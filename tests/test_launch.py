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
    for task in ["", "api key private", "hi@example.org", "A-1 and A-2", "x\x1btest"]:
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
    def task(args):
        invocation = launch.native_task(args)
        return invocation.prompt if invocation and invocation.prompt != "-" else None
    monkeypatch.setenv("RELAY_CUTOVER_DIR", str(tmp_path/"data"))
    assert task(["agent","-p","--mode","ask","task"])
    assert task(["codex","exec","--sandbox","read-only","task"])
    assert task(["claude","-p","--tools","","--","task"])
    for command in [
        ["codex"], ["claude"], ["agent"], ["cursor-agent", "--mode=ask"],
        ["codex", "--model", "example", "exec"], ["claude", "--model", "example", "-p"],
        ["agent", "--mode", "ask", "--print"], ["codex", "e", "--json"]
    ]:
        assert task(command+["QA-99 review this"])=="QA-99 review this"
    assert task(["agent","review the plan","--mode","ask"])=="review the plan"
    for args in [["codex","login"], ["claude","auth","login"], ["agent","status"],
                 ["agent","--workspace","path","my task"], ["claude","--model","my model"],
                 ["codex","exec","--","more","words"], ["claude","-p","--tools","text"],
                 ["codex","login","value"],["agent","-p","--api-key","value"],
                 ["codex","exec","--cd","other","task"],["claude","-p","-"]]:
        assert not task(args)
    path=tmp_path/".zshrc"
    path.write_text("# existing\n")
    connect.shell(tmp_path)
    connect.shell(tmp_path)
    assert path.read_text().count("# KaryaTrail tasks")==1
    assert (tmp_path/".zshrc.before-karyatrail").read_text()=="# existing\n"


@pytest.mark.parametrize("source", ["codex", "claude", "cursor"])
def test_interactive_turn_saved_privately_until_success(project, source, tmp_path, monkeypatch, capsys):
    session = str(uuid4())
    turn = str(uuid4())
    fields = dict(session_id=session, cwd=str(tmp_path), workspace_roots=[str(tmp_path)],
                  turn_id=turn, prompt_id=turn)

    def fire(kind, **args):
        automatic.hook(tmp_path,"engineering",source,tmp_path,dict(fields,hook_event_name=kind,**args),
                       save_tasks=True)

    submit = "beforeSubmitPrompt" if source == "cursor" else "UserPromptSubmit"
    if source=="cursor":
        fire("sessionStart")
    monkeypatch.setattr(recovery,"parent",os.getpid)
    fire(submit,prompt="DATA-19 private question")
    assert "private question" not in capsys.readouterr().out
    with project.db() as db:
        assert db.execute("SELECT task FROM task_starts").fetchone()[0]=="DATA-19 private question"
    def gone(pid, sig):
        raise ProcessLookupError
    with monkeypatch.context() as m:
        m.setattr(recovery.os,"kill",gone)
        packet = automatic.recall(project,"engineering","DATA-19")
    assert "private question" not in json.dumps(packet)
    assert packet["notes"][0]["title"]=="DATA-19 · Interrupted"
    fields.update(turn_id=str(uuid4()),prompt_id=str(uuid4()))
    fire(submit,prompt="DATA-20 next task")
    fire("afterAgentResponse" if source=="cursor" else "Stop",text="done",last_assistant_message="done")
    with project.db() as db:
        assert [r[0] for r in db.execute("SELECT task FROM task_starts")]==["DATA-19 private question"]


def test_prompt_backups_opt_in_and_filter(project, tmp_path):
    for save,task in [(False,"H-21 no opt in"),(True,"H-22 password example"),(True,"H-23 and H-24")]:
        automatic.hook(tmp_path,"engineering","claude",tmp_path,dict(session_id=str(uuid4()),
                       prompt_id=str(uuid4()),cwd=str(tmp_path),hook_event_name="UserPromptSubmit",prompt=task),
                       save_tasks=save)
    with project.db() as db:
        assert not db.execute("SELECT * FROM task_starts").fetchall()


@pytest.mark.parametrize("status", ["error", "aborted", "completed"])
def test_cursor_end_without_verified_answer_keeps_task(project, tmp_path, monkeypatch, status):
    ident, key = launch.remember(project, "cursor", "QA-91 private task")
    monkeypatch.setenv("KARYATRAIL_LAUNCH_ID", ident)
    monkeypatch.setattr(recovery, "parent", os.getpid)
    fields = dict(session_id=str(uuid4()), workspace_roots=[str(tmp_path)], final_status=status)
    for kind in ("sessionStart", "sessionEnd", "sessionEnd"):
        automatic.hook(tmp_path, "engineering", "cursor", tmp_path, dict(fields, hook_event_name=kind))
    with project.db() as db:
        row, = db.execute("SELECT task,session FROM task_starts").fetchall()
        assert tuple(row) == ("QA-91 private task", None)
        note, = db.execute("SELECT title,summary FROM handoffs").fetchall()
        assert note[0] == key+" · Interrupted" and "private task" not in note[1]


def test_cursor_start_receives_only_matching_case_memory(project, tmp_path, monkeypatch, capsys):
    with project.db() as db:
        automatic.capture(db, "engineering", "claude", "approved checklist", brief="QA-234")
        automatic.capture(db, "engineering", "codex", "wrong checklist", brief="QA-235")
    ident, _ = launch.remember(project, "cursor", "QA-234 private task")
    monkeypatch.setenv("KARYATRAIL_LAUNCH_ID", ident)
    monkeypatch.setattr(recovery, "parent", os.getpid)
    automatic.hook(tmp_path, "engineering", "cursor", tmp_path, dict(
        hook_event_name="sessionStart", session_id=str(uuid4()), workspace_roots=[str(tmp_path)]))
    payload = json.loads(capsys.readouterr().out)["additional_context"]
    assert "approved checklist" in payload
    assert "wrong checklist" not in payload and "private task" not in payload


@pytest.mark.parametrize("line", ["QA-96 review the queue", ""])
def test_cursor_first_task_in_connected_terminal(tmp_path, monkeypatch, line):
    import io

    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("RELAY_CUTOVER_DIR", str(tmp_path))
    (tmp_path/"identity.db").touch()
    (tmp_path/"desktop").mkdir()
    (tmp_path/"desktop/save-tasks").touch()
    (tmp_path/"spaces"/"test").mkdir(parents=True)
    journal = Journal(tmp_path/"spaces"/"test")
    with journal.db() as db:
        db.execute("INSERT INTO auto_memory VALUES('engineering')")
    monkeypatch.setattr(launch.projects, "resolve", lambda _: (tmp_path, "test"))
    monkeypatch.setattr(sys, "argv", ["kt", "--native", "agent"])
    stdin = io.StringIO(line+"\n")
    monkeypatch.setattr(stdin, "isatty", lambda: True)
    monkeypatch.setattr(sys, "stdin", stdin)
    monkeypatch.setattr(sys.stderr, "isatty", lambda: True)
    monkeypatch.setenv("KARYATRAIL_LAUNCH_ID", "")

    def execute(binary, args):
        assert binary == "agent"
        assert args == (["agent", "--", line] if line else ["agent"])
        with journal.db() as db:
            tasks = [row[0] for row in db.execute("SELECT task FROM task_starts")]
            assert tasks == ([line] if line else [])
        raise SystemExit(0)

    monkeypatch.setattr(os, "execvp", execute)
    with pytest.raises(SystemExit) as exit:
        launch.main()
    assert exit.value.code == 0


@pytest.mark.parametrize("args", [
    ["codex", "exec", "--effort", "low", "--color=never", "-sread-only", "--no-subagents"],
    ["codex", "-c", 'profile="QA-46"', "exec", "--output-last-message", "out.txt"],
    ["claude", "--permission-mode", "plan", "--verbose", "-p", "--tools", "Read", "Grep", "--"],
    ["cursor-agent", "-p", "-H", "X-Trace: QA-47", "--plan", "--stream-partial-output"],
    ["agent", "--api-key", "do-not-capture", "-p", "--future=value"],
    ["codex", "exec", "--new-option", "do-not-capture", "--color", "auto", "--"],
])
def test_only_positional_prompt_is_backed_up(args):
    parsed = launch.native_task(args + ["QA-45 review dependencies"])
    assert parsed == launch.Invocation("QA-45 review dependencies", Path.cwd(), True)


@pytest.mark.parametrize("args", [
    ["codex", "exec", "--unknown", "do-not-capture"],
    ["agent", "--api-key", "do-not-capture"],
    ["agent", "login", "--api-key", "do-not-capture"],
    ["claude", "-p", "--input-format=stream-json", "QA-42 ignored"],
    ["codex", "exec", "--worktree", "QA-42 ignored"],
    ["codex", "exec", "--cd", ".", "-C", ".", "QA-42 ignored"],
    ["codex", "exec", "--help"],
])
def test_ambiguous_invocations_are_not_prompts(args):
    assert launch.native_task(args) is None


def test_case_saved_to_selected_directory(tmp_path):
    folder = tmp_path/"selected project"
    folder.mkdir()
    for command in (["codex", "exec", "-C", str(folder)], ["codex", "exec", "-C"+str(folder)],
                    ["agent", "-p", "--workspace="+str(folder)]):
        assert launch.native_task(command + ["QA-11 verify"]).folder == folder.resolve()


def test_missing_partial_stage_cannot_start_task(project):
    with pytest.raises(ValueError, match='partial task was removed'):
        launch.remember(project, 'codex', 'QA-3 review', stage='a'*32)
    with project.db() as db:
        assert not db.execute('SELECT 1 FROM task_starts').fetchone()
        assert not db.execute('SELECT 1 FROM pending_turns').fetchone()
