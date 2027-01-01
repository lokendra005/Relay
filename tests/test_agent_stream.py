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
