import asyncio
import base64
import json
import os
import sys
import time
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from app.agents import DriverError
from app.agents.store import Store
from app.agents.text import TextFilter
from app.main import create_app


class Driver:
    def __init__(self, adapter, native, cwd, config, emit):
        self.agent, self.native_id, self.cwd, self.config, self.emit = adapter, native or uuid4().hex, cwd, dict(config), emit
        self.gate = asyncio.Event()
        self.closed = False
        self.decisions = []

    async def send(self, text, attachments):
        self.gate.clear()
        self.agent.sent.append((text, attachments))
        common = {'messageId': 'msg', 'role': 'assistant'}
        if text == 'failure':
            raise RuntimeError('stderr: bearer SUPER-SECRET-SYNTHETIC')
        if text == 'license':
            raise DriverError('license')
        if text == 'anchor':
            await self.emit('task.anchor', {'anchor': 'INTERNAL_NATIVE_TURN'})
        if text == 'big':
            await self.emit('text.delta', {**common, 'text': 'x' * (4 * 1024 * 1024 + 1)})
            return
        if text == 'long':
            content = '山河在长夜后苏醒。' * 3500
            secret = 'sk-proj-SYNTHETIC_EXAMPLE_9999999'
            await self.emit('message.start', common)
            for part in (content[:12000], content[12000:] + ' 前文 sk-', 'proj-SYNTHETIC_', 'EXAMPLE_9999999 后文。'):
                await self.emit('text.delta', {**common, 'text': part})
            await self.emit('message.end', {**common, 'text': content + f' 前文 {secret} 后文。'})
            return
        if text in ('approval', 'expiry', 'exit', 'reject'):
            await self.emit('approval.request', {'requestId': 'native-req', 'description': 'Write sample only',
                            'options': [{'id': 'native-yes', 'label': 'Approve'}, {'id': 'native-no', 'label': 'Deny'}],
                            **({'timeoutMs': 350} if text == 'expiry' else {})})
            for _ in range(6):
                await self.emit('queue.update', {'items': []})
            if text == 'exit':
                await self.gate.wait()
                await self.emit('process.exit', {'stderr': 'DO_NOT_EXPOSE'})
                return
            await self.gate.wait()
            if text == 'reject':
                return
        if text.startswith('fragment'):
            await self.emit('text.delta', {**common, 'text': 'Visible beginning password: '})
            await self.emit('text.delta', {**common, 'text': 'SYNTHETIC_PARTIAL'})
            await self.gate.wait()
            return
        if text.startswith('jump:'):
            path = text.splitlines()[0].split(':', 1)[1]
            await self.emit('tool.start', {'toolCallId': 'call', 'name': 'read', 'path': path, 'line': 3,
                            'arguments': {'path': path, 'apiKey': 'UNSAFE_CREDENTIAL'}})
            await self.emit('file.change', {'path': '../outside.txt', 'operation': 'write'})
            await self.emit('tool.update', {'toolCallId': 'call', 'arguments': {'path': '../outside.txt'}})
        for event in ('message.start', 'text.delta', 'message.end'):
            await self.emit(event, {**common, **({'text': 'visible answer'} if event != 'message.start' else {})})

    async def cancel(self):
        self.gate.set()

    async def close(self):
        self.closed = True
        self.gate.set()

    async def approve(self, request_id, option_id):
        if request_id != 'native-req' or option_id not in {'native-yes', 'native-no'}:
            raise RuntimeError('bad request')
        self.decisions.append(option_id)
        await self.emit('approval.resolved', {'requestId': request_id,
                                             'outcome': 'approved' if option_id == 'native-yes' else 'denied'})
        self.gate.set()

    async def action(self, name, data):
        if name == 'state':
            return {'values': self.config, 'actions': {'queue': False, 'forkBefore': True},
                    'fields': [{'id': 'style', 'type': 'select', 'apply': 'nextTurn', 'options': ['brief']}],
                    'config': {'token': 'never show full config'}}
        if name == 'configure':
            self.config.update(data['values'])
            return {'values': self.config}
        if name == 'models':
            return {'models': [{'id': 'native/model', 'label': 'Model', 'modalities': ['text', 'image'],
                                'credential': 'NEVER'}]}
        if name == 'fork':
            self.agent.fork_arguments.append(data)
            self.native_id = uuid4().hex
            return {'nativeId': self.native_id}
        if name == 'compact':
            await self.emit('compaction.end', {'status': 'completed', 'text': 'public checkpoint'})
            return {'skipped': False}
        if name in ('queue', 'steer'):
            return {'accepted': True}
        raise NotImplementedError


class Adapter:
    id = 'omp'
    commands = ('omp',)
    capabilities = dict.fromkeys(('streaming', 'resume', 'interrupt', 'images', 'modelSelection',
                                 'modelSwitch', 'approval', 'compact', 'fork', 'queue', 'steer'), True)
    fields = [dict(id='model', label='模型', type='string', apply='nextTurn', allowCustom=True),
              dict(id='effort', label='强度', type='select', apply='immediate', default='low', options=['low', 'high']),
              dict(id='newSetting', label='建会话配置', type='boolean', apply='newSession', default=False),
              dict(id='approvalMode', label='审批', type='select', options=['ask', 'yolo']),
              dict(id='apiKey', label='不应列出的字段', type='string')]

    def __init__(self):
        self.instances = []
        self.opens = []
        self.sent = []
        self.refuse_resume = False
        self.fork_arguments = []

    async def open(self, executable, cwd, state_dir, native_id, config, emit):
        self.opens.append((executable, cwd, state_dir, native_id, config))
        driver = Driver(self, None if self.refuse_resume else native_id, cwd, config, emit)
        self.instances.append(driver)
        return driver


class Workbench:
    def __init__(self, app, client, tmp_path):
        self.app, self.client, self.tmp = app, client, tmp_path
        self.runtime = app.state.agents
        self.agent = Adapter()
        self.runtime.registry.adapters['omp'] = self.agent
        self.runtime.registry.resolve = lambda provider: Path(sys.executable) if provider == 'omp' else None
        self.book, self.other = self.project('book'), self.project('other')

    def project(self, name):
        result = self.client.post('/api/v1/projects', json={'title': name, 'path': str(self.tmp / name)})
        assert result.status_code == 201, result.text
        return result.json()['id']

    def call(self, method, path, body=None, *, project=None, status=200):
        r = self.client.request(method, '/api/v1/agents' + path, json=body,
                                headers={'X-Workbench-Agent': '1', 'X-Project-Id': project or self.book})
        assert r.status_code == status, r.text
        return r.json() if r.content and 'json' in r.headers.get('Content-Type', '') else r.text

    def new(self, **body):
        return '/sessions/' + self.call('POST', '/sessions', {'provider': 'omp', **body}, status=201)['id']

    def send(self, path, text, **extra):
        return self.call('POST', path + '/messages', {'text': text, **extra}, status=202)['id']

    def settled(self, path, tid, expected='completed'):
        return self.until(lambda: self.call('GET', path + '/tasks/' + tid),
                          lambda row: row['status'] == expected)

    @staticmethod
    def until(get, predicate, timeout=3):
        end = time.monotonic() + timeout
        while True:
            data = get()
            if predicate(data):
                return data
            assert time.monotonic() < end, data
            time.sleep(0.01)

    def history(self, path, query=''):
        return self.call('GET', path + '/history' + query)


@pytest.fixture
def workbench(tmp_path):
    app = create_app(tmp_path / 'state')
    with TestClient(app, base_url='http://127.0.0.1') as client:
        yield Workbench(app, client, tmp_path)


def test_lifecycle_isolation_resume_group_and_export(workbench):
    w = workbench
    a = w.new(title='First', group='Act One')
    assert not w.agent.opens
    assert w.call('GET', a)['status'] == 'idle'
    w.call('POST', a + '/resume', status=409)
    w.call('GET', a, project=w.other, status=404)
    sse = '/api/v1/agents' + a + '/events?project_id=' + w.other
    assert w.client.get(sse).status_code == 404
    w.call('POST', a + '/messages', {'text': 'cross project'}, project=w.other, status=404)
    one = w.send(a, 'searchable phrase')
    w.settled(a, one)
    current = w.call('GET', a)
    assert current['connected'] and current['status'] == 'ready' and current['hasNativeSession']
    assert w.agent.opens[0][1] == w.tmp / 'book'
    assert w.agent.opens[0][2].is_relative_to(w.tmp / 'state')
    assert w.call('GET', '/sessions?q=searchable%20phrase')[0]['id'] == current['id']
    assert w.call('GET', '/groups')['groups'] == ['Act One']
    assert 'visible answer' in w.call('GET', a + '/export')
    closed = w.call('POST', a + '/close')
    assert closed['status'] == 'closed' and w.agent.instances[0].closed
    resumed = w.call('POST', a + '/resume')
    assert resumed['status'] == 'ready' and resumed['id'] == current['id']
    assert w.agent.opens[1][3] == w.agent.instances[0].native_id
    assert len(w.agent.sent) == 1
    w.call('POST', a + '/actions/fork', {'data': {'beforeTaskId': one}}, status=409)
    branch = w.call('POST', a + '/actions/fork')['result']
    b = '/sessions/' + branch['id']
    w.call('POST', b + '/resume')
    assert w.agent.opens[-1][3] != w.agent.opens[1][3]
    assert w.agent.opens[-1][2] == w.agent.opens[1][2]
    w.call('PATCH', a, {'archived': True, 'group': 'Finished'})
    assert w.call('GET', '/groups?archived=true')['groups'] == ['Finished']
    w.call('POST', a + '/messages', {'text': 'cannot send archived'}, status=409)
    w.call('DELETE', a, status=204)
    assert w.call('GET', '/sessions?archived=true') == []
    assert w.call('GET', b)['connected']
    assert w.call('GET', '/sessions', project=w.other) == []


@pytest.mark.parametrize(('scenario', 'outcome', 'terminal'), [
    ('approval', 'approved', 'completed'), ('reject', 'denied', 'completed'),
    ('approval', 'cancelled', 'cancelled'), ('expiry', 'expired', 'failed'), ('exit', 'exited', 'failed'),
])
def test_approval_snapshot_reconnect_and_cleanup(workbench, scenario, outcome, terminal):
    w = workbench
    path = w.new()
    tid = w.send(path, scenario)
    snapshot = w.until(lambda: w.history(path, '?latest=true&limit=1'),
                       lambda d: bool(d['pendingApprovals']))
    assert snapshot['events'][0]['kind'] != 'approval.request' and snapshot['hasEarlier']
    assert snapshot['pendingApprovals'][0]['taskId'] == tid
    assert snapshot['sessionState']['status'] == 'waiting_approval'
    assert w.call('GET', path)['status'] == 'waiting_approval'
    endpoint = path + '/approvals/' + snapshot['pendingApprovals'][0]['requestId']
    if scenario != 'expiry':
        w.call('POST', path + '/messages', {'text': 'second turn'}, status=409)
        w.call('DELETE', path, status=409)
        w.call('POST', endpoint, {'optionId': 'forged'}, status=422)
        w.call('POST', endpoint, {'optionId': 'native-yes'}, status=404, project=w.other)
    if outcome in ('approved', 'denied'):
        choice = 'native-yes' if outcome == 'approved' else 'native-no'
        w.call('POST', endpoint, {'optionId': choice}, status=204)
        assert w.agent.instances[0].decisions == [choice]
    elif outcome == 'cancelled':
        # A separate session can run to completion while this one awaits native permission.
        separate = w.new()
        w.settled(separate, w.send(separate, 'independent'))
        assert w.call('POST', path + '/stop')['status'] == 'cancelling'
    elif outcome == 'exited':
        w.client.portal.call(w.agent.instances[0].gate.set)
    w.settled(path, tid, terminal)
    latest = w.history(path, '?latest=true&limit=1')
    assert latest['pendingApprovals'] == []
    assert latest['asOfSeq'] > snapshot['asOfSeq']
    w.call('POST', endpoint, {'optionId': 'native-yes'}, status=409)
    if outcome not in ('approved', 'denied'):
        assert not w.agent.instances[0].decisions
    reconnect = w.history(path, f'?after={snapshot["asOfSeq"]}')['events']
    assert [e['data']['outcome'] for e in reconnect if e['kind'] == 'approval.resolved'] == [outcome]
    assert sum(e['kind'] == 'task.finished' for e in reconnect) == 1
    older = w.history(path, f'?before={snapshot["asOfSeq"]}&limit=100')
    assert any(e['kind'] == 'approval.request' for e in older['events']) and 'pendingApprovals' not in older
    assert 'DO_NOT_EXPOSE' not in json.dumps(reconnect)


def test_failed_turn_does_not_report_success_or_rebind(workbench):
    w = workbench
    path = w.new()
    tid = w.send(path, 'license')
    assert '许可' in w.settled(path, tid, 'failed')['error']
    assert w.call('GET', path)['status'] == 'failed'
    assert len(w.agent.sent) == 1
    w.agent.refuse_resume = True
    w.call('POST', path + '/resume', status=409)
    assert len(w.agent.sent) == 1
    w.agent.refuse_resume = False
    tid = w.send(path, 'failure')
    assert 'SECRET' not in str(w.settled(path, tid, 'failed'))
    assert len(w.agent.sent) == 2


def test_public_stream_neither_truncates_long_snapshots_nor_leaks_fragment(workbench):
    w = workbench
    path = w.new()
    tid = w.send(path, 'long')
    w.settled(path, tid)
    events = w.history(path)['events']
    delta = ''.join(e['data']['text'] for e in events if e['kind'] == 'text.delta')
    final, = [e['data']['text'] for e in events if e['kind'] == 'message.end']
    assert len(final) > 24000 and delta == final and '后文。' in final
    assert 'SYNTHETIC_' not in json.dumps(events) and 'EXAMPLE_9999999' not in json.dumps(events)
    assert final in w.call('GET', path + '/export')
    assert '正文上限' in w.settled(path, w.send(path, 'big'), 'failed')['error']
    tid = w.send(path, 'fragment turn')
    w.until(lambda: w.history(path)['events'], lambda rows: any(
        e['taskId'] == tid and 'Visible beginning' in e['data'].get('text', '') for e in rows))
    w.call('POST', path + '/stop')
    w.settled(path, tid, 'cancelled')
    assert 'SYNTHETIC_PARTIAL' not in json.dumps(w.history(path))


def test_settings_and_scope_shadowing(workbench):
    w = workbench
    key = '/settings/omp?scope='
    g = w.call('PUT', key + 'global', {'values': {'model': 'native/global', 'effort': 'high'}})
    assert g['sources']['effort'] == 'global'
    w.call('PUT', key + 'project', {'values': {'model': 'native/project'}})
    path = w.new(config={'effort': 'low'})
    view = w.call('GET', path + '/settings')
    assert view['effective']['model'] == 'native/project' and view['sources']['effort'] == 'session'
    assert 'apiKey' not in [f['id'] for f in view['fields']]
    w.call('PUT', path + '/settings', {'values': {'apiKey': 'not allowed'}}, status=422)
    w.call('PUT', path + '/settings', {'values': {'approvalMode': 'yolo'}}, status=422)
    w.settled(path, w.send(path, 'settings'))
    view = w.call('PUT', path + '/settings', {'values': {}})
    assert view['effective']['effort'] == 'high' and w.agent.instances[0].config['effort'] == 'high'
    w.call('PUT', path + '/settings', {'values': {'newSetting': True}}, status=409)
    state = w.call('POST', path + '/actions/state')['result']
    assert not state['actions']['queue'] and 'never show full config' not in str(state)
    assert w.call('GET', '/providers/omp/models')['models'][0]['id'] == 'native/model'
    assert 'NEVER' not in str(w.call('POST', path + '/actions/models'))
    assert w.call('POST', '/providers/omp/connection')['status'] == 'ready'
    assert w.agent.instances[-1].closed


def test_resources_jump_attachments_and_versioned_native_instructions(workbench):
    w = workbench
    headers = {'X-Project-Id': w.book}
    item = w.client.post('/api/v1/worldbuilding', headers=headers,
                         json={'kind': 'worldbuilding', 'title': 'World', 'body': 'visible reference body'}).json()
    found = w.call('GET', '/resources/worldbuilding/' + item['id'])
    assert found['text'] == 'visible reference body'
    assert (w.tmp / 'book' / found['path']).is_file()
    assert w.call('GET', '/resources?q=World')['resources'][0]['id'] == item['id']
    w.call('GET', '/resources/worldbuilding/' + item['id'], project=w.other, status=404)
    path = w.new()
    ref = {'collection': 'worldbuilding', 'id': item['id']}
    att = {'name': 'memo.txt', 'mimeType': 'text/plain', 'data': base64.b64encode('appendix'.encode()).decode()}
    w.settled(path, w.send(path, 'jump:' + found['path'], resourceRefs=[ref], attachments=[att]))
    assert 'visible reference body' in w.agent.sent[0][0] and 'appendix' in w.agent.sent[0][0]
    history = w.history(path)['events']
    assert 'appendix' not in str(history) and 'UNSAFE_CREDENTIAL' not in str(history)
    pixel = 'iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+jk6kAAAAASUVORK5CYII='
    image = {'name': 'pixel.png', 'mimeType': 'image/png', 'data': pixel}
    w.settled(path, w.send(path, '', attachments=[image]))
    assert w.agent.sent[-1][1] == [{**image, 'type': 'image'}]
    assert pixel not in str(w.history(path)) and pixel not in w.call('GET', path + '/export')
    assert next(e for e in history if e['kind'] == 'tool.start')['data']['resource']['id'] == item['id']
    assert all('outside.txt' not in str(evt) for evt in history)
    for upload in ({**att, 'name': '../memo.txt'}, {**att, 'data': 'not base64!!'}, {**att, 'mimeType': 'image/png'}):
        w.call('POST', path + '/messages', {'text': 'X', 'attachments': [upload]}, status=422)
    w.call('POST', path + '/messages', {'text': 'X', 'resourceRefs': [{'collection': 'worldbuilding', 'id': '0' * 32}]}, status=404)
    endpoint = '/instructions/omp'
    assert w.call('GET', endpoint)['version'] is None
    saved = w.call('PUT', endpoint, {'text': 'trusted instructions', 'version': None})
    assert (w.tmp / 'book' / '.omp' / 'AGENTS.md').read_text() == 'trusted instructions'
    w.call('PUT', endpoint, {'text': 'stale write', 'version': None}, status=409)
    assert w.call('GET', endpoint)['version'] == saved['version']
    assert w.call('GET', endpoint, project=w.other)['version'] is None
    assert w.call('PUT', endpoint, {'text': 'updated', 'version': saved['version']})['text'] == 'updated'
    current = w.call('GET', endpoint)
    assert '24,000' in w.call('PUT', endpoint, {'text': '字' * 8001, 'version': current['version']}, status=422)['detail']
    w.call('PUT', endpoint, {'text': '字' * 8000, 'version': current['version']})
    outside = w.tmp / 'outside-instructions'
    outside.write_text('outside data')
    native = w.tmp / 'other' / 'AGENTS.md'
    os.link(outside, native)
    w.call('GET', '/instructions/agy', project=w.other, status=403)


def test_chat_keeps_text_and_http_request_body_limits(workbench):
    w = workbench
    path = w.new()
    allowed = 'x' * 24_000
    w.settled(path, w.send(path, allowed))
    assert w.agent.sent == [(allowed, [])]
    w.call('POST', path + '/messages', {'text': allowed + 'x'}, status=422)
    rejected = w.call('POST', path + '/messages', {'text': 'x' * (6 * 1024**2)}, status=413)
    assert '6 MiB' in rejected['detail']
    assert w.agent.sent == [(allowed, [])]


def test_host_origin_rebinding_and_agent_request_gate(workbench):
    c = workbench.client
    route = '/api/v1/agents/providers'
    for headers in [{'Host': 'attacker.invalid:8000'}, {'Origin': 'https://attacker.invalid'},
                    {'Origin': 'http://localhost:9999'}, {'Origin': 'null'}, {'Sec-Fetch-Site': 'same-site'}]:
        assert c.get(route, headers={**headers, 'X-Workbench-Agent': '1'}).status_code == 403
    assert c.get(route).status_code == 403
    assert c.get('/api/v1/health', headers={'Host': 'attacker.invalid'}).status_code == 403
    assert c.get('/api/v1/health').json() == {'status': 'ok'}
    preflight = c.options(route, headers={'Origin': 'http://127.0.0.1:5173', 'Access-Control-Request-Method': 'PUT',
                                          'Access-Control-Request-Headers': 'x-workbench-agent,x-project-id'})
    assert preflight.status_code == 200 and 'PUT' in preflight.headers['access-control-allow-methods']
    assert c.get(route, headers={'X-Workbench-Agent': '1', 'Origin': 'http://127.0.0.1:5173'}).status_code == 200
    if os.name == 'nt':
        bad = workbench.tmp / 'codex.cmd'
        bad.write_text('@exit /b 0', encoding='utf-8')
        workbench.call('PUT', '/providers/codex/executable', {'path': str(bad)}, status=422)
    catalog = workbench.call('GET', '/providers')
    assert {p['id'] for p in catalog} == {'omp', 'agy', 'codex'}
    assert {p['id'] for p in catalog if not p['available'] and p['path'] is None} == {'agy', 'codex'}


def test_damaged_agent_sqlite_does_not_block_v1(tmp_path):
    state = tmp_path / 'state'
    state.mkdir()
    db = state / 'agents.sqlite3'
    original = b'not sqlite; ORIGINAL CORRUPT FILE'
    db.write_bytes(original)
    with TestClient(create_app(state), base_url='http://127.0.0.1') as c:
        assert c.get('/api/v1/health').json() == {'status': 'ok'}
        agent = c.get('/api/v1/agents/providers', headers={'X-Workbench-Agent': '1'})
        assert agent.status_code == 503 and '小说功能不受影响' in agent.json()['detail']
        assert db.read_bytes() == original
        project = c.post('/api/v1/projects', json={'title': 'book', 'path': str(tmp_path / 'book')})
        assert project.status_code == 201
        headers = {'X-Project-Id': project.json()['id']}
        document = c.post('/api/v1/characters', headers=headers,
                          json={'title': '岑川', 'kind': 'character', 'body': '角色正文'})
        assert document.status_code == 201
        key = document.json()['id']
        assert c.get('/api/v1/characters/' + key, headers=headers).json()['body'] == '角色正文'
        assert db.read_bytes() == original


def test_default_provider_preferences_inheritance_and_persistence(workbench):
    w = workbench
    path = '/preferences?scope='
    unset = {'defaultProvider': None, 'effectiveDefaultProvider': 'agy'}
    assert w.call('GET', path + 'global') == w.call('GET', path + 'project') == unset
    old_path = w.new(title='既有 OMP 会话', config={'effort': 'high'})
    old_session = w.call('GET', old_path)
    old_config = w.call('GET', old_path + '/settings')
    unavailable = w.call('POST', '/sessions', {}, status=503)
    assert 'agy' in unavailable['detail'] and '请选择' in unavailable['detail']
    assert w.call('GET', '/sessions') == [old_session] and not w.agent.opens
    w.call('POST', '/sessions', {'provider': None}, status=422)
    w.call('PUT', path + 'global', {'defaultProvider': 'omp'})
    assert w.call('GET', path + 'project') == {'defaultProvider': None, 'effectiveDefaultProvider': 'omp'}
    assert w.call('POST', '/sessions', {}, project=w.other, status=201)['provider'] == 'omp'
    w.call('PUT', path + 'project', {'defaultProvider': 'codex'})
    assert w.call('GET', path + 'project', project=w.other)['effectiveDefaultProvider'] == 'omp'
    assert 'codex' in w.call('POST', '/sessions', {}, status=503)['detail']
    assert w.call('POST', '/sessions', {'provider': 'omp'}, status=201)['provider'] == 'omp'
    assert w.call('PUT', path + 'project', {'defaultProvider': None})['effectiveDefaultProvider'] == 'omp'
    assert w.call('PUT', path + 'global', {'defaultProvider': None}) == unset
    w.call('PUT', path + 'project', {'defaultProvider': 'agd'}, status=422)
    w.call('PUT', path + 'project', {'defaultProvider': 'codex'})
    assert w.call('GET', old_path) == old_session
    assert w.call('GET', old_path + '/settings') == old_config
    with TestClient(create_app(w.tmp / 'state'), base_url='http://127.0.0.1') as restarted:
        assert restarted.get('/api/v1/agents' + path + 'project',
                             headers={'X-Workbench-Agent': '1', 'X-Project-Id': w.book}).json() == {
                                 'defaultProvider': 'codex', 'effectiveDefaultProvider': 'codex'}


def test_restart_recovers_unsettled_tasks_and_invalidates_approvals(tmp_path):
    state = tmp_path / 'state'
    book = tmp_path / 'book'
    with TestClient(create_app(state), base_url='http://127.0.0.1') as c:
        response = c.post('/api/v1/projects', json={'title': 'crash probe', 'path': str(book)})
        assert response.status_code == 201
        pid = response.json()['id']
    db = Store(state)
    try:
        sid = db.create(pid, 'omp', book, 'interrupted', '', {}, native='ORIGINAL_NATIVE_ID')['id']
        tid = db.start(sid, {'text': 'original input'}, True)['id']
        running = db.create(pid, 'omp', book, 'running', '', {})['id']
        rt = db.start(running, {'text': 'unfinished no approval'}, True)['id']
        db.state(running, 'running', True)
        db.state(sid, 'waiting_approval', True)
        db.add(sid, tid, 'approval.request', {'requestId': 'did-not-settle', 'description': 'test permission',
                                             'expiresAt': '2999-01-01T00:00:00+00:00', 'options': []})
        cursor = db.history(sid, 0, None, True, 1)['asOfSeq']
    finally:
        db.close()  # Simulate loss before normal runtime shutdown.
    for _ in range(2):
        with TestClient(create_app(state), base_url='http://127.0.0.1') as c:
            base = f'/api/v1/agents/sessions/{sid}'
            hdr = {'X-Project-Id': pid, 'X-Workbench-Agent': '1'}
            session = c.get(base, headers=hdr).json()
            assert session['status'] == 'failed' and session['hasNativeSession'] and not session['connected']
            history = c.get(base + '/history?latest=true', headers=hdr).json()
            assert c.get(f'/api/v1/agents/sessions/{running}/tasks/{rt}', headers=hdr).json()['status'] == 'failed'
            assert not history['pendingApprovals'] and history['sessionState']['activeTaskId'] is None
            result = c.get(base + f'/history?after={cursor}', headers=hdr).json()['events']
            assert [(e['kind'], e['data'].get('outcome')) for e in result if e['kind'] != 'session.state'] == [
                ('approval.resolved', 'interrupted'), ('task.finished', None)]
            assert result[-1]['taskId'] == tid and result[-1]['data']['status'] == 'failed'


def test_native_request_reuse_cannot_approve_new_pending_request(workbench):
    w = workbench
    path = w.new()
    one = w.send(path, 'approval')
    first = w.until(lambda: w.history(path, '?latest=true')['pendingApprovals'], bool)[0]['requestId']
    w.call('POST', path + '/approvals/' + first, {'optionId': 'native-no'}, status=204)
    w.settled(path, one)
    two = w.send(path, 'approval')
    second = w.until(lambda: w.history(path, '?latest=true')['pendingApprovals'], bool)[0]['requestId']
    assert first != second
    w.call('POST', path + '/approvals/' + first, {'optionId': 'native-yes'}, status=409)
    assert w.agent.instances[0].decisions == ['native-no']
    w.call('POST', path + '/approvals/' + second, {'optionId': 'native-no'}, status=204)
    w.settled(path, two)


def test_dynamic_fields_and_fork_require_native_anchor_on_this_session(workbench):
    w = workbench
    path = w.new()
    tid = w.send(path, 'anchor')
    w.settled(path, tid)
    state = w.call('POST', path + '/actions/state')['result']
    assert state['actions']['forkBefore'] and 'INTERNAL_NATIVE_TURN' not in str(w.history(path))
    w.call('PUT', path + '/settings', {'values': {'style': 'another'}}, status=422)
    w.call('PUT', path + '/settings', {'values': {'style': 'brief'}})
    w.call('POST', path + '/close')
    assert w.call('GET', path + '/settings')['effective']['style'] == 'brief'
    other = w.new()
    w.settled(other, w.send(other, 'no anchor'))
    w.call('POST', other + '/actions/fork', {'data': {'beforeTaskId': tid}}, status=409)
    fork = w.call('POST', path + '/actions/fork', {'data': {'beforeTaskId': tid}})['result']
    assert w.agent.fork_arguments == [{'beforeAnchor': 'INTERNAL_NATIVE_TURN'}] and fork['hasNativeSession']
    assert w.agent.opens[-1][4]['style'] == 'brief'


@pytest.mark.parametrize('snippet', [
    'Authorization: Bearer SYNTHETIC_AUTH_123',
    r'password = "before \" SYNTHETIC_AUTH_123"',
    'Cookie: first=ok; second=SYNTHETIC_AUTH_123',
    'https://user:SYNTHETIC_AUTH_123@example.invalid/verify?x=SYNTHETIC_AUTH_123',
])
def test_recognized_credentials_are_redacted_at_each_possible_frame_cut(snippet):
    original = f'begin {snippet}\nend'
    expected = TextFilter().feed(original, final=True)
    assert 'SYNTHETIC_AUTH_123' not in expected and expected.startswith('begin ') and expected.endswith('\nend')
    for index in range(len(original) + 1):
        stream = TextFilter()
        first = stream.feed(original[:index])
        actual = first + stream.feed(original[index:]) + stream.feed('', final=True)
        assert actual == expected, index


def test_combined_native_permission_defaults_cannot_disable_approval_on_writable_profile(workbench):
    w = workbench
    adapter = SimpleNamespace(id='codex', capabilities={}, fields=[
        dict(id='sandbox', type='select', default='read-only', options=['read-only', 'workspace-write']),
        dict(id='approvalPolicy', type='select', default='on-request', options=['on-request', 'never']),
    ])
    w.runtime.registry.adapters['codex'] = adapter
    w.call('PUT', '/settings/codex?scope=global', {'values': {'sandbox': 'workspace-write'}})
    w.call('PUT', '/settings/codex?scope=project', {'values': {'approvalPolicy': 'never'}}, status=422)
    result = w.call('PUT', '/settings/codex?scope=project', {'values': {'sandbox': 'read-only', 'approvalPolicy': 'never'}})
    assert result['effective'] == {'sandbox': 'read-only', 'approvalPolicy': 'never'}
