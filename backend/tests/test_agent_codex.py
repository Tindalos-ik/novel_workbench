"""Codex app-server adapter tests; the live test never picks an alternate model."""

import asyncio
import os
import sys
from pathlib import Path

import pytest

from app.agents.process import ChildProcess
from app.agents.providers import codex
from app.agents.providers._jsonrpc import NativeError, Rejected
from app.agents.registry import candidates, valid_executable


async def _collect(queue, kind):
    async with asyncio.timeout(4):
        while True:
            name, data = await queue.get()
            if name == kind:
                return data


_DOUBLE = r'''
import json, os, sys
from pathlib import Path
sid = 'test-codex-1'; tid = 'turn-one'; persisted = Path(sys.argv[1]); root = os.getcwd()
active = False

def out(**frame): print(json.dumps(frame),flush=True)
def ack(**result): out(id=req['id'],result=result)
def note(method, **params): out(method=method,params=params)
def update(method, **params): note(method,threadId=sid,turnId=tid,**params)
def turn(status): return {'id':tid,'status':status}
def thread(s=sid): return {'id':s,'cwd':root,'ephemeral':False}
def active_info(): return dict(model='native-test-model',modelProvider='test-only',cwd=root,
                               sandbox={'type':'readOnly','networkAccess':False},approvalPolicy='on-request',
                               approvalsReviewer='user',reasoningEffort='low')

for line in sys.stdin:
    req=json.loads(line); typ=req.get('method'); p=req.get('params',{})
    assert 'jsonrpc' not in req
    if typ=='initialize': ack(userAgent='test-app-server')
    elif typ=='initialized': pass
    elif typ=='model/list':
        if p['cursor'] is None: ack(data=[dict(model='native-test-model',displayName='Test',isDefault=True,
                                    inputModalities=['text','image'],supportedReasoningEfforts=[{'reasoningEffort':'low'}])],nextCursor='p2')
        else: ack(data=[dict(model='native-test-second',displayName='Test 2',inputModalities=['text'],
                             supportedReasoningEfforts=[{'reasoningEffort':'high'}])],nextCursor=None)
    elif typ=='thread/start':
        assert p['sandbox']=='read-only' and p['approvalPolicy']=='on-request' and not p['ephemeral']
        ack(thread=thread(), **active_info())
    elif typ=='thread/read':
        assert p['threadId']==sid and persisted.is_file(); ack(thread=thread())
    elif typ=='thread/resume':
        assert p['threadId']==sid and p['excludeTurns'] and 'history' not in p
        ack(thread=thread(),**active_info())
    elif typ=='thread/fork': ack(thread=thread('test-fork') | {'forkedFromId':sid},**active_info())
    elif typ=='thread/queue/list': ack(data=[],nextCursor=None)
    elif typ=='thread/queue/add': ack(queuedSubmission={'id':'queued'}); note('thread/queue/changed',threadId=sid)
    elif typ=='account/usage/read': ack(threadUsage={'threadId':sid,'estimatedUsageUsdMicros':20000})
    elif typ=='turn/steer': assert active and p['expectedTurnId']==tid; ack(turnId=tid)
    elif typ=='turn/start':
        if p['input'][0]['text']=='bad auth':
            ack(turn=turn('inProgress'))
            update('error',willRetry=False,error={'message':'missing bearer SECRET_DIAGNOSTIC'})
            note('turn/completed',threadId=sid,turn=turn('failed')); continue
        if p['input'][0]['text']=='prompt and cancel':
            active=True; note('turn/started',threadId=sid,turn=turn('inProgress')); ack(turn=turn('inProgress')); continue
        assert '引用正文' in p['input'][0]['text'] and p['input'][1]['url'].startswith('data:image/png;base64,')
        note('turn/started',threadId=sid,turn=turn('inProgress'))
        update('item/agentMessage/delta',itemId='assistant',delta='Test ')  # before ACK and item.start
        ack(turn=turn('inProgress'))
        update('item/agentMessage/delta',itemId='assistant',delta='reply B')
        update('item/completed',item={'id':'assistant','type':'agentMessage','text':'Test reply B'})
        update('item/reasoning/textDelta',itemId='thought',delta='PRIVATE_TRACE')
        update('item/completed',item={'id':'thought','type':'reasoning','content':['PRIVATE_TRACE'],'summary':['Public summary']})
        update('item/started',item={'id':'patch','type':'fileChange','status':'inProgress','changes':[
            {'path':os.path.join(root,'owned.md'),'kind':{'type':'add'}}]})
        out(id='native-approval',method='item/fileChange/requestApproval',params={'threadId':sid,'turnId':tid,'itemId':'patch'})
    elif req.get('id')=='native-approval':
        assert req['result']['decision']=='accept'
        Path('owned.md').write_text('native test',encoding='utf8')
        update('item/completed',item={'id':'patch','type':'fileChange','status':'completed','changes':[
            {'path':os.path.join(root,'owned.md'),'kind':{'type':'add'}}]})
        update('thread/tokenUsage/updated',tokenUsage={'last':{'totalTokens':8},'total':{'totalTokens':8},'modelContextWindow':99})
        persisted.touch(); note('turn/completed',threadId=sid,turn=turn('completed'))
    elif typ=='turn/interrupt':
        assert p['turnId']==tid; active=False; ack(); note('turn/completed',threadId=sid,turn=turn('interrupted'))
    elif typ=='thread/compact/start':
        ack(); note('turn/started',threadId=sid,turn=turn('inProgress')); note('turn/completed',threadId=sid,turn=turn('completed'))
    else: raise AssertionError(typ)
'''


def test_codex_provider_lifecycle_and_public_events(tmp_path, monkeypatch):
    root, state = tmp_path/'novel', tmp_path/'state'
    root.mkdir(); state.mkdir()
    script = tmp_path/'double.py'
    script.write_text(_DOUBLE, encoding='utf8')

    async def launch(exe, argv, *, cwd):
        assert argv[:3] == ('app-server', '--listen', 'stdio://') and cwd == root
        return await ChildProcess.start(exe, [str(script), str(tmp_path/'persisted')], cwd=cwd)
    monkeypatch.setattr(codex,'launch',launch)

    async def run():
        queue, events = asyncio.Queue(), []

        async def emit(kind,data):
            queue.put_nowait((kind,data)); events.append((kind,data))

        exe = Path(sys.executable)
        first = await codex.PROVIDER.open(exe,root,state,None,{},emit)
        try:
            catalog = (await first.action('models',{}))['models']
            assert [r['id'] for r in catalog] == ['native-test-model','native-test-second']
            with pytest.raises(NativeError, match='model_unavailable'):
                await first.action('configure',{'values':{'model':'native-test-second','thinking':'low'}})
            with pytest.raises(NativeError, match='invalid_input'):
                await first.action('configure',{'values':{'sandbox':'danger-full-access'}})
            image = {'type':'image','mimeType':'image/png','data':'iVBORw0KGgpmaXh0dXJl'}
            turn = asyncio.create_task(first.send('引用正文', [image]))
            approval = await _collect(queue,'approval.request')
            assert approval['path']=='owned.md'
            with pytest.raises(NativeError, match='invalid_input'):
                await first.approve(approval['requestId'],'absent-option')
            await first.approve(approval['requestId'],'accept')
            await turn
            assert (root/'owned.md').read_text() == 'native test'
            assert [v for k,v in events if k=='file.change'] == [{'path':'owned.md','operation':'create'}]
            assert ''.join(v['text'] for k,v in events if k=='text.delta')=='Test reply B'
            assert [v['text'] for k,v in events if k=='message.end']==['Test reply B']
            assert [v['text'] for k,v in events if k=='reasoning.summary']==['Public summary']
            assert 'PRIVATE_TRACE' not in str(events)
            assert [v for k,v in events if k=='usage.update'][-1]['turn'] == {'total':8}
            assert [v for k,v in events if k=='usage.update'][-1]['cost'] == {
                'amount':.02, 'currency':'USD', 'estimated':True, 'scope':'session'}
            sid=first.native_id
            assert sid=='test-codex-1'
            assert await first.action('compact',{}) == {'skipped':False}
            assert (await first.action('fork',{}))['nativeId']=='test-fork'
            with pytest.raises(NativeError,match='unsupported'):
                await first.action('fork',{'beforeTaskId':'unknown'})
        finally:
            await first.close()
        assert first.rpc.child.returncode == 0
        second = await codex.PROVIDER.open(exe,root,state,sid,{},emit)
        try:
            assert second.native_id==sid
            with pytest.raises(Rejected,match='auth_required') as error:
                await second.send('bad auth',[])
            assert 'SECRET_DIAGNOSTIC' not in str(error.value)
            t=asyncio.create_task(second.send('prompt and cancel',[]))
            async with asyncio.timeout(4):
                while not (await second.action('state',{}))['actions']['steer']:
                    await asyncio.sleep(.01)
            await second.action('steer',{'text':'user correction'})
            await second.cancel()
            with pytest.raises(NativeError,match='cancelled'):
                await t
        finally:
            await second.close()
        other = tmp_path/'other'; other.mkdir()
        with pytest.raises(NativeError, match='invalid_session'):
            await codex.PROVIDER.open(exe,other,state,sid,{},emit)

    asyncio.run(run())


@pytest.mark.skipif(os.getenv('NOVEL_WORKBENCH_CODEX_LIVE') != '1', reason='requires installed Codex and its normal native profile')
def test_codex_live_catalog_and_native_resume_boundary(tmp_path):
    target = 'gpt-6.2-sol'
    override = os.getenv('NOVEL_WORKBENCH_CODEX_EXE')
    exe = Path(override) if override else next((p for p in candidates('codex',codex.PROVIDER.commands) if valid_executable(p)),None)
    assert exe is not None and valid_executable(exe)
    exe = exe.resolve()
    root,state = tmp_path/'synthetic-novel',tmp_path/'private-state'
    root.mkdir(); state.mkdir()
    (root/'project.json').write_text('{"title":"Synthetic"}',encoding='utf8')

    async def emit(_kind, _data):
        pass

    async def run():
        driver = await codex.PROVIDER.open(exe,root,state,None,{},emit)
        try:
            catalog = (await driver.action('models',{}))['models']
            defaults = [m['id'] for m in catalog if m['isDefault']]
            assert defaults
            account = await driver.rpc.call('account/read', {'refreshToken':False})
            print('Codex: handshake ready; catalog', len(catalog), 'default', defaults,
                  'native account present', account.get('account') is not None)
            await driver._start_thread()
            assert driver.native_id is None
            created = driver.thread
            allow = defaults == [target] and driver.model == target
            if allow:
                # An approved target only; no replacement model is selected.
                await asyncio.wait_for(driver.send('Reply only with CODEX_SMOKE. Do not use tools.', []), 25)
                assert driver.native_id == created
            else:
                print('Codex: target-model generation not attempted; native/default selection differs.',
                      'thread model catalog-visible', driver.model in {m['id'] for m in catalog})
        finally:
            await driver.close()
        assert driver.rpc.child.returncode==0
        follow = await codex.PROVIDER.open(exe,root,state,created if allow else None,{},emit)
        try:
            if allow:
                assert follow.native_id==created
                print('Codex: same-thread native recovery passed.')
            else:
                # Verify the safe native failure path on this own provisional
                # thread (never inject history to turn it into a resumable one).
                try:
                    reply = await follow.rpc.call('thread/resume', follow._session_params() | {
                        'threadId':created,'excludeTurns':True})
                except Rejected as error:
                    print('Codex: empty thread native resume rejected; code', error.number)
                else:
                    assert reply['thread']['id']==created
                    print('Codex: empty native thread resumed; no generation verified.')
                with pytest.raises(NativeError, match='invalid_session'):
                    await codex.PROVIDER.open(exe,root,state,created,{},emit)
        finally:
            await follow.close()
        assert follow.rpc.child.returncode==0

    asyncio.run(run())
