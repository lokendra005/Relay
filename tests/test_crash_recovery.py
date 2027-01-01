import json
import os
from uuid import uuid4

import pytest

from workroom import automatic, recovery
from workroom.journal import Journal


@pytest.fixture(params=["claude", "codex"])
def turn(request, tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    project = tmp_path/"project"
    project.mkdir()
    j = Journal(tmp_path)
    session, turn = str(uuid4()), str(uuid4())
    client = request.param
    codex = client == "codex"
    file = (tmp_path/".codex/sessions"/f"rollout-date-{session}.jsonl" if codex
            else tmp_path/".claude/projects/trial"/f"{session}.jsonl")
    file.parent.mkdir(parents=True)
    with j.db() as db:
        db.execute("INSERT INTO auto_memory VALUES('engineering')")
    (tmp_path/"local-notes").touch()
    fields = {"turn_id" if codex else "prompt_id": turn, "cwd":str(project),
              "session_id":session, "transcript_path":str(file)}

    def fire(kind, **kw):
        automatic.hook(tmp_path, "engineering", client, project, fields | dict(hook_event_name=kind, **kw))

    monkeypatch.setattr(recovery, "parent", os.getpid)
    fire("UserPromptSubmit", prompt="CASE-101 private user input")
    def write(text, *, cwd=project, ref=turn):
        if codex:
            events = [dict(type="turn_context", payload=dict(turn_id=ref, cwd=str(cwd))),
                      dict(type="response_item", payload=dict(type="message", role="user", content=[])),
                      dict(type="response_item", payload=dict(type="message", role="assistant",
                           content=[dict(type="output_text", text=text)]))]
        else:
            same = dict(sessionId=session, cwd=str(cwd))
            events = [dict(type="user",promptId=ref,**same),
                      dict(type="assistant",message=dict(content=[dict(type="thinking",thinking="private"),
                            dict(type="text", text=text)]),**same)]
        file.write_text("".join(json.dumps(e)+"\n" for e in events)+"{")

    def crash():
        def gone(pid, sig):
            assert pid == os.getpid() and sig == 0
            raise ProcessLookupError
        monkeypatch.setattr(recovery.os, "kill", gone)
    return j, fire, write, file, crash


def test_recover_once_after_exit(turn):
    j, _, write, _, crash = turn
    write("Inspect yellow gate")
    assert not automatic.recall(j,"engineering","CASE-101")["notes"]
    crash()
    for _ in range(2):
        note, = automatic.recall(j,"engineering","CASE-101")["notes"]
        assert not automatic.recall(j,"engineering","CASE-101",team=True)["notes"]
        assert note["title"] == "CASE-101 · Interrupted"
        assert "Inspect yellow gate" in note["summary"] and "private" not in note["summary"]
        assert not automatic.recall(j,"engineering","CASE-10")["notes"]
    with j.db() as db:
        assert not db.execute("SELECT * FROM pending_turns").fetchall()
        db.execute("UPDATE handoffs SET state='withdrawn'")
    assert not automatic.recall(j,"engineering","CASE-101")["notes"]


@pytest.mark.parametrize("kind", ["wrong_turn","wrong_project","symlink","credential","missing","stop"])
def test_no_transcript_leaks(turn, tmp_path, kind):
    j, fire, write, file, crash = turn
    if kind == "wrong_turn":
        write("private",ref=str(uuid4()))
    if kind == "wrong_project":
        write("private",cwd=tmp_path)
    if kind == "symlink":
        write("private")
        file.symlink_to(file.rename(tmp_path/"other"))
    if kind == "credential":
        write("private api key")
    if kind == "stop":
        write("private")
        fire("Stop",last_assistant_message="finished")
    crash()
    note, = automatic.recall(j,"engineering","CASE-101")["notes"]
    assert "private" not in note["summary"]
    assert ("Interrupted" in note["title"]) == (kind != "stop")


def test_recovery_preserves_work_without_retry(tmp_path):
    j = Journal(tmp_path)
    with j.db() as db:
        db.execute("INSERT INTO auto_memory VALUES('engineering')")
    key = j.create("engineering", "GO-121 analyze", {})
    j.start(key)
    j.record(key,"analyst","first",dict(state="done",answer="Blue result"))
    j.record(key,"analyst","second",dict(state="waiting",answer="unapproved"))
    j.recover()
    j.recover()
    assert j.read(key)["status"] == "failed" and not j.start(key)
    with j.db() as db:
        row, = db.execute("SELECT * FROM handoffs")
        assert row["title"] == "GO-121 · Interrupted"
        assert "Blue result" in row["summary"] and "unapproved" not in row["summary"]
