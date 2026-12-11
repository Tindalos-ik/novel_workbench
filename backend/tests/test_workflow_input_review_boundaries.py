import asyncio
import json
import sqlite3
from contextlib import closing

import pytest
from fastapi.testclient import TestClient

from app.main import create_app
from app.workflows import engine
from conftest import Book
from workflow_fixtures import WorkflowAPI, definition, node, ref, scripted_app


BASE_URL = 'http://127.0.0.1'
LEGACY_DESCRIPTION = '旧版输入说明'


def _stored_graphs(db, workflow_id, run_id):
    definition_row = db.execute('SELECT data FROM definitions WHERE id=?', (workflow_id,)).fetchone()
    run_row = db.execute('SELECT data FROM runs WHERE id=?', (run_id,)).fetchone()
    return json.loads(definition_row[0]), json.loads(run_row[0])


def test_legacy_input_description_and_review_timeout_survive_restart(tmp_path, monkeypatch):
    state = tmp_path / 'state'
    execute = engine.execute

    async def slow_review(spec, context, services):
        if spec.type == 'review':
            # Force setup to yield longer than the timeout persisted by the old editor.
            await asyncio.sleep(0.04)
        return await execute(spec, context, services)

    monkeypatch.setattr(engine, 'execute', slow_review)
    review = node('author', 'review', content='{{inputs.requirements}}')
    review['strategy'] = {'timeout_seconds': 0.001}
    graph = definition(review, inputs=[{'id': 'requirements', 'type': 'long_text',
                                        'default': '## 作者预填提示词', 'description': LEGACY_DESCRIPTION}])
    with TestClient(create_app(state), base_url=BASE_URL) as client:
        book = Book(client, tmp_path / 'novel')
        project_id = book.project['id']
        api = WorkflowAPI(client, project_id)
        saved = api.create(graph)
        assert 'description' not in saved['inputs'][0]
        run_id = api.start(saved)
        pending = api.wait(run_id, 'waiting_review')
        assert pending['nodes']['author']['review']['content'] == '## 作者预填提示词'
        assert 'description' not in pending['snapshot']['inputs'][0]

    # Seed pre-upgrade records directly: the current API never stores the deleted field.
    with closing(sqlite3.connect(state / 'workflows.sqlite3')) as db, db:
        stored_definition, stored_run = _stored_graphs(db, saved['id'], run_id)
        assert 'description' not in stored_definition['inputs'][0]
        assert 'description' not in stored_run['snapshot']['inputs'][0]
        stored_definition['inputs'][0]['description'] = LEGACY_DESCRIPTION
        stored_run['snapshot']['inputs'][0]['description'] = LEGACY_DESCRIPTION
        db.execute('UPDATE definitions SET data=? WHERE id=?', (json.dumps(stored_definition), saved['id']))
        db.execute('UPDATE runs SET data=? WHERE id=?', (json.dumps(stored_run), run_id))

    with TestClient(create_app(state), base_url=BASE_URL) as client:
        api = WorkflowAPI(client, project_id)
        [loaded] = api.call('GET')
        assert 'description' not in loaded['inputs'][0]
        assert loaded['inputs'][0]['default'] == '## 作者预填提示词'
        restored = api.wait(run_id, 'waiting_review')
        assert restored['nodes']['author'] == pending['nodes']['author']
        attempt_id = restored['nodes']['author']['attempts'][0]['id']
        accepted = api.control(run_id, 'review', node_id='author', attempt_id=attempt_id,
                               decision='edit', content='作者恢复后改稿')
        assert accepted.status_code == 200, accepted.text
        assert api.wait(run_id, 'completed')['result']['output'] == '作者恢复后改稿'
        new_run = api.wait(api.start(loaded), 'waiting_review')
        assert 'description' not in new_run['snapshot']['inputs'][0]
        assert new_run['nodes']['author']['review']['content'] == '## 作者预填提示词'


def test_omitted_and_cleared_optional_inputs_keep_their_json_types(book):
    reference = ref('characters', book.create('characters', 'character'))
    api = WorkflowAPI(book.client, book.project['id'])
    fields = [
        {'id': 'prompt', 'type': 'long_text', 'default': '原提示词'},
        {'id': 'number', 'type': 'number', 'default': 0},
        {'id': 'flag', 'type': 'boolean', 'default': False},
        {'id': 'choice', 'type': 'select', 'default': 'A', 'options': ['A', 'B']},
        {'id': 'choices', 'type': 'multiselect', 'default': ['A'], 'options': ['A', 'B']},
        {'id': 'person', 'type': 'character', 'default': reference},
        {'id': 'people', 'type': 'resource', 'multiple': True, 'default': [reference]},
    ]
    expected_defaults = {field['id']: field['default'] for field in fields}
    saved = api.create(definition(inputs=[{**field, 'required': False} for field in fields]))

    defaults = api.wait(api.start(saved), 'completed')['inputs']
    assert defaults == expected_defaults
    assert type(defaults['number']) is int and defaults['flag'] is False

    cleared = api.start(saved, prompt='', number=None, flag='', choice='', choices=[], person=None, people=None)
    normalized = api.wait(cleared, 'completed')['inputs']
    assert normalized == {'prompt': '', 'number': None, 'flag': None, 'choice': None,
                          'choices': [], 'person': None, 'people': []}

    explicit = api.start(saved, prompt=None, number=0, flag=False)
    values = api.wait(explicit, 'completed')['inputs']
    assert values == {**expected_defaults, 'prompt': None}
    assert type(values['number']) is int and values['flag'] is False


@pytest.mark.parametrize(('kind', 'default', 'options', 'cleared'), [
    ('long_text', '预填', [], '   '),
    ('number', 0, [], None),
    ('boolean', False, [], ''),
    ('select', 'A', ['A', 'B'], ''),
    ('multiselect', ['A'], ['A', 'B'], []),
])
def test_clearing_required_input_does_not_restore_its_default(book, kind, default, options, cleared):
    api = WorkflowAPI(book.client, book.project['id'])
    workflow = api.create(definition(inputs=[{'id': 'must', 'label': '必填项', 'type': kind,
                                              'default': default, 'options': options}]))
    response = api.request('POST', f"/{workflow['id']}/runs", {'inputs': {'must': cleared}})
    assert response.status_code == 422, response.text
    assert '必填项' in response.json()['detail']
    assert api.call('GET', '/runs') == []
    value = api.wait(api.start(workflow), 'completed')['inputs']['must']
    assert value == default and type(value) is type(default)


def test_agent_strategy_timeout_still_stops_a_native_turn(tmp_path):
    app, provider = scripted_app(tmp_path / 'state')
    with TestClient(app, base_url=BASE_URL) as client:
        book = Book(client, tmp_path / 'novel')
        api = WorkflowAPI(client, book.project['id'])
        writer = node('writer', 'agent', provider='omp', prompt='[hold] 等待原生回合')
        writer['strategy'] = {'timeout_seconds': 0.5}
        saved = api.create(definition(writer, node('author', 'review')))
        run = api.wait(api.start(saved), 'failed')
        assert len(provider.turns) == 1
        assert run['nodes']['writer']['error'] == '节点执行超时。'
        assert run['nodes']['author']['attempts'] == []
