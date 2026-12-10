"""Provider admission is stricter than retry and recovery of existing state."""

import sys
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.agents import DriverError, registry
from app.main import create_app


class _Driver:
    native_id = 'local-fixture-session'

    def __init__(self, emit):
        self.emit = emit

    async def send(self, _text, _attachments):
        await self.emit('text.delta', {'messageId': 'answer', 'text': 'public fixture answer'})

    async def close(self):
        pass

    async def action(self, name, _data):
        assert name == 'state'
        return {}


class _Adapter:
    id = 'codex'
    fields = []
    capabilities = {'resume': True}
    fail_connection = False
    resumed = None

    async def open(self, _exe, cwd, _state, native_id, _config, emit):
        if cwd.name.startswith('agent-check-') and self.fail_connection:
            raise DriverError('auth_required')
        if native_id is not None:
            self.resumed = native_id
        return _Driver(emit)


@pytest.fixture
def workbench(tmp_path, monkeypatch):
    exe = Path(sys.executable).resolve()
    monkeypatch.setattr(registry, 'candidates', lambda provider, _: (exe,) if provider == 'codex' else ())
    app = create_app(tmp_path / 'state')
    with TestClient(app, base_url='http://127.0.0.1', headers={'X-Workbench-Agent': '1'}) as api:
        project = api.post('/api/v1/projects', json={'path': str(tmp_path / 'novel'), 'title': 'Synthetic'})
        assert project.status_code == 201
        api.headers['X-Project-Id'] = project.json()['id']

        def call(method, path, status=200, body=None):
            response = api.request(method, '/api/v1/agents' + path, json=body)
            assert response.status_code == status, (path, response.status_code, response.json())
            return response.json()

        yield app.state.agents.registry, call, exe


def _provider(call):
    return next(row for row in call('GET', '/providers') if row['id'] == 'codex')


def _create(call, status=201):
    return call('POST', '/sessions', status, {'provider': 'codex'})


def test_failed_checks_only_block_new_sessions_until_both_recover(workbench, monkeypatch):
    reg, call, _ = workbench
    adapter = reg.adapters['codex'] = _Adapter()
    result = ('timeout', None)

    async def probe_version(_exe, _cwd):
        return result

    monkeypatch.setattr(registry, 'probe_version', probe_version)
    path = '/providers/codex'
    row = _provider(call)
    assert row['available'] and row['probeStatus'] == 'unchecked' and row['connection'] is None
    session = '/sessions/' + _create(call)['id']
    task = call('POST', session + '/messages', 202, {'text': 'fixture only'})
    deadline = time.monotonic() + 3
    while True:
        status = call('GET', session + '/tasks/' + task['id'])['status']
        if status == 'completed':
            break
        assert status not in ('failed', 'cancelled') and time.monotonic() < deadline, status
        time.sleep(.01)
    assert call('POST', session + '/close')['hasNativeSession']

    timed_out = call('POST', path + '/probe')
    assert not timed_out['available'] and timed_out['probeStatus'] == 'timeout' and timed_out['connection'] is None
    assert call('POST', path + '/connection')['status'] == 'ready'
    assert not _provider(call)['available']  # Ready handshake cannot erase a version failure.
    _create(call, 503)

    adapter.fail_connection = True
    failed = call('POST', path + '/connection')
    assert failed['status'] == 'failed'
    result = ('ok', '1.2.3')
    probe = call('POST', path + '/probe')
    assert probe['probeStatus'] == 'ok' and not probe['available'] and probe['connection'] == failed
    _create(call, 503)
    assert [r['id'] for r in call('GET', '/sessions')] == [session.split('/')[-1]]

    history = call('GET', session + '/history')['events']
    assert any(e['kind'] == 'text.delta' and e['data']['text'] == 'public fixture answer' for e in history)
    assert call('POST', session + '/resume')['connected'] and adapter.resumed == _Driver.native_id
    adapter.fail_connection = False
    assert call('POST', path + '/connection')['status'] == 'ready'
    assert _provider(call)['available']
    _create(call)


def test_installation_failures_are_tied_to_path_and_missing_adapter_stays_unavailable(workbench, monkeypatch, tmp_path):
    reg, call, exe = workbench
    import_module = registry.importlib.import_module

    def missing(name):
        if name == 'app.agents.providers.codex':
            raise ModuleNotFoundError(name=name)
        return import_module(name)

    async def version(_exe, _cwd):
        return 'failed', None

    monkeypatch.setattr(registry.importlib, 'import_module', missing)
    monkeypatch.setattr(registry, 'probe_version', version)
    path = '/providers/codex'
    absent = _provider(call)
    assert absent['adapterStatus'] == 'missing' and absent['path'] and not absent['available']
    _create(call, 503)
    assert call('POST', path + '/connection')['status'] == 'unavailable'

    reg.adapters['codex'] = _Adapter()
    assert call('POST', path + '/probe')['probeStatus'] == 'failed'
    same = call('PUT', path + '/executable', body={'path': str(exe)})
    assert not same['available'] and same['probeStatus'] == 'failed'
    _create(call, 503)

    alternative = tmp_path / 'another-native.exe'
    alternative.write_bytes(b'MZ')
    alternative.chmod(0o700)
    new_path = call('PUT', path + '/executable', body={'path': str(alternative)})
    assert new_path['available'] and new_path['probeStatus'] == 'unchecked' and new_path['connection'] is None
    _create(call)
    old_path = call('PUT', path + '/executable', body={'path': None})
    assert not old_path['available'] and old_path['probeStatus'] == 'failed'
    _create(call, 503)
