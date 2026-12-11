import json
import sqlite3
from contextlib import closing

from fastapi.testclient import TestClient

from app.main import create_app
from app.workflows.definition import Definition
from app.workflows.store import WorkflowStore
from conftest import Book
from workflow_fixtures import WorkflowAPI, definition, node


def test_legacy_resource_definitions_and_runs_are_read_only(tmp_path):
    state = tmp_path / 'state'
    with TestClient(create_app(state), base_url='http://127.0.0.1') as client:
        book = Book(client, tmp_path / 'novel')
        project_id = book.project['id']
        api = WorkflowAPI(client, project_id)
        current = api.create(definition(node('write', 'prompt', template='新工作流仍可运行。')))

    legacy = Definition.model_validate({
        **definition(node('original', 'resource', selector='total_outline'), name='作者保存的旧工作流'),
        'id': 'a' * 32, 'project_id': project_id,
        'created_at': '2025-01-01T00:00:00Z', 'updated_at': '2025-01-02T00:00:00Z',
    })
    original = legacy.model_dump_json(indent=2)
    store = WorkflowStore(state)
    try:
        with store.db as db:
            db.execute('INSERT INTO definitions VALUES (?,?,?,?)',
                       (project_id, legacy.id, legacy.updated_at.isoformat(), original))
        pending = store.create_run(project_id, legacy, {})
        paused = store.create_run(project_id, legacy, {})
        paused['status'] = 'paused'
        assert store.save_run(paused, 0, 'run.paused', {})
        finished = store.create_run(project_id, legacy, {})
        finished['status'] = 'completed'
        finished['nodes']['original'].update(status='completed', output={'content': '历史正文', 'resources': []})
        finished['result'] = {'output': '历史正文'}
        assert store.save_run(finished, 0, 'run.completed', {})
        snapshots = {row['id']: (row['data'], row['revision'])
                     for row in store.db.execute('SELECT id,data,revision FROM runs')}
        events = {run_id: store.events(run_id, 0) for run_id in snapshots}
    finally:
        store.close()

    with TestClient(create_app(state), base_url='http://127.0.0.1') as client:
        api = WorkflowAPI(client, project_id)
        by_id = {graph['id']: graph for graph in api.call('GET')}
        assert by_id[current['id']] == current
        opened = api.call('GET', f'/{legacy.id}')
        assert opened == by_id[legacy.id]
        [issue] = opened.pop('unsupported_nodes')
        assert opened == json.loads(original)
        assert issue['code'] == 'unsupported_resource_node'
        assert issue['node_id'] == 'original'
        assert '删除' in issue['message'] and '重新创建' in issue['message']
        archived = by_id[legacy.id]
        assert api.call('POST', '/validate', archived) == {'valid': False, 'errors': [issue]}
        for method, path, body in [
            ('POST', '', archived),
            ('PUT', f'/{legacy.id}', archived),
            ('PUT', f'/{current["id"]}', archived),
            ('POST', f'/{legacy.id}/runs', {'inputs': {}}),
        ]:
            assert api.call(method, path, body, status=422) == {'detail': issue['message'], 'errors': [issue]}

        result = api.wait(api.start(current), 'completed')
        assert result['result']['output'] == '新工作流仍可运行。'
        for run, action in [(pending, 'cancel'), (paused, 'resume')]:
            response = api.control(run['id'], action)
            assert response.status_code == 409, response.text
            assert response.json()['detail'] == issue['message']
        listed = {run['id']: run for run in api.call('GET', f'/runs?workflow_id={legacy.id}')}
        assert listed == {run_id: json.loads(data) for run_id, (data, _) in snapshots.items()}
        for run_id in snapshots:
            assert api.run(run_id) == listed[run_id]
            assert api.call('GET', f'/runs/{run_id}/events') == events[run_id]

    with closing(sqlite3.connect(state / 'workflows.sqlite3')) as db:
        assert db.execute('SELECT data,updated_at FROM definitions WHERE id=?', (legacy.id,)).fetchone() == (
            original, legacy.updated_at.isoformat())
        assert db.execute('SELECT count(*) FROM definitions').fetchone() == (2,)
        assert {run_id: (data, revision) for run_id, data, revision in db.execute(
            'SELECT id,data,revision FROM runs WHERE workflow_id=?', (legacy.id,))} == snapshots
