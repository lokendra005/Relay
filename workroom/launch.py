"""Commit a private recovery copy before replacing this process with a coding client."""
import os
import secrets
import select
import stat
import time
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
kt list
kt show CASE-42  (or use the task ID)
kt forget TASK_ID"""
CHANNEL = "engineering"
TASK_LIMIT = 32000


def reference(task):
    if not task.strip() or len(task) > TASK_LIMIT or any(not c.isprintable() and c not in "\n\t\r" for c in task):
        raise ValueError("Use a nonempty text task up to 32,000 characters.")
    if automatic.SENSITIVE.search(task):
        raise ValueError("Remove sensitive text or fenced code before saving a task.")
    keys = {k.upper() for k in automatic.CASE.findall(task)}
    if len(keys) > 1:
        raise ValueError("Give each case a separate task.")
    return next(iter(keys)) if keys else f"KT-{secrets.randbelow(10**12):012d}"


def remember(journal, source, task, *, folder=None):
    key = reference(task)
    ident = uuid4().hex
    session = "launch:" + ident
    with journal.db() as db:
        db.execute("PRAGMA synchronous=FULL")
        db.execute("BEGIN IMMEDIATE")
        if not automatic.enabled(db, CHANNEL):
            raise ValueError("Automatic handoffs are paused.")
        db.execute("INSERT INTO task_starts VALUES(?,?,?,?,?,?,?)",
                   (ident, CHANNEL, source, key, task, now(), session))
        db.execute("INSERT INTO pending_turns VALUES(?,?,?,?,?,?,?,?)",
                   (CHANNEL, source, session, "", key, str(folder or Path.cwd()), os.getpid(), ""))
    return ident, key


def bind(db, channel, source, session):
    """Move the pre-launch marker to the native turn in the hook's transaction."""
    ident = os.getenv("KARYATRAIL_LAUNCH_ID")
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
        if command == "list" and not args:
            for row in db.execute("""SELECT t.id,t.subject,t.source,t.created,
                    CASE WHEN p.pid>0 THEN 'active' ELSE 'saved' END FROM task_starts t
                    LEFT JOIN pending_turns p ON p.session=t.session AND t.channel=p.channel
                    AND t.source=p.source WHERE t.channel=? ORDER BY t.rowid DESC""", (CHANNEL,)):
                print(*row)
            return
        if command not in ("show","forget") or len(args) != 1:
            raise ValueError(USAGE)
        rows = db.execute("""SELECT id,task FROM task_starts WHERE channel=? AND
                          (id=? OR subject=? COLLATE NOCASE)""", (CHANNEL, args[0], args[0])).fetchall()
        if len(rows) != 1:
            raise ValueError("Select one saved task by ID from kt list.")
        if command == "show":
            print(rows[0]["task"])
        elif args[0] == rows[0]["id"]:
            db.execute("DELETE FROM task_starts WHERE id=?", (args[0],))
            db.execute("DELETE FROM pending_turns WHERE session=?", ("launch:" + args[0],))
        else:
            raise ValueError("Use the complete task ID from kt list.")


@dataclass(frozen=True)
class Invocation:
    prompt: str
    folder: Path
    batch: bool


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
    batch = False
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
                if value is None or (flag == "--input-format" and value != "text"):
                    return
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
    return Invocation(task or "", folder or Path.cwd(), batch)


def _restore_pipe(prefix, eof):
    """Replay the exact bytes to the client, without a named file or argv copy."""
    if not prefix:
        return
    reader, writer = os.pipe()
    if eof and len(prefix) <= os.fpathconf(writer, "PC_PIPE_BUF"):
        os.write(writer, prefix)
    elif not os.fork():
        # The launcher is single-threaded. Drain long input concurrently with
        # the CLI, and stop even if the producer stalls after the CLI exits.
        try:
            os.close(reader)
            os.closerange(1, writer)
            poll = select.poll()
            poll.register(0, select.POLLIN)
            poll.register(writer, 0)
            chunk = memoryview(prefix)
            while chunk:
                while chunk:
                    chunk = chunk[os.write(writer, chunk):]
                if eof or any(fd == writer for fd, _ in poll.poll()):
                    break
                chunk = memoryview(os.read(0, 65536))
        finally:
            os._exit(0)
    os.close(writer)
    os.dup2(reader, 0)
    os.close(reader)


def stdin_prompt():
    """Inspect bounded, finite UTF-8 input. Leave streams to the native client."""
    limit = 4 * TASK_LIMIT + 1
    mode = os.fstat(0).st_mode
    if stat.S_ISREG(mode):
        raw = os.pread(0, limit, os.lseek(0, 0, os.SEEK_CUR))
    elif stat.S_ISFIFO(mode):
        raw = bytearray()
        deadline = time.monotonic() + 2
        eof = False
        while len(raw) < limit:
            remaining = deadline - time.monotonic()
            if remaining <= 0 or not select.select([0], [], [], remaining)[0]:
                break
            data = os.read(0, limit - len(raw))
            if not data:
                eof = True
                break
            raw.extend(data)
        _restore_pipe(raw, eof)
        if not eof:
            return None
    else:
        return ""
    if len(raw) < limit:
        try:
            return raw.decode("utf-8")
        except UnicodeDecodeError:
            return None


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
    if native and client in ("agent", "cursor-agent"):
        client = "cursor"
    if client not in (*CLIENTS, "list", "show", "forget"):
        raise ValueError(USAGE)
    if native and args[0] not in ("agent", "cursor-agent", "claude", "codex"):
        raise ValueError(USAGE)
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
    if piped:
        extra = stdin_prompt()
        if extra is None:
            print("KaryaTrail skipped backup for streaming, oversized or non-text input.", file=sys.stderr)
            os.execvp(args[0], args)
        if prompt in ("", "-"):
            prompt = extra
        elif extra:
            prompt += "\n\n<stdin>\n" + extra + "\n</stdin>"
        if not prompt:
            os.execvp(args[0], args)
    if ask:
        print("First Cursor task (saved locally and passed as an argument, Enter to skip): ",
              end="", file=sys.stderr, flush=True)
        prompt = sys.stdin.readline(TASK_LIMIT + 2).rstrip("\n")
        if not prompt.strip():
            os.execvp(args[0], args)
        args.extend(["--", prompt])
    if native:
        task = prompt
    else:
        task = rest[0] if rest[0] != "-" else sys.stdin.read(TASK_LIMIT + 1)
    if task.startswith("-") and not piped:
        raise ValueError("Start the task with a case number or description.")
    try:
        ident, key = remember(journal, client, task, folder=folder)
    except ValueError as exc:
        if not native or ask:
            raise
        print(f"KaryaTrail skipped task backup. {exc}", file=sys.stderr)
        os.execvp(args[0], args)
    print(f"KaryaTrail saved {key} locally. Recovery ID {ident}", file=sys.stderr, flush=True)
    if not native:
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
