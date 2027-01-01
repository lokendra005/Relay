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


@pytest.fixture(autouse=True)
def test_keyring(tmp_path, monkeypatch):
    import keyring
    from fixture_keyring import TestKeyring
    monkeypatch.setenv('KT_TEST_KEYRING', str(tmp_path/'test-keys.db'))
    monkeypatch.setenv('PYTHON_KEYRING_BACKEND', 'fixture_keyring.TestKeyring')
    previous = keyring.get_keyring()
    keyring.set_keyring(TestKeyring())
    yield
    keyring.set_keyring(previous)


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
    env = dict(os.environ, PATH=str(bindir)+os.pathsep+os.environ['PATH'], PYTHONPATH=os.pathsep.join([str(Path(__file__).resolve().parents[1]), str(Path(__file__).resolve().parent)]))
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
    from workroom import recovery, partial_seal
    monkeypatch.setenv('RELAY_CUTOVER_DIR', str(tmp_path))
    monkeypatch.setenv('RELAY_HOME', str(tmp_path/'providers'))
    folder = tmp_path/'project'
    folder.mkdir()
    login(TestClient(create_app(tmp_path), base_url='http://localhost'), tmp_path)
    workspace = projects.connect(folder)
    binary = tmp_path/'agent'
    binary.write_text('#!'+sys.executable+'\nprint("12345678-1234-1234-1234-123456789abc")\n')
    binary.chmod(0o700)
    env = dict(os.environ, PATH=str(tmp_path)+os.pathsep+os.environ['PATH'], PYTHONPATH=os.pathsep.join([str(Path(__file__).resolve().parents[1]), str(Path(__file__).resolve().parent)]))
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
            if row and partial_seal.decrypt(row['id'], row['task']) == task:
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
        assert saved['id'] == row['id'] and saved['task'] != task and saved['session'] is None
        assert partial_seal.decrypt(saved['id'], saved['task']) == task
        notes = db.execute('SELECT summary FROM handoffs').fetchall()
        assert len(notes) == 1 and 'partial data' not in notes[0]['summary']
    with journal.db() as db:
        db.execute('UPDATE task_starts SET task=? WHERE id=?', (b'X'+saved['task'][1:], row['id']))
    damaged = subprocess.run([sys.executable, '-m', 'workroom.launch', 'show', row['id']],
                             cwd=folder, env=env, capture_output=True, timeout=10)
    assert damaged.returncode != 0 and task not in damaged.stdout
    with journal.db() as db:
        db.execute('UPDATE task_starts SET task=? WHERE id=?', (saved['task'], row['id']))
    show = subprocess.run([sys.executable, '-m', 'workroom.launch', 'show', row['id']],
                          cwd=folder, env=env, capture_output=True, timeout=10)
    assert show.returncode == 0 and show.stdout == task
    forget = subprocess.run([sys.executable, '-m', 'workroom.launch', 'forget', row['id']],
                            cwd=folder, env=env, capture_output=True, timeout=10)
    assert forget.returncode == 0
    import keyring
    assert keyring.get_password(partial_seal.SERVICE, row['id']) is None


def test_partial_next_turn_is_saved_while_agent_is_running(tmp_path, monkeypatch):
    import signal
    from workroom.journal import Journal
    from workroom import partial_seal
    monkeypatch.setenv('RELAY_CUTOVER_DIR', str(tmp_path))
    monkeypatch.setenv('RELAY_HOME', str(tmp_path/'providers'))
    folder = tmp_path/'project'
    folder.mkdir()
    login(TestClient(create_app(tmp_path), base_url='http://localhost'), tmp_path)
    workspace = projects.connect(folder)
    binary = tmp_path/'codex'
    binary.write_text('#!'+sys.executable+'\nimport sys,time\nsys.stdin.read()\ntime.sleep(30)\n')
    binary.chmod(0o700)
    env = dict(os.environ, PATH=str(tmp_path)+os.pathsep+os.environ['PATH'], PYTHONPATH=os.pathsep.join([str(Path(__file__).resolve().parents[1]), str(Path(__file__).resolve().parent)]))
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
                rows = db.execute('SELECT id,subject,task FROM task_starts').fetchall()
            if any(r['subject']=='CASE-2' and partial_seal.decrypt(r['id'], r['task'])==b'CASE-2 unfinished' for r in rows):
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
    env = dict(os.environ, PYTHONPATH=os.pathsep.join([str(Path(__file__).resolve().parents[1]), str(Path(__file__).resolve().parent)]))
    p = subprocess.Popen([sys.executable, '-m', 'workroom.launch', 'stream', 'codex', '--text'], cwd=folder,
                         env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    journal = Journal(tmp_path/'spaces'/workspace)
    try:
        p.stdin.write(b'PRA-9 example ')
        p.stdin.flush()
        for _ in range(100):
            with journal.db() as db:
                row = db.execute('SELECT id,task FROM task_starts').fetchone()
                if row:
                    break
            time.sleep(.05)
        else:
            pytest.fail('Partial task was not saved')
        assert row['task'].startswith(b'KTP1') and b'PRA-9 example' not in row['task']
        assert b'PRA-9 example' not in journal.path.read_bytes()
        p.stdin.write(b'password: private\n')
        p.stdin.flush()
        assert p.wait(timeout=10) != 0
        assert b'private' not in p.stderr.read()
        with journal.db() as db:
            assert not db.execute('SELECT 1 FROM task_starts').fetchone()
            assert not db.execute('SELECT 1 FROM pending_turns').fetchone()
            assert not db.execute('SELECT 1 FROM partial_key_cleanup').fetchone()
        import keyring
        from workroom import partial_seal
        assert keyring.get_password(partial_seal.SERVICE, row['id']) is None
        assert b'PRA-9 example' not in journal.path.read_bytes()
    finally:
        if p.poll() is None:
            p.kill()
            p.wait(timeout=10)


def test_partial_cipher_rejects_tampering_and_unavailable_store(tmp_path):
    import keyring
    from keyring.backends.fail import Keyring as FailKeyring
    from workroom import partial_seal
    from workroom.journal import Journal
    ident = 'b'*32
    cipher = partial_seal.create(ident)
    protected = partial_seal.MAGIC + cipher.encrypt(b'confidential test bytes')
    assert b'confidential test bytes' not in protected
    assert partial_seal.decrypt(ident, protected) == b'confidential test bytes'
    corrupted = protected[:-1] + (b'A' if protected[-1:] != b'A' else b'B')
    with pytest.raises(ValueError, match='Could not unlock'):
        partial_seal.decrypt(ident, corrupted)
    with pytest.raises(ValueError, match='Could not unlock'):
        partial_seal.decrypt('c'*32, protected)
    journal = Journal(tmp_path)
    with journal.db() as db:
        db.execute('INSERT INTO partial_key_cleanup VALUES(?)', (ident,))
    backend = keyring.get_keyring()
    keyring.set_keyring(FailKeyring())
    try:
        with pytest.raises(ValueError):
            partial_seal.drain(journal)
        with journal.db() as db:
            assert db.execute('SELECT id FROM partial_key_cleanup').fetchone()[0] == ident
    finally:
        keyring.set_keyring(backend)
    from workroom import launch
    launch.manage(journal, 'list', [])
    with journal.db() as db:
        assert not db.execute('SELECT 1 FROM partial_key_cleanup').fetchone()
    assert backend.get_password(partial_seal.SERVICE, ident) is None


def test_forgetting_active_partial_does_not_recreate_it(tmp_path, monkeypatch):
    from workroom.journal import Journal
    monkeypatch.setenv('RELAY_CUTOVER_DIR', str(tmp_path))
    monkeypatch.setenv('RELAY_HOME', str(tmp_path/'providers'))
    folder = tmp_path/'project'
    folder.mkdir()
    login(TestClient(create_app(tmp_path), base_url='http://localhost'), tmp_path)
    workspace = projects.connect(folder)
    env = dict(os.environ, PYTHONPATH=os.pathsep.join([str(Path(__file__).resolve().parents[1]), str(Path(__file__).resolve().parent)]))
    p = subprocess.Popen([sys.executable, '-m', 'workroom.launch', 'stream', 'codex', '--text'], cwd=folder,
                         env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    journal = Journal(tmp_path/'spaces'/workspace)
    try:
        p.stdin.write(b'PRA-10 first fragment')
        p.stdin.flush()
        for _ in range(100):
            with journal.db() as db:
                row = db.execute('SELECT id FROM task_starts').fetchone()
            if row:
                break
            time.sleep(.05)
        else:
            pytest.fail('Partial task was not saved')
        result = subprocess.run([sys.executable, '-m', 'workroom.launch', 'forget', row['id']],
                                cwd=folder, env=env, capture_output=True, timeout=10)
        assert result.returncode == 0
        p.stdin.write(b' more text\n')
        p.stdin.flush()
        assert p.wait(timeout=10) != 0
        assert b'partial task was removed' in p.stderr.read()
        with journal.db() as db:
            assert not db.execute('SELECT 1 FROM task_starts').fetchone()
            assert not db.execute('SELECT 1 FROM partial_key_records').fetchone()
    finally:
        if p.poll() is None:
            p.kill()
            p.wait(timeout=10)


def test_concurrent_key_retirement_is_idempotent(tmp_path, monkeypatch):
    import keyring
    from workroom import partial_seal
    from workroom.journal import Journal
    ident = 'd'*32
    partial_seal.create(ident)
    journal = Journal(tmp_path)
    with journal.db() as db:
        db.execute('INSERT INTO partial_key_cleanup VALUES(?)', (ident,))
    backend = keyring.get_keyring()
    delete = backend.delete_password
    def already_deleted(service, name):
        delete(service, name)
        raise keyring.errors.PasswordDeleteError('Already deleted by another process')
    monkeypatch.setattr(backend, 'delete_password', already_deleted)
    partial_seal.retire(journal, ident)
    with journal.db() as db:
        assert not db.execute('SELECT 1 FROM partial_key_cleanup').fetchone()
