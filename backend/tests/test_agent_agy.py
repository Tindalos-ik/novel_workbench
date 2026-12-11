"""ACP tests with a stdio protocol double and an opt-in native connection smoke."""

import asyncio
import json
import os
import socket
import sys
import time
from pathlib import Path
from threading import Thread

import pytest
import uvicorn
from httpx2 import Client

from app.agents.process import ChildProcess
from app.agents.providers import agy
from app.agents.providers._jsonrpc import NativeError, Rejected
from app.agents.registry import candidates, valid_executable
from app.main import create_app
from conftest import Book
from workflow_fixtures import BASE, WorkflowAPI, definition, input_field, node, ref


_DOUBLE = r'''
import json, sys
from pathlib import Path
sid='agy-native-session'; branch='agy-native-branch'; marker=Path(sys.argv[1]); pending=None
workflow_resume=sys.argv[2] if len(sys.argv)>2 else None
prompt_log=Path(sys.argv[3]) if len(sys.argv)>3 else None
restored=False
model,thinking,mode='test-family','high','default'

def out(**frame): print(json.dumps(dict(jsonrpc='2.0',**frame)),flush=True)
def reply(result): out(id=req['id'],result=result)
def prompt_reply(rid, status='end_turn'): out(id=rid,result={'stopReason':status})
def update(update_kind, **extra): out(method='session/update',params={'sessionId':sid,'update':{'sessionUpdate':update_kind,**extra}})
def chunk(text, **extra): update('agent_message_chunk',content={'type':'text','text':text},**extra)
def fields():
    return [dict(id=key,type='select',currentValue=val, options=[{'value':v,'name':v} for v in options])
            for key,val,options in [('model',model,['test-family','test-other']), ('thought_level',thinking,['low','high']),
                                    ('mode',mode,['default','plan','accept-edits','auto'])]]

for line in sys.stdin:
    req=json.loads(line); t=req.get('method'); p=req.get('params',{})
    assert req['jsonrpc']=='2.0'
    if prompt_log is not None and t in ('session/new', 'session/resume', 'session/load'):
        assert Path(p['cwd']) == Path.cwd() and p['mcpServers'] == []
    if t=='initialize':
        assert p['protocolVersion']==1 and p['clientCapabilities']=={}
        caps={'close':{}}
        if workflow_resume is None:
            caps.update(resume={},fork={})
        elif workflow_resume=='resume':
            caps['resume']={}
        reply({'protocolVersion':1,'agentInfo':{'name':'Antigravity ACP Server'},'agentCapabilities':{
            'loadSession':workflow_resume in (None,'load'),'sessionCapabilities':caps,'promptCapabilities':{'image':True}}})
    elif t=='session/new':
        assert p['mcpServers']==[]
        marker.touch(exist_ok=workflow_resume is None)
        reply({'sessionId':sid,'configOptions':fields()})
    elif t in ('session/resume','session/load'):
        assert t==f'session/{workflow_resume or "resume"}'
        assert p['sessionId']==sid and marker.is_file()
        restored=True
        chunk('STALE_HISTORY_DONT_REPLAY')
        reply({'sessionId':sid,'configOptions':fields()})
    elif t=='session/fork': assert p['sessionId']==sid; reply({'sessionId':branch,'configOptions':fields()})
    elif t=='session/close': reply({})
    elif t=='session/set_config_option':
        choice=p['configId']; value=p['value']
        if choice=='model': model=value
        elif choice=='thought_level': thinking=value
        elif choice=='mode': assert value in ('plan','default'); mode=value
        else: raise AssertionError(choice)
        update('config_option_update',configOptions=fields()); reply({'configOptions':fields()})
    elif t=='session/prompt':
        text=p['prompt'][0]['text']
        if workflow_resume is not None:
            if prompt_log is not None:
                with prompt_log.open('a', encoding='utf8') as stream:
                    stream.write(json.dumps(p['prompt']) + '\n')
            else:
                assert '.agents/skills/' not in text
            structured = '仅返回一个 JSON 对象' in text
            if restored:
                assert 'REVIEW_SENTINEL' in text and 'DRAFT_SOURCE_SENTINEL' not in text
                chunk('{"draft":"Revised draft."}' if structured else 'Revised draft.')
            else:
                assert 'DRAFT_SOURCE_SENTINEL' in text and 'REVIEW_SENTINEL' not in text
                chunk('{"draft":"First draft."}' if structured else 'First draft.')
            prompt_reply(req['id']); continue
        if text=='terms':
            for part in ('You do not ', 'have a valid ', 'license of this product. https://accounts.invalid/verify?secret=NOPE (#35', '01)'):
                chunk(part)
            prompt_reply(req['id']); continue
        if text=='stop or steer':
            pending=req['id']; chunk('working'); continue
        if text=='pending approval':
            pending=('approval',req['id'])
            out(id=912,method='session/request_permission',params={'sessionId':sid,'toolCall':{'toolCallId':'blocked'},
                'options':[{'optionId':'allow-specific','kind':'allow_once','name':'Allow once'}]})
            continue
        if text=='explicit correction':
            assert pending is not None
            chunk(' correction'); prompt_reply(req['id']); continue
        if text.startswith('permission probe '):
            tool, options, choice = json.loads(text.removeprefix('permission probe '))
            pending=('probe',req['id'],choice)
            out(id=913,method='session/request_permission',params={'sessionId':sid,'toolCall':tool,'options':options})
            continue
        assert 'selected text' in text and p['prompt'][1]['mimeType']=='image/png' and 'path' not in p['prompt'][1]
        pending=req['id']
        update('usage_update',used=9,size=103)
        update('agent_thought_chunk',content={'type':'text','text':'NOT_PUBLIC'})
        chunk('ordinary ',messageId='one'); chunk('answer ',messageId='one'); chunk('a',messageId='one')
        call=dict(toolCallId='write',kind='edit',status='pending',title='Change chapter',locations=[{'path':'chapter.md','line':0}])
        update('tool_call',**call)
        out(id=911,method='session/request_permission',params={'sessionId':sid,'toolCall':call,'options':[
            {'optionId':'allow-specific', 'kind':'allow_once','name':'Allow once'},
            {'optionId':'deny-specific','kind':'reject_once','name':'Deny'}]})
    elif req.get('id')==911:
        assert req['result']['outcome']=={'outcome':'selected','optionId':'allow-specific'}
        Path('chapter.md').write_text('approved content',encoding='utf8')
        update('tool_call_update',toolCallId='write',status='completed',content=[
            {'type':'diff','path':'chapter.md','oldText':None,'newText':'approved content'},
            {'type':'diff','path':'never.md','oldText':None,'newText':'proposal only'}])
        prompt_reply(pending); pending=None
    elif req.get('id')==912:
        assert req['result']['outcome']=={'outcome':'cancelled'}
        prompt_reply(pending[1],'cancelled'); pending=None
    elif req.get('id')==913:
        assert req['result']['outcome']=={'outcome':'selected','optionId':pending[2]}
        prompt_reply(pending[1]); pending=None
    elif t=='session/cancel':
        assert p['sessionId']==sid and 'id' not in req
        if isinstance(pending,tuple): continue
        prompt_reply(pending,'cancelled'); pending=None
    else: raise AssertionError(t)
'''


def test_agy_native_approval_projection_resume_and_license(tmp_path, monkeypatch):
    root,state = tmp_path/'project',tmp_path/'private'
    root.mkdir(); state.mkdir()
    script=tmp_path/'double.py'; script.write_text(_DOUBLE,encoding='utf8')

    async def launch(exe, argv, *, cwd):
        assert argv == ('acp','--sandbox','--disable-telemetry') and cwd==root
        return await ChildProcess.start(exe,[str(script),str(tmp_path/'native-history')],cwd=cwd)
    monkeypatch.setattr(agy,'launch',launch)

    async def run():
        events=[]
        permissions=asyncio.Queue()
        async def emit(k,v):
            events.append((k,v))
            if k=='approval.request': permissions.put_nowait(v)

        exe=Path(sys.executable)
        driver=await agy.PROVIDER.open(exe,root,state,None,{},emit)
        sid=driver.native_id
        try:
            assert [r['id'] for r in (await driver.action('models',{}))['models']]==['test-family','test-other']
            with pytest.raises(NativeError,match='unsafe_permissions'):
                await driver.action('configure',{'values':{'mode':'accept-edits'}})
            changed=await driver.action('configure',{'values':{'model':'test-other','thinking':'low'}})
            assert changed['modelId']=='test-other' and changed['thinkingLevel']=='low'
            pic={'type':'image','mimeType':'image/png','data':'iVBORw0KGgpmaXh0dXJl'}
            task=asyncio.create_task(driver.send('selected text',[pic]))
            approve=await asyncio.wait_for(permissions.get(),4)
            assert [o['id'] for o in approve['options']]==['allow-specific','deny-specific']
            with pytest.raises(NativeError,match='invalid_input'):
                await driver.approve(approve['requestId'],'allow_once')
            await driver.approve(approve['requestId'],'allow-specific')
            await task
            assert (root/'chapter.md').read_text()=='approved content'
            assert [v for k,v in events if k=='file.change']==[{'path':'chapter.md','operation':'create'}]
            assert ''.join(v['text'] for k,v in events if k=='text.delta')=='ordinary answer a'
            assert [v['text'] for k,v in events if k=='message.end']==['ordinary answer a']
            assert 'NOT_PUBLIC' not in str(events)
            assert [v for k,v in events if k=='context.update']==[{'usedTokens':9,'maxTokens':103,'estimated':True}]
            assert (await driver.action('fork',{}))['nativeId']=='agy-native-branch'
        finally:
            await driver.close()
        assert driver.rpc.child.returncode==0
        events.clear()
        reopened=await agy.PROVIDER.open(exe,root,state,sid,{'thinking':'low'},emit)
        try:
            assert reopened.native_id==sid and (await reopened.action('state',{}))['thinkingLevel']=='low'
            assert not any(k.startswith('message.') for k,_ in events)
            with pytest.raises(Rejected,match='license'):
                await reopened.send('terms',[])
            assert not any(k in ('text.delta','message.end') for k,_ in events)
            assert 'NOPE' not in str(events)
            task=asyncio.create_task(reopened.send('stop or steer',[]))
            async with asyncio.timeout(4):
                while not (await reopened.action('state',{}))['actions']['steer']:
                    await asyncio.sleep(.01)
            assert await reopened.action('steer',{'text':'explicit correction'})=={'submitted':True}
            async with asyncio.timeout(4):
                while not any(k=='text.delta' and 'correction' in v['text'] for k,v in events):
                    await asyncio.sleep(.01)
            await reopened.cancel()
            with pytest.raises(NativeError,match='cancelled'):
                await task
            task=asyncio.create_task(reopened.send('pending approval',[]))
            pending=await asyncio.wait_for(permissions.get(),4)
            await reopened.cancel()
            with pytest.raises(NativeError,match='cancelled'):
                await task
            assert any(k=='approval.resolved' and v.get('requestId')==pending['requestId']
                       and v.get('outcome')=='cancelled' for k,v in events)
            with pytest.raises(NativeError,match='unsupported'):
                await reopened.action('compact',{})
        finally:
            await reopened.close()
        other=tmp_path/'other'; other.mkdir()
        with pytest.raises(NativeError,match='invalid_session'):
            await agy.PROVIDER.open(exe,other,state,sid,{},emit)

    asyncio.run(run())


@pytest.mark.parametrize('case', ['skill-read', 'outside', 'linked', 'hard-linked', 'edit', 'execute',
                                  'other-tool', 'always-only'])
def test_agy_only_auto_approves_native_skill_file_read(tmp_path, monkeypatch, workbench_root, case):
    root,state = tmp_path/'novel',tmp_path/'private'
    root.mkdir(); state.mkdir()
    skill = workbench_root/'.agents/skills/editorial/references'
    skill.mkdir(parents=True)
    target = skill/'flow-outline.md'
    outside = workbench_root/'outside'
    outside.mkdir()
    other = outside/target.name
    target.write_text('outline',encoding='utf8')
    other.write_text('outside',encoding='utf8')
    if case == 'outside':
        target = other
    elif case == 'linked':
        link = skill/'linked'
        if os.name=='nt':
            import _winapi
            _winapi.CreateJunction(str(outside),str(link))
        else:
            link.symlink_to(outside,target_is_directory=True)
        target = link/target.name
    elif case == 'hard-linked':
        target = target.with_name('hardlink.md')
        os.link(other,target)

    script=tmp_path/'double.py'; script.write_text(_DOUBLE,encoding='utf8')
    async def launch(exe, argv, *, cwd):
        return await ChildProcess.start(exe,[str(script),str(tmp_path/'history')],cwd=cwd)
    monkeypatch.setattr(agy,'launch',launch)

    kind = case if case in ('edit','execute') else 'read'
    tool = {'toolCallId':'probe','name':'other' if case=='other-tool' else 'read_file','kind':kind,
            'status':'pending','title':'File ../flow-outline.md','rawInput':{'Path':str(target)},
            'locations':[{'path':target.as_posix()}]}
    options = [
        {'optionId':'remember','kind':'allow_always','name':'Allow always'},
        {'optionId':'deny','kind':'reject_once','name':'Deny'},
    ]
    if case != 'always-only':
        options.append({'optionId':'once','kind':'allow_once','name':'Allow once'})

    async def run():
        approvals=asyncio.Queue()
        async def emit(kind,data):
            if kind=='approval.request':
                approvals.put_nowait(data)

        driver=await agy.PROVIDER.open(Path(sys.executable),root,state,None,{},emit)
        try:
            auto = case=='skill-read'
            prompt = 'permission probe '+json.dumps([tool,options,'once' if auto else 'deny'])
            async with asyncio.timeout(4):
                task=asyncio.create_task(driver.send(prompt,[]))
                try:
                    if not auto:
                        request=await approvals.get()
                        await driver.approve(request['requestId'],'deny')
                    await task
                    assert approvals.empty()
                finally:
                    if not task.done():
                        await driver.cancel()
                        await asyncio.gather(task,return_exceptions=True)
        finally:
            await driver.close()
        assert driver.rpc.child.returncode==0

    asyncio.run(run())


@pytest.mark.parametrize('resume', ['resume', 'load', 'none'])
def test_default_agy_runs_copied_template_and_respects_negotiated_draft_resume(client, book, tmp_path, monkeypatch, resume):
    script = tmp_path / 'agy-acp.py'
    script.write_text(_DOUBLE, encoding='utf8')
    exe = Path(sys.executable).resolve()

    async def launch(executable, argv, *, cwd):
        assert executable == exe and argv == ('acp', '--sandbox', '--disable-telemetry')
        return await ChildProcess.start(exe, ['-X', 'utf8', str(script), str(tmp_path / 'native-history'), resume], cwd=cwd)

    monkeypatch.setattr(agy, 'launch', launch)
    api = WorkflowAPI(client, book.project['id'])
    api.agent('PUT', '/providers/agy/executable', {'path': str(exe)})
    for template in api.call('GET', '/templates'):
        assert api.call('POST', '/validate', template) == {'valid': True, 'errors': []}, template['id']
    preset = next(item for item in api.call('GET', '/templates') if item['id'] == 'prose-polishing')
    graph = api.create(preset)
    unused = book.root / '.agents' / 'skills' / 'unused' / 'SKILL.md'
    unused.parent.mkdir(parents=True)
    unused.write_text('UNSELECTED_SKILL', encoding='utf8')
    volume = book.create('volumes', 'volume')
    chapter = book.create('chapters', 'chapter', parent_id=volume['id'], body='正式正文。\n')
    run_id = api.start(graph, chapter=ref('chapters', chapter), requirements='DRAFT_SOURCE_SENTINEL')
    waiting = api.wait(run_id, 'waiting_review')
    first = waiting['nodes']['polish']['attempts'][-1]
    assert first['output'] == 'First draft.' and first['metadata']['provider'] == 'agy'
    sid = first['session_id']
    api.agent('PUT', '/preferences?scope=project', {'defaultProvider': 'omp'})
    assert api.call('GET', f"/{graph['id']}") == graph
    response = api.control(run_id, 'review', decision='revise', feedback='REVIEW_SENTINEL')
    assert response.status_code == 200, response.text

    if resume == 'none':
        failed = api.wait(run_id, 'failed')
        assert '不支持该操作' in failed['nodes']['polish']['attempts'][-1]['error']
        assert [session['id'] for session in api.agent('GET', '/sessions')] == [sid]
        assert api.call('GET', f'/artifacts?execution_id={run_id}') == []
        return

    revised = api.wait(run_id, 'waiting_review')
    second = revised['nodes']['polish']['attempts'][-1]
    assert second['output'] == 'Revised draft.' and second['session_id'] == sid
    assert second['metadata']['native_session_id'] == first['metadata']['native_session_id']
    assert revised['snapshot'] == waiting['snapshot']
    session = api.agent('GET', f'/sessions/{sid}')
    assert session['provider'] == 'agy' and not session['connected'] and session['hasNativeSession']
    response = api.control(run_id, 'review', decision='approve')
    assert response.status_code == 200, response.text
    api.wait(run_id, 'completed')
    [artifact] = api.call('GET', f'/artifacts?execution_id={run_id}')
    assert artifact['content'] == 'Revised draft.'
    assert book.get('chapters', chapter) == chapter


@pytest.fixture
def skill_http_book(tmp_path, workbench_root):
    app = create_app(tmp_path / 'state')
    with socket.socket() as listener:
        listener.bind(('127.0.0.1', 0))
        port = listener.getsockname()[1]
        server = uvicorn.Server(uvicorn.Config(app, log_level='error', timeout_graceful_shutdown=3))
        thread = Thread(target=server.run, kwargs={'sockets': [listener]}, daemon=True)
        thread.start()
        try:
            deadline = time.monotonic() + 5
            while not server.started and thread.is_alive() and time.monotonic() < deadline:
                time.sleep(0.01)
            assert server.started
            with Client(base_url=f'http://127.0.0.1:{port}', timeout=5, trust_env=False) as client:
                yield Book(client, tmp_path / 'novel')
        finally:
            server.should_exit = True
            thread.join(timeout=6)
            assert not thread.is_alive()


def test_agy_sends_workbench_skill_in_first_turn_revision_and_retry(skill_http_book, workbench_root, tmp_path, monkeypatch):
    book = skill_http_book
    script = tmp_path / 'agy-acp.py'
    script.write_text(_DOUBLE, encoding='utf8')
    exe = Path(sys.executable).resolve()
    log = tmp_path / 'sent-prompts.jsonl'
    launches = []

    async def launch(executable, argv, *, cwd):
        assert executable == exe and argv == ('acp', '--sandbox', '--disable-telemetry')
        assert cwd == book.root.resolve()
        launches.append(cwd)
        return await ChildProcess.start(exe, ['-X', 'utf8', str(script), str(tmp_path / 'native-history'),
                                             'resume', str(log)], cwd=cwd)

    def sent_prompts():
        prompts = [json.loads(line) for line in log.read_text(encoding='utf8').splitlines()]
        return [blocks[0]['text'] for blocks in prompts]

    monkeypatch.setattr(agy, 'launch', launch)
    selected = workbench_root / '.agents/skills/editorial/SKILL.md'
    skill_intro = '# 工作台校对\r\npassword: SYNTHETIC_SKILL_CREDENTIAL\r\n'
    skill_tail = '\r\n先核对雨量 WORKBENCH_FIRST。'
    initial_body = skill_intro + 'a' * (24_000 - len((skill_intro + skill_tail).encode('utf8'))) + skill_tail
    revision_body = '# 工作台校对\n改为核对水位 WORKBENCH_REVISION。'
    retry_body = '# 工作台校对\n最后核对潮位 WORKBENCH_RETRY。'
    for path, body in (
        (selected, initial_body),
        (workbench_root / '.agents/skills/secret-other/SKILL.md', 'UNSELECTED_WORKBENCH'),
        (book.root / '.agents/skills/editorial/SKILL.md', 'SAME_NAME_NOVEL'),
        (book.root / '.agents/skills/novel-only/SKILL.md', 'NOVEL_ONLY'),
    ):
        path.parent.mkdir(parents=True)
        path.write_bytes(body.encode('utf8'))
    api = WorkflowAPI(book.client, book.project['id'])
    catalog = book.client.get(f'{BASE}/skills', params={'project_id': book.project['id']})
    assert catalog.status_code == 200
    assert catalog.json() == [dict(id=name, name=name) for name in ('editorial', 'secret-other')]
    api.agent('PUT', '/providers/agy/executable', {'path': str(exe)})
    directive = '保留原意，提交完整稿件。'
    upstream = '上游长篇正文。\n' * 4000 + 'SOURCE_TAIL'
    graph = api.create(definition(
        node('writer', 'agent', provider='agy', prompt=directive + '\n\nDRAFT_SOURCE_SENTINEL\n{{nodes.start.output.source}}',
             session='shared', session_key='draft:writer', revision_prompt=directive,
             format='json', schema={'draft': 'string'}),
        node('author', 'review', revision_node='writer'),
        inputs=[input_field('source', 'long_text')],
    ))
    route = f"/{graph['id']}"
    assert 'skill' not in api.call('GET', route)['nodes'][1]['config']
    graph['nodes'][1]['config']['skill'] = 'editorial'
    api.call('PUT', route, graph)
    reopened = api.call('GET', route)
    assert reopened['nodes'][1]['config']['skill'] == 'editorial'
    assert api.call('POST', '/validate', reopened) == {'valid': True, 'errors': []}

    run_id = api.start(reopened, source=upstream)
    run = api.wait(run_id, 'waiting_review')
    first = run['nodes']['writer']['attempts'][-1]
    assert first['output'] == {'draft': 'First draft.'}
    initial, = sent_prompts()
    assert initial.split('--- SKILL.md 正文 ---\n', 1)[1] == (
        initial_body + '\n--- SKILL.md 正文结束 ---\n\n' + directive + '\n\nDRAFT_SOURCE_SENTINEL\n' + upstream
        + '\n\n仅返回一个 JSON 对象，不要附加说明。必须包含以下字段及类型：\n{\n  "draft": "string"\n}'
    )
    preview = first['metadata']['prompt']
    assert '[已脱敏]' in preview and 'SYNTHETIC_SKILL_CREDENTIAL' not in preview
    assert preview.endswith('[提示词预览已截断]') and 'SOURCE_TAIL' not in preview
    assert run['snapshot']['nodes'][1]['config']['skill'] == 'editorial'

    selected.write_bytes(revision_body.encode('utf8'))
    assert api.control(run_id, 'review', decision='revise', feedback='REVIEW_SENTINEL_1').status_code == 200
    second = api.wait(run_id, 'waiting_review')['nodes']['writer']['attempts'][-1]
    assert second['session_id'] == first['session_id'] and second['output'] == {'draft': 'Revised draft.'}

    for count, data, error in (
        (3, b'\xff', 'UTF-8'),
        (4, b'x' * 24_001, '超过 24,000 字节'),
        (5, None, '不存在'),
    ):
        if data is None:
            selected.unlink()
        else:
            selected.write_bytes(data)
        if count == 3:
            response = api.control(run_id, 'review', decision='revise', feedback='REVIEW_SENTINEL_2')
        else:
            response = api.control(run_id, 'retry', node_id='writer')
        assert response.status_code == 200, response.text
        failed = api.wait(run_id, 'failed')['nodes']['writer']['attempts']
        assert len(failed) == count and error in failed[-1]['error']
        assert 'task_id' not in failed[-1] and len(launches) == len(sent_prompts()) == 2

    rejected = api.call('POST', route + '/runs', {'inputs': {}}, status=422)
    assert rejected['errors'][0]['node_id'] == 'writer' and '不存在' in rejected['errors'][0]['message']
    assert api.call('GET', route)['nodes'][1]['config']['skill'] == 'editorial'
    assert api.call('GET', f"/skills?project_id={book.project['id']}") == [dict(id='secret-other', name='secret-other')]
    selected.write_bytes(retry_body.encode('utf8'))
    assert api.control(run_id, 'retry', node_id='writer').status_code == 200
    revised = api.wait(run_id, 'waiting_review')['nodes']['writer']['attempts'][-1]
    assert revised['session_id'] == first['session_id'] and revised['output'] == {'draft': 'Revised draft.'}
    initial, compact, retried = sent_prompts()
    assert directive + '\n\nDRAFT_SOURCE_SENTINEL' in initial and 'REVIEW_SENTINEL' not in initial
    for prompt, note in ((compact, 'REVIEW_SENTINEL_1'), (retried, 'REVIEW_SENTINEL_2')):
        assert '修订本会话上一轮交付的同一稿件' in prompt and directive in prompt
        assert note in prompt and 'DRAFT_SOURCE_SENTINEL' not in prompt and 'First draft.' not in prompt
    for prompt, body in zip((initial, compact, retried), (initial_body, revision_body, retry_body), strict=True):
        assert prompt.count(body) == 1 and prompt.count('WORKBENCH_') == 1
        assert '仅返回一个 JSON 对象' in prompt and '"draft": "string"' in prompt
        assert f'真实文件："{selected.resolve().as_posix()}"' in prompt
        assert '不会自动加载' in prompt and '无需重新读取' in prompt
        assert '真实文件的父目录' in prompt and '如实说明' in prompt
        assert 'UNSELECTED_WORKBENCH' not in prompt and 'SAME_NAME_NOVEL' not in prompt and 'NOVEL_ONLY' not in prompt
        assert str(book.root) not in prompt and book.root.as_posix() not in prompt
    assert api.control(run_id, 'review', decision='approve').status_code == 200
    api.wait(run_id, 'completed')


@pytest.mark.skipif(os.getenv('NOVEL_WORKBENCH_AGY_LIVE')!='1',reason='requires installed Agy native profile')
def test_agy_live_acp_catalog_resume_fork_and_inactive_error(tmp_path):
    override = os.getenv('NOVEL_WORKBENCH_AGY_EXE')
    exe = Path(override) if override else next((p for p in candidates('agy',agy.PROVIDER.commands) if valid_executable(p)),None)
    assert exe is not None and valid_executable(exe)
    exe = exe.resolve()
    root,state = tmp_path/'synthetic-novel',tmp_path/'private-state'
    root.mkdir(); state.mkdir()
    (root/'project.json').write_text('{"title":"Synthetic"}',encoding='utf8')
    events = []

    async def emit(kind,data):
        events.append((kind,data))

    async def run():
        first = await agy.PROVIDER.open(exe,root,state,None,{},emit)
        try:
            sid = first.native_id
            catalog = (await first.action('models',{}))['models']
            assert catalog and sid
            original = await first.action('state',{})
            assert original['mode']=='default'
            print('Agy: ACP v1, native model families',len(catalog), 'default effort', original['thinkingLevel'])
        finally:
            await first.close()
        assert first.rpc.child.returncode == 0
        resumed = await agy.PROVIDER.open(exe,root,state,sid,{},emit)
        try:
            assert resumed.native_id==sid
            branch=(await resumed.action('fork',{}))['nativeId']
            assert branch!=sid
            # Driver fork closes the branch on the native connection. A
            # prompt on that inactive ID must fail before any inference.
            with pytest.raises(Rejected) as err:
                await resumed.rpc.call('session/prompt',{'sessionId':branch,
                    'prompt':[{'type':'text','text':'Inactive validation only.'}]},timeout=8)
            assert err.value.number == -32002
            assert not any(k in ('text.delta','message.end') for k,_ in events)
            print('Agy: same native ID resumed; fork produced new ID; inactive prompt rejected with -32002')
        finally:
            await resumed.close()
        assert resumed.rpc.child.returncode == 0

    asyncio.run(run())


@pytest.mark.parametrize('provider,flag', [('codex','NOVEL_WORKBENCH_CODEX_LIVE'),
                                          ('agy','NOVEL_WORKBENCH_AGY_LIVE')])
def test_product_registered_native_provider(tmp_path,provider,flag,monkeypatch):
    if os.getenv(flag)!='1':
        pytest.skip('requires installed native profile')
    monkeypatch.setenv('NOVEL_WORKBENCH_STATE_DIR',str(tmp_path/'workbench-state'))
    from fastapi.testclient import TestClient
    from app.main import create_app

    with TestClient(create_app(tmp_path/'workbench-state'),base_url='http://127.0.0.1',
                    headers={'X-Workbench-Agent':'1'}) as api:
        def call(method,route,status=200,body=None):
            response=api.request(method,'/api/v1'+route,json=body)
            assert response.status_code==status, (route,response.status_code,response.json())
            return response.json()

        remote=f'/agents/providers/{provider}'
        entry=next(r for r in call('GET','/agents/providers') if r['id']==provider)
        assert entry['adapterAvailable'] and entry['available'] and Path(entry['path']).is_file()
        probe=call('POST',remote+'/probe')
        assert probe['probeStatus']=='ok' and probe['version'], probe
        conn=call('POST',remote+'/connection')
        assert conn['status']=='ready', conn
        root=tmp_path/'synthetic-novel'
        project=call('POST','/projects',201,{'path':str(root),'title':'Synthetic'})
        api.headers['X-Project-Id']=project['id']
        catalog=call('GET',remote+'/models')['models']
        assert catalog and all(row['id'] and row['label'] and row.get('provider',provider)==provider
                               for row in catalog)
        print(f'API {provider}: version {probe["version"]}; adapter/probe/connection ready; {len(catalog)} models')
        row=call('POST','/agents/sessions',201,{'provider':provider})
        assert os.path.samefile(row['cwd'],root)
        path='/agents/sessions/'+row['id']
        if provider=='codex':
            call('POST',path+'/resume',409)
            print('API codex: Workbench rejects resume before native history exists; no generation')
            return

        # At most one native prompt, unmodified account and model; protocol
        # errors and model availability are not retried or treated as success.
        accepted=call('POST',path+'/messages',202,{'text':'Reply with SYNTHETIC_SMOKE only. Do not use tools.'})
        deadline=time.monotonic()+12
        while time.monotonic()<deadline:
            history=call('GET',path+'/history?latest=true')['events']
            done=next((e for e in history if e['kind']=='task.finished'),None)
            if done:
                break
            time.sleep(.05)
        else:
            pytest.fail('Agy did not reach a terminal task state before the smoke deadline')
        assert done['taskId']==accepted['id']
        end=done['data']
        if end['status']=='failed':
            assert end['error'] in ('当前账号没有原生 Agent 许可。','原生 Agent 需要登录。',
                                    '已达到原生 Agent 的额度限制。'), end
            assert not any(e['kind']=='text.delta' for e in history), 'Account diagnostic leaked as assistant text'
            assert '#3501' not in str(history)
            print('API agy: one real prompt ended failed:',end['error'])
        else:
            assert end['status']=='completed' and any(e['kind']=='text.delta' for e in history), end
            print('API agy: one real default-model prompt completed with public deltas')
        closed=call('POST',path+'/close')
        assert not closed['connected']
        if end['status']=='completed' or end['error']=='当前账号没有原生 Agent 许可。':
            assert closed['hasNativeSession']
        if closed['hasNativeSession']:
            resumed=call('POST',path+'/resume')
            assert resumed['connected'] and resumed['hasNativeSession']
            after=call('GET',path+'/history?latest=true')['events']
            assert sum(e['kind']=='task.finished' for e in after)==1
            call('POST',path+'/close')
            print('API agy: disconnected and reopened native session without replay or retry')
