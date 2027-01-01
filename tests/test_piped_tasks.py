"""Exercise the real fd 0 boundary in a fresh process, independent of the developer shell."""
import os
import time
import subprocess
import sys
from pathlib import Path

import pytest

from workroom import launch


READ = """
import sys
from workroom.launch import stdin_prompt, PipedTask
result = stdin_prompt()
received = sys.stdin.buffer.read()
assert (b"".join(result.parts()) if isinstance(result, PipedTask) else result.encode()) == received
sys.stdout.buffer.write(received)
"""


@pytest.mark.parametrize("payload", [
    b"", b"QA-1 test\r\nsecond line\n", ("中 🔍 " * 7000).encode(), b"\xff\x00", b"X" * 300000,
])
def test_replay_exact_stdin(payload):
    assert subprocess.check_output([sys.executable, "-c", READ], input=payload, timeout=12) == payload


def test_file_redirection_preserves_offset(tmp_path):
    f = tmp_path/"task"
    f.write_bytes(b"prefixQA-5 title\n")
    with f.open("rb", buffering=0) as source:
        source.seek(6)
        assert subprocess.check_output([sys.executable, "-c", READ], stdin=source) == b"QA-5 title\n"


def test_slow_text_pipe_keeps_late_tail():
    with subprocess.Popen([sys.executable, "-c", READ], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                          stderr=subprocess.PIPE) as client:
        client.stdin.write(b"first")
        client.stdin.flush()
        time.sleep(2.2)
        output, error = client.communicate(b"later", timeout=5)
        assert client.returncode == 0 and output == b"firstlater" and not error


@pytest.mark.parametrize("args", [
    ["codex", "exec", "-"], ["agent", "-p"], ["codex", "exec", "--ephemeral", "-"], ["claude", "--print", "--input-format=text"],
    ["cursor-agent", "--mode", "ask", "-p"], ["agent", "-p", "--plan"],
    ["codex", "exec", "--future-switch", "-"], ["claude", "--future-switch", "-p"],
])
@pytest.mark.parametrize("data", [b"PIPE-7 review changes\n", b'{"request":"PIPE-7 review"}\nsecond line\n'])
def test_pipe_is_saved_before_client_starts(tmp_path, args, data):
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
        r = subprocess.run(command, input=data, cwd=folder, env=env, capture_output=True, timeout=10)
        assert r.returncode and b"saved PIPE-7" in r.stderr and data not in r.stderr
        r = subprocess.run(command, input=b"PIPE-9 password: private\n", cwd=folder, env=env, capture_output=True, timeout=10)
        assert r.returncode and b"saved PIPE-9" not in r.stderr
        with launch.Journal(root).db() as db:
            saved, = db.execute("SELECT task FROM task_starts").fetchall()
            assert saved["task"].encode() == data


@pytest.mark.parametrize("end", ["QA-987", "QA-987\n", "QA-987 end\r\n"])
def test_recover_large_input_after_process_exit(tmp_path, end):
    from workroom.journal import Journal
    with Journal(tmp_path).db() as db:
        db.execute("INSERT INTO auto_memory VALUES('engineering')")
    code = """
from workroom.launch import Journal, Path, stdin_prompt, remember
import sys, os
task = stdin_prompt(sys.argv[2])
remember(Journal(Path(sys.argv[1])), 'codex', task)
os._exit(17)
"""
    for prefix in ["", "Review the attached report"]:
        payload = ("a " * (launch.BLOCK * 8 - 1) + "₹ " + end).encode()
        proc = subprocess.run([sys.executable, "-c", code, str(tmp_path), prefix], input=payload, timeout=10)
        assert proc.returncode == 17
        with Journal(tmp_path).db() as db:
            row = db.execute("SELECT * FROM task_starts ORDER BY rowid DESC").fetchone()
            assert row["subject"] == "QA-987"
            expected = prefix.encode()+b"\n\n<stdin>\n"+payload+b"\n</stdin>" if prefix else payload
            assert row["task"] == expected
        show = "from workroom.launch import *;manage(Journal(Path(sys.argv[1])), 'show', [sys.argv[2]])"
        assert subprocess.check_output([sys.executable, "-c", show, str(tmp_path), row["id"]]) == expected


@pytest.mark.parametrize("tail", ["private key", "ab@example.org", "-----BEGIN", "token", "QA-34 and OPS-72"])
def test_boundary_filters_still_apply(tail):
    class Split:
        def parts(self):
            yield b"a " * 30000 + tail[:2].encode()
            yield tail[2:].encode()
    with pytest.raises(ValueError):
        launch.reference(Split())


def test_first_case_split_across_short_reads():
    class Split:
        def parts(self):
            yield b"QA-1"
            yield b"23"
            yield b" inspect the tail"
    assert launch.reference(Split()) == "QA-123"
