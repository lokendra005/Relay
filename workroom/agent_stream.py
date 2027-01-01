"""Run newline-delimited user messages in one resumable native agent session."""
import json
import os
import queue
import subprocess
import sys
import threading
from uuid import uuid4

from . import automatic, partial_seal, projects, recovery
from .journal import Journal, now
from .launch import remember


def plain_lines(journal, client, source):
    """Persist every received chunk before waiting for more input or starting a turn."""
    def save(item):
        data = bytes(item[1])
        if automatic.SENSITIVE.search(data.decode("utf-8", "ignore")):
            with journal.db() as db:
                db.execute("BEGIN IMMEDIATE")
                db.execute("DELETE FROM task_starts WHERE id=?", (item[0],))
                db.execute("DELETE FROM pending_turns WHERE channel='engineering' AND source=? AND session=? AND pid=?",
                           (client, "launch:"+item[0], os.getpid()))
                if len(item) > 2:
                    db.execute("DELETE FROM partial_key_records WHERE id=?", (item[0],))
                    db.execute("INSERT OR IGNORE INTO partial_key_cleanup VALUES(?)", (item[0],))
            if len(item) > 2:
                partial_seal.retire(journal, item[0])
            raise ValueError("Remove sensitive text or fenced code before saving a task.")
        if len(item) == 2:
            item.append(partial_seal.create(item[0]))
        encrypted = partial_seal.MAGIC + item[2].encrypt(data)
        with journal.db() as db:
            db.execute("PRAGMA synchronous=FULL")
            db.execute("BEGIN IMMEDIATE")
            if not automatic.enabled(db, "engineering"):
                raise ValueError("Automatic handoffs are paused.")
            ident = item[0]
            if len(item) > 3 and not db.execute(
                    "SELECT 1 FROM pending_turns WHERE channel=? AND source=? AND session=? AND pid=?",
                    ("engineering", client, "launch:"+ident, os.getpid())).fetchone():
                raise ValueError("The partial task was removed. Start it again.")
            found = {m.upper() for m in automatic.CASE.findall(data.decode("utf-8", "ignore"))}
            key = next(iter(found)) if len(found) == 1 else "KT-"+str(int(ident[:10], 16)).zfill(12)
            db.execute("INSERT OR IGNORE INTO partial_key_records VALUES(?)", (ident,))
            db.execute("INSERT OR REPLACE INTO task_starts VALUES(?,?,?,?,?,?,?)",
                       (ident, "engineering", client, key, encrypted, now(), "launch:"+ident))
            db.execute("INSERT OR REPLACE INTO pending_turns VALUES(?,?,?,?,?,?,?,?)",
                       ("engineering", client, "launch:"+ident, "", key, os.getcwd(), os.getpid(), ""))
        if len(item) == 3:
            item.append(True)

    ready = queue.Queue()

    def receive():
        tail = None
        try:
            while raw := os.read(source.fileno(), 65536):
                for part in raw.splitlines(keepends=True):
                    if tail is None:
                        tail = [uuid4().hex, bytearray()]
                    tail[1].extend(part)
                    save(tail)
                    if part.endswith(b"\n"):
                        ready.put(tail[0])
                        tail = None
            if tail:
                ready.put(tail[0])
        except Exception as error:
            ready.put(error)
        finally:
            ready.put(None)

    threading.Thread(target=receive, daemon=True).start()
    while True:
        item = ready.get()
        if item is None:
            return
        if isinstance(item, Exception):
            raise item
        with journal.db() as db:
            row = db.execute("SELECT task FROM task_starts WHERE id=? AND session=?",
                             (item, "launch:"+item)).fetchone()
        if not row:
            raise ValueError("The partial task was removed. Start it again.")
        yield item, partial_seal.decrypt(item, row["task"]).decode("utf-8")


def run(client, stdin=sys.stdin, stdout=sys.stdout, *, plain=False):
    target = projects.resolve(os.getcwd())
    if not target:
        raise ValueError("Connect this project using Connect agents.command first.")
    root = projects.base()/"spaces"/target[1]
    if root.is_symlink() or not (root/"workroom.db").is_file() or (root/"workroom.db").is_symlink():
        raise ValueError("Cannot open the connected project.")
    journal = Journal(root)
    if plain:
        partial_seal.drain(journal)
    session = None
    if client == "cursor":
        session = subprocess.check_output(["agent", "create-chat"], text=True, stdin=subprocess.DEVNULL).strip()
        if not recovery.IDENTIFIER.fullmatch(session):
            raise ValueError("Cursor did not return a valid chat ID.")
    lines = plain_lines(journal, client, stdin.buffer) if plain else ((None, line) for line in stdin)
    for stage, line in lines:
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
            ident, key = remember(journal, client, task, pid=process.pid, stage=stage)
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
