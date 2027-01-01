"""Cursor CLI builds that emit sessionStart/sessionEnd but no response event."""
import hashlib
import json
import re
import sqlite3
import sys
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


def checkpoint(db, channel, project, session, event, stamp, key):
    from .automatic import capture, topic

    if not re.fullmatch(r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}", session):
        return
    kind = event.get("hook_event_name")
    # Cursor names workspace directories by this checksum of the absolute path.
    folder = hashlib.md5(str(Path(project).resolve()).encode(), usedforsecurity=False).hexdigest()
    path = Path.home()/".cursor/chats"/folder/session/"store.db"
    params = (channel, session)
    if kind == "sessionStart":
        db.execute("DELETE FROM cursor_sessions WHERE updated<?", (stamp - 86400,))
        # Never import a pre-existing conversation on first connection.
        if not path.exists():
            db.execute("INSERT OR REPLACE INTO cursor_sessions VALUES(?,?,0,?)", (*params, stamp))
        return
    if kind == "afterAgentResponse" or (kind == "sessionEnd" and event.get("final_status") != "completed"):
        db.execute("DELETE FROM cursor_sessions WHERE channel=? AND session=?", params)
        return
    if kind != "sessionEnd":
        return
    row = db.execute("SELECT position FROM cursor_sessions WHERE channel=? AND session=? AND updated>=?",
                     (*params, stamp - 86400)).fetchone()
    if not row:
        return
    try:
        if path.resolve() != path or not path.is_file():
            raise ValueError("Invalid session store")
        position, turns = messages(path, session, row[0])
        if not position or position < row[0]:
            raise ValueError("Invalid session offset")
    except (OSError, sqlite3.Error, ValueError, TypeError, KeyError, AttributeError):
        db.execute("DELETE FROM cursor_sessions WHERE channel=? AND session=?", params)
        print("KaryaTrail could not verify this Cursor session. Start a new chat.", file=sys.stderr)
        return
    for prompt, answer in turns:
        if prompt is None:
            key = ""
            continue
        requested = topic(prompt)
        if requested != "Project":
            key = requested
        if answer:
            key = key or topic(answer)
            capture(db, channel, "cursor", answer, brief=key if key != "Project" else "")
    db.execute("INSERT OR REPLACE INTO cursor_sessions VALUES(?,?,?,?)", (*params, position, stamp))
    db.execute("INSERT OR REPLACE INTO active_cases VALUES(?,'cursor',?,?,?)", (channel, session, key, stamp))
