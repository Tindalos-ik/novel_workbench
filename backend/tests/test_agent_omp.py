"""OMP wire/process regression tests. The child speaks scripted JSONL, not a model."""

import asyncio
import base64
import json
import os
import sys
from pathlib import Path

import pytest

from app.agents.public import error_detail
from app.agents.process import ChildProcess, ProcessError
from app.agents.providers import omp
from app.agents.providers._omp_wire import CHUNK, LOGICAL, PHYSICAL, FrameDecoder, OmpError, Rpc


SCRIPT = r'''
import json, os, sys
from pathlib import Path

args = sys.argv[1:]
def arg(x): return args[args.index(x) + 1]
root = Path(arg('--session-dir'))
first, branch = '11223344-0800-abcd-4242-112233445566', '11223344-0800-abcd-4242-112233445577'
sid = first
selector = 'test-provider/test-model'
level, compacting, queued = 'low', False, []
active, approval, count = None, 0, 0

def persist():
    dest = root / ('2030-01-01_' + sid + '.jsonl')
    title = json.dumps(dict(type='title', v=1, title=''), separators=(',', ':'))
    dest.write_text(title + '\n' + json.dumps(dict(type='session', id=sid, cwd=os.getcwd())) + '\n', encoding='utf8')

def out(type, **kw): print(json.dumps(dict(type=type, **kw)), flush=True)
def ack(req, data=None, error=None):
    out('response', id=req['id'], command=req['type'], success=error is None, data=data, error=error)
def model(value):
    provider, mid = value.split('/', 1)
    return dict(provider=provider,id=mid,name=mid,input=['text','image'], thinking={'efforts':['low','high']}, headers={'Authorization':'HIDDEN'})

def done(status='completed', **extra):
    global active, count
    out('prompt_result', id=active['id'], agentInvoked=True, status=status, sessionSettled=True, **extra)
    out('session_settled')
    active = None
    count += 2

if '--resume' in args:
    with Path(arg('--resume')).open(encoding='utf8') as f:
        assert json.loads(f.readline())['type'] == 'title'
        sid = json.loads(f.readline())['id']
    count = 2
out('ready', protocolVersion=1,supportedProtocolVersions=[1,2],maxFrameBytes=1048576,maxReassembledFrameBytes=67108864)
sys.stderr.write('secret diagnostics ever' * 40000); sys.stderr.flush()
for line in sys.stdin:
    req=json.loads(line); t=req['type']
    if t == 'negotiate_protocol': ack(req, {'protocolVersion':2})
    elif t == 'set_event_filter': ack(req, {'messageUpdates':req['messageUpdates']})
    elif t == 'new_session': persist(); ack(req, {'cancelled':False})
    elif t == 'get_state':
        ack(req, dict(sessionId=sid, sessionFile=str(root / ('2030-01-01_' + sid + '.jsonl')), model=model(selector),
                      systemPrompt=['NEVER_PUBLIC_SYSTEM'], thinkingLevels=['off','auto','low','high'],
                      configuredThinkingLevel=level, autoCompactionEnabled=compacting,
                      messageCount=count, contextUsage=dict(tokens=9,contextWindow=99)))
    elif t == 'get_session_stats': ack(req, {'tokens':{'input':5,'output':2,'total':7},'cost':0.04})
    elif t == 'get_available_models': ack(req, {'models':[model(selector),model('other/second-model')]})
    elif t == 'get_model_picker': ack(req, {'rows':[{'provider':'other','id':'second-model','thinking':['high']}]})
    elif t == 'set_model':
        selector = req['provider'] + '/' + req['modelId']; level = req.get('thinkingLevel',level); ack(req, model(selector))
    elif t == 'set_thinking_level': level=req['level']; ack(req)
    elif t == 'set_auto_compaction': compacting=req['enabled']; ack(req)
    elif t == 'fork': sid=branch; persist(); ack(req, {'cancelled':False})
    elif t == 'compact':
        out('manual_compaction_start'); out('manual_compaction_end',result={'tokensBefore':9,'tokensAfter':4,'summary':'NEVER_PUBLIC_CONTEXT'}); ack(req, {'tokensBefore':9,'tokensAfter':4,'summary':'NEVER_PUBLIC_CONTEXT'})
    elif t == 'prompt':
        active=req; ack(req)
        if req['message'] == 'crash': sys.exit(3)
        if req['message'] == 'bad frame': print('{bad frame hidden', flush=True); continue
        if req['message'].startswith('failure:'):
            payload = json.loads(req['message'].split(':', 1)[1])
            error = dict(message='Authentication required. Bearer NEVER_PUBLIC_ERROR', **payload)
            done('error', error=error); continue
        if req['message'] in ('permission','expire','exit-approval'):
            approval += 1
            name=f'fixture-{approval}.md'
            out('tool_execution_start',toolName='write',toolCallId='call1',args={'path':name,'content':'fixture'})
            out('extension_ui_request',method='select',id='perm'+str(approval),title=f'Allow tool: write\nPath: {name}',
                options=['Approve','Deny'], **({'timeout':15} if req['message']=='expire' else {}))
            if req['message']=='exit-approval': sys.exit(3)
            continue
        assert '用户选取的资料' in req['message']
        assert req['images'][0]['mimeType']=='image/png' and 'path' not in req['images'][0]
        mid='msg-1'
        out('message_start',messageId=mid,message={'role':'assistant'})
        for delta in ('前 ', 'Author', 'ization: Be', 'arer SENSITIVE', ' with spaces\n后 B'):
            out('message_update',messageId=mid,message={'role':'assistant'}, assistantMessageEvent={'type':'text_delta','delta':delta,'contentIndex':0})
        out('message_end',messageId=mid,message={'role':'assistant','content':[
            {'type':'text','text':'前 Authorization: Bearer SENSITIVE with spaces\n后 B'},
            {'type':'thinking','thinking':'NEVER_PUBLIC_RAW_REASONING'},
            {'type':'thinking','summary':True,'thinking':'公开摘要','thinkingSignature':'NEVER_PUBLIC_SIGNATURE'}],
            'usage':{'input':5,'output':2,'totalTokens':7,'cost':{'total':0.04}}})
        done()
    elif t in ('steer','follow_up'):
        queued.append(req['message']); out('queue_update',steering=queued,followUp=[],liveSteered=0); ack(req)
    elif t == 'extension_ui_response':
        ok = req.get('value') == 'Approve'
        path = Path(f'fixture-{approval}.md')
        assert req['id'] == 'perm'+str(approval)
        if ok: path.write_text('fixture',encoding='utf8')
        out('tool_execution_end',toolName='write',toolCallId='call1',isError=not ok,
            result={'content':[{'type':'text','text':'wrote'}], 'details':{'resolvedPath':str(path.resolve())}})
        done()
    elif t == 'abort_and_restore_queue':
        out('extension_ui_request',method='cancel',id='cancel',targetId='perm'+str(approval))
        out('queue_update',steering=[],followUp=[],liveSteered=0)
        done('aborted'); ack(req, {'steering':[], 'followUp':[]})
    else:
        raise AssertionError(t)
'''


@pytest.fixture
def workbench(tmp_path, monkeypatch):
    root, state = tmp_path / 'novel space', tmp_path / 'state'
    root.mkdir()
    state.mkdir()
    script = tmp_path / 'cli double.py'
    script.write_text(SCRIPT, encoding='utf-8')
    start = ChildProcess.start

    async def spawn(executable, args, **kwargs):
        assert Path(executable) == Path(sys.executable)
        assert kwargs['cwd'] == root
        assert args[args.index('--mode') + 1] == 'rpc-ui'
        assert args.count('--approval-mode') == 1 and arg_value(args, '--approval-mode') in ('always-ask', 'always-ask-cached')
        assert not {'--no-ui', '--auto-approve', '--yolo'} & set(args)
        return await start(executable, [str(script), *args], **kwargs)

    monkeypatch.setattr(ChildProcess, 'start', spawn)
    return root, state

def arg_value(args, flag):
    return args[args.index(flag) + 1]



async def _open(workbench, events, native_id=None, *, config=None):
    async def emit(kind, data):
        events.put_nowait((kind, data))
    return await omp.PROVIDER.open(Path(sys.executable), *workbench, native_id,
                                   {} if config is None else config, emit)


async def _event(queue, kind):
    while True:
        k, data = await asyncio.wait_for(queue.get(), 3)
        if k == kind:
            return data


def _events(queue):
    return [queue.get_nowait() for _ in range(queue.qsize())]


def test_negotiated_big_frame_and_interrupts():
    original = {'type': 'message_end', 'content': '😊' * (PHYSICAL // 4)}
    raw = json.dumps(original, ensure_ascii=False).encode()
    frames = [json.dumps(dict(type='rpc_chunk', chunkId='chunk', index=index,
                              count=(len(raw) + CHUNK - 1) // CHUNK, byteLength=len(raw),
                              data=base64.b64encode(raw[offset:offset + CHUNK]).decode())).encode()
              for index, offset in enumerate(range(0, len(raw), CHUNK))]
    decoder = FrameDecoder()
    with pytest.raises(OmpError, match='元数据'):
        decoder.feed(frames[0])
    decoder.negotiated = True
    for line in frames[:-1]:
        assert decoder.feed(line) is None
    assert decoder.feed(frames[-1]) == original
    decoder.feed(frames[0])
    with pytest.raises(OmpError, match='打断'):
        decoder.feed(b'{"type":"session_settled"}')
    with pytest.raises(OmpError, match='之前退出'):
        decoder.eof()
    for value in (b'{bad', b'{"type":"ready","text":"\xff"}', b'{"type":"ready","n":NaN}'):
        with pytest.raises(OmpError, match='无效 JSON'):
            FrameDecoder().feed(value)
    oversize = json.loads(frames[0]) | {'byteLength': LOGICAL + 1}
    with pytest.raises(OmpError, match='元数据'):
        decoder.feed(json.dumps(oversize).encode())


def test_project_turn_projection_configuration_and_reopen(workbench):
    async def run():
        queue = asyncio.Queue()
        driver = await _open(workbench, queue)
        sid = driver.native_id
        try:
            assert (await driver.action('state', {}))['context'] == dict(usedTokens=9, maxTokens=99, estimated=True)
            assert (await driver.action('models', {}))['models'][0]['id'] == 'test-provider/test-model'
            with pytest.raises(OmpError, match='不支持'):
                await driver.action('configure', {'values': {'model':'other/second-model','thinking':'low'}})
            state = await driver.action('configure', {'values': {'model':'other/second-model','thinking':'high'}})
            assert state['modelId'] == 'other/second-model' and state['thinkingLevel'] == 'high'
            with pytest.raises(OmpError, match='路径'):
                await driver.send('写作', [{'type':'image','path':'C:/do-not-read.png'}])
            with pytest.raises(OmpError, match='不接受 OMP 命令'):
                await driver.send(' /login', [])
            with pytest.raises(OmpError, match='上限'):
                await driver.send('写作', [{'type':'image','mimeType':'image/png','data':'A'*PHYSICAL}])
            encoded = base64.b64encode(b'\x89PNG\r\n\x1a\nfixture').decode()
            await driver.send('用户选取的资料\n小说正文', [{'type':'image','mimeType':'image/png','data':encoded}])
            frames = _events(queue)
            deltas = [v for k,v in frames if k == 'text.delta']
            final = [v for k,v in frames if k == 'message.end'][0]
            assert len(deltas) >= 2 and {v['messageId'] for v in deltas} == {final['messageId']}
            assert ''.join(v['text'] for v in deltas) == final['text'] == '前 [已隐藏]\n后 B'
            assert [v['text'] for k,v in frames if k == 'reasoning.summary'] == ['公开摘要']
            usage = [v for k,v in frames if k == 'usage.update']
            assert {u['cost']['scope'] for u in usage} == {'turn','session'}
            assert usage[-1]['turn']['total'] == usage[-1]['session']['total'] == 7
            assert 'NEVER_PUBLIC' not in str(frames) and 'SENSITIVE' not in str(frames)
            assert await driver.action('compact', {}) == {'tokensBefore':9,'tokensAfter':4}
            assert (await _event(queue, 'compaction.end'))['outcome'] == 'completed'
            with pytest.raises(OmpError, match='整会话'):
                await driver.action('fork', {'beforeTaskId':'not-a-durable-anchor'})
            branch = (await driver.action('fork', {}))['nativeId']
            assert driver.native_id == branch != sid
        finally:
            await driver.close()
        assert driver.rpc.process.returncode == 0
        restored = await _open(workbench, queue, sid)
        try:
            assert restored.native_id == sid
        finally:
            await restored.close()
        with pytest.raises(OmpError, match='无效'):
            await _open(workbench, queue, '../../credentials')
        other = workbench[0].with_name('another project')
        other.mkdir()
        with pytest.raises(OmpError, match='项目不匹配'):
            omp._resume_file(workbench[1], other, sid)
        assert not list(workbench[1].glob('.omp-workbench-*'))

    asyncio.run(run())


def test_native_approval_replies_queue_cancel_expiry_and_exit(workbench):
    async def run():
        queue = asyncio.Queue()
        driver = await _open(workbench, queue)
        root, _ = workbench
        try:
            for label in ('Approve','Deny'):
                turn = asyncio.create_task(driver.send('permission', []))
                request = await _event(queue, 'approval.request')
                rid = request['requestId']
                with pytest.raises(OmpError, match='有效选项'):
                    await driver.approve(rid,'from-other-provider')
                option = next(x['id'] for x in request['options'] if x['label'] == label)
                await driver.approve(rid, option)
                await turn
                frames = _events(queue)
                confirmed = [v for k,v in frames if k == 'file.change']
                assert confirmed == ([{'path':'fixture-1.md','operation':'write'}] if label == 'Approve' else [])
                with pytest.raises(OmpError, match='失效'):
                    await driver.approve(rid, option)
            assert (root/'fixture-1.md').read_text() == 'fixture' and not (root/'fixture-2.md').exists()
            turn = asyncio.create_task(driver.send('permission', []))
            await _event(queue, 'approval.request')
            await driver.action('queue', {'text':'待发内容'})
            await driver.action('steer', {'text':'追加内容'})
            assert (await _event(queue, 'queue.update'))['items'] == [{'text':'待发内容'}]
            await driver.cancel()
            with pytest.raises(OmpError, match='已取消'):
                await turn
            assert (await _event(queue, 'approval.resolved'))['outcome'] == 'cancelled'
            turn = asyncio.create_task(driver.send('expire', []))
            await _event(queue, 'approval.request')
            assert (await _event(queue, 'approval.resolved'))['outcome'] == 'expired'
            with pytest.raises(OmpError, match='审批超时'):
                await turn
            assert not (root/'fixture-3.md').exists() and not (root/'fixture-4.md').exists()
            turn = asyncio.create_task(driver.send('exit-approval', []))
            await _event(queue, 'approval.request')
            with pytest.raises(OmpError, match='已退出'):
                await turn
            assert (await _event(queue, 'approval.resolved'))['outcome'] == 'cancelled'
        finally:
            await driver.close()

    asyncio.run(run())


@pytest.mark.parametrize(('prompt', 'error'), [('bad frame', '无效 JSON'), ('crash', '已退出')])
def test_failure_does_not_echo_native_diagnostics(workbench, prompt, error):
    async def run():
        queue = asyncio.Queue()
        driver = await _open(workbench, queue)
        try:
            with pytest.raises(OmpError, match=error) as exc:
                await driver.send(prompt, [])
            assert 'NEVER_PUBLIC' not in str(exc.value) and 'secret diagnostics' not in str(exc.value)
            assert 'NEVER_PUBLIC' not in str(_events(queue))
        finally:
            await driver.close()

    asyncio.run(run())


def test_prompt_result_error_whitelist_reaches_public_diagnostics(workbench):
    cases = [
        ({'httpStatus': 401}, 'auth_required', '重新授权'),
        ({'httpStatus': 403}, 'access_denied', '拒绝访问'),
        ({'httpStatus': 429}, 'quota', '限流'),
        ({'httpStatus': 404}, 'model_unavailable', '模型 ID'),
        ({'httpStatus': 410}, 'model_unavailable', '模型 ID'),
        ({'httpStatus': 502}, 'network', '检查网络'),
        ({'httpStatus': 503}, 'network', '检查网络'),
        ({'httpStatus': 504}, 'timeout', '超时'),
        ({'httpStatus': 408}, 'timeout', '超时'),
        ({'code': 'cost_cap'}, 'cost_cap', '估算费用上限'),
        ({'code': 'NEVER_PUBLIC_ERROR', 'retryable': True}, 'omp_error', '通用失败'),
        ({'httpStatus': '429'}, 'omp_error', '通用失败'),
        ({'httpStatus': 429.0}, 'omp_error', '通用失败'),
        ({'httpStatus': 500}, 'omp_error', '通用失败'),
    ]

    async def run():
        queue = asyncio.Queue()
        driver = await _open(workbench, queue)
        try:
            for failure, code, detail in cases:
                with pytest.raises(OmpError) as exc:
                    await driver.send('failure:' + json.dumps(failure), [])
                assert exc.value.code == code
                public = error_detail(exc.value, '通用失败')
                assert detail in public
                assert 'NEVER_PUBLIC_ERROR' not in str(exc.value) + public
            assert (await driver.rpc.request('get_state'))['messageCount'] == 2 * len(cases)
            assert 'NEVER_PUBLIC_ERROR' not in str(_events(queue))
        finally:
            await driver.close()

    asyncio.run(run())


def test_native_approval_and_optional_cost_are_restart_only(workbench, monkeypatch):
    captured = []
    start = ChildProcess.start

    async def observe(executable, args, **kwargs):
        captured.append(tuple(args))
        assert kwargs.get('env') is None
        return await start(executable, args, **kwargs)

    monkeypatch.setattr(ChildProcess, 'start', observe)
    settings = {'approvalMode': 'always-ask-cached', 'maxCost': 0.25}

    async def run():
        queue = asyncio.Queue()
        driver = await _open(workbench, queue)
        sid = driver.native_id
        try:
            state = await driver.action('state', {})
            assert state['values']['approvalMode'] == 'always-ask' and 'maxCost' not in state['values']
            fields = {f['id']: f for f in state['fields']}
            assert fields['approvalMode']['default'] == 'always-ask'
            assert [o['value'] for o in fields['approvalMode']['options']] == ['always-ask', 'always-ask-cached']
            assert fields['approvalMode']['apply'] == fields['maxCost']['apply'] == 'restart'
            with pytest.raises(OmpError) as exc:
                await driver.action('configure', {'values': settings})
            assert exc.value.code == 'restart_required'
            assert (await driver.action('state', {}))['values']['approvalMode'] == 'always-ask'
        finally:
            await driver.close()
        driver = await _open(workbench, queue, sid, config=settings)
        try:
            assert driver.native_id == sid
            actual = (await driver.action('state', {}))['values']
            assert all(actual[k] == v for k, v in settings.items())
        finally:
            await driver.close()

        for config in (
            {'approvalMode': 'yolo'}, {'approvalMode': 'write'}, {'approvalMode': ['always-ask']},
            {'approvalMode': None}, {'approvalMode': 'always-ask --auto-approve'},
            {'argv': ['--auto-approve']}, {'env': {}},
            *({'maxCost': invalid} for invalid in (False, -1, 0.009, 100.01, '1', float('inf'), float('nan'))),
        ):
            with pytest.raises(OmpError) as exc:
                await _open(workbench, queue, config=config)
            assert exc.value.code == 'invalid_input'

    asyncio.run(run())
    first, resumed = captured
    assert arg_value(first, '--approval-mode') == 'always-ask' and '--max-cost' not in first
    assert arg_value(resumed, '--approval-mode') == 'always-ask-cached'
    assert arg_value(resumed, '--max-cost') == '0.25' and '--resume' in resumed


@pytest.mark.skipif(os.getenv('NOVEL_WORKBENCH_OMP_CONNECT') != '1', reason='opt-in: local OMP handshake without inference')
def test_installed_omp_configuration_reconnect_without_inference(tmp_path):
    from app.agents.registry import Registry
    from app.agents.store import Store

    root, state = tmp_path / 'synthetic-novel', tmp_path / 'private'
    root.mkdir()
    state.mkdir()
    store = Store(tmp_path / 'registry')
    try:
        exe = Registry(store).resolve('omp')
    finally:
        store.close()
    assert exe is not None, 'This opt-in test requires an existing OMP executable.'

    async def run():
        event_kinds = set()

        async def emit(kind, _data):
            event_kinds.add(kind)

        first = await omp.PROVIDER.open(exe, root, state, None, {}, emit)
        try:
            sid = first.native_id
            assert (await first.action('state', {}))['values']['approvalMode'] == 'always-ask'
        finally:
            await first.close()
        second = await omp.PROVIDER.open(exe, root, state, sid,
                                         {'approvalMode': 'always-ask-cached', 'maxCost': 0.01}, emit)
        try:
            assert second.native_id == sid
            actual = (await second.action('state', {}))['values']
            assert actual['approvalMode'] == 'always-ask-cached' and actual['maxCost'] == 0.01
        finally:
            await second.close()
        assert first.rpc.process.returncode == second.rpc.process.returncode == 0
        assert not {'text.delta', 'message.end', 'usage.update'} & event_kinds

    asyncio.run(run())


def test_native_process_drains_stderr_and_reaps_descendants(tmp_path):
    async def run():
        executable = Path(sys.executable)
        program = ('import subprocess,sys; '
                   'sys.stderr.write("secret"*90000); sys.stderr.flush(); '
                   'subprocess.Popen([sys.executable,"-c","import time; print(123,flush=True); time.sleep(8)"], '
                   'stdin=subprocess.DEVNULL,stdout=sys.stdout,stderr=sys.stderr)')
        process = await ChildProcess.start(executable, ['-c', program], cwd=tmp_path)
        try:
            assert await asyncio.wait_for(process.read_line(), 3) == b'123'
            assert await asyncio.wait_for(process.close(grace=0.05), 3) == 0
            assert await process.read_line() is None
        finally:
            await process.close(grace=0)
        for data, message in (('x'*100, 'line limit'), ('abc','middle of a line')):
            child = await ChildProcess.start(executable, ['-c', f'import sys; sys.stdout.write({data!r})'],
                                             cwd=tmp_path,max_line_bytes=64)
            try:
                with pytest.raises(ProcessError, match=message):
                    await asyncio.wait_for(child.read_line(), 3)
            finally:
                assert await child.close() == 0

    asyncio.run(run())


def test_rpc_timeout_reaps_stalled_process(tmp_path):
    async def run():
        ready = dict(type='ready', protocolVersion=1, supportedProtocolVersions=[1, 2],
                     maxFrameBytes=PHYSICAL, maxReassembledFrameBytes=LOGICAL)
        program = f'import time; print({json.dumps(ready)!r}, flush=True); time.sleep(8)'
        process = await ChildProcess.start(Path(sys.executable), ['-c', program], cwd=tmp_path)
        exited = asyncio.Event()

        async def event(_frame):
            pytest.fail('A stalled CLI should not generate events.')

        async def disconnected(_error):
            exited.set()

        rpc = Rpc(process, event, disconnected)
        try:
            # A request that cannot be correlated in time invalidates the
            # connection; it must not stay alive and later run stale work.
            with pytest.raises(OmpError, match='超时'):
                await rpc.request('get_state', timeout=0.15)
            await asyncio.wait_for(exited.wait(), 3)
            # Windows Job Object close can terminate the leader with code 0.
            # The RPC timeout, not that OS exit code, is the failure evidence.
            assert process.returncode is not None
        finally:
            await rpc.close()

    asyncio.run(run())
