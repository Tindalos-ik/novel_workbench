import pytest
from fastapi.testclient import TestClient

from conftest import Book
from workflow_fixtures import WorkflowAPI, definition, input_field, node, ref, scripted_app


@pytest.fixture
def workbench(tmp_path, workbench_root):
    app, provider = scripted_app(tmp_path / 'state')
    with TestClient(app, base_url='http://127.0.0.1') as client:
        book = Book(client, tmp_path / 'novel')
        yield WorkflowAPI(client, book.project['id']), book, provider, tmp_path


def role(api, name, **fields):
    return api.agent('POST', '/roles', {'name': name, 'provider': 'omp', 'instructions': f'角色约束：{name}', **fields},
                     status=201)


def step(key, role_, **config):
    return node(key, 'agent', roleId=role_['id'], **config)


def approval(api, run, node_id, decision='approve', **payload):
    attempt = run['nodes'][node_id]['attempts'][-1]
    result = api.control(run['id'], 'review', node_id=node_id, attempt_id=attempt['id'], decision=decision, **payload)
    assert result.status_code == 200, result.text


def test_roles_freeze_at_launch_with_upstream_resources_and_historical_impact(workbench):
    api, book, provider, _ = workbench
    volume = book.create('volumes', 'volume', '潮汐卷')
    chapter = book.create('chapters', 'chapter', '城外钟声', parent_id=volume['id'], body='城外传来第三次潮铃。')
    chapter_ref = ref('chapters', chapter)
    plot = role(api, '剧情策划', format='json', timeout=60)
    writer = role(api, '小说主笔', config={'model': 'writer-default', 'effort': 'low'},
                  resourceRules=[{'selector': 'chapter', 'required': True}])
    reviewer = role(api, '一致性审稿', format='text')
    body = definition(
        step('plan', plot, prompt='规划：{{inputs.note}}', schema={'body': 'string', 'meta': 'object'}),
        node('approve', 'review'),
        step('writer', writer, prompt='写下获批方案：{{nodes.approve.output.body}}',
             references='{{inputs.target}}',
             roleOverrides={'config': {'model': 'writer-turn', 'effort': 'high'},
                            'chapter': '{{nodes.start.output.resources.selection.resources.0}}',
                            'resourceRefs': '{{nodes.start.output.resources.selection.resources}}', 'timeout': 60}),
        step('reviewer', reviewer, prompt='审阅：{{nodes.writer.output}}'),
        node('save', 'output', name='审稿产物'),
        inputs=[input_field('note'), input_field('target', 'chapter')],
    )
    body['nodes'][0]['config']['resources'] = [
        {'id': 'selection', 'name': '目标章节', 'selector': 'selected', 'reference': '{{inputs.target}}'},
    ]
    graph = api.create(body)
    run_id = api.start(graph, note='写潮铃', target=chapter_ref)
    waiting = api.wait(run_id, 'waiting_review')
    assert waiting['roleSnapshots']['writer']['resources'] == []
    assert waiting['roleSnapshots']['writer']['resourcesDeferred'] is True
    frozen = waiting['roleSnapshots']['writer']
    assert frozen['effective'] == {'model': 'writer-turn', 'effort': 'high'}

    api.agent('PATCH', f'/roles/{writer["id"]}', {'name': '主笔新版', 'instructions': '新版本约束'})
    updated_id = api.start(graph, note='写下一章', target=chapter_ref)
    updated = api.wait(updated_id, 'waiting_review')
    assert updated['roleSnapshots']['writer']['role']['instructions'] == '新版本约束'
    assert api.control(updated_id, 'cancel').status_code == 200

    reviewer_path = f'/roles/{reviewer["id"]}'
    api.agent('PATCH', reviewer_path, {'enabled': False})
    disabled = api.request('POST', f"/{graph['id']}/runs", {'inputs': {'note': '失败', 'target': chapter_ref}})
    assert disabled.status_code == 422 and '禁用' in disabled.json()['detail']
    impact = api.agent('GET', reviewer_path + '/impact')
    assert [entry['nodeIds'] for entry in impact['workflows']] == [['reviewer']]
    assert {entry['id'] for entry in impact['executions']} == {run_id, updated_id}
    assert [entry['id'] for entry in impact['activeExecutions']] == [run_id]
    api.agent('DELETE', reviewer_path, status=409)
    api.agent('DELETE', reviewer_path + '?confirm=true', status=204)
    missing = api.request('POST', f"/{graph['id']}/runs", {'inputs': {'note': '失败', 'target': chapter_ref}})
    assert missing.status_code == 422 and '角色' in missing.json()['detail']

    approval(api, waiting, 'approve')
    done = api.wait(run_id, 'completed')
    assert done['roleSnapshots']['writer'] == frozen
    plan, draft, review = (done['nodes'][key]['attempts'][-1] for key in ('plan', 'writer', 'reviewer'))
    assert plan['output']['body'] == '模型起草的人物正文。'
    assert draft['roleSnapshot']['role']['name'] == '小说主笔'
    assert draft['roleSnapshot']['resources'] == [chapter_ref]
    assert draft['roleSnapshot']['overrides']['chapter'] == chapter_ref
    assert draft['roleSnapshot']['timeout'] == 60
    assert review['roleSnapshot']['role']['name'] == '一致性审稿'
    assert review['roleSnapshot']['format'] == 'text'
    assert len({item['session_id'] for item in (plan, draft, review)}) == 3
    assert '角色约束：剧情策划' in provider.turns[0]['text']
    assert '小说主笔' in provider.turns[-2]['text'] and '新版本约束' not in provider.turns[-2]['text']
    assert chapter['body'] in provider.turns[-2]['text']
    assert '一致性审稿' in provider.turns[-1]['text']
    [artifact] = api.call('GET', f'/artifacts?execution_id={run_id}')
    assert artifact['content'] == review['output'] and artifact['status'] == 'draft'
    assert book.get('chapters', chapter)['body'] == chapter['body']


@pytest.mark.parametrize('second_mode', ['other-role', 'manual', 'different-config'])
def test_shared_role_conflicts_reject_run_before_dispatch(workbench, second_mode):
    api, _, provider, _ = workbench
    shared = {'session': 'shared', 'session_key': 'story'}
    writer = role(api, '主笔')
    second = {
        'other-role': lambda: step('second', role(api, '审稿'), prompt='检查。', **shared),
        'manual': lambda: node('second', 'agent', provider='omp', prompt='检查。', **shared),
        'different-config': lambda: step('second', writer, prompt='检查。', roleOverrides={'config': {'effort': 'high'}}, **shared),
    }[second_mode]()
    graph = api.create(definition(step('first', writer, prompt='写。', **shared), second))
    errors = api.call('POST', '/validate', graph)['errors']
    assert {issue['node_id'] for issue in errors if issue['code'] == 'agent_role_shared'} == {'first', 'second'}
    rejected = api.request('POST', f"/{graph['id']}/runs", {'inputs': {}})
    assert rejected.status_code == 422 and '共享会话组' in rejected.json()['detail']
    assert provider.turns == []


def test_compatible_shared_role_uses_each_turns_resources_and_freezes_fractional_node_timeout(workbench):
    api, book, provider, _ = workbench
    one = book.create('corpus', 'corpus', '第一份', body='第一次引用正文。')
    two = book.create('corpus', 'corpus', '第二份', body='第二次引用正文。')
    writer = role(api, '主笔', timeout=70)
    shared = {'session': 'shared', 'session_key': 'story'}
    first = step('first', writer, prompt='写一。', roleOverrides={'resourceRefs': [ref('corpus', one)]}, **shared)
    second = step('second', writer, prompt='写二。', roleOverrides={'resourceRefs': '{{inputs.next}}'}, **shared)
    first['strategy'] = {'timeout_seconds': 65.5}
    graph = api.create(definition(first, second, inputs=[input_field('next', 'corpus')]))
    done = api.wait(api.start(graph, next=ref('corpus', two)), 'completed')
    a, b = (done['nodes'][key]['attempts'][0] for key in ('first', 'second'))
    assert a['session_id'] == b['session_id']
    assert a['roleSnapshot']['timeout'] == 65.5 and b['roleSnapshot']['timeout'] == 70
    assert [a['roleSnapshot']['resources'], b['roleSnapshot']['resources']] == [[ref('corpus', one)], [ref('corpus', two)]]
    first_turn, second_turn = provider.turns
    assert first_turn['native_id'] == second_turn['native_id']
    assert one['body'] in first_turn['text'] and one['body'] not in second_turn['text']
    assert two['body'] in second_turn['text'] and '角色约束：主笔' not in second_turn['text']


def test_dynamic_foreign_resource_fails_before_the_role_turn(workbench):
    api, _, provider, root = workbench
    other = Book(api.client, root / 'other')
    foreign = other.create('corpus', 'corpus', '其他项目资料', body='不可跨项目。')
    writer = role(api, '主笔')
    graph = api.create(definition(
        step('writer', writer, prompt='写。', roleOverrides={'resourceRefs': [
            {'collection': 'corpus', 'id': '{{inputs.foreign_id}}'},
        ]}),
        inputs=[input_field('foreign_id')],
    ))
    failed = api.wait(api.start(graph, foreign_id=foreign['id']), 'failed')
    assert failed['roleSnapshots']['writer']['role']['id'] == writer['id']
    assert failed['nodes']['writer']['attempts'][0]['error']
    assert provider.turns == []
