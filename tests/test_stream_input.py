import json
import os
from pathlib import Path
import subprocess
import sys
from uuid import uuid4

from workroom import automatic, launch, projects, recovery
from workroom.stream_input import user_text


def frame(content, **extra):
    return (json.dumps(dict(type="user", message={"role":"user", "content":content}, **extra))+"\n").encode()


def test_only_user_text_is_eligible():
    assert user_text(frame("QA-91 task")) == "QA-91 task"
    assert user_text(frame([dict(type="text", text="QA-91"),dict(type="text", text="task")])) == "QA-91\ntask"
    for record in [b"not json", b"{}", b'{"type":"control_request"}',frame("skip",isReplay=True),
                   frame("skip",isSynthetic=True),frame("skip",parent_tool_use_id="tool"),
                   frame([dict(type="tool_result",content="ignore")]),frame([{"type":"image"}])]:
        assert user_text(record) is None


def test_stream_frames_replay_once_and_preserve_queued_tasks(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient
    from cutover.app import create_app
    from workspace_login import login
    monkeypatch.setenv("RELAY_CUTOVER_DIR", str(tmp_path))
    folder = tmp_path/"client"
    folder.mkdir()
    login(TestClient(create_app(tmp_path),base_url="http://localhost"),tmp_path)
    space = projects.connect(folder)
    j = launch.Journal(tmp_path/"spaces"/space)
    code = """
import sys
from workroom.stream_input import connect
connect(sys.argv[1])
sys.stdout.buffer.write(sys.stdin.buffer.read())
"""
    first = "OPS-1 " + "text " * 31000
    data = (frame(first)+b'{"type":"control_request"}\r\n'+frame("OPS-8 password: example")+
            frame([dict(type="tool_result",content="not a prompt")])+
            frame([dict(type="text", text="private mixed input"), dict(type="image")])+frame("OPS-2 task").rstrip())
    env = dict(os.environ, PYTHONPATH=str(Path(launch.__file__).resolve().parents[1]))
    proc = subprocess.run([sys.executable,"-c",code,space],cwd=folder,env=env,input=data,
                          stdout=subprocess.PIPE,stderr=subprocess.PIPE,timeout=10,check=True)
    assert proc.stdout == data and b"password" not in proc.stderr
    assert proc.stderr.count(b"could not back up this user message") == 1
    assert b"private mixed input" not in proc.stderr
    recovery.recover(j, "engineering")
    with j.db() as db:
        assert [r[0] for r in db.execute("SELECT task FROM task_starts ORDER BY rowid")] == [first,"OPS-2 task"]
        assert {r[0] for r in db.execute("SELECT title FROM handoffs")} == {"OPS-1 · Interrupted","OPS-2 · Interrupted"}


def test_first_completion_cannot_erase_queued_followup(tmp_path, monkeypatch):
    monkeypatch.setenv("RELAY_HOME", str(tmp_path/"empty"))
    monkeypatch.delenv("KARYATRAIL_LAUNCH_ID", raising=False)
    monkeypatch.setattr(recovery,"parent",os.getpid)
    stream = "a"*16
    monkeypatch.setenv("KARYATRAIL_STREAM",stream)
    j = launch.Journal(tmp_path)
    (tmp_path/"local-notes").touch()
    with j.db() as db:
        db.execute("INSERT INTO auto_memory VALUES('engineering')")
    for task in ("OPS-7 First", "Continue privately"):
        launch.remember(j,"claude",task,stream=stream)
    session = str(uuid4())
    def send(kind, turn, **extra):
        automatic.hook(tmp_path,"engineering","claude",tmp_path,dict(
            cwd=str(tmp_path),session_id=session,hook_event_name=kind,prompt_id=turn,**extra),save_tasks=True)
    turn = str(uuid4())
    send("UserPromptSubmit",turn,prompt="OPS-7 First")
    send("Stop",turn,last_assistant_message="OPS-7 Completed")
    send("UserPromptSubmit",str(uuid4()),prompt="Continue privately")
    with j.db() as db:
        row, = db.execute("SELECT subject,task FROM task_starts").fetchall()
        assert tuple(row)==("OPS-7","Continue privately")
