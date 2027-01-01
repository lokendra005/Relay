"""Commit a private recovery copy before replacing this process with a coding client."""
import os
import secrets
import codecs
import json
from itertools import chain
import stat
import tempfile
import sqlite3
import sys
from collections import deque
from dataclasses import dataclass
from pathlib import Path
from uuid import uuid4

from . import automatic, projects, recovery
from .journal import Journal, now

CLIENTS = {"codex": ["codex", "exec"], "claude": ["claude", "-p"], "cursor": ["agent", "-p"]}
USAGE = """kt {codex|claude|cursor} 'CASE-42 task'   (use - to read a task from stdin)
kt stream {codex|cursor} [--text]  (one message per line)
kt list
kt show CASE-42  (or use the task ID)
kt forget TASK_ID"""
CHANNEL = "engineering"
BLOCK = 65536


def reference(task):
    """Validate the entire input, including tokens split across read boundaries."""
    keys = set()
    seen = False
    carry = ""
    overlap = 512
    chunks = [task] if isinstance(task, str) else codecs.iterdecode(task.parts(), "utf-8")
    for part in chunks:
        if any(not c.isprintable() and c not in "\n\t\r" for c in part):
            raise ValueError("Use printable text for recovery.")
        seen |= bool(part.strip())
        text = carry + part
        if automatic.SENSITIVE.search(text):
            raise ValueError("Remove sensitive text or fenced code before saving a task.")
        # Keep the last possible unfinished case until its right boundary is known.
        # Only a truncated window can invent a left boundary at position zero.
        for match in automatic.CASE.finditer(text):
            if match.end() < len(text) and (match.start() or len(carry) < overlap):
                keys.add(match[0].upper())
        carry = text[-overlap:]
    if not seen:
        raise ValueError("Use a nonempty text task.")
    for match in automatic.CASE.finditer(carry):
        if match.end() == len(carry):
            keys.add(match[0].upper())
    if len(keys) > 1:
        raise ValueError("Give each case a separate task.")
    return next(iter(keys)) if keys else f"KT-{secrets.randbelow(10**12):012d}"


@dataclass
class PipedTask:
    prompt: str
    size: int

    def parts(self):
        if self.prompt:
            yield self.prompt.encode() + b"\n\n<stdin>\n"
        offset = 0
        while offset < self.size:
            piece = os.pread(0, min(BLOCK, self.size - offset), offset)
            if not piece:
                raise OSError("Incomplete input snapshot.")
            offset += len(piece)
            yield piece
        if self.prompt:
            yield b"\n</stdin>"


def remember(journal, source, task, *, folder=None, pid=None, stream="", stage=None):
    key = reference(task)
    ident = stream + uuid4().hex[len(stream):]
    session = "launch:" + ident
    with journal.db() as db:
        db.execute("PRAGMA synchronous=FULL")
        db.execute("BEGIN IMMEDIATE")
        if not automatic.enabled(db, CHANNEL):
            raise ValueError("Automatic handoffs are paused.")
        if stage and not db.execute("SELECT 1 FROM pending_turns WHERE channel=? AND source=? AND session=? AND pid=?",
                                    (CHANNEL, source, "launch:"+stage, os.getpid())).fetchone():
            raise ValueError("The partial task was removed. Start it again.")
        if isinstance(task, PipedTask) and task.size <= BLOCK:
            task = b"".join(task.parts()).decode()
        if isinstance(task, PipedTask):
            # Store large inputs incrementally in the same transaction as the case marker.
            size = task.size + (len(task.prompt.encode()) + len(b"\n\n<stdin>\n\n</stdin>") if task.prompt else 0)
            row = db.execute("INSERT INTO task_starts VALUES(?,?,?,?,zeroblob(?),?,?)",
                             (ident, CHANNEL, source, key, size, now(), session))
            with db.blobopen("task_starts", "task", row.lastrowid) as blob:
                for piece in task.parts():
                    blob.write(piece)
        else:
            db.execute("INSERT INTO task_starts VALUES(?,?,?,?,?,?,?)",
                       (ident, CHANNEL, source, key, task, now(), session))
        db.execute("INSERT INTO pending_turns VALUES(?,?,?,?,?,?,?,?)",
                   (CHANNEL, source, session, "", key, str(folder or Path.cwd()), pid or os.getpid(), ""))
        if stage:
            db.execute("DELETE FROM partial_key_records WHERE id=?", (stage,))
            db.execute("INSERT OR IGNORE INTO partial_key_cleanup VALUES(?)", (stage,))
            db.execute("DELETE FROM task_starts WHERE id=? AND channel=? AND source=? AND session=?",
                       (stage, CHANNEL, source, "launch:"+stage))
            db.execute("DELETE FROM pending_turns WHERE channel=? AND source=? AND session=? AND pid=?",
                       (CHANNEL, source, "launch:"+stage, os.getpid()))
    if stage:
        from .partial_seal import retire
        retire(journal, stage)
    return ident, key


def bind(db, channel, source, session, prompt=None, previous=None):
    """Move the pre-launch marker to the native turn in the hook's transaction."""
    ident = os.getenv("KARYATRAIL_LAUNCH_ID")
    stream = os.getenv("KARYATRAIL_STREAM")
    if stream and not ident and source == "claude" and isinstance(prompt, str):
        # Several queued turns can share the same case. Bind only the submitted message.
        row = db.execute("""SELECT id FROM task_starts WHERE channel=? AND source=?
                         AND substr(id,1,16)=? AND session='launch:'||id AND task=?
                         ORDER BY rowid LIMIT 1""", (channel, source, stream, prompt)).fetchone()
        if row:
            ident = row[0]
    if not ident or not session:
        return
    row = db.execute("SELECT session,subject FROM task_starts WHERE id=? AND channel=? AND source=?",
                     (ident, channel, source)).fetchone()
    if not row:
        return
    if row["session"] == "launch:" + ident:
        if not db.execute("""DELETE FROM pending_turns WHERE channel=? AND source=? AND session=?
                          AND pid=?""", (channel, source, row["session"], recovery.parent())).rowcount:
            return
        db.execute("UPDATE task_starts SET session=NULL WHERE channel=? AND source=? AND session=?",
                   (channel, source, session))
        if stream and previous and prompt and not automatic.CASE.search(prompt):
            db.execute("UPDATE task_starts SET session=?,subject=? WHERE id=?", (session, previous, ident))
            return previous
        db.execute("UPDATE task_starts SET session=? WHERE id=?", (session, ident))
    elif row["session"] != session:
        return
    return row["subject"]


def on_submit(db, params, task, key):
    """Retain one private task per submitted turn, even in an interactive client."""
    if not recovery.IDENTIFIER.fullmatch(params[2]):
        return key
    # Preserve any older draft that never got a completion signal.
    db.execute("UPDATE task_starts SET session=NULL WHERE channel=? AND source=? AND session=?", params)
    try:
        generated = reference(task)
    except ValueError:
        return key
    if key == "Project":
        key = generated
    db.execute("INSERT INTO task_starts VALUES(?,?,?,?,?,?,?)",
               (uuid4().hex, params[0], params[1], key, task, now(), params[2]))
    return key


def manage(journal, command, args):
    recovery.recover(journal, CHANNEL)
    with journal.db() as db:
        cleanup = db.execute("SELECT 1 FROM partial_key_cleanup LIMIT 1").fetchone()
    if cleanup:
        try:
            from .partial_seal import drain
            drain(journal)
        except ValueError as error:
            print(f"KaryaTrail could not finish recovery-key cleanup. {error}", file=sys.stderr)
    forget_key = None
    with journal.db() as db:
        if command == "list" and not args:
            for row in db.execute("""SELECT t.id,t.subject,t.source,t.created,
                    CASE WHEN p.pid>0 THEN 'active' ELSE 'saved' END FROM task_starts t
                    LEFT JOIN pending_turns p ON p.session=t.session AND t.channel=p.channel
                    AND t.source=p.source WHERE t.channel=? ORDER BY t.rowid DESC""", (CHANNEL,)):
                print(*row)
            return
        if command not in ("show","forget") or len(args) != 1:
            raise ValueError(USAGE)
        rows = db.execute("""SELECT id,rowid,typeof(task) AS storage,
                          EXISTS(SELECT 1 FROM partial_key_records k WHERE k.id=task_starts.id) AS sealed
                          FROM task_starts WHERE channel=? AND
                          (id=? OR subject=? COLLATE NOCASE)""", (CHANNEL, args[0], args[0])).fetchall()
        if len(rows) != 1:
            raise ValueError("Select one saved task by ID from kt list.")
        if command == "show":
            if rows[0]["sealed"]:
                from .partial_seal import decrypt
                data = db.execute("SELECT task FROM task_starts WHERE id=?", (rows[0]["id"],)).fetchone()[0]
                sys.stdout.buffer.write(decrypt(rows[0]["id"], data))
            elif rows[0]["storage"] == "blob":
                with db.blobopen("task_starts", "task", rows[0]["rowid"], readonly=True) as blob:
                    while piece := blob.read(BLOCK):
                        sys.stdout.buffer.write(piece)
            else:
                print(db.execute("SELECT task FROM task_starts WHERE id=?", (rows[0]["id"],)).fetchone()[0])
        elif args[0] == rows[0]["id"]:
            db.execute("DELETE FROM task_starts WHERE id=?", (args[0],))
            db.execute("DELETE FROM pending_turns WHERE session=?", ("launch:" + args[0],))
            if rows[0]["sealed"]:
                forget_key = rows[0]["id"]
                db.execute("DELETE FROM partial_key_records WHERE id=?", (forget_key,))
                db.execute("INSERT OR IGNORE INTO partial_key_cleanup VALUES(?)", (forget_key,))
        else:
            raise ValueError("Use the complete task ID from kt list.")
    if forget_key:
        from .partial_seal import retire
        retire(journal, forget_key)


@dataclass(frozen=True)
class Invocation:
    prompt: str
    folder: Path
    batch: bool
    structured: bool = False


# Only parse option boundaries. Never put an option value into a recovery record.
VALUES = {
    "codex": """-c --config --enable --disable --web-search --approvals-reviewer --service-tier
                --reasoning-summary --verbosity --effort -i --image -m --model --local-provider
                -p --profile -s --sandbox -a --ask-for-approval --add-dir --thread-source
                --output-schema --color -o --output-last-message""".split(),
    "claude": """--agent --agents --append-system-prompt --autocompact --debug-file --effort
                --fallback-model --input-format --json-schema --max-budget-usd --model -n --name
                --output-format --permission-mode --permission-prompts --plugin-dir --session-id
                --setting-sources --settings --system-prompt --system-prompt-snapshot""".split(),
    "cursor": "--api-key -H --header --output-format --mode --model --sandbox".split(),
}
SWITCHES = {
    "codex": """--json --ephemeral --no-alt-screen --no-daemon --read-memories --no-read-memories
                --subagents --no-subagents --strict-config --oss --search --trust --ignore-rules
                --skip-git-repo-check --ignore-user-config --approve-for-me
                --dangerously-bypass-approvals-and-sandbox --dangerously-bypass-hook-trust""".split(),
    "claude": """--no-session-persistence --verbose --bare --brief --chrome --no-chrome --ide
                 --disable-slash-commands --strict-mcp-config --include-hook-events --include-partial-messages
                 --fork-session -c --continue --safe-mode --restricted --dangerously-skip-permissions
                 --allow-dangerously-skip-permissions""".split(),
    "cursor": "--plan --continue --stream-partial-output -f --force --approve-mcps".split(),
}
DIRECTORY = {"codex": ("--cd", "-C"), "cursor": ("--workspace",), "claude": ()}


def native_task(args):
    """Return the explicit prompt and effective project, or defer to native hooks."""
    client, *rest = args
    if client in ("agent", "cursor-agent"):
        client = "cursor"
    codex = client == "codex"
    batch = structured = False
    task = folder = None
    tokens = deque(rest)
    while tokens:
        token = tokens.popleft()
        if token == "--":
            if task is not None:
                return
            task = tokens.popleft() if tokens else None
            if tokens:
                return
            break
        if codex and token in ("exec", "e") and task is None and not batch:
            batch = True
        elif not codex and token in ("-p", "--print"):
            batch = True
        elif token in SWITCHES[client]:
            continue
        elif token in ("--resume", "-r") and not codex:
            if not tokens or not recovery.IDENTIFIER.fullmatch(tokens.popleft()):
                return
        elif token.startswith("-") and token != "-":
            flag, equals, value = token.partition("=")
            if codex and len(flag)>2 and flag[:2] in ("-C", "-m", "-s", "-c", "-o", "-p", "-a", "-i"):
                flag, equals, value = token[:2], "=", token[2:]
            if flag in DIRECTORY[client]:
                if folder is not None:
                    return
                value = value if equals else tokens.popleft() if tokens else None
                if not value or not Path(value).is_dir():
                    return
                folder = Path(value).resolve()
            elif flag in VALUES[client]:
                value = value if equals else tokens.popleft() if tokens else None
                if value is None:
                    return
                if flag == "--input-format":
                    if value not in ("text", "stream-json"):
                        return
                    structured = value == "stream-json"
            elif client == "claude" and flag in (
                    "--tools", "--allowedTools", "--allowed-tools", "--disallowedTools",
                    "--disallowed-tools", "--mcp-config", "--add-dir", "--betas", "--file"):
                # Variadic options absorb positional words up to the next flag.
                if not equals:
                    while tokens and not tokens[0].startswith("-"):
                        tokens.popleft()
            elif flag in ("--worktree", "-w", "--remote", "--cloud", "--help", "-h", "--version", "-V"):
                return
            elif not (equals and flag.startswith("--")):
                # A trailing switch or another flag has no ambiguous positional value.
                # Otherwise require an explicit boundary before treating anything as a task.
                if not flag.startswith("--"):
                    return
                if tokens and not tokens[0].startswith("-"):
                    if "--" not in tokens:
                        return
                    while tokens and not tokens[0].startswith("-"):
                        tokens.popleft()
        elif task is None:
            task = token
        else:
            return
    if task and task.startswith("-") and task != "-":
        return
    if not batch and (not task or (not automatic.CASE.search(task) and len(task.split()) < 2)):
        return
    if codex and batch and task in ("help", "resume", "fork", "review"):
        return
    if structured and (task or not batch):
        return
    return Invocation(task or "", folder or Path.cwd(), batch, structured)


def stdin_prompt(prompt="", prefix=b""):
    """Plain batch clients consume through EOF. Snapshot once, then replay at offset zero."""
    if not (stat.S_ISREG(os.fstat(0).st_mode) or stat.S_ISFIFO(os.fstat(0).st_mode)):
        return prompt
    with tempfile.TemporaryFile() as snapshot:
        snapshot.write(prefix)
        while raw := sys.stdin.buffer.read(BLOCK):
            snapshot.write(raw)
        size = snapshot.tell()
        snapshot.seek(0)
        os.dup2(snapshot.fileno(), 0)
    return PipedTask(prompt, size) if size else prompt


def main():
    args = sys.argv[1:]
    if not args or args[0] in ("--help", "-h"):
        print(USAGE)
        return
    native = args[0] == "--native"
    if native:
        args = args[1:]
    if not args:
        raise ValueError(USAGE)
    client, *rest = args
    if not native and client == "stream":
        if len(rest) not in (1, 2) or rest[0] not in ("codex", "cursor") or (len(rest) == 2 and rest[1] != "--text"):
            raise ValueError(USAGE)
        from .agent_stream import run
        return run(rest[0], plain=len(rest) == 2)
    if native and client in ("agent", "cursor-agent"):
        client = "cursor"
    if client not in (*CLIENTS, "list", "show", "forget"):
        raise ValueError(USAGE)
    if native and args[0] not in ("agent", "cursor-agent", "claude", "codex"):
        raise ValueError(USAGE)
    if native and args in (["codex", "exec", "--karyatrail-text-stream", "-"],
                           ["agent", "-p", "--karyatrail-text-stream"],
                           ["cursor-agent", "-p", "--karyatrail-text-stream"]):
        from .agent_stream import run
        return run(client, plain=True)
    invocation = native_task(args) if native else None
    prompt = invocation.prompt if invocation else None
    folder = invocation.folder if invocation else Path.cwd()
    ask = native and client == "cursor" and not rest and sys.stdin.isatty() and sys.stderr.isatty()
    piped = invocation and invocation.batch and not sys.stdin.isatty()
    if native and (not prompt or prompt == "-") and not (ask or piped):
        os.execvp(args[0], args)
    target = projects.resolve(folder) if (projects.base()/"identity.db").is_file() else None
    if not target:
        if native:
            os.execvp(args[0], args)
        raise ValueError("Connect this project using Connect agents.command first.")
    root = projects.base()/"spaces"/target[1]
    if root.is_symlink() or not (root/"workroom.db").is_file() or (root/"workroom.db").is_symlink():
        raise ValueError("Cannot open the connected project.")
    journal = Journal(root)
    if client not in CLIENTS:
        return manage(journal, client, rest)
    if not native and len(rest) != 1:
        raise ValueError(USAGE)
    if piped or ask:
        with journal.db() as db:
            enabled = automatic.enabled(db, CHANNEL)
        if not enabled or (ask and not (projects.base()/"desktop/save-tasks").is_file()):
            os.execvp(args[0], args)
    # An initial JSON text message identifies the framed protocol.
    prefix = b""
    header = b'{"type":"karyatrail.stream"}\n'
    supported = (["codex", "exec", "-"], ["codex", "exec"], ["agent", "-p"],
                 ["agent", "-p", "-"], ["cursor-agent", "-p"], ["cursor-agent", "-p", "-"])
    if piped and args in supported and (stat.S_ISREG(os.fstat(0).st_mode) or stat.S_ISFIFO(os.fstat(0).st_mode)):
        prefix = sys.stdin.buffer.read(1)
        if prefix == b"{":
            prefix += sys.stdin.buffer.readline()
            if prefix == header:
                from .agent_stream import run
                return run(client)
            try:
                first = json.loads(prefix)
            except (ValueError, UnicodeDecodeError, RecursionError):
                first = None
            if (prefix.endswith(b"\n") and isinstance(first, dict) and set(first) == {"text"}
                    and isinstance(first["text"], str) and first["text"].strip()):
                from .agent_stream import run
                return run(client, stdin=chain((prefix.decode("utf-8"),), sys.stdin))
    if piped and invocation.structured:
        from .stream_input import connect
        connect(target[1])
        os.execvp(args[0], args)
    if piped:
        prompt = stdin_prompt("" if prompt == "-" else prompt, prefix)
        if not prompt:
            os.execvp(args[0], args)
    if ask:
        print("First Cursor task (saved locally and passed as an argument, Enter to skip): ",
              end="", file=sys.stderr, flush=True)
        prompt = sys.stdin.readline().rstrip("\n")
        if not prompt.strip():
            os.execvp(args[0], args)
        args.extend(["--", prompt])
    if native:
        task = prompt
    else:
        task = rest[0] if rest[0] != "-" else stdin_prompt()
        if rest[0] == "-" and sys.stdin.isatty():
            task = sys.stdin.read()
    if isinstance(task, str) and task.startswith("-") and not piped:
        raise ValueError("Start the task with a case number or description.")
    try:
        ident, key = remember(journal, client, task, folder=folder)
    except UnicodeError:
        if not native:
            raise ValueError("Use UTF-8 text for recovery.") from None
        print("KaryaTrail skipped non-text input.", file=sys.stderr)
        os.execvp(args[0], args)
    except ValueError as exc:
        if not native or ask:
            raise
        print(f"KaryaTrail skipped task backup. {exc}", file=sys.stderr)
        os.execvp(args[0], args)
    print(f"KaryaTrail saved {key} locally. Recovery ID {ident}", file=sys.stderr, flush=True)
    if not native:
        if isinstance(task, PipedTask):
            args = CLIENTS[client]
        else:
            args = [*CLIENTS[client], task if automatic.CASE.search(task) else key+" "+task]
    os.environ["KARYATRAIL_LAUNCH_ID"] = ident
    os.execvp(args[0], args)


def entry():
    try:
        main()
    except (OSError, sqlite3.Error, ValueError) as error:
        raise SystemExit(f"KaryaTrail could not continue. {error}") from None


if __name__ == "__main__":
    entry()
