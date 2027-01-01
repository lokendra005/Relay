"""Local desktop routing. Select a workspace from a verified working directory, never from a model argument."""
import json
import os
import sqlite3
import sys
from contextlib import closing
from pathlib import Path
from uuid import uuid4

from .journal import Journal, now
from .settings import home


def base():
    return Path(os.getenv("RELAY_CUTOVER_DIR") or Path.home() / ".relay-cutover")


def database():
    return sqlite3.connect((base() / "identity.db").resolve().as_uri()+"?mode=rw", uri=True, timeout=10)


def owner(db):
    row = db.execute("SELECT user_id FROM membership WHERE workspace='personal' AND role='owner'").fetchone()
    if not row:
        raise ValueError("Create the first workspace owner before connecting projects.")
    return row[0]


def repository(folder):
    """Only trust a linked checkout if the main repository points back to it."""
    marker = folder / ".git"
    if marker.is_symlink():
        raise ValueError("Symlinked Git directories cannot be connected.")
    if not marker.is_file():
        return folder
    if marker.stat().st_size > 4096:
        raise ValueError("Invalid checkout pointer.")
    text = marker.read_text().strip()
    if not text.startswith("gitdir: "):
        raise ValueError("Invalid checkout pointer.")
    target = (folder / text[8:]).resolve()
    back = target / "gitdir"
    if (target.parent.name != "worktrees" or target.parent.parent.name != ".git"
            or not back.is_file() or back.stat().st_size > 4096
            or (target / back.read_text().strip()).resolve() != marker):
        raise ValueError("Unverified linked checkout.")
    return target.parents[2]


def forget_sessions(root, workspace):
    with Journal(root / "spaces" / workspace).db() as journal:
        journal.execute("UPDATE task_starts SET session=NULL")
        journal.execute("DELETE FROM pending_turns")
        journal.execute("DELETE FROM cursor_sessions")
        journal.execute("DELETE FROM active_cases")


def connect(folder):
    folder = folder.expanduser().resolve(strict=True)
    if not folder.is_dir() or folder in (Path.home(), Path(folder.anchor)):
        raise ValueError("Choose a project folder.")
    repo = repository(folder)
    marker = repo / ".git"
    stamp = str((marker if marker.exists() else repo).stat().st_ino)
    with closing(database()) as db, db:
        db.execute("BEGIN IMMEDIATE")
        uid = owner(db)
        row = db.execute("SELECT workspace,stamp FROM project_links WHERE folder=?", (str(repo),)).fetchone()
        if row:
            if row[1] != stamp:
                raise ValueError("Project identity changed. Disconnect the old project before reconnecting.")
            if db.execute("DELETE FROM disconnected_projects WHERE workspace=?", (row[0],)).rowcount:
                forget_sessions(base(), row[0])
            return row[0]
        workspace = uuid4().hex
        name = "Project · " + repo.name[:65]
        if db.execute("SELECT 1 FROM workspaces WHERE name=?", (name,)).fetchone():
            name += " " + workspace[:5]
        root = base() / "spaces" / workspace
        root.mkdir(mode=0o700, parents=True)
        if not (home()/"connections.json").exists():
            (root/"local-notes").touch(mode=0o600)
        with Journal(root).db() as journal:
            journal.execute("INSERT INTO auto_memory VALUES('engineering')")
        db.execute("INSERT INTO workspaces VALUES(?,?)", (workspace, name))
        db.execute("INSERT INTO membership VALUES(?,?,'owner')", (workspace, uid))
        db.execute("INSERT INTO project_links VALUES(?,?,?)", (str(repo), stamp, workspace))
        return workspace


def resolve(cwd):
    path = Path(cwd).resolve(strict=True)
    with closing(database()) as db:
        links = {Path(name): (stamp, workspace) for name, stamp, workspace in db.execute(
            "SELECT folder,stamp,workspace FROM project_links WHERE workspace NOT IN (SELECT workspace FROM disconnected_projects)")}
    for folder in [path, *path.parents]:
        if folder not in links and not (folder / ".git").exists():
            continue
        repo = repository(folder)
        if repo not in links:
            return None
        stamp, workspace = links[repo]
        marker = repo / ".git"
        if str((marker if marker.exists() else repo).stat().st_ino) == stamp:
            return folder, workspace
        return None


def connected(db, user):
    if user != owner(db):
        return []
    rows = db.execute("""SELECT w.id,w.name FROM project_links p JOIN workspaces w ON p.workspace=w.id
                         JOIN membership m ON w.id=m.workspace WHERE m.user_id=? AND w.id NOT IN (SELECT workspace FROM disconnected_projects) ORDER BY w.name""", (user,))
    return [dict(id=key, name=name, clients=dict(db.execute(
        "SELECT client,seen FROM project_clients WHERE workspace=?", (key,)))) for key, name in rows]


def dispatch(client, mode):
    event = json.load(sys.stdin.buffer) if mode == "hook" else None
    if event is not None:
        roots = event.get("workspace_roots") if client == "cursor" else [event.get("cwd")]
        if not roots or len(roots) != 1 or not roots[0]:
            return
        cwd = roots[0]
    else:
        cwd = Path.cwd()
    result = resolve(cwd)
    if not result:
        if mode == "mcp":
            from mcp.server.mcpserver import MCPServer
            MCPServer("KaryaTrail · no project selected", log_level="ERROR").run()
        return
    _, workspace = result
    root = base() / "spaces" / workspace
    if root.is_symlink() or not (root / "workroom.db").is_file():
        raise ValueError("Open this project in KaryaTrail before connecting.")
    with closing(database()) as db, db:
        db.execute("INSERT OR REPLACE INTO project_clients VALUES(?,?,?)", (workspace, client, now()))
    if event is not None:
        from .automatic import hook
        return hook(root, "engineering", client, cwd, event,
                    save_tasks=(base()/"desktop/save-tasks").is_file())
    from .memory_mcp import server
    def still_connected():
        binding = resolve(cwd)
        if not binding or binding[1] != workspace:
            raise ValueError("Project disconnected. Restart your session.")
    server(Journal(root), "engineering", client, guard=still_connected).run()
