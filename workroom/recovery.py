"""Repair an interrupted desktop turn on the next memory read, without replaying work."""
import json
import os
import re
import subprocess
import time
from pathlib import Path

from . import automatic, cursor_cli

IDENTIFIER = re.compile(r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}")


def parent():
    pid = os.getppid()
    # Cursor runs its hook inside a short-lived shell.
    try:
        info = subprocess.check_output(["/bin/ps", "-p", str(pid), "-o", "ppid=,comm="],
                                       text=True, timeout=1).strip().split(None, 1)
        if len(info) == 2 and Path(info[1]).name in {"sh", "zsh", "bash", "dash"}:
            pid = int(info[0])
    except (OSError, ValueError, subprocess.SubprocessError):
        pass
    return pid


def track(db, channel, source, session, project, event, subject):
    if not IDENTIFIER.fullmatch(session):
        return
    kind = event.get("hook_event_name")
    turn = event.get("turn_id") or event.get("prompt_id") or ""
    params = (channel, source, session)
    if kind == "sessionEnd" and source == "cursor":
        # Successful CLI completion replaces the running PID with a resume offset.
        db.execute("""DELETE FROM pending_turns WHERE channel=? AND source=? AND session=?
                      AND (pid!=0 OR NOT EXISTS (SELECT 1 FROM cursor_sessions WHERE channel=? AND session=?))""",
                   (*params, channel, session))
    elif kind in ("Stop", "afterAgentResponse"):
        db.execute("DELETE FROM pending_turns WHERE channel=? AND source=? AND session=? AND (turn=? OR turn='' OR pid=0)",
                   (*params, turn))
    elif kind in ("UserPromptSubmit", "sessionStart", "beforeSubmitPrompt"):
        if source == "cursor":
            if not db.execute("SELECT 1 FROM cursor_sessions WHERE channel=? AND session=?", (channel, session)).fetchone():
                return
            turn = ""
        elif not isinstance(turn, str) or not IDENTIFIER.fullmatch(turn):
            return
        db.execute("INSERT OR REPLACE INTO pending_turns VALUES(?,?,?,?,?,?,?,?)",
                   (*params, turn, subject, str(Path(project).resolve()), parent(), event.get("transcript_path") or ""))


def transcript(row):
    """Accept assistant text only for the exact turn in a native, local transcript."""
    session, turn, project = row["session"], row["turn"], row["project"]
    path = Path(row["path"])
    codex = row["source"] == "codex"
    root = Path.home()/(".codex/sessions" if codex else ".claude/projects")
    name_ok = path.name.endswith("-"+session+".jsonl") if codex else path.name == session+".jsonl"
    if not name_ok or not path.is_relative_to(root) or path.resolve() != path or not path.is_file():
        return
    current = False
    result = None
    with path.open("rb") as f:
        # Bound the work for very long conversations. Never infer the turn from the last line.
        if os.fstat(f.fileno()).st_size > 16_000_000:
            f.seek(-16_000_000, 2)
            f.readline()
        for line in f:
            if not line.endswith(b"\n"):
                break
            item = json.loads(line)
            kind = item.get("type")
            if codex:
                payload = item.get("payload") or {}
                if kind == "turn_context":
                    if current and payload.get("turn_id") != turn:
                        break
                    current = payload.get("turn_id") == turn and payload.get("cwd") == project
                elif current and kind == "event_msg" and payload.get("type") == "turn_aborted":
                    return
                elif current and kind == "response_item" and payload.get("type") == "message" and payload.get("role") == "assistant":
                    result = "\n".join(part["text"] for part in payload["content"] if part["type"] == "output_text")
            elif item.get("sessionId") == session and item.get("cwd") == project and not item.get("isSidechain"):
                if kind == "user" and item.get("promptId"):
                    if current and item["promptId"] != turn:
                        break
                    current = item["promptId"] == turn
                elif current and kind == "assistant" and not item.get("isApiErrorMessage"):
                    text = "\n".join(part["text"] for part in item["message"]["content"] if part["type"] == "text")
                    result = text or result
    return result


def recover(journal, channel):
    with journal.db() as db:
        if not automatic.enabled(db, channel):
            return
        stamp = int(time.time())
        rows = db.execute("""SELECT p.rowid,p.*,c.updated FROM pending_turns p
            LEFT JOIN cursor_sessions c ON c.session=p.session AND c.channel=p.channel
            WHERE p.channel=?""", (channel,)).fetchall()
        for row in rows:
            watch = row["pid"] == 0
            expired = watch and (row["updated"] or 0) < stamp - 86400
            if watch:
                if not expired and not cursor_cli.resumed(row):
                    continue
            else:
                try:
                    os.kill(row["pid"], 0)
                    continue
                except PermissionError:
                    continue
                except ProcessLookupError:
                    pass
            # Claim and checkpoint atomically. A concurrent Stop, pause or another reader wins.
            if not db.execute("DELETE FROM pending_turns WHERE rowid=? AND session=? AND turn=? AND pid=?",
                              (row["rowid"], row["session"], row["turn"], row["pid"])).rowcount:
                continue
            key, source = row["subject"], row["source"]
            db.execute("UPDATE task_starts SET session=NULL WHERE channel=? AND source=? AND session=?",
                       (channel, source, row["session"]))
            if expired:
                db.execute("DELETE FROM cursor_sessions WHERE channel=? AND session=?", (channel, row["session"]))
                continue
            if row["session"].startswith("launch:"):
                automatic.interrupted(db, channel, source, key, None)
                continue
            if source == "cursor":
                cursor_cli.checkpoint(db, channel, row["project"], row["session"], {}, stamp, key, recovering=True)
                continue
            text = None
            try:
                text = transcript(row)
            except (OSError, ValueError, TypeError, KeyError, AttributeError, RecursionError, RuntimeError):
                pass
            automatic.interrupted(db, channel, source, key, text)
