import os
from functools import partial

import pytest

from app.errors import WorkbenchError
from app.files import version
from app.repository import Repository
from app.resources import Resources
from conftest import Book, okay
from test_roles_api import BASE, HEADERS, call, create
from workflow_fixtures import ref


def live_provider(client, monkeypatch, *, available=True):
    service = client.app.state.agents.roles
    monkeypatch.setattr(service.registry, 'describe', lambda _provider: {'available': available})
    return service


def resolve(client, *args, **kwargs):
    return client.portal.call(partial(client.app.state.agents.roles.resolve, *args, **kwargs))


def test_effective_settings_and_provider_switch(client, book, monkeypatch):
    live_provider(client, monkeypatch)
    config_path = '/api/v1/agents/settings/omp'
    okay(client.put(config_path + '?scope=global', headers=HEADERS,
                    json={'values': {'model': 'provider/global', 'autoCompaction': True}}))
    okay(client.put(config_path + '?scope=project', headers={**HEADERS, **book.headers},
                    json={'values': {'model': 'provider/project'}}))
    role = create(client, provider='omp', config={'model': 'provider/role', 'maxCost': 2}, timeout=30,
                  format='markdown', instructions='工作方式')
    body = {'roleId': role['id'], 'roleOverrides': {'config': {'model': 'provider/task'}, 'timeout': None, 'format': 'json'}}
    result = call(client, 'POST', '/preview', body, headers=book.headers)
    assert result['provider'] == 'omp' and result['instructionMode'] == 'userMessage'
    assert result['effective'] == {'approvalMode': 'always-ask', 'autoCompaction': True,
                                   'model': 'provider/task', 'maxCost': 2}
    assert {key: result['sources'][key] for key in result['effective']} == {
        'approvalMode': 'default', 'autoCompaction': 'global', 'model': 'override', 'maxCost': 'role'}
    assert result['format'] == 'json' and result['timeout'] is None and not result['errors']
    derived = create(client, provider='omp')
    result = call(client, 'POST', '/preview', {'roleId': derived['id']}, headers=book.headers)
    assert result['effective']['model'] == 'provider/project' and result['sources']['model'] == 'project'

    body['roleOverrides'] = {'provider': 'codex', 'config': {'model': 'codex-model'}}
    switched = call(client, 'POST', '/preview', body, headers=book.headers)
    assert switched['effective'] == {'approvalPolicy': 'on-request', 'sandbox': 'read-only', 'summary': 'auto',
                                     'model': 'codex-model'} and not switched['errors']
    assert switched['sources']['provider'] == 'override' and any('不继承 omp' in msg for msg in switched['warnings'])
    assert call(client, 'GET', '/' + role['id'])['config']['model'] == 'provider/role'


def test_unavailable_provider_and_incompatible_explicit_fields(client, monkeypatch):
    live_provider(client, monkeypatch, available=False)
    role = create(client, provider='agy', config={'model': 'previous-model'})
    result = call(client, 'POST', '/preview', {'roleId': role['id']})
    assert result['provider'] == 'agy' and any('不可用' in err for err in result['errors'])
    with pytest.raises(WorkbenchError) as denied:
        resolve(client, role['id'])
    assert denied.value.status == 503

    live_provider(client, monkeypatch)
    names = [dict(id='model', type='select', options=['new-model'])]
    result = resolve(client, role['id'], dynamic=names, preview=True)
    assert 'model' not in result['effective'] and any('model' in err for err in result['errors'])
    with pytest.raises(WorkbenchError) as denied:
        resolve(client, role['id'], dynamic=names)
    assert denied.value.status == 422

    unset = create(client)
    selection = call(client, 'POST', '/preview', {'roleId': unset['id']})
    assert selection['provider'] is None and any('请选择 Provider' in err for err in selection['errors'])
    call(client, 'POST', '/preview', {'roleId': unset['id'], 'roleOverrides': {'provider': None}}, status=422)


@pytest.mark.parametrize('provider,config,expected', [
    ('agy', {'mode': 'default'}, {'mode': 'plan'}),
    ('omp', {'approvalMode': 'always-ask-cached'}, {'approvalMode': 'always-ask'}),
    ('codex', {'sandbox': 'workspace-write'}, {'sandbox': 'read-only', 'approvalPolicy': 'never'}),
])
def test_draft_preview_uses_native_test_restrictions(client, monkeypatch, provider, config, expected):
    live_provider(client, monkeypatch)
    draft = {'name': '未保存', 'provider': provider, 'config': config}
    snap = call(client, 'POST', '/preview', {'roleDraft': draft, 'roleTest': True})
    assert snap['roleTest'] and snap['draft'] and not snap['errors']
    assert {key: snap['effective'][key] for key in expected} == expected
    assert all(snap['sources'][key] == 'test' for key in expected)
    assert any('无法保证只读' in note for note in snap['warnings']) == (provider != 'codex')
    assert call(client, 'GET') == []
    with pytest.raises(WorkbenchError) as denied:
        resolve(client, draft=draft)
    assert '未保存' in denied.value.detail


def test_permission_combinations_cannot_circumvent_native_settings(client, book, monkeypatch):
    live_provider(client, monkeypatch)
    role = create(client, provider='codex', config={'sandbox': 'workspace-write'})
    snapshot = call(client, 'POST', '/preview', {'roleId': role['id'],
                                                'roleOverrides': {'config': {'approvalPolicy': 'never'}}},
                    headers=book.headers)
    assert any('只读' in msg for msg in snapshot['errors'])
    for config in ({'approvalPolicy': 'yolo'}, {'command': 'not-run'}, {'sandbox': 'danger-full-access'}):
        call(client, 'POST', payload={'name': '主笔', 'provider': 'codex', 'config': config}, status=422)
    okay(client.put('/api/v1/agents/settings/codex?scope=project', headers={**HEADERS, **book.headers},
                    json={'values': {'sandbox': 'read-only'}}))
    preview = call(client, 'POST', '/preview', {'roleId': role['id']}, headers=book.headers)
    assert any('不能放宽' in msg for msg in preview['errors'])
    assert preview['effective']['sandbox'] == 'read-only' and preview['sources']['sandbox'] == 'project'


def test_skill_order_status_version_and_existing_only_edit(workbench_root, client, monkeypatch):
    live_provider(client, monkeypatch)
    directory = workbench_root / '.agents' / 'skills'
    paths = {}
    for ident, content in {
        'first': b'\xef\xbb\xbf# First\r\n', 'second': b'# Second\n', 'third': b'---\nenabled: false\n---\n# Third',
        'broken': b'\xff', 'large': b'x' * 24_001,
    }.items():
        paths[ident] = directory / ident / 'SKILL.md'
        paths[ident].parent.mkdir(parents=True)
        paths[ident].write_bytes(content)
    role = create(client, provider='agy', skills=['first', 'second', 'third', 'missing', 'broken', 'large'])
    snapshot = resolve(client, role['id'], overrides={'addSkills': ['first'], 'removeSkills': ['second']},
                       defer_resources=True)
    assert [(s['id'], s['status']) for s in snapshot['skills']] == [
        ('first', 'available'), ('third', 'disabled'), ('missing', 'missing'), ('broken', 'unreadable'),
        ('large', 'unreadable')]
    assert snapshot['skills'][0]['version'] == version(b'# First\r\n')
    assert [s['delivery'] for s in snapshot['skills']] == ['prompt', 'none', 'none', 'none', 'none']
    assert 'First' not in str(snapshot['skills'])
    unsupported = resolve(client, role['id'], overrides={'provider': 'omp'}, defer_resources=True)
    assert unsupported['skills'][0]['status'] == 'incompatible'
    assert not any(s['delivery'] == 'prompt' for s in unsupported['skills'])

    items = {item['id']: item for item in call(client, 'GET', '/skills')}
    assert items['third']['enabled'] is False and items['broken']['readable'] is False
    original = call(client, 'GET', '/skills/first')
    assert original['version'] == version(paths['first'].read_bytes())
    assert original['content'] == '# First\r\n'
    edit = {'content': '# First rev 2\n', 'version': original['version']}
    assert client.put(BASE + '/skills/first', json=edit).status_code == 403
    updated = call(client, 'PUT', '/skills/first', edit)
    assert paths['first'].read_text(encoding='utf-8') == updated['content']
    call(client, 'PUT', '/skills/first', {**edit, 'content': 'stale'}, status=409)
    call(client, 'PUT', '/skills/first', {'version': updated['version'], 'content': '甲' * 8_001}, status=413)
    call(client, 'PUT', '/skills/unknown', edit, status=422)
    assert not (directory / 'unknown').exists()
    assert resolve(client, role['id'], defer_resources=True)['skills'][0]['version'] != snapshot['skills'][0]['version']
    outside = workbench_root.parent / 'outside.md'
    outside.write_text('外部文件', encoding='utf-8')
    paths['first'].unlink()
    os.link(outside, paths['first'])
    call(client, 'GET', '/skills/first', status=422)
    call(client, 'PUT', '/skills/first', {'version': updated['version'], 'content': '拒绝硬链接'}, status=422)
    assert outside.read_text(encoding='utf-8') == '外部文件'
    paths['first'].rename(paths['first'].with_name('REMOVED.md'))
    assert resolve(client, role['id'], defer_resources=True)['skills'][0]['status'] == 'missing'


def test_role_resource_resolution_dedupes_and_freezes_role_not_live_resources(client, book, tmp_path, monkeypatch):
    service = live_provider(client, monkeypatch)
    previous_volume = book.create('volumes', 'volume', '上卷')
    volume = book.create('volumes', 'volume', '下卷')
    prev = book.create('chapters', 'chapter', '上卷末章', parent_id=previous_volume['id'])
    chapter = book.create('chapters', 'chapter', '本章', parent_id=volume['id'])
    character = book.create('characters', 'character', '岑远')
    rules = book.create('worldbuilding', 'category', '自定义规则')
    setting = book.create('worldbuilding', 'worldbuilding', '日落规则', parent_id=rules['id'])
    total = book.create('outlines', 'outline', '总纲', meta={'scope': 'book', 'target_id': None})
    volume_outline = book.create('outlines', 'outline', '分卷大纲', meta={'scope': 'volume', 'target_id': volume['id']})
    role = create(client, provider='agy', instructions='冻结指令', resourceRules=[
        {'selector': 'total_outline', 'required': True}, {'selector': 'volume_outline'},
        {'selector': 'chapter_outline'}, {'selector': 'chapter', 'required': True, 'delivery': 'excerpt'},
        {'selector': 'previous_chapters', 'count': 2}, {'selector': 'worldbuilding', 'kind': '自定义规则'},
        {'selector': 'task_references', 'collection': 'characters', 'required': True}])
    no_context = call(client, 'POST', '/preview', {'roleId': role['id']}, headers=book.headers)
    assert ref('outlines', total) in no_context['resources']
    assert any('请选择当前章节' in msg for msg in no_context['errors'])
    assert any('请选择当前分卷' in msg for msg in no_context['warnings'])

    frozen = resolve(client, role['id'], project_id=book.project['id'], defer_resources=True)
    assert frozen['resourcesDeferred'] and not frozen['resources']
    call(client, 'PATCH', '/' + role['id'], {'instructions': '新配置', 'enabled': False, 'resourceRules': []})
    chapter_ref, person_ref = ref('chapters', chapter), ref('characters', character)
    detail = book.create('outlines', 'outline', '运行时新增细纲', meta={'scope': 'chapter', 'target_id': chapter['id']})
    project = Resources(Repository(book.root))
    resolved = service.resolve_resources(frozen, project, context={'chapter': chapter_ref},
                                         resource_refs=[person_ref, chapter_ref, person_ref])
    assert resolved['role']['instructions'] == '冻结指令' and not resolved['resourcesDeferred']
    assert resolved['resources'] == [ref('outlines', total), ref('outlines', volume_outline), ref('outlines', detail),
                                      chapter_ref, ref('chapters', prev), ref('worldbuilding', setting), person_ref]
    assert {**chapter_ref, 'delivery': 'excerpt', 'title': chapter['title'],
            'version': chapter['version']} in resolved['resourceDetails']
    assert resolved['sources']['resources'] == 'rules+task'
    assert resolved['overrides']['resourceRefs'] == [person_ref, chapter_ref]
    assert frozen['overrides'] == {} and frozen['resourcesDeferred']
    with pytest.raises(WorkbenchError) as denied:
        service.resolve_resources(frozen, project, context={'chapter': chapter_ref, 'resourceRefs': ''})
    assert '上下文格式不正确' in denied.value.detail
    with pytest.raises(WorkbenchError) as denied:
        resolve(client, role['id'])
    assert denied.value.status == 409

    other = Book(client, tmp_path / '另一个小说')
    with pytest.raises(WorkbenchError) as denied:
        service.resolve_resources(frozen, Resources(Repository(other.root)))
    assert denied.value.status == 409 and '所属项目不符' in denied.value.detail
    with pytest.raises(WorkbenchError) as denied:
        service.resolve_resources({**frozen, 'projectId': other.project['id']}, Resources(Repository(other.root)),
                                  context={'chapter': chapter_ref}, resource_refs=[person_ref])
    assert '任务资源' in denied.value.detail and '未找到该资源' in denied.value.detail
