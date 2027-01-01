"""Connect existing projects to local agent clients without editing any repository."""
import argparse
import json
import os
import shlex
import shutil
import subprocess
import sys
from contextlib import closing
from pathlib import Path
from tempfile import NamedTemporaryFile

from . import projects
from .identity import Identity


def write(path, text):
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    if path.is_symlink():
        raise ValueError("Refusing to replace a linked settings file.")
    if path.exists() and path.read_text() == text:
        return
    with NamedTemporaryFile("w", dir=path.parent, delete=False) as f:
        f.write(text)
        f.flush()
        os.fsync(f.fileno())
    os.replace(f.name, path)


def update(path, edit):
    if path.is_symlink():
        raise ValueError("Use a regular client settings file.")
    raw = path.read_text() if path.exists() else "{}"
    data = json.loads(raw)
    edit(data)
    if data != json.loads(raw):
        if path.exists():
            backup = path.with_name(path.name + ".before-karyatrail")
            if not backup.exists():
                write(backup, raw)
        write(path, json.dumps(data, ensure_ascii=False, indent=2)+"\n")


def hooks(config, client, cmd):
    cursor = client == "cursor"
    if cursor:
        config.setdefault("version", 1)
    events = ("sessionStart", "beforeSubmitPrompt", "afterAgentResponse", "sessionEnd") if cursor else ("UserPromptSubmit", "Stop")
    for event in events:
        steps = config.setdefault("hooks", {}).setdefault(event, [])
        spec = {"command": cmd} if cursor else {"hooks": [{"type": "command", "command": cmd, "timeout": 20}]}
        if spec not in steps:
            steps.append(spec)


def runtime():
    # Hooks need a private, stable runtime even when a removable checkout is absent.
    target = projects.base() / "desktop"
    target.mkdir(mode=0o700, parents=True, exist_ok=True)
    if target.is_symlink() or target.stat().st_uid != os.getuid() or target.stat().st_mode & 0o077:
        raise ValueError("Desktop runtime must be a private directory.")
    python = target / "venv/bin/python"
    if not python.exists():
        subprocess.run([sys.executable, "-m", "venv", str(target / "venv")], check=True)
    if subprocess.run([python, "-I", "-c", "from mcp import Client; import fastapi, httpx, pydantic, cryptography, keyring; "
                      "from importlib.metadata import version; "
                      "assert int(version('cryptography').split('.')[0]) >= 42 and int(version('keyring').split('.')[0]) == 25"],
                      stderr=subprocess.DEVNULL).returncode:
        subprocess.run([python, "-m", "pip", "install", "mcp>=2.3,<3", "fastapi>=0.110",
                        "httpx>=0.27", "pydantic>=2.6", "cryptography>=42", "keyring>=25,<26"], check=True)
    repo = Path(__file__).resolve().parents[1]
    for file in [repo/"contracts.py", *(repo/"workroom").glob("*.py")]:
        write(target/file.relative_to(repo), file.read_text())
    code = ("import sys;sys.path.insert(0," + repr(str(target)) +
            ");from workroom.projects import dispatch;dispatch(*sys.argv[1:])")
    command = [str(python), "-I", "-c", code]
    subprocess.run([python, "-I", "-c", code.split(";dispatch(")[0]+";import workroom.memory_mcp"], check=True)
    return command


def cursor_permissions(path, server):
    # Grant only these named MCP calls. The CLI config may contain credentials, so do not duplicate it.
    if not path.exists() or path.is_symlink():
        return
    raw = path.read_text()
    data = json.loads(raw)
    allowed = data.setdefault("permissions", {"deny": [], "allow": []}).setdefault("allow", [])
    for tool in ("context", "read", "recall", "resume", "checkpoint"):
        permission = f"Mcp({server}:karyatrail_{tool})"
        if permission not in allowed:
            allowed.append(permission)
    if data != json.loads(raw):
        if path.read_text() != raw:
            raise ValueError("Cursor changed its settings. Retry after the current task.")
        write(path, json.dumps(data, ensure_ascii=False, indent=2)+"\n")


def launcher(home, python):
    target = projects.base() / "desktop"
    entry = home / ".local/bin/kt"
    header = "#!/bin/sh\n# KaryaTrail desktop launcher\n"
    if entry.is_symlink() or (entry.exists() and not entry.read_text().startswith(header)):
        raise ValueError("Another command already uses ~/.local/bin/kt.")
    code = f"import sys;sys.path.insert(0,{str(target)!r});from workroom.launch import entry;entry()"
    write(entry, header + "exec " + shlex.join([python, "-I", "-c", code]) + ' "$@"\n')
    entry.chmod(0o700)


def shell(home):
    """Optional interactive zsh integration. Never replace binaries or aliases."""
    path = home/".zshrc"
    if path.is_symlink():
        raise ValueError("Use kt directly with a linked .zshrc.")
    hook = projects.base()/"desktop/tasks.zsh"
    entry = shlex.quote(str(home/".local/bin/kt"))
    code = []
    for client in ("agent", "cursor-agent", "claude", "codex"):
        code.append(f"""if (( ! $+functions[{client}] && ! $+aliases[{client}] )); then
  function {client} {{
    if [[ -x {entry} ]]; then
      {entry} --native {client} "$@"
    else
      command {client} "$@"
    fi
  }}
fi
""")
    write(hook, "".join(code))
    quoted = shlex.quote(str(hook))
    line = f"[[ -r {quoted} ]] && source {quoted} # KaryaTrail tasks"
    original = path.read_text() if path.exists() else ""
    if line not in original.splitlines():
        backup = home/".zshrc.before-karyatrail"
        if path.exists() and not backup.exists():
            write(backup, original)
        with path.open("a") as f:
            f.write("\n" + line + "\n")


def install():
    home = Path.home()
    command = runtime()
    launcher(home, command[0])
    name = "karyatrail_desktop"
    codex = Path(os.getenv("CODEX_HOME") or home/".codex").expanduser()
    claude = Path(os.getenv("CLAUDE_CONFIG_DIR") or home/".claude").expanduser()
    for client, path in (("codex", codex/"hooks.json"), ("claude", claude/"settings.json"),
                         ("cursor", home/".cursor/hooks.json")):
        if not path.is_absolute():
            raise ValueError("Choose an absolute settings directory for " + client)
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        config = {"command": command[0], "args": command[1:]+[client, "mcp"]}
        cmd = shlex.join(command+[client, "hook"])
        if client == "cursor":
            def edit(data):
                existing = data.setdefault("mcpServers", {}).setdefault(name, config)
                if existing != config:
                    raise ValueError("A different desktop connection already uses this name.")
            update(home/".cursor/mcp.json", edit)
        elif shutil.which(client):
            check = subprocess.run([client, "mcp", "get", name], cwd=home, capture_output=True, text=True)
            if check.returncode:
                args = (["add", name, "--", *command, client, "mcp"] if client == "codex" else
                        ["add-json", "--scope", "user", name, json.dumps(config)])
                subprocess.run([client, "mcp", *args], cwd=home, check=True, stdout=subprocess.DEVNULL)
            elif str(command[0]) not in check.stdout:
                raise ValueError("Review the existing KaryaTrail entry in " + client)
        update(path, lambda data: hooks(data, client, cmd))


def cursor_enable(folder):
    binary = shutil.which("agent") or shutil.which("cursor-agent")
    if not binary:
        return
    # Do not grant approval to a repository override of the named desktop server.
    local = folder/".cursor/mcp.json"
    if local.exists() and "karyatrail_desktop" in json.loads(local.read_text()).get("mcpServers", {}):
        raise ValueError("Project overrides the desktop server. Review its Cursor settings.")
    subprocess.run([binary, "mcp", "enable", "karyatrail_desktop"], cwd=folder,
                   capture_output=True, timeout=30, check=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("folders", nargs="*", type=Path)
    parser.add_argument("--scan", action="append", type=Path, default=[], help="Connect immediate child repositories")
    parser.add_argument("--install", action="store_true", help="Install desktop hooks and MCP clients")
    parser.add_argument("--shell", action="store_true", help="Save supported interactive and one-shot zsh tasks before CLI startup")
    parser.add_argument("--save-tasks", action=argparse.BooleanOptionalAction, default=None,
                        help="Back up eligible interactive prompts privately at the submit hook")
    args = parser.parse_args()
    if args.save_tasks is not None and not args.install:
        parser.error("Use --save-tasks or --no-save-tasks with --install.")
    if args.shell and not args.install:
        parser.error("Use --shell with --install.")
    os.umask(0o077)
    if not (projects.base()/"identity.db").exists():
        parser.error("Open KaryaTrail and create your account first.")
    Identity(projects.base())
    with closing(projects.database()) as db:
        projects.owner(db)
    folders = set(args.folders)
    for parent in args.scan:
        folders.update(p for p in parent.expanduser().iterdir()
                       if not p.is_symlink() and not p.name.startswith(".") and (p/".git").exists())
    if not folders and not args.install:
        parser.error("Select one or more project folders.")
    if args.install:
        install()
        if args.shell:
            shell(Path.home())
        flag = projects.base()/"desktop/save-tasks"
        if args.save_tasks:
            write(flag, "Local task recovery enabled.\n")
        elif args.save_tasks is False:
            flag.unlink(missing_ok=True)
    registered = set()
    for folder in sorted(folders):
        folder = folder.expanduser().resolve()
        registered.add(projects.connect(folder))
        if args.install:
            try:
                cursor_enable(folder)
            except (OSError, ValueError, subprocess.SubprocessError):
                print(f"Cursor needs manual server review in {folder.name}.", file=sys.stderr)
    # Cursor may create its first CLI config during mcp enable.
    if args.install:
        cursor_permissions(Path.home()/".cursor/cli-config.json", "karyatrail_desktop")
    if folders:
        print(f"Connected {len(folders)} folder(s) across {len(registered)} project(s).")
    else:
        print("Desktop connections updated. Existing project selections are unchanged.")
    print("Open http://127.0.0.1:8765/work#connect to review connections. Review new Codex hooks in /hooks.")


if __name__ == "__main__":
    main()
