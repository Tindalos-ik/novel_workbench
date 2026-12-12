"""Opt-in live OMP role session smoke using existing native credentials and model."""

import json
import os
import secrets
import socket
import subprocess
import sys
import time
from contextlib import suppress
from urllib.error import URLError
from urllib.request import ProxyHandler, Request, build_opener

import pytest


@pytest.mark.skipif(os.getenv('WORKBENCH_ROLE_LIVE') != '1', reason='requires a configured native OMP profile')
def test_real_omp_role_session_stream(tmp_path):
    with socket.socket() as listener:
        listener.bind(('127.0.0.1', 0))
        port = listener.getsockname()[1]
    base = f'http://127.0.0.1:{port}/api/v1'
    transport = build_opener(ProxyHandler({}))
    headers = {'X-Workbench-Agent': '1'}
    novel = tmp_path / 'novel'
    skill_root = tmp_path / 'workbench-code'
    skill_root.mkdir()
    process = subprocess.Popen(
        [sys.executable, '-m', 'uvicorn', 'app.main:app', '--host', '127.0.0.1', '--port', str(port),
         '--log-level', 'error'], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        env={**os.environ, 'NOVEL_WORKBENCH_STATE_DIR': str(tmp_path / 'state'),
             'NOVEL_WORKBENCH_ROOT': str(skill_root)})
    session_path = None

    def call(path, *, method='GET', body=None, status=200, timeout=8):
        request = Request(base + path, headers=headers, method=method)
        if body is not None:
            request.add_header('Content-Type', 'application/json')
            request.data = json.dumps(body).encode('utf-8')
        with transport.open(request, timeout=timeout) as response:
            assert response.status == status
            return json.load(response)

    try:
        for _ in range(100):
            try:
                call('/health', timeout=0.3)
                break
            except (URLError, TimeoutError):
                assert process.poll() is None, 'live OMP API server exited before health check'
                time.sleep(0.05)
        else:
            pytest.fail('live OMP API server health check timed out')
        if executable := os.getenv('WORKBENCH_OMP_EXECUTABLE'):
            call('/agents/providers/omp/executable', method='PUT', body={'path': executable})
        project = call('/projects', method='POST', body={'path': str(novel), 'title': 'Synthetic role smoke'}, status=201)
        headers['X-Project-Id'] = project['id']
        before = {file.relative_to(novel): file.read_bytes() for file in novel.rglob('*') if file.is_file()}
        marker = 'NW_ROLE_' + secrets.token_hex(6).upper()
        instruction = f'For a task that requests the marker, reply with exactly {marker}. Never use any tools.'
        role = call('/agents/roles', method='POST', status=201,
                    body={'name': 'OMP smoke', 'provider': 'omp', 'instructions': instruction, 'timeout': 45})
        row = call('/agents/sessions', method='POST', status=201, body={'roleId': role['id'], 'roleTest': True})
        session_path = f'/agents/sessions/{row["id"]}'
        assert row['roleSnapshot']['role']['instructions'] == instruction and row['roleTest']
        assert not row['hasNativeSession']
        task_text = 'Reply with the exact marker from your role now. Do not use tools or modify any files.'
        task = call(session_path + '/messages', method='POST', body={'text': task_text}, status=202)
        deadline = time.monotonic() + 55
        streamed = []
        with transport.open(base + session_path + '/events?project_id=' + project['id'], timeout=20) as stream:
            assert stream.headers.get_content_type() == 'text/event-stream'
            while time.monotonic() < deadline and (line := stream.readline()):
                if not line.startswith(b'data: '):
                    continue
                evt = json.loads(line[6:])
                if evt['taskId'] != task['id']:
                    continue
                assert evt['kind'] not in ('approval.request', 'file.change', 'tool.start'), evt['kind']
                if evt['kind'] == 'text.delta':
                    streamed.append(evt['data']['text'])
                elif evt['kind'] == 'task.finished':
                    assert evt['data']['status'] == 'completed', evt['data']
                    break
            else:
                pytest.fail('SSE did not report a completed role turn')
        assert ''.join(streamed).strip() == marker
        history = call(session_path + '/history?latest=true')
        assert not history['pendingApprovals']
        assert next(e['data']['text'] for e in history['events'] if e['kind'] == 'message.user') == task_text
        assert next(e['data']['text'] for e in history['events'] if e['kind'] == 'message.end').strip() == marker
        assert any(e['kind'] == 'role.context' and e['data']['instructionMode'] == 'initial-user-message'
                   for e in history['events'])
        assert call(session_path)['roleSnapshot'] == row['roleSnapshot']
        assert {file.relative_to(novel): file.read_bytes() for file in novel.rglob('*') if file.is_file()} == before
        assert not call(session_path + '/close', method='POST')['connected']
        session_path = None
    finally:
        if session_path:
            with suppress(URLError, TimeoutError):
                call(session_path + '/close', method='POST', timeout=12)
        if process.poll() is None:
            process.terminate()
            try:
                process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(timeout=5)
