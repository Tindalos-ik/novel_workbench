import asyncio
import sqlite3
import sys
from contextlib import closing
from pathlib import Path
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from app.agents.store import Store, session
from app.errors import WorkbenchError
from app.main import create_app
from test_agent_runtime import Adapter, Driver, Workbench


class RoleDriver(Driver):
    async def send(self, text, attachments):
        if 'WAIT_FOR_ROLE_TURN' in text:
            self.agent.sent.append((text, attachments))
            await self.gate.wait()
            return
        await super().send(text, attachments)


class RoleAdapter(Adapter):
    def __init__(self, native):
        super().__init__()
        self.id, self.fields, self.capabilities = native.id, native.fields, native.capabilities

    async def open(self, executable, cwd, state_dir, native_id, config, emit):
        self.opens.append((executable, cwd, state_dir, native_id, dict(config)))
        driver = RoleDriver(self, native_id, cwd, config, emit)
        self.instances.append(driver)
        return driver


@pytest.fixture
def roles(tmp_path, workbench_root):
    app = create_app(tmp_path / 'state')
    with TestClient(app, base_url='http://127.0.0.1') as client:
        w = Workbench(app, client, tmp_path)
        registry = w.runtime.registry
        del registry.adapters['omp']  # Use the real providers' declarations for role resolution.
        w.adapters = {name: RoleAdapter(registry.adapter(name)) for name in ('agy', 'omp', 'codex')}
        registry.adapters.update(w.adapters)
        w.available = set(w.adapters)
        registry.resolve = lambda provider: Path(sys.executable) if provider in w.available else None
        w.skill_root = workbench_root / '.agents' / 'skills'
        yield w


def create_role(w, **fields):
    return w.call('POST', '/roles', {'name': '分析角色', 'provider': 'omp', **fields}, status=201)


def create_session(w, role=None, **fields):
    body = {'roleId': role['id'], **fields} if role is not None else fields
    row = w.call('POST', '/sessions', body, status=201)
    return '/sessions/' + row['id'], row


def corpus(w, project, title, body):
    response = w.client.post('/api/v1/corpus', headers={'X-Project-Id': project},
                             json={'title': title, 'kind': 'corpus', 'body': body})
    assert response.status_code == 201, response.text
    return {'collection': 'corpus', 'id': response.json()['id']}


def write_skill(w, name, text):
    directory = w.skill_root / name
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / 'SKILL.md'
    path.write_text(text, encoding='utf-8')
    return path


def test_frozen_role_session_history_and_project_isolation(roles):
    w = roles
    old_text = 'ROLE_FROZEN_OLD_INSTRUCTIONS'
    role = create_role(w, instructions=old_text, format='json', config={'thinking': 'high'})
    wrong_project_ref = corpus(w, w.other, '另一个项目', 'PRIVATE_OTHER_PROJECT_BODY')
    own_ref = corpus(w, w.book, '当前项目', 'LOCAL_EXCERPT_START' + 'x' * 4100 + 'OMIT_EXCERPT_END')
    role = w.call('PATCH', f'/roles/{role["id"]}',
                  {'resourceRules': [{'selector': 'task_references', 'delivery': 'excerpt'}]})
    w.call('PUT', '/settings/omp?scope=global', {'values': {'maxCost': 3}})
    w.call('PUT', '/settings/omp?scope=project', {'values': {'thinking': 'low'}})
    w.call('POST', '/sessions', {'roleId': role['id'], 'roleOverrides': {'resourceRefs': [wrong_project_ref]}},
           status=422)
    path, row = create_session(w, role, roleOverrides={'config': {'thinking': 'medium'},
                                                       'resourceRefs': [own_ref, own_ref]})
    other = w.call('POST', '/sessions', {'roleId': role['id']}, project=w.other, status=201)
    assert not w.adapters['omp'].opens
    assert row['roleSnapshot']['resources'] == [own_ref]
    assert row['roleSnapshot']['effective']['maxCost'] == 3
    assert row['roleSnapshot']['effective']['thinking'] == 'medium'
    assert other['roleSnapshot']['resources'] == [] and other['id'] != row['id']
    assert w.call('GET', path, project=w.other, status=404)
    w.call('POST', path + '/messages', {'text': 'wrong scope'}, project=w.other, status=404)
    w.call('POST', path + '/messages', {'text': 'wrong resource', 'resourceRefs': [wrong_project_ref]}, status=404)
    w.call('PUT', path + '/settings', {'values': {'thinking': 'off'}}, status=409)
    w.call('POST', path + '/actions/configure', {'data': {'values': {'thinking': 'off'}}}, status=409)
    w.call('PUT', '/settings/omp?scope=global', {'values': {'maxCost': 7}})
    w.call('PATCH', f'/roles/{role["id"]}', {'name': '新版', 'instructions': 'ROLE_EDITED'})

    first = w.send(path, 'TASK_TEXT_ALONE', resourceRefs=[own_ref, own_ref])
    w.settled(path, first)
    adapter = w.adapters['omp']
    prompt = adapter.sent[-1][0]
    assert (prompt.index(old_text) < prompt.index('【当前任务】') < prompt.index('TASK_TEXT_ALONE')
            < prompt.index('LOCAL_EXCERPT_START') < prompt.index('[资料正文已截断]'))
    assert prompt.count('LOCAL_EXCERPT_START') == 1 and 'OMIT_EXCERPT_END' not in prompt
    assert 'ROLE_EDITED' not in prompt and 'PRIVATE_OTHER_PROJECT_BODY' not in prompt
    assert '只输出有效 JSON' in prompt
    assert adapter.opens[-1][-1] == row['roleSnapshot']['effective']
    events = w.history(path)['events']
    user_event = next(e['data'] for e in events if e['kind'] == 'message.user')
    assert user_event['text'] == 'TASK_TEXT_ALONE' and len(user_event['resourceRefs']) == 1
    assert user_event['resourceRefs'][0]['id'] == own_ref['id']
    assert user_event['resourceRefs'][0]['delivery'] == 'excerpt'
    w.call('POST', path + '/actions/fork', status=409)
    assert w.call('POST', path + '/actions/state')['result']['actions']['fork'] is False

    w.call('POST', path + '/close')
    w.call('POST', path + '/resume')
    w.settled(path, w.send(path, 'SECOND_TASK'))
    assert adapter.opens[-1][-1] == row['roleSnapshot']['effective']
    assert adapter.opens[-1][3] == adapter.instances[0].native_id
    assert old_text not in adapter.sent[-1][0]
    other_path = '/sessions/' + other['id']
    tid = w.call('POST', other_path + '/messages', {'text': 'OTHER_TASK'}, project=w.other, status=202)['id']
    w.until(lambda: w.call('GET', other_path + '/tasks/' + tid, project=w.other),
            lambda task: task['status'] == 'completed')
    assert adapter.opens[-1][1] == w.tmp / 'other' and adapter.opens[-1][3] is None
    assert adapter.instances[-1].native_id != adapter.instances[0].native_id
    w.call('DELETE', f'/roles/{role["id"]}', status=204)
    assert w.call('GET', path)['roleSnapshot'] == row['roleSnapshot']
    assert w.call('GET', '/sessions')[0]['roleSnapshot'] == row['roleSnapshot']
    w.call('POST', '/sessions', {'roleId': role['id']}, status=404)


def test_agy_ordered_first_turn_and_version_pin(roles):
    w = roles
    first = write_skill(w, 'first', 'FIRST_SKILL_ORIGINAL')
    write_skill(w, 'second', 'SECOND_SKILL_ORIGINAL')
    write_skill(w, 'disabled', '---\nenabled: false\n---\nDO_NOT_SEND_DISABLED')
    write_skill(w, 'removed', 'DO_NOT_SEND_REMOVED')
    role = create_role(w, provider='agy', instructions='ROLE_GUIDE', skills=['first', 'removed', 'disabled', 'missing'])
    overrides = {'addSkills': ['second', 'first'], 'removeSkills': ['removed']}
    stale_path, _ = create_session(w, role, roleOverrides=overrides)
    first.write_text('FIRST_SKILL_CHANGED', encoding='utf-8')
    w.call('POST', stale_path + '/messages', {'text': 'stale skill task'}, status=409)
    assert not w.adapters['agy'].opens
    assert w.call('GET', stale_path + '/tasks') == []

    path, row = create_session(w, role, roleOverrides=overrides)
    assert [(s['id'], s['status']) for s in row['roleSnapshot']['skills']] == [
        ('first', 'available'), ('disabled', 'disabled'), ('missing', 'missing'), ('second', 'available')]
    assert 'FIRST_SKILL_CHANGED' not in str(row['roleSnapshot'])
    w.settled(path, w.send(path, 'TASK_ONE'))
    adapter = w.adapters['agy']
    prompt = adapter.sent[-1][0]
    assert prompt.index('ROLE_GUIDE') < prompt.index('FIRST_SKILL_CHANGED') < prompt.index('SECOND_SKILL_ORIGINAL')
    assert 'DO_NOT_SEND_DISABLED' not in prompt and 'DO_NOT_SEND_REMOVED' not in prompt
    assert prompt.index('SECOND_SKILL_ORIGINAL') < prompt.index('【当前任务】\nTASK_ONE')
    assert [e['data'] for e in w.history(path)['events'] if e['kind'] == 'role.context'] == [
        {'instructionMode': 'initial-user-message', 'transmittedSkills': ['first', 'second']}]
    first.unlink()
    w.call('POST', path + '/close')
    w.settled(path, w.send(path, 'TASK_TWO'))
    assert adapter.sent[-1][0] == 'TASK_TWO'

    omp_path, omp_row = create_session(w, role, roleOverrides={'provider': 'omp', 'addSkills': ['second']})
    assert any(s['id'] == 'second' and s['status'] == 'incompatible' for s in omp_row['roleSnapshot']['skills'])
    w.settled(omp_path, w.send(omp_path, 'OMP_TASK'))
    assert 'SECOND_SKILL_ORIGINAL' not in w.adapters['omp'].sent[-1][0]
    w.available.remove('agy')
    w.call('POST', '/sessions', {'roleId': role['id']}, status=503)


@pytest.mark.parametrize(('provider', 'requested', 'restricted'), [
    ('codex', {'sandbox': 'workspace-write', 'approvalPolicy': 'on-request'},
     {'sandbox': 'read-only', 'approvalPolicy': 'never'}),
    ('agy', {'mode': 'default'}, {'mode': 'plan'}),
    ('omp', {'approvalMode': 'always-ask-cached'}, {'approvalMode': 'always-ask'}),
])
def test_draft_tests_never_escalate_native_permissions(roles, provider, requested, restricted):
    w = roles
    draft = {'name': '未保存测试', 'provider': provider, 'instructions': 'UNSAVED_DRAFT_ROLE'}
    w.call('POST', '/sessions', {'roleDraft': draft}, status=422)
    w.call('POST', '/sessions', {'roleDraft': draft, 'roleTest': 'true'}, status=422)
    w.call('POST', '/sessions', {'roleDraft': draft, 'roleTest': True, 'roleId': uuid4().hex}, status=422)
    w.call('POST', '/sessions', {'roleOverrides': {'provider': provider}}, status=422)
    w.call('POST', '/sessions', {'roleDraft': {**draft, 'skills': ['../outside']}, 'roleTest': True}, status=422)
    w.call('POST', '/sessions', {'roleDraft': draft, 'roleTest': True,
                                 'roleOverrides': {'config': {'apiKey': 'never-persist'}}}, status=422)
    w.call('POST', '/sessions', {'roleDraft': draft, 'roleTest': True,
                                 'roleOverrides': {'config': {'approvalMode': 'yolo'}}}, status=422)
    path, row = create_session(w, roleDraft=draft, roleTest=True, roleOverrides={'config': requested})
    snap = row['roleSnapshot']
    assert row['roleTest'] and snap['roleTest'] and snap['draft']
    assert all(snap['effective'][key] == value for key, value in restricted.items())
    if provider != 'codex':
        assert any('只读' in warning for warning in snap['warnings'])
    w.settled(path, w.send(path, '测试任务'))
    adapter = w.adapters[provider]
    assert all(adapter.opens[-1][-1][key] == value for key, value in restricted.items())
    assert '不主动修改小说文件' in adapter.sent[-1][0]
    refs = w.client.portal.call(w.runtime.role_references, snap['role']['id'])
    assert refs == {'sessions': [], 'activeSessions': []}
    assert w.call('GET', path)['roleSnapshot'] == snap


def test_role_timeout_and_unsafe_first_turn_replay(roles):
    w = roles
    role = create_role(w, instructions='FIRST_CONTEXT_FOR_TIMEOUT', timeout=1)
    path, row = create_session(w, role)
    tid = w.send(path, 'WAIT_FOR_ROLE_TURN')
    w.until(lambda: w.call('GET', path), lambda data: data['status'] == 'running')
    w.call('POST', path + '/messages', {'text': 'busy cannot overlap'}, status=409)
    refs = w.client.portal.call(w.runtime.role_references, role['id'])
    assert [ref['id'] for ref in refs['activeSessions']] == [row['id']]
    failed = w.settled(path, tid, 'failed')
    assert '时限' in failed['error'] and w.adapters['omp'].instances[0].closed
    assert not any(e['kind'] == 'role.context' for e in w.history(path)['events'])
    w.call('POST', path + '/messages', {'text': 'cannot repeat uncertain first context'}, status=409)
    w.call('POST', path + '/resume', status=409)

    stop_path, _ = create_session(w, role, roleOverrides={'timeout': 20})
    stop_tid = w.send(stop_path, 'WAIT_FOR_ROLE_TURN')
    w.until(lambda: w.call('GET', stop_path), lambda data: data['status'] == 'running')
    w.call('DELETE', f'/roles/{role["id"]}', status=409)
    w.call('POST', stop_path + '/stop')
    w.settled(stop_path, stop_tid, 'cancelled')
    assert not any(e['kind'] == 'role.context' for e in w.history(stop_path)['events'])


def test_workflow_role_context_uses_current_node_resources(roles):
    w = roles
    role = create_role(w, instructions='SHARED_FROZEN_ROLE')
    source = corpus(w, w.book, '源资料', 'BODY_ONLY_FOR_NODE_ONE')
    target = corpus(w, w.book, '目标资料', 'BODY_ONLY_FOR_NODE_TWO')
    rt = w.runtime

    async def run():
        root = w.tmp / 'book'
        origin = dict(workflow_id=uuid4().hex, execution_id=uuid4().hex,
                      node_id='one', attempt_id=uuid4().hex)
        frozen = rt.roles.resolve(role['id'], project_id=w.book, defer_resources=True)
        first = {**frozen, 'format': 'text', 'resources': [source]}
        second = {**frozen, 'format': 'json', 'resources': [target]}
        row = rt.store.create_workflow(w.book, 'omp', root, '流程角色', {}, origin, 'shared',
                                       first['effective'], role_snapshot=first)
        sid = row['id']
        with pytest.raises(WorkbenchError, match='根目录'):
            rt.start_workflow(row, w.tmp / 'other', 'OUTSIDE_PROJECT', (), origin, role_snapshot=first)
        with pytest.raises(WorkbenchError, match='不兼容'):
            rt.start_workflow(row, root, 'INCOMPATIBLE', (), origin, role_snapshot={**first, 'provider': 'codex'})
        for snapshot, node in ((first, 'one'), (second, 'two')):
            task = rt.start_workflow(rt.store.by_id(sid), root, f'TASK_{node}', (), {**origin, 'node_id': node},
                                     role_snapshot=snapshot)
            await asyncio.wait_for(rt.slots[sid].runner, 2)
            assert rt.store.get_task(sid, task['id'])['status'] == 'completed'
        assert session(rt.store.by_id(sid))['roleSnapshot']['resources'] == [source]

    w.client.portal.call(run)
    adapter = w.adapters['omp']
    one, two = [item[0] for item in adapter.sent]
    assert 'BODY_ONLY_FOR_NODE_ONE' in one and 'BODY_ONLY_FOR_NODE_TWO' not in one
    assert 'BODY_ONLY_FOR_NODE_TWO' in two and 'BODY_ONLY_FOR_NODE_ONE' not in two
    assert 'SHARED_FROZEN_ROLE' in one and 'SHARED_FROZEN_ROLE' not in two
    assert '只输出有效 JSON' in two and adapter.opens[-1][3] == adapter.instances[0].native_id


def test_agent_sqlite_migrates_existing_history(tmp_path):
    store = Store(tmp_path)
    pid = uuid4().hex
    sid = store.create(pid, 'omp', tmp_path, 'legacy chat', '', {})['id']
    task = store.start(sid, {'text': 'legacy task text', 'resourceRefs': [], 'attachments': []}, False)
    store.finish(sid, task['id'], 'completed', None, False, 'closed')
    store.close()
    # An old database has no role extension; keep the previously written rows and events intact.
    with closing(sqlite3.connect(tmp_path / 'agents.sqlite3')) as db, db:
        db.execute('DROP TABLE session_roles')
    try:
        assert 'roleSnapshot' not in session(store.get(pid, sid))
        assert any(e['kind'] == 'message.user' and e['data']['text'] == 'legacy task text'
                   for e in store.history(sid, 0, None, False, 10)['events'])
        snapshot = {'role': {'id': uuid4().hex}, 'provider': 'omp', 'effective': {}, 'skills': []}
        role = store.create(pid, 'omp', tmp_path, 'new role chat', '', {}, role_snapshot=snapshot)
        store.close()
        assert session(store.get(pid, role['id']))['roleSnapshot'] == snapshot
    finally:
        store.close()
