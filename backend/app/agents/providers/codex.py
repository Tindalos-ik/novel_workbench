"""Codex app-server stdio (0.160.x): native threads, turns, and approvals."""

import asyncio
import os
from contextlib import suppress
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

from ..text import TextFilter, redact
from ._jsonrpc import JsonRpc, NativeError, Rejected, failure, items, launch, obj
from ._native import Approvals, binding, config_field, image_inputs, integer, matching_cwd, native_id, roots, safe_path

_SANDBOX = {'read-only': 'readOnly', 'workspace-write': 'workspaceWrite'}
_POLICIES = ('on-request', 'never')
_SUMMARIES = ('auto', 'concise', 'detailed', 'none')
_DECISIONS = {'accept': '仅同意这一次', 'acceptForSession': '同意此会话', 'decline': '拒绝', 'cancel': '拒绝并中断'}
# Avoid unrelated automation and model calls; Codex still owns native auth, sandbox, and tool execution.
_ARGS = ('app-server', '--listen', 'stdio://', '--disable', 'hooks', '--disable', 'apps', '--disable',
         'remote_plugin', '--disable', 'multi_agent', '--disable', 'multi_agent_v2', '--disable', 'memories',
         '--disable', 'goals', '--disable', 'shell_snapshot', '-c', 'web_search="disabled"', '-c', 'analytics.enabled=false')
_TOOL = {'commandExecution', 'fileChange', 'mcpToolCall', 'webSearch', 'dynamicToolCall'}


def _fields(catalog=(), model=None):
    return [
        config_field('model', '模型', kind='string', options=((r['id'],r['label']) for r in catalog),
                     description='使用 Codex 原生目录；不替换缺失模型。'),
        config_field('thinking', '思考强度', options=((e,e) for e in (model or {}).get('efforts', ()))),
        config_field('summary', '公开摘要', options=((s,s) for s in _SUMMARIES), default='auto'),
        config_field('sandbox', '原生沙箱', options=(('read-only','只读'), ('workspace-write','工作区写入')),
                     default='read-only', apply='restart'),
        config_field('approvalPolicy', '原生审批', options=(('on-request','请求审批'),('never','不批准提升')),
                     default='on-request', apply='restart'),
    ]


def _config(value):
    if not isinstance(value, dict) or value.keys() - {'model', 'thinking', 'summary', 'sandbox', 'approvalPolicy'}:
        raise NativeError('invalid_input')
    if any(not isinstance(v, str) or not v.strip() or len(v) > 160 or any(ord(c) < 32 for c in v)
           for v in value.values()):
        raise NativeError('invalid_input')
    if (value.get('sandbox', 'read-only') not in _SANDBOX or value.get('approvalPolicy','on-request') not in _POLICIES
            or value.get('summary', 'auto') not in _SUMMARIES or value.get('thinking') == 'ultra'
            or value.get('approvalPolicy') == 'never' and value.get('sandbox') == 'workspace-write'):
        raise NativeError('invalid_input')
    return value


def _catalog_row(value):
    raw = obj(value)
    mid = raw.get('model')
    if not isinstance(mid, str) or not 0 < len(mid) <= 160:
        return None
    label = raw.get('displayName')
    return {'id': mid, 'label': redact(label if isinstance(label, str) else mid, 160),
            'efforts': [e for val in items(raw.get('supportedReasoningEfforts'))
                        if isinstance(e := obj(val).get('reasoningEffort'), str) and e != 'ultra'],
            'modalities': [m for m in items(raw.get('inputModalities')) if m in ('text', 'image')],
            'isDefault': raw.get('isDefault') is True}


def _tokens(value):
    raw = obj(value)
    return {key: n for key, src in (('input','inputTokens'),('output','outputTokens'),('total','totalTokens'),
                                   ('cacheRead','cachedInputTokens'),('cacheWrite','cacheWriteInputTokens'))
            if (n := integer(raw.get(src))) is not None}


@dataclass
class _Turn:
    future: asyncio.Future
    compact: bool = False
    id: str | None = None
    identified: asyncio.Event = field(default_factory=asyncio.Event)
    messages: dict = field(default_factory=dict)
    tools: dict = field(default_factory=dict)
    summaries: set = field(default_factory=set)
    terminal_error: NativeError | None = None
    cancelled: bool = False
    baseline: dict | None = None
    totals: dict | None = None


class CodexDriver:
    def __init__(self, child, executable, cwd, state_dir, emit, config):
        self.executable, self.cwd, self.state_dir, self.emit = executable, cwd, state_dir, emit
        self.rpc = JsonRpc(child, versioned=False, dispatch=self._dispatch, disconnected=self._disconnected)
        self.approvals = Approvals(self.rpc, emit, self._expired)
        self.native_id = self.thread = None
        self.catalog: dict[str, dict] = {}
        self.model = self.effort = self.provider = None
        self.pending = {}
        self.summary = config.get('summary', 'auto')
        self.sandbox = config.get('sandbox', 'read-only')
        self.policy = config.get('approvalPolicy', 'on-request')
        self.context, self.usage = {}, {}
        self._totals = None
        self._queue_supported = False
        self._queue_task = None
        self._turn = None
        self._operation = asyncio.Lock()
        self._closing = None
        self._prefix = uuid4().hex

    def _session_params(self):
        return {'cwd':str(self.cwd), 'sandbox':self.sandbox, 'approvalPolicy':self.policy, 'approvalsReviewer':'user',
                'config': {'sandbox_workspace_write.network_access':False,
                           'sandbox_workspace_write.writable_roots':[]}}

    async def initialise(self, sid, config):
        result = obj(await self.rpc.call('initialize', {'clientInfo': {'name':'novel_workbench','version':'2.0.0'},
                                                        'capabilities':{'experimentalApi':True}}))
        if not isinstance(result.get('userAgent'), str):
            raise NativeError('bad_frame')
        await self.rpc.notify('initialized')
        if sid is not None:
            stored = binding('codex', self.state_dir, self.cwd, self.executable, sid)
            original = obj(await self.rpc.call('thread/read', {'threadId':sid, 'includeTurns':False}))
            self._verify_thread(original.get('thread'), expected=sid)
            stored_model = stored.get('model')
            self._activate(await self.rpc.call('thread/resume', self._session_params() | {
                'threadId':sid, 'excludeTurns':True} | ({'model':stored_model} if isinstance(stored_model,str) else {})),
                expected=sid, choose=stored_model)
            self.native_id = sid
            await self._discover_queue()
        if 'model' in config or 'thinking' in config:
            await self._configure({k:v for k,v in config.items() if k in ('model','thinking')})

    def _verify_thread(self, value, expected=None):
        thread = obj(value)
        sid = native_id(thread.get('id'))
        if (expected is not None and sid != expected or not matching_cwd(thread.get('cwd'), self.cwd)
                or thread.get('ephemeral') is not False):
            raise NativeError('invalid_session')
        return sid

    def _activate(self, value, *, expected=None, choose=None):
        result = obj(value)
        sid = self._verify_thread(result.get('thread'), expected)
        model = result.get('model')
        sandbox = obj(result.get('sandbox'))
        if (result.get('approvalPolicy') != self.policy or result.get('approvalsReviewer') != 'user'
                or not matching_cwd(result.get('cwd'), self.cwd) or sandbox.get('type') != _SANDBOX[self.sandbox]
                or sandbox.get('networkAccess') is not False or sandbox.get('writableRoots') not in (None, [])):
            raise NativeError('unsafe_permissions')
        if not isinstance(model, str) or not model or choose is not None and model != choose:
            raise NativeError('model_unavailable')
        self.thread, self.model, self.effort = sid, model, result.get('reasoningEffort')
        self.provider = result.get('modelProvider') if isinstance(result.get('modelProvider'), str) else None

    async def _start_thread(self):
        choose = self.pending.get('model')
        result = await self.rpc.call('thread/start', self._session_params() | {'ephemeral':False}
                                     | ({'model':choose} if choose else {}))
        self._activate(result, choose=choose)
        await self._discover_queue()

    async def _discover_queue(self):
        # Empty Codex threads may be lazy. Publish the binding only after a
        # native terminal boundary (or explicit durable fork).
        try:
            self._queue_supported = isinstance(obj(await self.rpc.call('thread/queue/list', {
                'threadId':self.thread,'limit':1})).get('data'), list)
        except Rejected:
            self._queue_supported = False

    async def _models(self):
        result = {}
        seen = set()
        cursor = None
        for _ in range(40):
            page = obj(await self.rpc.call('model/list', {'cursor':cursor,'limit':100,'includeHidden':False}))
            if not isinstance(page.get('data'), list):
                raise NativeError('bad_frame')
            for candidate in page['data']:
                if row := _catalog_row(candidate):
                    result[row['id']] = row
            cursor = page.get('nextCursor')
            if cursor is None:
                self.catalog = result
                return {'models':list(result.values())}
            if not isinstance(cursor, str) or len(cursor) > 4096 or cursor in seen:
                break
            seen.add(cursor)
        raise NativeError('bad_frame')

    async def _configure(self, config):
        if config.keys() & {'sandbox','approvalPolicy'}:
            raise NativeError('unsupported')
        if 'model' in config or 'thinking' in config:
            if not self.catalog:
                await self._models()
            target = config.get('model', self.pending.get('model', self.model))
            if target is None:
                defaults = [m['id'] for m in self.catalog.values() if m['isDefault']]
                target = defaults[0] if len(defaults) == 1 else None
            model = self.catalog.get(target)
            if model is None or 'thinking' in config and config['thinking'] not in model['efforts']:
                raise NativeError('model_unavailable')
            if 'model' in config and config['model'] != self.pending.get('model', self.model):
                self.pending.pop('thinking',None)
            self.pending.update({k:v for k,v in config.items() if k in ('model','thinking')})
        if 'summary' in config:
            self.summary = config['summary']
        return self._state()

    def _state(self):
        model = self.catalog.get(self.model)
        values = {'sandbox':self.sandbox, 'approvalPolicy':self.policy, 'summary':self.summary}
        if self.model:
            values['model'] = self.model
        if isinstance(self.effort, str):
            values['thinking'] = self.effort
        running = self._turn is not None and not self._turn.compact and not self._turn.cancelled and not self._turn.future.done()
        return {'modelId':self.model, 'thinkingLevel':self.effort, 'model':model, 'values':values,
                'fields':_fields(self.catalog.values(), self.catalog.get(self.pending.get('model', self.model))),
                'context':self.context, 'usage':self.usage,
                'actions':{'compact':bool(self.native_id) and not self._operation.locked(),
                           'fork':bool(self.native_id) and not self._operation.locked(),
                           'steer':running and self._turn.id is not None,
                           'queue':running and self._queue_supported}}

    @staticmethod
    def _input(text, attachments, allow):
        images = image_inputs(text, attachments, allow)
        return ([{'type':'text','text':text}] if text else []) + [
            {'type':'image','url':f'data:{mime};base64,{data}'} for mime, data in images]

    async def send(self, text, attachments):
        if self._operation.locked():
            raise NativeError('session_busy')
        async with self._operation:
            if not self.catalog:
                await self._models()
            if self.thread is None:
                await self._start_thread()
            target = self.pending.get('model', self.model)
            row = self.catalog.get(target)
            if row is None:
                raise NativeError('model_unavailable')
            input_ = self._input(text, attachments, 'image' in row['modalities'])
            opts = {'model':self.pending['model']} if 'model' in self.pending else {}
            if 'thinking' in self.pending:
                opts['effort'] = self.pending['thinking']
            await self._run_turn('turn/start', {'input':input_, 'summary':self.summary, **opts}, target=target)

    async def _run_turn(self, method, params, *, target=None):
        turn = self._turn = _Turn(asyncio.get_running_loop().create_future(), compact=method != 'turn/start',
                                  baseline=self._totals)
        self.usage.pop('turn', None)
        if turn.compact:
            if not self.thread:
                self._turn = None
                raise NativeError('invalid_session')
            await self.emit('compaction.start', {'status':'running'})
        try:
            def ack(raw):
                if turn.compact:
                    return
                reply = obj(obj(raw).get('turn'))
                self._turn_id(turn, reply.get('id'))
                if reply.get('status') in ('completed','interrupted','failed') and not turn.future.done():
                    turn.future.set_result(reply)
            await self.rpc.call(method, {'threadId': self.thread, **params}, on_result=ack)
            if target is not None:
                self.model = target
                self.effort = self.pending.get('thinking', self.effort)
                self.pending.clear()
            try:
                async with asyncio.timeout(570 if not turn.compact else 175):
                    result = await asyncio.shield(turn.future)
            except TimeoutError:
                self.rpc.break_connection(NativeError('timeout'))
                raise NativeError('timeout') from None
            if isinstance(result, NativeError):
                raise result
            if self.thread:
                binding('codex', self.state_dir, self.cwd, self.executable, self.thread, create=True,
                        metadata={'model':self.model})
                self.native_id = self.thread
            if turn.terminal_error:
                raise turn.terminal_error
            if result.get('status') != 'completed' or turn.cancelled:
                raise failure(result.get('error')) if result.get('status') == 'failed' else NativeError('cancelled')
            if not turn.compact:
                await self._estimate_cost()
        except (asyncio.CancelledError, NativeError):
            if turn.compact:
                await self.emit('compaction.end', {'status':'failed'})
            raise
        else:
            if turn.compact:
                await self.emit('compaction.end', {'status':'completed'})
        finally:
            self._turn = None
            await self.approvals.clear()

    def _turn_id(self, turn, value):
        tid = native_id(value)
        if turn.id is not None and turn.id != tid:
            raise NativeError('bad_frame')
        turn.id = tid
        turn.identified.set()

    async def cancel(self):
        turn = self._turn
        if not turn or turn.cancelled or turn.future.done():
            return
        turn.cancelled = True
        await self.approvals.clear(answer=True)
        try:
            async with asyncio.timeout(5):
                await turn.identified.wait()
            if not turn.future.done():
                await self.rpc.call('turn/interrupt', {'threadId':self.thread,'turnId':turn.id},timeout=7)
        except TimeoutError:
            self.rpc.break_connection(NativeError('timeout'))
            raise NativeError('timeout') from None

    async def approve(self, request_id, option_id):
        await self.approvals.approve(request_id, option_id)

    def _expired(self):
        if self._turn:
            self._turn.terminal_error = NativeError('timeout')

    async def close(self):
        if self._closing is None:
            self._closing = asyncio.create_task(self._close())
        await asyncio.shield(self._closing)

    async def _close(self):
        try:
            if self.rpc.error is None:
                with suppress(NativeError):
                    await self.cancel()
                await self.approvals.clear(answer=True)
        finally:
            if self._queue_task is not None:
                # It is safe to let EOF settle the read-only in-flight RPC.
                self._queue_task.add_done_callback(lambda task: None if task.cancelled() else task.exception())
            await self.rpc.close()
            await self.approvals.clear()
            if self._turn is not None and not self._turn.future.done():
                self._turn.future.set_result(NativeError('cancelled'))

    async def action(self, name, data):
        if name == 'state' and not data:
            return self._state()
        if name == 'models' and not data:
            return await self._models()
        if name in ('queue','steer'):
            turn = self._turn
            if not turn or not turn.id or turn.compact or turn.cancelled or turn.future.done() or set(data) != {'text'}:
                raise NativeError('unsupported')
            input_ = self._input(data['text'], [], False)
            if name == 'steer':
                await self.rpc.call('turn/steer', {'threadId':self.thread,'expectedTurnId':turn.id,'input':input_})
            elif self._queue_supported:
                await self.rpc.call('thread/queue/add', {'threadId':self.thread,'input':input_,
                                                         'clientUserMessageId':uuid4().hex})
            else:
                raise NativeError('unsupported')
            return {'accepted':True}
        if self._operation.locked():
            raise NativeError('session_busy')
        async with self._operation:
            if name == 'configure' and set(data) == {'values'}:
                return await self._configure(_config(data['values']))
            if name == 'compact' and self.native_id and not data:
                await self._run_turn('thread/compact/start', {})
                return {'skipped':False}
            if name == 'fork' and self.native_id and not data:
                result = obj(await self.rpc.call('thread/fork', self._session_params() | {
                    'threadId':self.thread, 'excludeTurns':True, 'ephemeral':False}))
                new = self._verify_thread(result.get('thread'))
                if new == self.thread or obj(result['thread']).get('forkedFromId') not in (None,self.thread):
                    raise NativeError('invalid_session')
                binding('codex', self.state_dir, self.cwd, self.executable, new, create=True,
                        metadata={'model':result.get('model')})
                return {'nativeId':new}
            raise NativeError('unsupported')

    async def _disconnected(self, error):
        if self._turn:
            if not self._turn.future.done():
                self._turn.future.set_result(error)
            self._turn.identified.set()
        await self.approvals.clear()
        if self._closing is None:
            await self.emit('process.exit', {})

    async def _dispatch(self, method, params, rid):
        turn = self._turn
        if rid is not None:
            await self._request(method, params, rid, turn)
            return
        if method == 'serverRequest/resolved':
            if params.get('threadId') == self.thread:
                await self.approvals.resolved(params.get('requestId'))
            return
        if method == 'account/rateLimits/updated':
            await self._rates(params)
            return
        if not self.thread or params.get('threadId') != self.thread:
            return
        if method == 'thread/queue/changed':
            if self._queue_task is None or self._queue_task.done():
                self._queue_task = asyncio.create_task(self._read_queue())
            return
        if turn is None:
            return
        if method in ('turn/started','turn/completed'):
            native = obj(params.get('turn'))
            if turn.id is not None and native.get('id') != turn.id:
                return
            self._turn_id(turn, native.get('id'))
            if method == 'turn/completed' and not turn.future.done():
                turn.future.set_result(native)
            return
        # A turn-scoped notification may be emitted before the start response.
        if not isinstance(params.get('turnId'), str):
            return
        if turn.id is None:
            self._turn_id(turn, params['turnId'])
        if params['turnId'] != turn.id:
            return
        if method == 'error' and params.get('willRetry') is not True:
            turn.terminal_error = failure(params.get('error'))
        elif method == 'model/rerouted':
            turn.terminal_error = NativeError('model_unavailable')
        elif method == 'thread/tokenUsage/updated':
            await self._token_usage(turn, obj(params.get('tokenUsage')))
        elif method in ('item/started','item/completed'):
            await self._item(turn, method == 'item/completed', obj(params.get('item')))
        elif method == 'item/agentMessage/delta':
            iid, delta = params.get('itemId'), params.get('delta')
            if isinstance(iid, str) and isinstance(delta,str):
                mask = await self._message(turn, iid)
                if mask is not None and (public := mask.feed(delta)):
                    await self.emit('text.delta', {'messageId':self._key(turn,iid),'text':public})
        elif method in ('item/commandExecution/outputDelta','item/fileChange/outputDelta'):
            iid = params.get('itemId')
            if isinstance(iid,str) and iid in turn.tools:
                # Arbitrary stdout may contain credentials. Publish the tool
                # activity, not raw shell/environment output.
                await self.emit('tool.update', {'toolCallId':self._key(turn,iid),'status':'inProgress'})

    def _key(self, turn, iid):
        return f'{self._prefix}:{turn.id}:{native_id(iid)}'

    async def _message(self, turn, iid):
        if iid not in turn.messages:
            turn.messages[iid] = TextFilter()
            await self.emit('message.start', {'messageId':self._key(turn,iid),'role':'assistant'})
        return turn.messages[iid]

    async def _item(self, turn, final, item):
        iid, kind = item.get('id'), item.get('type')
        if not isinstance(iid,str):
            return
        key = self._key(turn,iid)
        if kind == 'agentMessage':
            mask = await self._message(turn,iid)
            if final and mask is not None:
                turn.messages[iid] = None
                if tail := mask.feed('',final=True):
                    await self.emit('text.delta', {'messageId':key,'text':tail})
                text = item.get('text')
                await self.emit('message.end', {'messageId':key,'role':'assistant',
                                                'text': redact(text, 4*1024**2) if isinstance(text,str) else ''})
        elif kind == 'reasoning' and final and iid not in turn.summaries:
            turn.summaries.add(iid)
            if text := '\n\n'.join(s for s in items(item.get('summary')) if isinstance(s,str)):
                await self.emit('reasoning.summary', {'messageId':key, 'text':redact(text,16000)})
        elif kind in _TOOL:
            if turn.tools.get(iid) == 'finished':
                return
            info = self._tool_info(item)
            if iid not in turn.tools:
                turn.tools[iid] = info
                await self.emit('tool.start', {'toolCallId':key, **info})
            if final:
                turn.tools[iid] = 'finished'
                ok = item.get('status') == 'completed'
                await self.emit('tool.end', {'toolCallId':key, **info, 'isError':not ok,
                                            'result':'已完成' if ok else '原生工具未完成'})
                if ok and kind == 'fileChange':
                    for change in items(item.get('changes')):
                        change = obj(change)
                        mode = obj(change.get('kind'))
                        operation = {'add':'create','delete':'delete','update':'edit'}.get(mode.get('type'))
                        raw_path = mode.get('movePath') or change.get('path')
                        if operation and (path := safe_path(self.cwd,self.state_dir,raw_path,exists=operation!='delete')):
                            await self.emit('file.change', {'path':path,'operation':'move' if mode.get('movePath') else operation})

    def _tool_info(self, item):
        kind, status = item.get('type'), item.get('status')
        data = {'name':kind}
        if status in ('inProgress','completed','failed','declined'):
            data['status'] = status
        if kind == 'commandExecution' and isinstance(item.get('command'),str):
            data['arguments'] = {'command':redact(item['command'], 3000)}
        elif kind == 'fileChange':
            paths = [p for val in items(item.get('changes'))[:20]
                     if (p := safe_path(self.cwd,self.state_dir,obj(val).get('path')))]
            if paths:
                data.update(path=paths[0], arguments={'paths':paths})
        elif kind in ('mcpToolCall','dynamicToolCall') and isinstance(item.get('tool'),str):
            data['title'] = redact(item['tool'], 160)
        return data

    async def _request(self, method, params, rid, turn):
        command = method == 'item/commandExecution/requestApproval'
        file = method == 'item/fileChange/requestApproval'
        if not (command or file):
            if method == 'item/permissions/requestApproval':
                await self.rpc.reply(rid, {'permissions':{}, 'scope':'turn'})
            else:
                await self.rpc.reject(rid)
            return
        valid = turn and not turn.cancelled and params.get('threadId') == self.thread and (
            turn.id is None or params.get('turnId') == turn.id)
        if not valid or self.policy != 'on-request':
            await self.rpc.reply(rid, {'decision':'cancel'})
            return
        offered = params.get('availableDecisions') if command else None
        # A supplied list is the source of truth. Persistent policy amendments
        # and network grants are not exposed by this client.
        raw = offered if isinstance(offered,list) else list(_DECISIONS)
        choices = [(d,_DECISIONS[d],{'decision':d}) for d in dict.fromkeys(x for x in raw if isinstance(x,str))
                   if d in _DECISIONS]
        description = 'Codex 请求执行命令' if command else 'Codex 请求变更文件'
        info = obj(turn.tools.get(params.get('itemId')))
        path = info.get('path')
        if command and isinstance(params.get('command'),str):
            description += '\n' + redact(params['command'], 3000)
        if path:
            description += '\n' + path
        if not choices:
            await self.rpc.reply(rid, {'decision':'cancel'})
            return
        await self.approvals.offer(rid,description,choices,{'decision':'cancel'},path)

    async def _read_queue(self):
        try:
            value = obj(await self.rpc.call('thread/queue/list', {'threadId':self.thread,'limit':100}))
            queue = []
            for raw in items(value.get('data')):
                row = obj(raw)
                text = '\n'.join(p['text'] for p in items(row.get('input')) if isinstance(p,dict)
                                 and p.get('type') == 'text' and isinstance(p.get('text'),str))
                if text and isinstance(row.get('id'),str):
                    queue.append({'id':native_id(row['id']),'text':redact(text,24000)})
            await self.emit('queue.update', {'items':queue})
        except NativeError:
            self._queue_supported = False

    async def _token_usage(self, turn, value):
        self.context = {'estimated':True}
        if (used := _tokens(value.get('last')).get('total')) is not None:
            self.context['usedTokens'] = used
        if (window := integer(value.get('modelContextWindow'))) is not None:
            self.context['maxTokens'] = window
        if len(self.context) > 1:
            await self.emit('context.update', self.context)
        cumulative = _tokens(value.get('total'))
        if cumulative:
            turn.totals = self._totals = cumulative
            self.usage['session'] = cumulative
            if turn.baseline is not None:
                self.usage['turn'] = {k:v-turn.baseline[k] for k,v in cumulative.items()
                                      if k in turn.baseline and v >= turn.baseline[k]}
            elif self.native_id is None:
                self.usage['turn'] = cumulative
            await self.emit('usage.update', dict(self.usage))

    async def _estimate_cost(self):
        try:
            reply = obj(await self.rpc.call('account/usage/read', {'threadId':self.thread}, timeout=5,
                                            optional_read=True))
        except NativeError:
            return  # Unsupported billing path does not invalidate a completed turn.
        usage = obj(reply.get('threadUsage'))
        if usage.get('threadId') == self.thread and (amount := integer(usage.get('estimatedUsageUsdMicros'))) is not None:
            self.usage['cost'] = {'amount':amount/1_000_000,'currency':'USD','estimated':True,'scope':'session'}
            await self.emit('usage.update', dict(self.usage))

    async def _rates(self, params):
        out = []
        snapshots = list(obj(params.get('rateLimitsByLimitId')).values()) or [params.get('rateLimits')]
        for raw in snapshots[:12]:
            snapshot = obj(raw)
            for key in ('primary','secondary'):
                window = obj(snapshot.get(key))
                percent = integer(window.get('usedPercent'))
                if percent is None or percent > 100:
                    continue
                row = {'label':key,'usedPercent':percent}
                if (seconds := integer(window.get('resetsAt'))) is not None:
                    with suppress(ValueError, OverflowError, OSError):
                        row['resetsAt'] = datetime.fromtimestamp(seconds, UTC).isoformat()
                out.append(row)
        if out:
            self.usage['rateLimits'] = out
            await self.emit('usage.update', dict(self.usage))


class CodexProvider:
    id = 'codex'
    commands = ('codex.exe','codex') if os.name == 'nt' else ('codex',)
    capabilities = dict.fromkeys(('streaming','modelSelection','modelSwitch','thinkingLevel','reasoningSummary',
                                  'tools','approval','contextUsage','compact','resume','fork','interrupt','queue',
                                  'steer','fileReferences','images','usage','cost','rateLimits'),True)
    fields = _fields()

    async def open(self, executable, cwd, state_dir, native_id, config, emit):
        cfg = _config(config)
        cwd,state_dir = roots(cwd,state_dir)
        executable = Path(executable)
        if native_id is not None:
            binding('codex', state_dir, cwd, executable, native_id)
        child = await launch(executable, _ARGS, cwd=cwd)
        driver = CodexDriver(child,executable,cwd,state_dir,emit,cfg)
        try:
            await driver.initialise(native_id,cfg)
            return driver
        except BaseException:
            with suppress(NativeError):
                await driver.close()
            raise


PROVIDER = CodexProvider()
