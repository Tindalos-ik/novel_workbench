"""Opt-in real Windows/POSIX API test. Uses the native OMP login; no other model."""
import json
import os
import secrets
import socket
import sqlite3
import subprocess
import sys
import time
from contextlib import closing, contextmanager
from urllib.error import HTTPError, URLError
from urllib.request import ProxyHandler, Request, build_opener

import pytest


@pytest.mark.skipif(os.environ.get('WORKBENCH_OMP_SMOKE') != '1', reason='requires existing native OMP credentials')
def test_real_omp_api_smoke(tmp_path):
    with socket.socket() as sock:
        sock.bind(('127.0.0.1', 0))
        port = sock.getsockname()[1]
    base = f'http://127.0.0.1:{port}/api/v1'
    exe = os.environ.get('WORKBENCH_OMP_EXECUTABLE')
    state = tmp_path / 'state'

    def boot():
        return subprocess.Popen([sys.executable, '-m', 'uvicorn', 'app.main:app', '--host', '127.0.0.1',
                                 '--port', str(port), '--log-level', 'error'],
                                env={**os.environ, 'NOVEL_WORKBENCH_STATE_DIR': str(state)},
                                stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

    def shutdown(proc):
        if proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait(timeout=5)

    def native_mapping(sid):
        with closing(sqlite3.connect(state / 'agents.sqlite3')) as db:
            return db.execute('SELECT native_id FROM sessions WHERE id=?', (sid,)).fetchone()[0]

    process = boot()
    transport = build_opener(ProxyHandler({}))
    headers = {'X-Workbench-Agent': '1'}

    def call(path, body=None, *, method='GET', expected=200, timeout=30):
        request = Request(base + path, method=method, headers=headers)
        if body is not None:
            request.add_header('Content-Type', 'application/json')
            request.data = json.dumps(body).encode()
        try:
            with transport.open(request, timeout=timeout) as response:
                assert response.status == expected
                return json.loads(response.read())
        except HTTPError as exc:
            pytest.fail(f'{method} {path}: HTTP {exc.code}, {json.loads(exc.read()).get("detail")}')

    def post(path, body=None, **kwargs):
        return call(path, body, method='POST', **kwargs)

    @contextmanager
    def sse(path, cursor):
        with transport.open(Request(base + path, headers={'Last-Event-ID': str(cursor)}), timeout=35) as stream:
            assert stream.headers.get_content_type() == 'text/event-stream'
            def frames():
                while True:
                    record = stream.readline()
                    if not record:
                        raise AssertionError('SSE closed before expected event')
                    if record.startswith(b'data: '):
                        yield json.loads(record[6:])
            yield frames()

    def wait_ready(proc):
        for _ in range(100):
            try:
                call('/health', timeout=0.5)
                return
            except (URLError, TimeoutError):
                assert proc.poll() is None, 'Uvicorn exited before health check'
                time.sleep(0.1)
        pytest.fail('Uvicorn health check timed out')

    try:
        wait_ready(process)
        if exe:
            call('/agents/providers/omp/executable', {'path': exe}, method='PUT')
        probe = post('/agents/providers/omp/probe')
        assert probe['available'] and probe['version'], probe
        native = post('/agents/providers/omp/connection')
        assert native['status'] == 'ready', native
        print('native OMP executable version:', probe['version'], 'connection:', native['status'])
        cwd = tmp_path / 'novel'
        project = post('/projects', {'path': str(cwd), 'title': 'Synthetic novel'}, expected=201)
        headers['X-Project-Id'] = project['id']
        book, sid = '/agents/sessions', None
        row = post(book, {'provider': 'omp', 'config': {'model': 'openai-codex/gpt-6.2-sol', 'thinking': 'low'}}, expected=201)
        assert row['status'] == 'idle' and not row['connected'] and not row['hasNativeSession']
        assert os.path.samefile(row['cwd'], cwd)
        sid = row['id']
        session = f'{book}/{sid}'
        stream_path = f'{session}/events?project_id={project["id"]}'
        marker = 'NW_OMP_' + secrets.token_hex(6)
        first = post(session + '/messages', {'text': f'Remember {marker}. Reply with exactly this marker. Do not use tools.'}, expected=202)
        with sse(stream_path, 0) as events:
            first_delta = next(evt for evt in events if evt['kind'] in ('text.delta', 'task.finished'))
        assert first_delta['kind'] == 'text.delta', first_delta['data']
        with sse(stream_path, first_delta['seq']) as events:
            replay = []
            for evt in events:
                assert evt['seq'] > (replay[-1]['seq'] if replay else first_delta['seq'])
                replay.append(evt)
                if evt['kind'] == 'task.finished':
                    break
        assert replay[-1]['taskId'] == first['id'] and replay[-1]['data']['status'] == 'completed', replay[-1]['data']
        past = call(session + '/history?latest=true')
        assert past['asOfSeq'] == replay[-1]['seq'] and not past['pendingApprovals']
        assert ''.join(e['data']['text'] for e in past['events'] if e['kind'] == 'text.delta').strip() == marker
        print('first real OMP turn and SQLite/SSE reconnect:', len(past['events']), 'events,',
              sum(e['kind'] == 'text.delta' for e in past['events']), 'text deltas')

        # Separate native stop from close: pause at a real write permission request and never approve it.
        file = 'never-approved.txt'
        second = post(session + '/messages', {'text': f'Use the write tool now to create {file} in the current directory with the exact content SYNTHETIC. Do not use other tools.'}, expected=202)
        with sse(stream_path, past['asOfSeq']) as events:
            waiting = next(evt for evt in events if evt['kind'] in ('approval.request', 'task.finished'))
            assert waiting['kind'] == 'approval.request', waiting['data']
            assert call(session)['status'] == 'waiting_approval'
            post(session + '/stop')
            stopped = next(evt for evt in events if evt['kind'] == 'task.finished')
        assert stopped['taskId'] == second['id'] and stopped['data']['status'] == 'cancelled', stopped['data']
        assert not (cwd / file).exists()
        closed = post(session + '/close')
        assert closed['status'] == 'closed' and not closed['connected'] and closed['hasNativeSession']
        saved_history = call(session + '/history?latest=true')
        saved_id = native_mapping(sid)
        assert saved_id
        shutdown(process)
        process = boot()
        wait_ready(process)
        assert call(session) == closed
        assert call(session + '/history?latest=true') == saved_history
        with sse(stream_path + '&after=0', stopped['seq']) as events:
            last = next(events)
            assert last['seq'] == saved_history['asOfSeq'] and last['data']['status'] == 'closed'
        assert native_mapping(sid) == saved_id
        resumed = post(session + '/resume')
        assert resumed['status'] == 'ready' and resumed['connected'] and resumed['id'] == sid
        assert native_mapping(sid) == saved_id
        print('native approval stopped without write; after Uvicorn restart, SQLite/history/SSE cursor and native ID restored')

        after = call(session + '/history?latest=true')['asOfSeq']
        third = post(session + '/messages', {'text': 'Recall the exact marker from my first prompt. Reply with just the marker. Do not use tools.'}, expected=202)
        with sse(stream_path, after) as events:
            response = []
            for evt in events:
                if evt['kind'] == 'text.delta':
                    response.append(evt['data']['text'])
                if evt['kind'] == 'task.finished':
                    assert evt['taskId'] == third['id'] and evt['data']['status'] == 'completed', evt['data']
                    break
        assert ''.join(response).strip() == marker
        assert post(session + '/close')['status'] == 'closed'
        print('resumed process used its native history for model recall; final close verified')
    finally:
        shutdown(process)
