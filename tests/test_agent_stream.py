import json
import os
from pathlib import Path
import subprocess
import sys
import select
import time

import pytest
from fastapi.testclient import TestClient
from cutover.app import create_app
from workspace_login import login
from workroom import projects


@pytest.mark.parametrize("client", ["codex", "cursor"])
@pytest.mark.parametrize("mode", ["explicit", "native", "legacy", "text", "native_text", "text_failure", "native_text_failure"])
def test_open_pipe_captures_each_turn_and_resumes(client, mode, tmp_path, monkeypatch):
    monkeypatch.setenv("RELAY_CUTOVER_DIR", str(tmp_path))
    monkeypatch.setenv("RELAY_HOME", str(tmp_path/"providers"))
    folder = tmp_path/"project"
    folder.mkdir()
    login(TestClient(create_app(tmp_path), base_url="http://localhost"), tmp_path)
    projects.connect(folder)
    bindir = tmp_path/"bin"
    bindir.mkdir()
    fake = '''#!%s
import json,sys
if 'create-chat' in sys.argv:
 print('12345678-1234-1234-1234-123456789abc')
else:
 task=sys.stdin.read()
 if sys.argv[0].endswith('codex'):
  print(json.dumps({'type':'thread.started','thread_id':'12345678-1234-1234-1234-123456789abc'}),flush=True)
 print(json.dumps({'type':'output','task':task,'resumed':'resume' in sys.argv or '--resume' in sys.argv}),flush=True)
 if 'FAIL-1' not in task:
  if sys.argv[0].endswith('codex'):
   print(json.dumps({'type':'turn.completed'}),flush=True)
  else:
   print(json.dumps({'type':'result','subtype':'success','is_error':False,'session_id':'12345678-1234-1234-1234-123456789abc'}),flush=True)
''' % sys.executable
    for name in ('codex','agent'):
        f = bindir/name
        f.write_text(fake)
        f.chmod(0o700)
    env = dict(os.environ, PATH=str(bindir)+os.pathsep+os.environ['PATH'], PYTHONPATH=str(Path(__file__).resolve().parents[1]))
    plain = mode in ('text', 'native_text', 'text_failure', 'native_text_failure')
    native_text = mode in ('native_text', 'native_text_failure')
    if mode in ('explicit', 'text', 'text_failure'):
        args = ['stream', client] + (['--text'] if plain else [])
    elif client == 'codex':
        args = ['--native', 'codex', 'exec'] + (['--karyatrail-text-stream'] if native_text else []) + ['-']
    else:
        args = ['--native', 'agent', '-p'] + (['--karyatrail-text-stream'] if native_text else [])
    with subprocess.Popen([sys.executable, '-m', 'workroom.launch', *args], cwd=folder,
                          env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, bufsize=1) as proc:
        if mode == 'legacy':
            proc.stdin.write('{"type":"karyatrail.stream"}\n')
            proc.stdin.flush()
        for index in range(2):
            task = f'CASE-{index+1} review' + (' x'*100000 if index == 0 else '')
            wire = task if plain else json.dumps({'text':task})
            proc.stdin.write(wire[:7])
            proc.stdin.flush()
            if plain and index == 0:
                time.sleep(.2)
            proc.stdin.write(wire[7:]+'\n')
            proc.stdin.flush()
            messages = []
            while not messages or messages[-1]['type'] != 'turn_complete':
                assert select.select([proc.stdout], [], [], 10)[0]
                messages.append(json.loads(proc.stdout.readline()))
            assert messages[0]['type'] == 'saved'
            result = next(x['event'] for x in messages if x['type']=='event' and x['event']['type']=='output')
            assert result['task']==task and result['resumed']==(client=='cursor' or index==1)
        if plain and not mode.endswith('_failure'):
            proc.stdin.write('CASE-3 final without newline')
            proc.stdin.close()
            remaining = [json.loads(line) for line in proc.stdout]
            assert any(x['type']=='turn_complete' for x in remaining)
            assert any(x['type']=='event' and x['event'].get('task')=='CASE-3 final without newline' for x in remaining)
            assert proc.wait(timeout=10)==0
        else:
            proc.stdin.write(('FAIL-1 recovery' if plain else json.dumps({'text':'FAIL-1 recovery'}))+'\n')
            proc.stdin.flush()
            proc.stdin.close()
            remaining = [json.loads(line) for line in proc.stdout]
            assert any(x['type']=='saved' for x in remaining)
            assert not any(x['type']=='turn_complete' for x in remaining)
            assert proc.wait(timeout=10)!=0
            assert 'saved task remains available' in proc.stderr.read()


@pytest.mark.parametrize('client', ['codex', 'cursor'])
def test_partial_input_survives_kill_before_newline(client, tmp_path, monkeypatch):
    import sqlite3
    from workroom.journal import Journal
    from workroom import recovery
    monkeypatch.setenv('RELAY_CUTOVER_DIR', str(tmp_path))
    monkeypatch.setenv('RELAY_HOME', str(tmp_path/'providers'))
    folder = tmp_path/'project'
    folder.mkdir()
    login(TestClient(create_app(tmp_path), base_url='http://localhost'), tmp_path)
    workspace = projects.connect(folder)
    binary = tmp_path/'agent'
    binary.write_text('#!'+sys.executable+'\nprint("12345678-1234-1234-1234-123456789abc")\n')
    binary.chmod(0o700)
    env = dict(os.environ, PATH=str(tmp_path)+os.pathsep+os.environ['PATH'], PYTHONPATH=str(Path(__file__).resolve().parents[1]))
    p = subprocess.Popen([sys.executable, '-m', 'workroom.launch', 'stream', client, '--text'],
                         cwd=folder, env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    journal = Journal(tmp_path/'spaces'/workspace)
    task = b'PRA-41 partial data \xe2\x82'
    try:
        p.stdin.write(task)
        p.stdin.flush()
        for _ in range(100):
            with journal.db() as db:
                row = db.execute('SELECT id,subject,task FROM task_starts').fetchone()
            if row and row['task'] == task:
                break
            time.sleep(.05)
        else:
            pytest.fail('Partial task was not saved while the pipe remained open')
        assert row['subject'] == 'PRA-41'
    finally:
        p.kill()
        p.wait(timeout=10)
    recovery.recover(journal, 'engineering')
    with journal.db() as db:
        saved, = db.execute('SELECT id,task,session FROM task_starts').fetchall()
        assert saved['id'] == row['id'] and saved['task'] == task and saved['session'] is None
        notes = db.execute('SELECT summary FROM handoffs').fetchall()
        assert len(notes) == 1 and 'partial data' not in notes[0]['summary']


def test_partial_next_turn_is_saved_while_agent_is_running(tmp_path, monkeypatch):
    import signal
    from workroom.journal import Journal
    monkeypatch.setenv('RELAY_CUTOVER_DIR', str(tmp_path))
    monkeypatch.setenv('RELAY_HOME', str(tmp_path/'providers'))
    folder = tmp_path/'project'
    folder.mkdir()
    login(TestClient(create_app(tmp_path), base_url='http://localhost'), tmp_path)
    workspace = projects.connect(folder)
    binary = tmp_path/'codex'
    binary.write_text('#!'+sys.executable+'\nimport sys,time\nsys.stdin.read()\ntime.sleep(30)\n')
    binary.chmod(0o700)
    env = dict(os.environ, PATH=str(tmp_path)+os.pathsep+os.environ['PATH'], PYTHONPATH=str(Path(__file__).resolve().parents[1]))
    p = subprocess.Popen([sys.executable, '-m', 'workroom.launch', 'stream', 'codex', '--text'], cwd=folder,
                         env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, start_new_session=True)
    journal = Journal(tmp_path/'spaces'/workspace)
    try:
        p.stdin.write(b'CASE-1 first\n')
        p.stdin.flush()
        assert select.select([p.stdout], [], [], 10)[0]
        assert json.loads(p.stdout.readline())['type'] == 'saved'
        p.stdin.write(b'CASE-2 unfinished')
        p.stdin.flush()
        for _ in range(120):
            with journal.db() as db:
                rows = db.execute('SELECT subject,task FROM task_starts').fetchall()
            if any(r['subject']=='CASE-2' and r['task']==b'CASE-2 unfinished' for r in rows):
                break
            time.sleep(.05)
        else:
            pytest.fail('The queued partial task was not saved')
    finally:
        os.killpg(p.pid, signal.SIGKILL)
        p.wait(timeout=10)


def test_partial_stage_is_removed_when_sensitive_text_is_detected(tmp_path, monkeypatch):
    from workroom.journal import Journal
    monkeypatch.setenv('RELAY_CUTOVER_DIR', str(tmp_path))
    monkeypatch.setenv('RELAY_HOME', str(tmp_path/'providers'))
    folder = tmp_path/'project'
    folder.mkdir()
    login(TestClient(create_app(tmp_path), base_url='http://localhost'), tmp_path)
    workspace = projects.connect(folder)
    env = dict(os.environ, PYTHONPATH=str(Path(__file__).resolve().parents[1]))
    p = subprocess.Popen([sys.executable, '-m', 'workroom.launch', 'stream', 'codex', '--text'], cwd=folder,
                         env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    journal = Journal(tmp_path/'spaces'/workspace)
    try:
        p.stdin.write(b'PRA-9 example ')
        p.stdin.flush()
        for _ in range(100):
            with journal.db() as db:
                if db.execute('SELECT 1 FROM task_starts').fetchone():
                    break
            time.sleep(.05)
        else:
            pytest.fail('Partial task was not saved')
        p.stdin.write(b'password: private\n')
        p.stdin.flush()
        assert p.wait(timeout=10) != 0
        assert b'private' not in p.stderr.read()
        with journal.db() as db:
            assert not db.execute('SELECT 1 FROM task_starts').fetchone()
            assert not db.execute('SELECT 1 FROM pending_turns').fetchone()
    finally:
        if p.poll() is None:
            p.kill()
            p.wait(timeout=10)
