import json
import os
import subprocess
import sys
from uuid import uuid4
from pathlib import Path

import pytest

from workroom import automatic, connect, launch, recovery
from workroom.journal import Journal


@pytest.fixture
def project(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("KARYATRAIL_LAUNCH_ID", raising=False)
    monkeypatch.setenv("RELAY_HOME", str(tmp_path/"providers"))
    j = Journal(tmp_path)
    with j.db() as db:
        db.execute("INSERT INTO auto_memory VALUES('engineering')")
    (tmp_path/"local-notes").touch()
    return j


@pytest.mark.parametrize("client", ["cursor", "codex", "claude"])
def test_instant_exit_before_hook(project, client, capsys):
    task = "OPS-987 review the private queue"
    code = """from workroom.launch import remember, Journal
from pathlib import Path
import os, sys
remember(Journal(Path.cwd()), sys.argv[1], sys.argv[2])
os._exit(17)
"""
    env = dict(os.environ, PYTHONPATH=str(Path(launch.__file__).resolve().parents[1]))
    assert subprocess.run([sys.executable, "-c", code, client, task], env=env).returncode == 17
    launch.manage(project,"show",["ops-987"])
    assert capsys.readouterr().out.strip() == task
    for _ in range(2):
        packet = automatic.recall(project,"engineering","OPS-987")
        note, = packet["notes"]
        assert note["source"] == client and note["title"] == "OPS-987 · Interrupted"
        assert "private queue" not in json.dumps(packet)
    assert not automatic.recall(project,"engineering","OPS-987",team=True)["notes"]


@pytest.mark.parametrize("client", ["cursor", "codex", "claude"])
def test_transfer_and_finish(project, tmp_path, monkeypatch, client):
    ident, key = launch.remember(project,client,"single task")
    assert automatic.CASE.fullmatch(key)
    monkeypatch.setenv("KARYATRAIL_LAUNCH_ID", ident)
    monkeypatch.setattr(recovery,"parent",os.getpid)
    session = str(uuid4())
    fields = dict(session_id=session,cwd=str(tmp_path),workspace_roots=[str(tmp_path)],
                  turn_id=str(uuid4()),prompt_id=str(uuid4()))
    def send(kind, **args):
        automatic.hook(tmp_path, "engineering",client,tmp_path,dict(fields,hook_event_name=kind,**args))
    send("sessionStart" if client=="cursor" else "UserPromptSubmit",prompt="single task")
    with project.db() as db:
        assert [tuple(r) for r in db.execute("SELECT session,subject FROM pending_turns")] == [(session,key)]
    send("afterAgentResponse" if client=="cursor" else "Stop",text="finished",last_assistant_message="finished")
    with project.db() as db:
        assert not db.execute("SELECT * FROM task_starts").fetchall()
        assert not db.execute("SELECT * FROM pending_turns").fetchall()
        assert db.execute("SELECT title FROM handoffs").fetchone()[0] == key+" · Automatic note"


def test_sensitive_paused_and_duplicate_cases(project, capsys):
    for task in ["", "api key private", "hi@example.org", "A-1 and A-2", "x\x1btest", "a "*17000]:
        with pytest.raises(ValueError):
            launch.remember(project,"cursor",task)
    one, _ = launch.remember(project,"cursor","QA-7 first")
    two, _ = launch.remember(project,"cursor","QA-7 second")
    with pytest.raises(ValueError):
        launch.manage(project,"show",["QA-7"])
    with pytest.raises(ValueError):
        launch.manage(project,"list",[two])
    launch.manage(project,"forget",[one])
    launch.manage(project,"show",[two])
    assert capsys.readouterr().out.strip()=="QA-7 second"
    with project.db() as db:
        db.execute("DELETE FROM auto_memory")
    with pytest.raises(ValueError):
        launch.remember(project,"claude","paused task")


def test_shell_installer_and_native_options(tmp_path, monkeypatch):
    monkeypatch.setenv("RELAY_CUTOVER_DIR", str(tmp_path/"data"))
    assert launch.supported(["agent","-p","--mode","ask","task"])
    assert launch.supported(["codex","exec","--sandbox","read-only","task"])
    assert launch.supported(["claude","-p","--tools","","--","task"])
    for args in [["codex","login","value"],["agent","-p","--api-key","value"],
                 ["codex","exec","--cd","other","task"],["claude","-p","-"]]:
        assert not launch.supported(args)
    path=tmp_path/".zshrc"
    path.write_text("# existing\n")
    connect.shell(tmp_path)
    connect.shell(tmp_path)
    assert path.read_text().count("# KaryaTrail tasks")==1
    assert (tmp_path/".zshrc.before-karyatrail").read_text()=="# existing\n"
