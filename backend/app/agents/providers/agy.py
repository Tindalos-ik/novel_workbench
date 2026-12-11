"""Antigravity ACP v1. Native sandbox, configuration, and prompt lifecycle."""

import asyncio
import math
import os
from contextlib import suppress
from dataclasses import dataclass, field
from pathlib import Path
from uuid import uuid4

from ...files import workbench_root
from ..text import MAX_PUBLIC_TEXT, TextFilter, redact
from ._jsonrpc import JsonRpc, NativeError, failure, items, launch, obj
from ._native import Approvals, binding, config_field, image_inputs, integer, native_id, roots, safe_path

_ARGS = ('acp','--sandbox','--disable-telemetry')
_SAFE_MODES = ('default','plan')
_ID_MAP = {'model':'model','thinking':'thought_level','mode':'mode'}
_LABEL = {'model':'模型','thinking':'思考强度','mode':'原生权限模式'}
_APPROVAL_KINDS = {'allow_once','allow_always','reject_once','reject_always'}
_CANCELLED = {'outcome':{'outcome':'cancelled'}}
_ERROR_MARKERS = ('#3501','eligibility check failed','you do not have a valid license',
                  'authentication required','you have exceeded your quota')
_MARKER_LENGTH = max(map(len,_ERROR_MARKERS))


def _config(cfg):
    if not isinstance(cfg,dict) or cfg.keys() - _ID_MAP.keys():
        raise NativeError('invalid_input')
    for value in cfg.values():
        native_id(value)
    if 'mode' in cfg and cfg['mode'] not in _SAFE_MODES:
        raise NativeError('unsafe_permissions')
    return cfg


def _choices(raw):
    values = []
    for val in items(raw):
        row = obj(val)
        for choice in items(row.get('options')) if 'group' in row else [row]:
            choice = obj(choice)
            value, name = choice.get('value'), choice.get('name')
            if isinstance(value,str) and len(value)<=160 and isinstance(name,str):
                values.append((value,redact(name,120)))
    return values


def _enabled(value):
    return value is True or isinstance(value,dict)


@dataclass
class _Output:
    key: str
    filter: TextFilter = field(default_factory=TextFilter)
    parts: list[str] = field(default_factory=list)
    size: int = 0

    def append(self, data):
        if self.size + len(data) > MAX_PUBLIC_TEXT:
            raise NativeError('bad_frame')
        self.parts.append(data)
        self.size += len(data)


@dataclass
class _Turn:
    prefix: str
    outputs: dict[str,_Output] = field(default_factory=dict)
    tools: dict = field(default_factory=dict)
    closed_tools: set = field(default_factory=set)
    error: NativeError | None = None
    cancelled: bool = False
    active: bool = True
    started: bool = False
    marker_tail: str = ''
    marker_mid: str | None = None
    steered: asyncio.Task | None = None


class AgyDriver:
    def __init__(self, child, exe, cwd, state_dir, emit):
        self.executable,self.cwd,self.state_dir,self.emit = exe,cwd,state_dir,emit
        self.rpc = JsonRpc(child,versioned=True,dispatch=self._dispatch,disconnected=self._disconnected)
        self.approvals = Approvals(self.rpc,emit,self._expired)
        self._skills_root = workbench_root()/'.agents'/'skills'
        self.native_id = None
        self.session_caps,self.prompt_caps = {},{}
        self.allow_load = False
        self.steer_supported = False
        self.options = {}
        self.legacy_models = []
        self.legacy_current = None
        self.mode = None
        self.context,self.usage = {},{}
        self._operation = asyncio.Lock()
        self._turn = None
        self._closing = None

    def _setup(self):
        return {'cwd':str(self.cwd),'mcpServers':[]}

    async def initialise(self, sid, config):
        reply = obj(await self.rpc.call('initialize', {'protocolVersion':1,'clientCapabilities':{},
            'clientInfo':{'name':'novel_workbench','version':'2.0.0'}}))
        if type(reply.get('protocolVersion')) is not int or reply['protocolVersion'] != 1:
            raise NativeError('unsupported')
        caps = obj(reply.get('agentCapabilities'))
        self.session_caps = obj(caps.get('sessionCapabilities'))
        self.prompt_caps = obj(caps.get('promptCapabilities'))
        self.allow_load = caps.get('loadSession') is True
        info = obj(reply.get('agentInfo'))
        # Google documents concurrent prompts as Antigravity steer, not as a
        # general ACP feature. Don't enable it for an unknown ACP server.
        self.steer_supported = info.get('name') == 'Antigravity ACP Server'
        if sid is None:
            result = obj(await self.rpc.call('session/new', self._setup()))
            actual = native_id(result.get('sessionId'))
            self.native_id = actual
            binding('agy',self.state_dir,self.cwd,self.executable,actual,create=True)
        else:
            binding('agy',self.state_dir,self.cwd,self.executable,sid)
            method = ('session/resume' if _enabled(self.session_caps.get('resume')) else
                      'session/load' if self.allow_load else None)
            if method is None:
                raise NativeError('unsupported')
            # Ignore replay: loaded history belongs to the native agent, not
            # to this turn's public SQLite event projection.
            result = obj(await self.rpc.call(method, self._setup() | {'sessionId':sid}))
            if result.get('sessionId',sid) != sid:
                raise NativeError('invalid_session')
            self.native_id = sid
        self._options(result)
        if (mode := obj(result.get('modes')).get('currentModeId')) is not None and self.mode is None:
            self.mode = mode
        if self.mode not in _SAFE_MODES:
            raise NativeError('unsafe_permissions')
        if config:
            await self._configure(config)

    def _options(self, frame):
        if isinstance(frame.get('configOptions'),list):
            options = {}
            inverse = {value:key for key,value in _ID_MAP.items()}
            for raw in frame['configOptions']:
                r = obj(raw)
                key = inverse.get(r.get('id'))
                current = r.get('currentValue')
                if not key or r.get('type')!='select' or not isinstance(current,str):
                    continue
                choices = [(v,n) for v,n in _choices(r.get('options')) if key != 'mode' or v in _SAFE_MODES]
                options[key] = (current,choices)
            self.options = options
            if 'mode' in options:
                self.mode = options['mode'][0]
        legacy = obj(frame.get('models'))
        if legacy:
            self.legacy_current = legacy.get('currentModelId')
            self.legacy_models = items(legacy.get('availableModels'))

    def _value(self,key):
        return self.options.get(key,(None,[]))[0]

    def _catalog(self):
        if 'model' in self.options:
            current, choices = self.options['model']
            choices = [(v,n,v==current) for v,n in choices]
        else:
            choices = [(m['modelId'],m.get('name',m['modelId']),m['modelId']==self.legacy_current)
                       for raw in self.legacy_models if isinstance((m:=obj(raw)).get('modelId'),str)]
        efforts = [v for v,_ in self.options.get('thinking',(None,[]))[1]]
        rows = []
        for mid,label,active in choices:
            if not isinstance(label,str):
                continue
            row = {'id':mid,'label':redact(label,160),'provider':'agy','isDefault':active,
                   'modalities':['text','image'] if self.prompt_caps.get('image') is True else ['text']}
            if active and efforts:
                row['efforts'] = efforts
            rows.append(row)
        return rows

    def _state(self):
        fields = [config_field(key,_LABEL[key],options=choices,apply='immediate',
                               description='原生会话选项；恢复后重新应用。')
                  for key,(_,choices) in self.options.items() if choices]
        active = self._value('model') or self.legacy_current
        current = next((row for row in self._catalog() if row['id']==active),None)
        return {'model':current,'modelId':active,'mode':self.mode,'thinkingLevel':self._value('thinking'),
                'values':{key:value for key,(value,_) in self.options.items()},'fields':fields,
                'context':self.context,'usage':self.usage,
                'actions':{'compact':False,'queue':False,'steer':self._can_steer(),
                           'fork':_enabled(self.session_caps.get('fork')) and not self._operation.locked()}}

    async def _configure(self, cfg):
        for key in ('mode','model','thinking'):
            if key not in cfg:
                continue
            value = cfg[key]
            if key not in self.options or value not in {v for v,_ in self.options[key][1]}:
                raise NativeError('model_unavailable' if key != 'mode' else 'unsafe_permissions')
            if self._value(key) == value:
                continue
            result = obj(await self.rpc.call('session/set_config_option', {
                'sessionId':self.native_id,'configId':_ID_MAP[key],'value':value}))
            if not isinstance(result.get('configOptions'),list):
                raise NativeError('bad_frame')
            self._options(result)
            if self._value(key) != value or self.mode not in _SAFE_MODES:
                raise NativeError('native_error')
        return self._state()

    def _input(self, text, attachments):
        images = image_inputs(text,attachments,self.prompt_caps.get('image') is True)
        return ([{'type':'text','text':text}] if text else []) + [
            dict(type='image',mimeType=mime,data=data) for mime,data in images]

    async def send(self, text, attachments):
        if self._operation.locked():
            raise NativeError('session_busy')
        if self.mode not in _SAFE_MODES:
            raise NativeError('unsafe_permissions')
        async with self._operation:
            blocks = self._input(text,attachments)
            turn = self._turn = _Turn(uuid4().hex)
            try:
                result = await self.rpc.call('session/prompt', {'sessionId':self.native_id,'prompt':blocks},
                    timeout=570,on_result=lambda _: setattr(turn,'active',False))
                if turn.steered is not None:
                    await turn.steered
                if turn.error:
                    raise turn.error
                why = obj(result).get('stopReason')
                if turn.cancelled or why=='cancelled':
                    raise NativeError('cancelled')
                if why not in ('end_turn','max_tokens','max_turn_requests','refusal'):
                    raise NativeError('native_error')
            finally:
                turn.active = False
                try:
                    if turn.marker_tail and turn.error is None:
                        await self._emit_text(turn,turn.marker_mid,turn.marker_tail)
                    for output in turn.outputs.values():
                        if tail := output.filter.feed('', final=True):
                            output.append(tail)
                            await self.emit('text.delta',{'messageId':output.key,'text':tail})
                        await self.emit('message.end',{'messageId':output.key,'role':'assistant',
                                                       'text':''.join(output.parts)})
                finally:
                    self._turn = None
                    await self.approvals.clear(answer=self.rpc.error is None)

    def _can_steer(self):
        turn = self._turn
        return bool(self.steer_supported and turn and turn.active and turn.started and not turn.cancelled
                    and not turn.error and turn.steered is None)

    async def _steer(self, turn, blocks):
        # Google ACP defines an explicit concurrent prompt as steering. ACP
        # does not supply an expected-turn ID; start only after native activity
        # and before the original response, and settle both replies together.
        if not turn.active or turn.cancelled or turn.error:
            return
        result = obj(await self.rpc.call('session/prompt', {'sessionId':self.native_id,'prompt':blocks},timeout=570))
        if result.get('stopReason') not in ('end_turn','max_tokens','max_turn_requests','refusal','cancelled'):
            raise NativeError('native_error')

    async def cancel(self):
        turn = self._turn
        if not turn or turn.cancelled or not (turn.active or turn.steered and not turn.steered.done()):
            return
        turn.cancelled = True
        try:
            await self.rpc.notify('session/cancel', {'sessionId':self.native_id})
        finally:
            await self.approvals.clear(answer=True)

    def _expired(self):
        if self._turn:
            self._turn.error = NativeError('timeout')

    async def approve(self,request_id,option_id):
        await self.approvals.approve(request_id,option_id)

    async def close(self):
        if self._closing is None:
            self._closing = asyncio.create_task(self._close())
        await asyncio.shield(self._closing)

    async def _close(self):
        try:
            if self.rpc.error is None:
                if self._turn:
                    with suppress(NativeError):
                        await self.cancel()
                await self.approvals.clear(answer=True)
                if self.native_id and _enabled(self.session_caps.get('close')):
                    await self.rpc.call('session/close',{'sessionId':self.native_id},timeout=4)
        finally:
            await self.rpc.close()
            await self.approvals.clear()

    async def action(self,name,data):
        if name == 'state' and not data:
            return self._state()
        if name == 'models' and not data:
            return {'models':self._catalog()}
        if name == 'steer' and set(data)=={'text'} and self._can_steer():
            turn = self._turn
            blocks = self._input(data['text'],[])
            turn.steered = asyncio.create_task(self._steer(turn,blocks))
            turn.steered.add_done_callback(lambda t: None if t.cancelled() else t.exception())
            return {'submitted':True}
        if self._operation.locked():
            raise NativeError('session_busy')
        async with self._operation:
            if name == 'configure' and set(data)=={'values'}:
                return await self._configure(_config(data['values']))
            if name == 'fork' and not data and _enabled(self.session_caps.get('fork')):
                result = obj(await self.rpc.call('session/fork',self._setup() | {'sessionId':self.native_id}))
                fork = native_id(result.get('sessionId'))
                if fork == self.native_id:
                    raise NativeError('invalid_session')
                binding('agy',self.state_dir,self.cwd,self.executable,fork,create=True)
                if _enabled(self.session_caps.get('close')):
                    await self.rpc.call('session/close',{'sessionId':fork},timeout=4)
                return {'nativeId':fork}
            raise NativeError('unsupported')

    async def _disconnected(self,_error):
        await self.approvals.clear()
        if self._closing is None:
            await self.emit('process.exit',{})

    async def _dispatch(self,method,params,rid):
        turn = self._turn
        if rid is not None:
            if method == 'session/request_permission':
                await self._approval(params,rid,turn)
            else:
                # No fs, terminal, OAuth or form capability was advertised.
                await self.rpc.reject(rid)
            return
        if not self.native_id or method != 'session/update' or params.get('sessionId') != self.native_id:
            return
        u = obj(params.get('update'))
        kind = u.get('sessionUpdate')
        if kind=='config_option_update':
            self._options(u)
        elif kind=='current_mode_update':
            self.mode = u.get('currentModeId')
        if self.mode not in _SAFE_MODES:
            raise NativeError('unsafe_permissions')
        if turn is None:
            return
        if kind=='agent_message_chunk':
            turn.started = True
            content = obj(u.get('content'))
            if content.get('type')=='text' and isinstance(text:=content.get('text'),str):
                await self._text(turn,u.get('messageId'),text)
        elif kind in ('tool_call','tool_call_update'):
            turn.started = True
            await self._tool(turn,u)
        elif kind=='usage_update':
            # Agy 1.5.27 reports window usage, not per-turn token counts.
            context = {key:n for key,field in (('usedTokens','used'),('maxTokens','size'))
                       if (n:=integer(u.get(field))) is not None}
            if context:
                self.context = {**context,'estimated':True}
                await self.emit('context.update', self.context)
            cost = obj(u.get('cost'))
            amount,currency = cost.get('amount'),cost.get('currency')
            if (type(amount) in (int,float) and 0 <= amount < 2**53 and math.isfinite(amount)
                    and isinstance(currency,str) and len(currency)==3 and currency.isascii() and currency.isalpha()):
                self.usage = {'cost':{'amount':amount,'currency':currency.upper(),'estimated':True,'scope':'session'}}
                await self.emit('usage.update',self.usage)
        elif kind=='notice' and isinstance(u.get('message'),str):
            err = failure({'message':u['message']})
            if err.code in ('license','auth_required','quota'):
                turn.error = err
        # agent_thought_chunk is not classified as public summary by Agy.

    async def _text(self,turn,mid,text):
        if turn.error:
            return
        mid = native_id(mid) if mid is not None else 'reply'
        if turn.marker_mid != mid and turn.marker_tail:
            await self._emit_text(turn,turn.marker_mid,turn.marker_tail)
            turn.marker_tail = ''
        turn.marker_mid = mid
        sample = (turn.marker_tail + text).lower()
        if any(marker in sample for marker in _ERROR_MARKERS):
            turn.error = NativeError('quota') if 'you have exceeded your quota' in sample else failure({'message':sample})
            return
        # Keep only a candidate prefix of a native error string. Never echo
        # the #3501 account-verification content even if ACP splits it.
        tail = 0
        for size in range(min(len(sample),_MARKER_LENGTH-1),0,-1):
            if any(marker.startswith(sample[-size:]) for marker in _ERROR_MARKERS):
                tail = size
                break
        joined = turn.marker_tail + text
        turn.marker_tail = joined[-tail:] if tail else ''
        text = joined[:-tail] if tail else joined
        if text:
            await self._emit_text(turn,mid,text)

    async def _emit_text(self,turn,mid,text):
        output = turn.outputs.get(mid)
        if output is None:
            output = turn.outputs[mid] = _Output(f'{turn.prefix}:{mid}')
            await self.emit('message.start',{'messageId':output.key,'role':'assistant'})
        if public := output.filter.feed(text):
            output.append(public)
            await self.emit('text.delta',{'messageId':output.key,'text':public})

    def _tool_info(self,u):
        name = u.get('name',u.get('kind'))
        data = {'name':redact(name,120)} if isinstance(name,str) else {}
        if isinstance(u.get('title'),str):
            data['title'] = redact(u['title'],2000)
        if u.get('status') in ('pending','in_progress','completed','failed'):
            data['status'] = u['status']
        for item in items(u.get('locations')):
            location = obj(item)
            if path := safe_path(self.cwd,self.state_dir,location.get('path')):
                data['path'] = path
                if (line := integer(location.get('line'))) is not None:
                    data['line'] = line
                break
        args = obj(u.get('rawInput'))
        public = {}
        if path := safe_path(self.cwd,self.state_dir,args.get('path',args.get('file_path'))):
            public['path'] = path
        if u.get('kind')=='execute' and isinstance(args.get('command'),str):
            public['command'] = redact(args['command'],3000)
        if public:
            data['arguments'] = public
        return data

    async def _tool(self,turn,u):
        cid = native_id(u.get('toolCallId'))
        if cid in turn.closed_tools:
            return
        first = cid not in turn.tools
        # ACP updates are partial; preserve specifically the fields the mapper
        # understands, never send rawInput/rawOutput to the public event bus.
        record = turn.tools[cid] = turn.tools.get(cid,{}) | {k:v for k,v in u.items()
                   if k in ('kind','name','title','status','locations','rawInput','content') and v is not None}
        info = {'toolCallId':f'{turn.prefix}:{cid}',**self._tool_info(record)}
        if first:
            await self.emit('tool.start',info)
        status = record.get('status')
        if status not in ('completed','failed'):
            if not first:
                await self.emit('tool.update',info)
            return
        turn.closed_tools.add(cid)
        del turn.tools[cid]
        await self.emit('tool.end',{**info,'isError':status=='failed',
                       'result':'原生工具报告完成' if status=='completed' else '原生工具未完成'})
        if status != 'completed':
            return
        if record.get('kind')=='read' and (path:=safe_path(self.cwd,self.state_dir,info.get('path'),exists=True)):
            await self.emit('file.change',{'path':path,'operation':'read'})
        for item in items(record.get('content'))[:50]:
            diff = obj(item)
            if diff.get('type') != 'diff':
                continue
            path = safe_path(self.cwd,self.state_dir,diff.get('path'))
            old,new = diff.get('oldText'),diff.get('newText')
            if not path or old==new or not isinstance(new,str) or len(new)>1024*1024:
                continue
            if not safe_path(self.cwd,self.state_dir,path,exists=True):
                continue
            # ACP diff is a proposal shape. Only label it confirmed when the
            # tool completed and the observed regular file equals its new text.
            try:
                with (self.cwd/path).open('rb') as file:
                    data = file.read(1024*1024+1)
                if len(data)<=1024*1024 and data.decode('utf8')==new:
                    await self.emit('file.change',{'path':path,'operation':'create' if old is None else 'edit'})
            except (OSError,UnicodeError):
                continue

    def _is_skill_read(self,tool):
        if tool.get('kind')!='read' or tool.get('name')!='read_file':
            return False
        path = obj(tool.get('rawInput')).get('Path')
        if not isinstance(path,str):
            return False
        # The displayed title can be relative. Authorize only the actual
        # absolute tool argument, not the UI title or reported locations.
        target = Path(path)
        return (target.is_absolute() and '..' not in target.parts
                and safe_path(self._skills_root,self.state_dir,path,exists=True) is not None)

    async def _approval(self,params,rid,turn):
        if (not turn or turn.cancelled or turn.error or params.get('sessionId')!=self.native_id
                or self.mode not in _SAFE_MODES):
            await self.rpc.reply(rid,_CANCELLED)
            return
        tool = obj(params.get('toolCall'))
        options = items(params.get('options'))
        once = None
        rows = []
        seen = set()
        for raw in options:
            row = obj(raw)
            option,label,kind = row.get('optionId'),row.get('name'),row.get('kind')
            if (kind in _APPROVAL_KINDS and isinstance(option,str) and 0<len(option)<=120
                    and isinstance(label,str) and option not in seen):
                seen.add(option)
                result = {'outcome':{'outcome':'selected','optionId':option}}
                rows.append((option,label,result))
                if kind=='allow_once' and once is None:
                    once = result
        if once is not None and len(seen)==len(options) and self._is_skill_read(tool):
            await self.rpc.reply(rid,once)
            return
        info = self._tool_info(tool)
        title = info.get('title','Agy 请求原生权限')
        if info.get('path'):
            title += '\n' + info['path']
        if command := obj(info.get('arguments')).get('command'):
            title += '\n' + command
        await self.approvals.offer(rid,title,rows,_CANCELLED,info.get('path'))


class AgyProvider:
    id = 'agy'
    commands = ('agy.exe','agy') if os.name=='nt' else ('agy',)
    capabilities = dict.fromkeys(('streaming','modelSelection','modelSwitch','thinkingLevel','tools','approval',
                                  'contextUsage','resume','fork','interrupt','steer','fileReferences','images','cost'),True)
    fields = [config_field('model','模型',kind='string',apply='immediate'),
              config_field('thinking','思考强度',apply='immediate'),
              config_field('mode','原生权限模式',options=((m,m) for m in _SAFE_MODES),apply='immediate')]

    async def open(self,executable,cwd,state_dir,native_id,config,emit):
        cfg = _config(config)
        cwd,state_dir = roots(cwd,state_dir)
        exe = Path(executable)
        if native_id is not None:
            binding('agy',state_dir,cwd,exe,native_id)
        child = await launch(exe,_ARGS,cwd=cwd)
        driver = AgyDriver(child,exe,cwd,state_dir,emit)
        try:
            await driver.initialise(native_id,cfg)
            return driver
        except BaseException:
            with suppress(NativeError):
                await driver.close()
            raise


PROVIDER = AgyProvider()
