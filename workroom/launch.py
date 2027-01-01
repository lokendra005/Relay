"""Commit a private recovery copy before replacing this process with a coding client."""
import os
import secrets
import sqlite3
import sys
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


def reference(task):
    if not task.strip() or len(task) > 32000 or any(not c.isprintable() and c not in "\n\t\r" for c in task):
        raise ValueError("Use a nonempty text task up to 32,000 characters.")
    if automatic.SENSITIVE.search(task):
        raise ValueError("Remove sensitive text or fenced code before saving a task.")
    keys = {k.upper() for k in automatic.CASE.findall(task)}
    if len(keys) > 1:
        raise ValueError("Give each case a separate task.")
    return next(iter(keys)) if keys else f"KT-{secrets.randbelow(10**12):012d}"


def remember(journal, source, task):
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
                   (CHANNEL, source, session, "", key, str(Path.cwd()), os.getpid(), ""))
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


def native_task(args):
    """Extract one explicit prompt without changing the client's arguments."""
    client, *rest = args
    codex = client == "codex"
    cursor = client in ("agent", "cursor-agent")
    batch = False
    task = None
    tokens = iter(rest)
    for token in tokens:
        if token == "--":
            if task is not None:
                return
            task = next(tokens, None)
            if next(tokens, None) is not None:
                return
            break
        if codex and token in ("exec", "e") and task is None and not batch:
            batch = True
        elif not codex and token in ("-p", "--print"):
            batch = True
        elif (codex and token in ("--ephemeral", "--json", "--no-alt-screen")) or (
                cursor and token == "--plan") or (client == "claude" and token == "--no-session-persistence"):
            continue
        elif token == "--resume" and not codex:
            if not recovery.IDENTIFIER.fullmatch(next(tokens, "")):
                return
        elif token.startswith("-"):
            flag, equals, _ = token.partition("=")
            # Never infer a task from an auth flag, a different workspace or an unknown option.
            if flag not in ("--model", "-m", "--sandbox", "--mode", "--output-format", "--tools"):
                return
            if not equals and next(tokens, None) is None:
                return
        elif task is None:
            task = token
        else:
            return
    if not task or task.startswith("-"):
        return
    # A single bare word can be a management command (login, update, mcp, ...).
    if not batch and not automatic.CASE.search(task) and len(task.split()) < 2:
        return
    return task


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
    prompt = native_task(args) if native else None
    ask = native and client == "cursor" and not rest and sys.stdin.isatty() and sys.stderr.isatty()
    if native and not prompt and not ask:
        os.execvp(args[0], args)
    target = projects.resolve(Path.cwd()) if (projects.base()/"identity.db").is_file() else None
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
    if ask:
        with journal.db() as db:
            enabled = automatic.enabled(db, CHANNEL)
        if not enabled or not (projects.base()/"desktop/save-tasks").is_file():
            os.execvp(args[0], args)
        print("First Cursor task (saved locally and passed as an argument, Enter to skip): ",
              end="", file=sys.stderr, flush=True)
        prompt = sys.stdin.readline(32002).rstrip("\n")
        if not prompt.strip():
            os.execvp(args[0], args)
        args.extend(["--", prompt])
    if native:
        task = prompt
    else:
        task = rest[0] if rest[0] != "-" else sys.stdin.read(32001)
    if task.startswith("-"):
        raise ValueError("Start the task with a case number or description.")
    try:
        ident, key = remember(journal, client, task)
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
