"""Cursor CLI builds that emit sessionStart/sessionEnd but no response event."""
import hashlib
import json
import re
import sqlite3
import sys
import subprocess
from contextlib import closing
from pathlib import Path


def messages(path, session, after):
    # shortcut: version-specific local Cursor store. Prefer native response events
    # and fail closed on a changed schema. Never follow an event's transcript path.
    with closing(sqlite3.connect(path.as_uri()+"?mode=ro", uri=True, timeout=1)) as store:
        store.execute("PRAGMA trusted_schema=OFF")
        store.execute("BEGIN")
        meta, = store.execute("SELECT value FROM meta WHERE key='0' AND length(value)<65536").fetchone()
        if json.loads(bytes.fromhex(meta))["agentId"] != session:
            raise ValueError("Session mismatch")
        end = store.execute("SELECT max(rowid) FROM blobs").fetchone()[0]
        rows = store.execute("""SELECT CASE WHEN length(data)<=2000000 THEN data END
                                FROM blobs WHERE rowid>? AND substr(data,1,1)=x'7b' ORDER BY rowid""", (after,))
        turns = []
        for raw, in rows:
            msg = json.loads(raw)
            role = msg.get("role")
            if role not in ("user", "assistant", "tool"):
                continue
            parts = msg["content"]
            if not isinstance(parts, list):
                turns.append([None, None])
                continue
            text = "\n".join(p["text"] for p in parts if p["type"] == "text")
            if role == "user":
                query = re.fullmatch(r"<user_query>\s*(.*?)\s*</user_query>", text, re.S)
                turns.append([query[1] if query else None, None])
            elif turns:
                # Keep only a completed text answer, never intermediate tool work.
                final = role == "assistant" and all(p["type"] in ("text", "reasoning") for p in parts)
                turns[-1][1] = text if final else None
        return end, turns


def store_path(project, session):
    # Cursor names workspace directories by this checksum of the absolute path.
    folder = hashlib.md5(str(Path(project).resolve()).encode(), usedforsecurity=False).hexdigest()
    return Path.home()/".cursor/chats"/folder/session/"store.db"


def revision(path):
    try:
        wal = path.with_name("store.db-wal")
        return str(max(path.stat().st_mtime_ns, wal.stat().st_mtime_ns if wal.is_file() else 0))
    except OSError:
        return ""


def resumed(row):
    # This CLI can skip sessionStart on --resume. Only inspect changed stores
    # after the client closes them. Never infer a crash from elapsed time.
    path = store_path(row["project"], row["session"])
    try:
        if path.resolve() != path or revision(path) == row["turn"]:
            return False
        opened = subprocess.run(["/usr/sbin/lsof", "-t", str(path)], capture_output=True, timeout=2)
        return opened.returncode == 1 and not opened.stdout and not opened.stderr
    except (OSError, RuntimeError, subprocess.SubprocessError):
        return False


def checkpoint(db, channel, project, session, event, stamp, key, *, recovering=False):
    from .automatic import capture, topic, interrupted

    if not re.fullmatch(r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}", session):
        return
    kind = event.get("hook_event_name")
    path = store_path(project, session)
    params = (channel, session)
    if kind == "sessionStart":
        db.execute("""DELETE FROM cursor_sessions WHERE updated<? AND NOT EXISTS
                      (SELECT 1 FROM pending_turns p WHERE p.channel=cursor_sessions.channel
                       AND p.session=cursor_sessions.session AND p.source='cursor')""", (stamp - 86400,))
        # Never import a pre-existing conversation on first connection.
        if not path.exists():
            db.execute("INSERT OR REPLACE INTO cursor_sessions VALUES(?,?,0,?)", (*params, stamp))
        return
    if kind == "afterAgentResponse" or (kind == "sessionEnd" and event.get("final_status") != "completed"):
        db.execute("DELETE FROM cursor_sessions WHERE channel=? AND session=?", params)
        return
    if kind != "sessionEnd" and not recovering:
        return
    row = db.execute("SELECT position,updated FROM cursor_sessions WHERE channel=? AND session=? AND updated>=?",
                     (*params, 0 if recovering else stamp - 86400)).fetchone()
    if not row:
        return
    found = False
    try:
        if path.resolve() != path or not path.is_file():
            raise ValueError("Invalid session store")
        position, turns = messages(path, session, row[0])
        if not position or position < row[0]:
            raise ValueError("Invalid session offset")
    except (OSError, sqlite3.Error, ValueError, TypeError, KeyError, AttributeError, RecursionError, RuntimeError):
        db.execute("DELETE FROM cursor_sessions WHERE channel=? AND session=?", params)
        if recovering:
            interrupted(db, channel, "cursor", key, None)
            return
        print("KaryaTrail could not verify this Cursor session. Start a new chat.", file=sys.stderr)
        return
    for prompt, answer in turns:
        if prompt is None:
            key = ""
            continue
        requested = topic(prompt)
        if requested != "Project":
            key = requested
        if recovering:
            found = True
            interrupted(db, channel, "cursor", key, answer)
        elif answer:
            key = key or topic(answer)
            capture(db, channel, "cursor", answer, brief=key if key != "Project" else "")
    if recovering and not found and not row[0]:
        interrupted(db, channel, "cursor", key, None)
    # Retain only an offset and revision for the 24-hour CLI resume window.
    if recovering and row[0] and not found:
        stamp = row[1]
    db.execute("INSERT OR REPLACE INTO cursor_sessions VALUES(?,?,?,?)", (*params, position, stamp))
    db.execute("INSERT OR REPLACE INTO pending_turns VALUES(?, 'cursor', ?, ?, ?, ?, 0, '')",
               (channel, session, revision(path), key, str(Path(project).resolve())))
    db.execute("INSERT OR REPLACE INTO active_cases VALUES(?,'cursor',?,?,?)", (channel, session, key, stamp))
    # An offset alone can represent a prompt or tool call without a final reply.
    return bool(turns and turns[-1][0] is not None and (turns[-1][1] or "").strip())
