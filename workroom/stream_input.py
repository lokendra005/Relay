"""Journal user messages before forwarding unchanged Claude stream-json frames."""
import json
import os
import select
import subprocess
import sys
from pathlib import Path

from . import projects
from .journal import Journal


def user_text(frame):
    try:
        obj = json.loads(frame)
    except (ValueError, RecursionError):
        return
    if not isinstance(obj, dict) or obj.get("type") != "user" or obj.get("parent_tool_use_id"):
        return
    if obj.get("isReplay") or obj.get("isSynthetic"):
        return
    msg = obj.get("message")
    if not isinstance(msg, dict) or msg.get("role") != "user":
        return
    parts = msg.get("content")
    if isinstance(parts, str):
        return parts
    if isinstance(parts, list) and parts and all(
            isinstance(p, dict) and p.get("type") == "text" and isinstance(p.get("text"), str) for p in parts):
        return "\n".join(p["text"] for p in parts)


def forward(workspace, pid):
    from .launch import remember
    journal = Journal(projects.base()/"spaces"/workspace)
    stream = os.environ["KARYATRAIL_STREAM"]
    pending = bytearray()
    ready = False
    poll = select.poll()
    poll.register(0, select.POLLIN)
    poll.register(1, 0)  # POLLERR on a closed reader, even when input stays open.
    while True:
        events = poll.poll(None if ready else 0)
        if any(fd == 1 for fd, _ in events):
            return
        if not events:
            # A controller may wait for the client to start before sending input.
            os.write(1, b"+")
            ready = True
            continue
        raw = os.read(0, 65536)
        start = len(pending)
        pending.extend(raw)
        while pending:
            end = pending.find(b"\n", start) + 1
            if not end and raw:
                break
            end = end or len(pending)
            frame = bytes(pending[:end])
            del pending[:end]
            start = 0
            task = user_text(frame)
            if not task:
                try:
                    obj = json.loads(frame)
                except (ValueError, RecursionError):
                    obj = None
                if (isinstance(obj, dict) and obj.get("type") == "user" and
                        not obj.get("parent_tool_use_id") and not obj.get("isReplay") and
                        not obj.get("isSynthetic") and isinstance(obj.get("message"), dict) and
                        obj["message"].get("role") == "user" and
                        not (isinstance(obj["message"].get("content"), list) and
                             all(isinstance(part, dict) and part.get("type") == "tool_result"
                                 for part in obj["message"]["content"]))):
                    print("KaryaTrail could not back up this user message. Its non-text or mixed content is still forwarded.",
                          file=sys.stderr, flush=True)
            if task:
                target = projects.resolve(Path.cwd())
                if target and target[1] == workspace:
                    try:
                        ident, key = remember(journal, "claude", task, pid=pid, stream=stream)
                        print(f"KaryaTrail saved {key} locally. Recovery ID {ident}", file=sys.stderr, flush=True)
                    except ValueError:
                        print("KaryaTrail skipped filtered or paused stream input.", file=sys.stderr)
            if not ready:
                os.write(1, b"+")
                ready = True
            try:
                sys.stdout.buffer.write(frame)
                sys.stdout.buffer.flush()
            except BrokenPipeError:
                os._exit(0)
        if not raw:
            if not ready:
                os.write(1, b"+")
            return


def connect(workspace):
    """Keep the original CLI PID. The feeder runs in a clean interpreter."""
    os.environ.pop("KARYATRAIL_LAUNCH_ID", None)
    os.environ["KARYATRAIL_STREAM"] = os.urandom(8).hex()
    code = ("import sys;sys.path.insert(0," + repr(str(Path(__file__).resolve().parents[1])) +
            ");from workroom.stream_input import forward;forward(sys.argv[1],int(sys.argv[2]))")
    feeder = subprocess.Popen([sys.executable, "-I", "-c", code, workspace, str(os.getpid())],
                              stdout=subprocess.PIPE, bufsize=0)
    # Only the launcher consumes this byte. No protocol frames are modified.
    if feeder.stdout.read(1) != b"+":
        raise OSError("Could not start stream capture.")
    os.dup2(feeder.stdout.fileno(), 0)
