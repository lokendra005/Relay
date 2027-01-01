import hashlib
import json
import sqlite3
from contextlib import closing
from uuid import uuid4

import pytest

from workroom import automatic, connect
from workroom.journal import Journal


@pytest.fixture
def chat(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    project = tmp_path/"My project"
    project.mkdir()
    journal = Journal(tmp_path)
    session = str(uuid4())
    folder = hashlib.md5(str(project.resolve()).encode(), usedforsecurity=False).hexdigest()
    store = tmp_path/".cursor/chats"/folder/session/"store.db"
    store.parent.mkdir(parents=True)
    with journal.db() as db:
        db.execute("INSERT INTO auto_memory VALUES('engineering')")

    def event(kind="sessionEnd", **kw):
        fields = dict(hook_event_name=kind, workspace_roots=[str(project)], session_id=session,
                      final_status="completed", transcript_path=str(tmp_path/"ignored"))
        automatic.hook(tmp_path, "engineering", "cursor", project, fields | kw)

    def notes():
        with journal.db() as db:
            return [tuple(r) for r in db.execute("SELECT title,summary FROM handoffs ORDER BY rowid")]

    event("sessionStart")
    with closing(sqlite3.connect(store)) as db:
        db.executescript("CREATE TABLE meta(key TEXT,value TEXT);CREATE TABLE blobs(data BLOB);")
        db.execute("INSERT INTO meta VALUES('0',?)", (json.dumps({"agentId":session}).encode().hex(),))

        def add(role, text, kind="text"):
            content = [dict(type=kind, text=text)]
            if role == "assistant":
                content.insert(0, dict(type="reasoning", text="not for sharing"))
            db.execute("INSERT INTO blobs VALUES(?)", (json.dumps(dict(role=role,content=content)).encode(),))
            db.commit()

        add("user", "<user_query>Private question about GO-83</user_query>")
        add("assistant", "intermediate")
        add("tool", "private output")
        add("assistant", "Violet")
        yield event, notes, add, db, store


def test_cursor_local_save_without_mcp_and_resume(chat):
    event, notes, add, _, _ = chat
    config = {}
    for _ in range(2):
        connect.hooks(config, "cursor", "bridge")
    assert config["hooks"]["sessionEnd"] == [{"command":"bridge"}]
    event()
    event()
    add("user", "<user_query>Follow up</user_query>")
    add("assistant", "Blue")
    event()
    add("user", "<user_query>New question HI-22</user_query>")
    add("assistant", "password: skip this")
    event()
    assert notes() == [("GO-83 · Automatic note", reply) for reply in ("Violet", "Blue")]


@pytest.mark.parametrize("issue", ["cancelled", "wrong_id", "symlink", "unregistered", "tool", "schema", "native"])
def test_cursor_no_import_or_replay(chat, issue):
    event, notes, add, db, store = chat
    if issue == "cancelled":
        event(final_status="aborted")
    elif issue == "wrong_id":
        db.execute("UPDATE meta SET value=?", (json.dumps({"agentId":str(uuid4())}).encode().hex(),))
        db.commit()
    elif issue == "symlink":
        store.symlink_to(store.rename(store.with_name("elsewhere")))
    elif issue == "unregistered":
        event(final_status="error")
        event("sessionStart")  # already exists, no history import
    elif issue == "tool":
        add("assistant", "internal", "tool-call")
    elif issue == "schema":
        db.execute("DROP TABLE blobs")
    else:
        event("afterAgentResponse", text="GO-83 native answer")
    event()
    assert notes() == ([("GO-83 · Automatic note", "GO-83 native answer")] if issue=="native" else [])
