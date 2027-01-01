"""Exercise the real fd 0 boundary in a fresh process, independent of the developer shell."""
import os
import select
import subprocess
import sys
from pathlib import Path

import pytest

from workroom import launch


READ = """
import sys
from workroom.launch import stdin_prompt
result = stdin_prompt()
assert (result is None) == (sys.argv[1] == 'skip')
received = sys.stdin.buffer.read()
if result is not None:
    assert result.encode() == received
sys.stdout.buffer.write(received)
"""


@pytest.mark.parametrize("payload,expected", [
    (b"", "capture"), (b"QA-1 test\r\nsecond line\n", "capture"),
    (("中 🔍 " * 7000).encode(), "capture"), (b"\xff\x00", "skip"),
    (b"X" * 300000, "skip"),
])
def test_replay_exact_stdin(payload, expected):
    result = subprocess.run([sys.executable, "-c", READ, expected], input=payload,
                            capture_output=True, timeout=12, check=True)
    assert result.stdout == payload


def test_file_redirection_preserves_offset(tmp_path):
    f = tmp_path/"task"
    f.write_bytes(b"prefixQA-5 title\n")
    with f.open("rb", buffering=0) as source:
        source.seek(6)
        assert subprocess.check_output([sys.executable, "-c", READ, "capture"], stdin=source) == b"QA-5 title\n"


def test_partial_stream_is_not_truncated():
    code = READ.replace("received =", "print('ready', file=sys.stderr, flush=True)\nreceived =")
    with subprocess.Popen([sys.executable, "-c", code, "skip"], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                          stderr=subprocess.PIPE) as client:
        client.stdin.write(b"first")
        client.stdin.flush()
        assert select.select([client.stderr], [], [], 6)[0]
        assert client.stderr.readline().strip() == b"ready"
        output, error = client.communicate(b"later", timeout=5)
        assert client.returncode == 0 and output == b"firstlater" and not error


@pytest.mark.parametrize("args", [
    ["codex", "exec", "--ephemeral", "-"], ["claude", "--print", "--input-format=text"],
    ["cursor-agent", "--mode", "ask", "-p"], ["agent", "-p", "--plan"],
    ["codex", "exec", "--future-switch", "-"], ["claude", "--future-switch", "-p"],
])
def test_pipe_is_saved_before_client_starts(tmp_path, args):
    from fastapi.testclient import TestClient
    from cutover.app import create_app
    from workroom import projects
    from workspace_login import login
    from unittest.mock import patch

    folder = tmp_path/"client"
    folder.mkdir()
    with patch.dict(os.environ, RELAY_CUTOVER_DIR=str(tmp_path), RELAY_HOME=str(tmp_path/"provider")):
        login(TestClient(create_app(tmp_path),base_url="http://localhost"),tmp_path)
        space = projects.connect(folder)
        root = tmp_path/"spaces"/space
        env = dict(os.environ, PYTHONPATH=str(Path(launch.__file__).resolve().parents[1]), PATH=str(tmp_path))
        # No client executable exists. A failed exec must still leave the exact task in the project.
        command = [sys.executable, "-m", "workroom.launch", "--native", *args]
        data = b"PIPE-7 review changes\n"
        r = subprocess.run(command, input=data, cwd=folder, env=env, capture_output=True, timeout=10)
        assert r.returncode and b"saved PIPE-7" in r.stderr and data not in r.stderr
        r = subprocess.run(command, input=b"PIPE-9 password: private\n", cwd=folder, env=env, capture_output=True, timeout=10)
        assert r.returncode and b"saved PIPE-9" not in r.stderr
        with launch.Journal(root).db() as db:
            saved, = db.execute("SELECT task FROM task_starts").fetchall()
            assert saved["task"].encode() == data
