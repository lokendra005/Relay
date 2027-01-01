"""Run newline-delimited user messages in one resumable native agent session."""
import json
import os
import subprocess
import sys

from . import projects, recovery
from .journal import Journal
from .launch import remember


def run(client, stdin=sys.stdin, stdout=sys.stdout, *, plain=False):
    target = projects.resolve(os.getcwd())
    if not target:
        raise ValueError("Connect this project using Connect agents.command first.")
    root = projects.base()/"spaces"/target[1]
    if root.is_symlink() or not (root/"workroom.db").is_file() or (root/"workroom.db").is_symlink():
        raise ValueError("Cannot open the connected project.")
    journal = Journal(root)
    session = None
    if client == "cursor":
        session = subprocess.check_output(["agent", "create-chat"], text=True, stdin=subprocess.DEVNULL).strip()
        if not recovery.IDENTIFIER.fullmatch(session):
            raise ValueError("Cursor did not return a valid chat ID.")
    for line in stdin:
        if plain:
            task = line.removesuffix("\n").removesuffix("\r")
            if not task.strip():
                raise ValueError("Each input line must contain a nonempty task.")
        else:
            try:
                item = json.loads(line)
                task = item["text"]
                if not isinstance(task, str) or not task.strip() or set(item) != {"text"}:
                    raise ValueError
            except (ValueError, TypeError, KeyError):
                raise ValueError("Each input line must be a JSON object with one nonempty text field.") from None
        if client == "codex":
            command = ["codex", "exec", "--sandbox", "read-only", "--json", "-"] if session is None else ["codex", "exec", "resume", "--json", session, "-"]
        else:
            command = ["agent", "--print", "--mode", "ask", "--output-format", "stream-json", "--resume", session]
        # The client blocks on stdin until the durable copy has committed.
        wrapper = "import os,sys; os.environ['KARYATRAIL_LAUNCH_ID']=b''.join(iter(lambda: os.read(0,1), b'\\n')).decode(); os.execvp(sys.argv[1],sys.argv[1:])"
        process = subprocess.Popen([sys.executable, "-I", "-c", wrapper, *command],
                                   stdin=subprocess.PIPE, stdout=subprocess.PIPE)
        try:
            ident, key = remember(journal, client, task, pid=process.pid)
            print(json.dumps({"type": "saved", "case": key, "id": ident}), file=stdout, flush=True)
            process.stdin.write((ident+"\n").encode()+task.encode("utf-8"))
            process.stdin.close()
            completed = False
            for raw in process.stdout:
                event = json.loads(raw)
                if client == "codex" and event.get("type") == "thread.started":
                    found = event.get("thread_id")
                    if not isinstance(found, str) or not recovery.IDENTIFIER.fullmatch(found) or (session and session != found):
                        raise ValueError("Codex returned an unexpected session ID.")
                    session = found
                if client == "codex" and event.get("type") == "turn.completed":
                    completed = True
                if client == "cursor" and event.get("type") == "result":
                    completed = event.get("subtype") == "success" and event.get("is_error") is False and event.get("session_id") == session
                print(json.dumps({"type": "event", "event": event}, ensure_ascii=False), file=stdout, flush=True)
            if process.wait() != 0 or not session or not completed:
                raise ValueError("The agent did not complete. The saved task remains available for recovery.")
            print(json.dumps({"type": "turn_complete", "session": session}), file=stdout, flush=True)
        finally:
            if process.poll() is None:
                process.kill()
                process.wait()
