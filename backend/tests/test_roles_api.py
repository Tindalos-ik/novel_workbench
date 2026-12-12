import json
from datetime import datetime, timezone
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from app.main import create_app
from conftest import Book, okay
from workflow_fixtures import definition, node

BASE = '/api/v1/agents/roles'
HEADERS = {'X-Workbench-Agent': '1'}


def call(client, method, path='', payload=None, *, status=200, headers=None):
    return okay(client.request(method, BASE + path, json=payload, headers={**HEADERS, **(headers or {})}), status)


def create(client, **fields):
    return call(client, 'POST', payload={'name': '主笔', **fields}, status=201)


def test_role_lifecycle_is_global_and_survives_app_restart(tmp_path, workbench_root):
    state = tmp_path / 'state'
    with TestClient(create_app(state), base_url='http://127.0.0.1') as client:
        first, second = Book(client, tmp_path / '甲'), Book(client, tmp_path / '乙')
        role = create(client, name='剧情策划', tags=['长篇', '长篇'], category='策划', instructions='先核对大纲。',
                      skills=['one', 'two', 'one'], timeout=42, format='markdown')
        role_url = '/' + role['id']
        clone = call(client, 'POST', role_url + '/copy', {'name': '新策划'}, status=201)
        updated = call(client, 'PATCH', role_url, {'name': '新名字', 'enabled': False, 'timeout': None})
        assert updated['id'] == role['id'] and updated['createdAt'] == role['createdAt']
        assert updated['tags'] == ['长篇'] and updated['skills'] == ['one', 'two']
        assert clone['id'] != role['id'] and clone['enabled'] and clone['timeout'] == 42
        assert clone['instructions'] == role['instructions']
        assert call(client, 'GET', '?q=新名&category=策划&tag=长篇&enabled=false', headers=second.headers) == [updated]
        assert call(client, 'GET', role_url, headers=first.headers) == updated
        result = call(client, 'POST', '/preview', {'roleId': role['id']})
        assert any('禁用' in issue for issue in result['errors'])
        assert client.get(BASE).status_code == 403
    with TestClient(create_app(state), base_url='http://127.0.0.1') as client:
        assert call(client, 'GET', role_url)['name'] == '新名字'
        assert call(client, 'GET', '/' + clone['id'])['name'] == '新策划'
        assert call(client, 'PATCH', role_url, {'enabled': True})['enabled']


@pytest.mark.parametrize('field,value', [
    ('projectId', '77' * 16), ('scope', 'project'), ('schemaVersion', True), ('schemaVersion', 2),
    ('timeout', 0), ('timeout', '60'), ('enabled', 'false'), ('format', 'yaml'), ('skills', ['../outside']),
    ('resourceRules', [{'selector': 'selected', 'reference': {'collection': 'chapters', 'id': '22' * 16}}]),
    ('resourceRules', [{'selector': 'previous_chapters', 'count': 51}]),
    ('resourceRules', [{'selector': 'chapter', 'kind': 'rules'}]),
    ('resourceRules', [{'selector': 'worldbuilding', 'collection': 'characters'}]),
    ('provider', 'arbitrary'), ('name', ' '), ('instructions', '\x00'),
])
def test_roles_reject_invalid_or_project_bound_definitions(client, field, value):
    call(client, 'POST', payload={'name': '主笔', field: value}, status=422)
    assert call(client, 'GET') == []


def test_templates_are_editable_with_no_machine_specific_dependencies(client):
    templates = call(client, 'GET', '/templates')
    assert {item['id'] for item in templates} == {'writer', 'planner', 'worldbuilder', 'character-designer',
                                                  'reviewer', 'polisher', 'foreshadowing', 'material-curator'}
    assert all(item['draft']['instructions'] and item['suggestedSkills'] for item in templates)
    created = call(client, 'POST', '/templates/planner', {'name': '我的策划'}, status=201)
    assert created['instructions'] and created['provider'] is None and created['config'] == {} and not created['skills']
    assert call(client, 'PATCH', '/' + created['id'], {'instructions': '自定义工作规范。'})['instructions'] == '自定义工作规范。'
    assert next(i for i in call(client, 'GET', '/templates') if i['id'] == 'planner')['draft']['instructions'] != '自定义工作规范。'


def test_delete_confirms_workflow_references_across_projects(client, book, tmp_path):
    other = Book(client, tmp_path / '远山')
    role = create(client, name='策划')
    role_url = '/' + role['id']
    graph = definition(node('plan', 'agent', roleId=role['id'], prompt='设计计划'), name='远山计划')
    saved = okay(client.post('/api/workflows', headers=other.headers, json=graph), 201)
    old_impact = call(client, 'GET', role_url + '/impact', headers=book.headers)
    assert old_impact['workflows'] == [dict(id=saved['id'], projectId=other.project['id'], name='远山计划', nodeIds=['plan'])]
    call(client, 'DELETE', role_url, status=409)
    assert call(client, 'GET', role_url)['id'] == role['id']
    call(client, 'DELETE', role_url + '?confirm=true', status=204)
    kept = okay(client.get('/api/workflows/' + saved['id'], headers=other.headers))
    assert kept['nodes'][1]['config']['roleId'] == role['id']
    call(client, 'GET', role_url, status=404)


def test_safe_import_checks_version_conflict_permissions_and_content(client, monkeypatch):
    service = client.app.state.agents.roles
    monkeypatch.setattr(service.registry, 'describe', lambda _provider: {'available': False})
    role = create(client, instructions='检查设定。', provider='codex', config={'sandbox': 'read-only'}, skills=['missing'])
    role_url = '/' + role['id']
    exported = call(client, 'GET', role_url + '/export')
    assert exported == role
    preview = call(client, 'POST', '/import', {'role': exported, 'preview': True})
    assert preview['conflict'] and not preview['errors']
    assert any('missing' in warning for warning in preview['warnings'])
    assert any('不可用' in warning for warning in preview['warnings'])
    assert call(client, 'GET', role_url)['enabled']
    call(client, 'POST', '/import', {'role': exported}, status=409)
    new = call(client, 'POST', '/import', {'role': exported, 'conflict': 'new'})['role']
    assert not new['enabled'] and new['id'] != role['id'] and new['config'] == role['config']
    result = call(client, 'POST', '/import', {'role': {**exported, 'instructions': '更新文本'}, 'conflict': 'replace'})
    assert result['role']['id'] == role['id'] and not result['role']['enabled']
    assert call(client, 'GET', role_url)['instructions'] == '更新文本'

    injected = 'fake_sensitive_authentication_value'
    dangerous = {**role, 'id': uuid4().hex, 'instructions': f'api_key={injected}',
                 'config': {'sandbox': 'danger-full-access', 'apiKey': injected}}
    res = client.post(BASE + '/import', headers=HEADERS, json={'role': dangerous, 'preview': True})
    assert injected not in res.text
    assert len(okay(res)['errors']) == 2
    call(client, 'POST', '/import', {'role': dangerous}, status=422)
    call(client, 'GET', '/' + dangerous['id'], status=404)
    for version in (2, True, None):
        call(client, 'POST', '/import', {'role': {**role, 'schemaVersion': version}}, status=422)
    no_version = {key: value for key, value in role.items() if key != 'schemaVersion'}
    call(client, 'POST', '/import', {'role': no_version}, status=422)
    response = client.post(BASE + '/import', headers={**HEADERS, 'Content-Type': 'application/json'},
                           content=json.dumps({'data': 'x' * (512 * 1024)}))
    assert response.status_code == 413
    duplicate = '{"role":' + json.dumps(role) + ',"preview":false,"preview":true}'
    response = client.post(BASE + '/import', headers={**HEADERS, 'Content-Type': 'application/json'}, content=duplicate)
    assert '重复 JSON 字段' in okay(response, 422)['detail']


def test_export_redacts_credentials_without_truncating_long_instructions(client):
    text = '文' * 30_000 + '\napi_key=fake_authentication_value\n结尾保留。'
    role = create(client, instructions=text, skills=['sk-this-is-a-synthetic-secret', 'local-skill'],
                  resourceRules=[{'selector': 'worldbuilding', 'kind': 'secret=synthetic-value'}])
    exported = call(client, 'GET', '/' + role['id'] + '/export')
    assert exported['skills'] == ['local-skill'] and exported['resourceRules'] == []
    assert 'fake_authentication_value' not in exported['instructions']
    assert exported['instructions'].startswith('文' * 30_000)
    assert exported['instructions'].endswith('结尾保留。')
    assert datetime.fromisoformat(exported['createdAt']).tzinfo == timezone.utc
    assert call(client, 'GET', '/' + role['id'])['instructions'] == text
