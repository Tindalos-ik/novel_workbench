"""Native OMP RPC UI driver. All paths and executable selection belong to the backend."""

import asyncio
import base64
import binascii
import gzip
import json
import math
import os
import re
import stat
from collections.abc import Awaitable, Callable
from contextlib import suppress
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from tempfile import NamedTemporaryFile
from uuid import uuid4

from ..process import ChildProcess, ProcessError
from ._omp_wire import PHYSICAL, OmpError, Rpc

_UUID = re.compile(r'[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}')
_SELECTOR = re.compile(r'[a-zA-Z0-9][\w.-]*/[a-zA-Z0-9][\w./+-]{0,190}', re.ASCII)
_LEVELS = ('off', 'minimal', 'low', 'medium', 'high', 'xhigh', 'max', 'auto')
_TOOLS = frozenset(('read', 'write', 'edit'))
_APPROVAL = re.compile(r'Allow tool: (read|write|edit)(?:\n|$)')
_DEFAULT_APPROVAL = 'always-ask'
_APPROVAL_MODES = {
    _DEFAULT_APPROVAL: '普通读取自动放行；写入与执行请求审批',
    'always-ask-cached': '无授权的文件读取也请求审批；原生授权可被记住',
}
_MIN_COST, _MAX_COST = 0.01, 100
_STARTUP_FIELDS = frozenset(('approvalMode', 'maxCost'))
# RPC v2's prompt_result exposes numeric HTTP status. A transient flag alone
# cannot distinguish transport, service, or quota failures.
_HTTP_FAILURES = {
    401: 'auth_required', 403: 'access_denied', 404: 'model_unavailable', 410: 'model_unavailable',
    408: 'timeout', 429: 'quota', 502: 'network', 503: 'network', 504: 'timeout',
}
_IMAGE_TYPES = {'image/png', 'image/jpeg', 'image/webp', 'image/gif'}
_TOKEN_KEYS = ('input', 'output', 'cacheRead', 'cacheWrite', 'total')
_TURN_TIMEOUT = 600
_APPROVAL_TIMEOUT = 90
# Only fixed code-controlled settings reach this file. OMP continues to enforce
# its own operator policies (including explicit denies), not a Workbench policy map.
_OVERLAY = '''advisor:
  enabled: false
providers:
  cacheWarming: off
retry:
  enabled: false
images:
  describeForTextModels: false
workspace:
  additionalDirectories: []
'''

# Never surface provider diagnostics, wire snapshots, credentials or unclassified
# thinking. Free-form public text also gets a conservative common-secret filter.
_SPECIAL = re.compile(r'[\x00-\x08\x0b-\x1f\x7f-\x9f\ud800-\udfff]')
_MARKERS = ('bearer ', 'basic ', 'authorization:', 'proxy-authorization:', 'api_key=', 'api_key:',
            'api-key:', 'apikey:', 'access_token=', 'access_token:', 'refresh_token=', 'refresh_token:',
            'password=', 'password:', 'secret=', 'secret:', 'sk-', 'ghp_', 'gho_', 'github_pat_', 'eyj')
_MARKER = re.compile('|'.join(re.escape(x) for x in _MARKERS), re.I)
_PREFIXES = {word[:n] for word in _MARKERS for n in range(1, len(word))}
_TAIL = max(map(len, _PREFIXES))
_TERMINATOR = re.compile(r'[\s,;"\'<>\]}]')
_SEP = ' \t\"\''
_MASK = '[已隐藏]'


class _Mask:
    """Mask common secret forms even if a provider splits the key across deltas."""

    def __init__(self):
        self.tail = ''
        self.hiding = False
        self.waiting = False
        self.header = False

    def feed(self, text: str, *, final=False) -> str:
        text = self.tail + _SPECIAL.sub('', text.replace('\r\n', '\n'))
        self.tail = ''
        output = []
        while text:
            if self.header:
                end = text.find('\n')
                if end < 0:
                    break
                self.header = False
                text = text[end:]
            if self.hiding:
                if self.waiting:
                    text = text.lstrip(_SEP)
                    if not text:
                        break
                    self.waiting = False
                end = _TERMINATOR.search(text)
                if end is None:
                    break
                self.hiding = False
                text = text[end.start():]
            found = _MARKER.search(text)
            if found:
                output.extend((text[:found.start()], _MASK))
                # Header contents (e.g. Authorization: Bearer …) end at a newline.
                if 'authorization:' in found[0].lower():
                    self.header = True
                    text = text[found.end():]
                    continue
                self.hiding = self.waiting = True
                text = text[found.end():]
                continue
            if not final:
                tail = text[-_TAIL:].lower()
                for size in range(len(tail), 0, -1):
                    if tail[-size:] in _PREFIXES:
                        self.tail, text = text[-size:], text[:-size]
                        break
            output.append(text)
            break
        return ''.join(output)


def _visible(value, limit=None) -> str:
    if not isinstance(value, str):
        return ''
    # Bound previews before regex work. Full final replies retain the wire bounds.
    return _Mask().feed(value if limit is None else value[:limit], final=True)


def _obj(value) -> dict:
    return value if isinstance(value, dict) else {}


def _list(value) -> list:
    return value if isinstance(value, list) else []


def _integer(value):
    return value if type(value) is int and 0 <= value <= 2**53 - 1 else None


def _number(value):
    if type(value) is int:
        return _integer(value)
    return value if type(value) is float and math.isfinite(value) and value >= 0 else None


def _model_id(value) -> tuple[str, str]:
    if not isinstance(value, str) or len(value) > 250 or not _SELECTOR.fullmatch(value):
        raise OmpError('模型必须使用原生 provider/model-id。')
    return tuple(value.split('/', 1))


def _model(value, *, current=False) -> dict | None:
    raw = _obj(value)
    provider, model = raw.get('provider'), raw.get('id')
    if not isinstance(provider, str) or not isinstance(model, str):
        return None
    selector = f'{provider}/{model}'
    if len(selector) > 250 or not _SELECTOR.fullmatch(selector):
        return None
    result = {'id': selector, 'provider': provider, 'label': _visible(raw.get('name'), 160) or model,
              'isDefault': current}
    modalities = [item for item in _list(raw.get('input')) if item in ('text', 'image')]
    if modalities:
        result['modalities'] = modalities
    levels = _obj(raw.get('thinking')).get('efforts')
    if isinstance(levels, list):
        result['efforts'] = [value for value in levels if value in _LEVELS]
    return result


def _config(config) -> dict:
    if not isinstance(config, dict) or config.keys() - {'model', 'thinking', 'autoCompaction'} - _STARTUP_FIELDS:
        raise OmpError('OMP 配置含不支持的字段。', code='invalid_input')
    mode = config.get('approvalMode', _DEFAULT_APPROVAL)
    if not isinstance(mode, str) or mode not in _APPROVAL_MODES:
        raise OmpError('OMP 只支持两种原生询问审批模式。', code='invalid_input')
    if (cost := config.get('maxCost')) is not None:
        if type(cost) not in (int, float) or not _MIN_COST <= cost <= _MAX_COST:
            raise OmpError('OMP 估算费用上限必须在 0.01 至 100 美元之间。', code='invalid_input')
    result = {key: val for key, val in config.items() if val is not None}
    if 'model' in result:
        _model_id(result['model'])
    if 'thinking' in result and result['thinking'] not in _LEVELS:
        raise OmpError('OMP 思考强度无效。')
    if 'autoCompaction' in result and type(result['autoCompaction']) is not bool:
        raise OmpError('OMP 自动压缩必须为布尔值。')
    return result


def _within(root: Path, value, *, strict=False) -> Path | None:
    if (not isinstance(value, str) or not value or len(value) > 4096
            or any(ord(char) < 32 for char in value) or '://' in value):
        return None
    try:
        path = Path(os.path.abspath(root / value))
        if path == root or not path.is_relative_to(root):
            return None
        # Reject paths that cross folder links or reparse points, including
        # junctions, even when the target would still be inside the project.
        for part in (path, *path.parents):
            if part == root:
                break
            try:
                info = part.lstat()
            except FileNotFoundError:
                if strict:
                    return None
                continue
            if (stat.S_ISLNK(info.st_mode) or getattr(info, 'st_file_attributes', 0) & 0x400
                    or stat.S_ISREG(info.st_mode) and info.st_nlink != 1):
                return None
        return path if path.resolve(strict=strict) == path else None
    except (ValueError, OSError, RuntimeError):
        return None


def _session_path(path, state_dir, native_id):
    file = _within(state_dir, path)
    if (file is None or file.parent != state_dir
            or not file.name.endswith((f'_{native_id}.jsonl', f'_{native_id}.jsonl.gz'))):
        raise OmpError('OMP 会话文件不在受信会话目录中。')
    return file


def _resume_file(state_dir: Path, cwd: Path, native_id: str) -> Path:
    if not isinstance(native_id, str) or not _UUID.fullmatch(native_id):
        raise OmpError('原生 OMP 会话 ID 无效。')
    try:
        files = [file for pattern in (f'*_{native_id}.jsonl', f'*_{native_id}.jsonl.gz')
                 for file in state_dir.glob(pattern)]
        if len(files) != 1:
            raise OmpError('受信目录中找不到唯一的 OMP 原生会话。')
        file = _session_path(str(files[0]), state_dir, native_id)
        if not file.is_file():
            raise OmpError('OMP 原生会话并非普通文件。')
        opener = gzip.open if file.suffix == '.gz' else open
        with opener(file, 'rb') as stream:
            def record(limit):
                line = stream.readline(limit + 1)
                if len(line) > limit or not line.endswith(b'\n'):
                    raise OmpError('OMP 会话头不完整或过长。')
                return _obj(json.loads(line.decode('utf-8')))

            # v19 reserves a first-line slot for the mutable title. The
            # immutable session ID/cwd are in the record immediately after it.
            header = record(65536)
            if header.get('type') == 'title' and header.get('v') == 1:
                header = record(65536)
        origin = header.get('cwd')
        if (header.get('type') != 'session' or header.get('id') != native_id
                or not isinstance(origin, str) or not Path(origin).is_absolute()
                or Path(origin).resolve(strict=True) != cwd):
            raise OmpError('OMP 原生会话与当前项目不匹配。')
        return file
    except (ValueError, OSError, RuntimeError, EOFError) as error:
        if isinstance(error, OmpError):
            raise
        raise OmpError('无法读取当前项目的 OMP 会话头。') from None


def _fields(levels=_LEVELS):
    return [
        {'id': 'model', 'label': '模型', 'type': 'string', 'options': [], 'default': None,
         'apply': 'nextTurn', 'allowCustom': True, 'description': 'OMP 原生 provider/model-id。'},
        {'id': 'thinking', 'label': '思考强度', 'type': 'select',
         'options': [{'value': level, 'label': level} for level in levels], 'default': None,
         'apply': 'nextTurn', 'description': '按当前模型发现，下轮使用。'},
        {'id': 'autoCompaction', 'label': '自动压缩', 'type': 'boolean', 'options': [], 'default': False,
         'apply': 'immediate', 'description': '原生会话内开启自动上下文压缩。'},
        {'id': 'approvalMode', 'label': '原生审批', 'type': 'select', 'default': _DEFAULT_APPROVAL,
         'options': [{'value': mode, 'label': label} for mode, label in _APPROVAL_MODES.items()],
         'apply': 'restart', 'description': '重连后生效；由 OMP 执行原生权限规则，不是沙箱。'},
        {'id': 'maxCost', 'label': 'OMP 单会话估算费用上限（USD）', 'type': 'number',
         'min': _MIN_COST, 'max': _MAX_COST, 'default': None, 'apply': 'restart',
         'description': '留空不覆盖原生设置。到限不发新模型请求；在途请求仍可能超出，不是账单上限。'},
    ]


def _text_and_images(text, attachments, model):
    if not isinstance(text, str) or not isinstance(attachments, (list, tuple)) or len(attachments) > 4:
        raise OmpError('OMP 消息或附件无效。')
    if not text.strip() and not attachments:
        raise OmpError('OMP 消息不能为空。')
    # OMP routes slash/skill commands and model mentions inside prompt. This API
    # is ordinary chat; privileged operations have separate typed endpoints.
    if text.lstrip().startswith(('/', '^')):
        raise OmpError('工作台消息不接受 OMP 命令或开头的模型切换指令。')
    if len(text) >= PHYSICAL:
        raise OmpError('OMP 消息超过单行上限。')
    if attachments and (not model or 'image' not in model.get('modalities', ())):
        raise OmpError('当前 OMP 模型未声明图片输入。')
    images = []
    encoded_length = 0
    for image in attachments:
        if (not isinstance(image, dict) or image.keys() - {'type', 'name', 'mimeType', 'data'}
                or image.get('type') != 'image' or image.get('mimeType') not in _IMAGE_TYPES
                or not isinstance(image.get('data'), str)):
            raise OmpError('OMP 仅接受已验证的内联图片，不接受上传路径。')
        data, mime = image['data'], image['mimeType']
        encoded_length += len(data)
        if encoded_length >= PHYSICAL:
            raise OmpError('OMP 图片超过 JSONL 输入上限；请缩小图片。')
        try:
            raw = base64.b64decode(data, validate=True)
        except (ValueError, binascii.Error):
            raise OmpError('OMP 图片 Base64 无效。') from None
        signatures = {
            'image/png': raw.startswith(b'\x89PNG\r\n\x1a\n'), 'image/jpeg': raw.startswith(b'\xff\xd8\xff'),
            'image/gif': raw.startswith((b'GIF87a', b'GIF89a')),
            'image/webp': raw.startswith(b'RIFF') and raw[8:12] == b'WEBP',
        }
        if not signatures[mime]:
            raise OmpError('OMP 图片内容与声明格式不符。')
        images.append({'type': 'image', 'mimeType': mime, 'data': data})
    return {'message': text, 'images': images} if images else {'message': text}


def _context(value) -> dict:
    raw = _obj(value)
    context = {out: n for src, out in (('tokens', 'usedTokens'), ('contextWindow', 'maxTokens'))
               if (n := _integer(raw.get(src))) is not None}
    if context:
        context['estimated'] = True
    return context


def _tokens(value, *, msg=False) -> dict:
    raw = _obj(value)
    return {key: n for key in _TOKEN_KEYS
            if (n := _integer(raw.get('totalTokens' if msg and key == 'total' else key))) is not None}


@dataclass
class _Turn:
    id: str
    result: asyncio.Future
    settled: asyncio.Event = field(default_factory=asyncio.Event)
    tokens: dict | None = None
    cost: int | float | None = None
    samples: int = 0
    cancelled: bool = False
    approval_expired: bool = False

    def add(self, usage):
        if not isinstance(usage, dict):
            self.samples += 1
            self.tokens = {}
            self.cost = None
            return
        tokens = _tokens(usage, msg=True)
        cost = _number(_obj(usage.get('cost')).get('total'))
        if not self.samples:
            self.tokens, self.cost = tokens, cost
        else:
            self.tokens = {key: count + tokens[key] for key, count in self.tokens.items() if key in tokens}
            self.cost = self.cost + cost if self.cost is not None and cost is not None else None
        self.samples += 1


@dataclass
class _Approval:
    options: dict[str, str]
    deadline: float
    timer: asyncio.Task | None = None


class OmpDriver:
    def __init__(self, child, cwd, state_dir, overlay, emit: Callable[[str, dict], Awaitable[None]], *, startup):
        self.cwd, self.state_dir, self.overlay, self.emit = cwd, state_dir, overlay, emit
        self._startup = startup
        self.native_id: str | None = None
        self.model: dict | None = None
        self._turn: _Turn | None = None
        self._operation = asyncio.Lock()
        self._approvals: dict[str, _Approval] = {}
        self._messages: dict[str, dict[int, _Mask]] = {}
        self._calls: dict[str, tuple[str, str | None]] = {}
        self._prefix = uuid4().hex
        self._closing: asyncio.Task | None = None
        self.rpc = Rpc(child, self._event, self._disconnected)

    async def initialise(self, native_id, config):
        await self.rpc.handshake()
        projection = await self.rpc.request('set_event_filter', events=[
            'message_start', 'message_update', 'message_end', 'tool_execution_start', 'tool_execution_update',
            'tool_stream_update', 'tool_execution_end', 'queue_update', 'manual_compaction_start',
            'manual_compaction_end', 'auto_compaction_start', 'auto_compaction_end', 'notice',
        ], messageUpdates='delta')
        if _obj(projection).get('messageUpdates') != 'delta':
            raise OmpError('OMP 未启用可验证的增量消息协议。')
        raw = await self._raw_state()
        file = self._bind(raw, native_id)
        if native_id is None and not file.is_file():
            # OMP's initial launch is lazy; /new materializes a real native
            # header without a model prompt. Never bind an ID we cannot resume.
            if _obj(await self.rpc.request('new_session')).get('cancelled') is not False:
                raise OmpError('OMP 未建立可恢复的原生会话。')
            raw = await self._raw_state()
            file = self._bind(raw)
            if not file.is_file():
                raise OmpError('OMP 未保存原生会话头。')
        if native_id is None and config.get('model') and config['model'] != _obj(self.model).get('id'):
            raise OmpError('OMP 未加载指定模型；未发出模型请求。')
        # Resolve the saved model first. An explicit workbench preference can
        # then be applied to that restored conversation, never as a fallback
        # for an unavailable saved model.
        settings = {**config, 'autoCompaction': config.get('autoCompaction', False)}
        await self._configure(settings, raw=raw)

    def _bind(self, raw, expected=None):
        value = raw.get('sessionId')
        if not isinstance(value, str) or not _UUID.fullmatch(value) or expected is not None and value != expected:
            raise OmpError('OMP 返回的原生会话身份不匹配。')
        file = _session_path(raw.get('sessionFile'), self.state_dir, value)
        self.native_id = value
        return file

    async def _raw_state(self):
        value = await self.rpc.request('get_state')
        if not isinstance(value, dict):
            raise OmpError('OMP 返回了无效状态。')
        self.model = _model(value.get('model'), current=True)
        return value

    @staticmethod
    def _levels(value):
        return [level for level in _list(value.get('thinkingLevels')) if level in _LEVELS]

    def _validate_effort(self, effort, raw):
        if effort is not None and effort not in self._levels(raw):
            raise OmpError('当前 OMP 模型不支持该思考强度。')

    def _state(self, raw):
        busy = self._turn is not None or bool(raw.get('isStreaming') or raw.get('isCompacting'))
        # RPC get_state has no approval-mode/cost-limit readback. These are
        # the validated overrides supplied to this particular native process.
        values = {**self._startup, 'autoCompaction': raw.get('autoCompactionEnabled') is True}
        if self.model:
            values['model'] = self.model['id']
        if (effort := raw.get('configuredThinkingLevel', raw.get('thinkingLevel'))) in _LEVELS:
            values['thinking'] = effort
        steerable = self._turn is not None and not (self._turn.cancelled or self._turn.result.done())
        actions = {'compact': not busy and bool(raw.get('messageCount')),
                   'fork': not busy and bool(raw.get('messageCount')), 'queue': steerable, 'steer': steerable}
        return {'values': values, 'model': self.model, 'modelId': values.get('model'),
                'thinkingLevel': values.get('thinking'), 'fields': _fields(self._levels(raw)),
                'actions': actions, 'context': _context(raw.get('contextUsage'))}

    async def send(self, text, attachments):
        if self._operation.locked():
            raise OmpError('OMP 已有进行中的任务或配置操作。')
        async with self._operation:
            content = _text_and_images(text, attachments, self.model)
            turn = _Turn(self.rpc.next_id(), asyncio.get_running_loop().create_future())
            self._turn = turn
            try:
                async with asyncio.timeout(_TURN_TIMEOUT):
                    ack = await self.rpc.request('prompt', rid=turn.id, timeout=35, **content)
                    if _obj(ack).get('agentInvoked') is False:
                        raise OmpError('OMP 将此输入作为本地命令处理，未运行模型。')
                    result = await asyncio.shield(turn.result)
                    if isinstance(result, OmpError):
                        raise result
                    if result.get('sessionSettled') is not True:
                        await turn.settled.wait()
                    if self.rpc.error:
                        raise self.rpc.error
                    try:
                        if turn.approval_expired:
                            raise OmpError('OMP 审批超时，未授予许可。', code='timeout')
                        self._check_outcome(result, cancelled=turn.cancelled)
                    except OmpError:
                        # Even a rejected or cancelled turn can have billed tool
                        # iterations. Never let a failed query hide its outcome.
                        with suppress(OmpError):
                            await self._publish_metrics(turn)
                        raise
                    await self._publish_metrics(turn)
            except TimeoutError:
                with suppress(OmpError):
                    await self.close()
                raise OmpError('OMP 回合超时，已关闭进程，未重发请求。', code='timeout') from None
            except asyncio.CancelledError:
                with suppress(OmpError):
                    await self.close()
                raise
            except OmpError:
                if self.rpc.error:
                    with suppress(OmpError):
                        await self.close()
                raise
            finally:
                self._turn = None
                await self._clear_approvals('cancelled')
                self._messages.clear()
                self._calls.clear()

    @staticmethod
    def _check_outcome(result, *, cancelled=False):
        status = result.get('status')
        if status == 'aborted' or cancelled:
            raise OmpError('OMP 回合已取消。')
        if status == 'completed' and result.get('agentInvoked') is True:
            return
        error = _obj(result.get('error')) if status == 'error' else {}
        # 19.4.7 exports exactly one non-HTTP prompt error code: cost_cap.
        # Do not infer anything from provider messages, arbitrary codes or retryable.
        code = ('cost_cap' if error.get('code') == 'cost_cap' else
                _HTTP_FAILURES.get(_integer(error.get('httpStatus')), 'omp_error'))
        raise OmpError('OMP 未收到成功的模型回合终态。', code=code)

    async def cancel(self):
        turn = self._turn
        if (turn is None or turn.cancelled or turn.settled.is_set()
                or turn.result.done() and _obj(turn.result.result()).get('sessionSettled') is True):
            return
        turn.cancelled = True
        try:
            # Plain abort can start a new turn with stranded steers. A Stop
            # request must not deliver already queued input after cancellation.
            await self.rpc.request('abort_and_restore_queue', timeout=15)
        except OmpError:
            await self.close()
            raise
        finally:
            await self._clear_approvals('cancelled')

    async def close(self):
        if self._closing is None:
            self._closing = asyncio.create_task(self._close())
        await asyncio.shield(self._closing)

    async def _close(self):
        try:
            await self.rpc.close()
        finally:
            await self._clear_approvals('cancelled')
            with suppress(OSError):
                self.overlay.unlink(missing_ok=True)

    async def action(self, name, data):
        if not isinstance(data, dict):
            raise OmpError('OMP 操作参数无效。')
        if name == 'state' and not data:
            return self._state(await self._raw_state())
        if name == 'models' and not data:
            models = _list(_obj(await self.rpc.request('get_available_models', timeout=25)).get('models'))
            selected = _obj(self.model).get('id')
            rows = []
            for raw in models:
                row = _model(raw)
                if row is not None:
                    row['isDefault'] = row['id'] == selected
                    rows.append(row)
            return {'models': rows}
        if name in ('queue', 'steer') and data.keys() == {'text'}:
            if self._turn is None or self._turn.result.done() or self._turn.cancelled:
                raise OmpError('OMP 没有可排队或追加的活动回合。')
            content = _text_and_images(data['text'], [], self.model)
            await self.rpc.request('follow_up' if name == 'queue' else 'steer', **content)
            return {'accepted': True}
        if name not in ('configure', 'compact', 'fork'):
            raise OmpError('OMP 不支持该操作或参数。')
        if self._operation.locked():
            raise OmpError('OMP 会话在忙，请等待当前操作结束。')
        async with self._operation:
            if name == 'configure':
                if data.keys() == {'values'}:
                    data = data['values']
                config = _config(data)
                if _STARTUP_FIELDS.intersection(config):
                    raise OmpError('OMP 原生审批或费用上限需要重连后生效。', code='restart_required')
                return await self._configure(config)
            if name == 'compact':
                if data.keys() - {'customInstructions'}:
                    raise OmpError('OMP 压缩参数无效。')
                focus = data.get('customInstructions')
                if focus is not None and (not isinstance(focus, str) or len(focus) > 8192):
                    raise OmpError('OMP 压缩指示无效或过长。')
                result = await self.rpc.request('compact', timeout=180, **data)
                await self._publish_metrics()
                return self._compaction_result(result)
            if data:
                raise OmpError('OMP 只开放整会话分叉，不支持按工作台消息分叉。')
            source = self.native_id
            result = await self.rpc.request('fork')
            if _obj(result).get('cancelled') is not False:
                raise OmpError('OMP 拒绝分叉当前会话。')
            self._bind(await self._raw_state())
            if self.native_id == source:
                raise OmpError('OMP 分叉没有产生新的会话 ID。')
            return {'nativeId': self.native_id}

    async def _configure(self, config, *, raw=None):
        if raw is None:
            raw = await self._raw_state()
        changed = False
        effort = config.get('thinking')
        selector = config.get('model')
        if selector and selector != _obj(self.model).get('id'):
            provider, model = _model_id(selector)
            if effort is not None:
                picker = _obj(await self.rpc.request('get_model_picker', query=selector, limit=20))
                row = next((v for v in _list(picker.get('rows'))
                            if _obj(v).get('provider') == provider and v.get('id') == model), None)
                if effort not in _list(_obj(row).get('thinking')):
                    raise OmpError('目标 OMP 模型不支持该思考强度。')
            await self.rpc.request('set_model', provider=provider, modelId=model,
                                   **({'thinkingLevel': effort} if effort is not None else {}))
            changed = True
        elif effort is not None:
            self._validate_effort(effort, raw)
            if effort != raw.get('configuredThinkingLevel', raw.get('thinkingLevel')):
                await self.rpc.request('set_thinking_level', level=effort)
                changed = True
        if 'autoCompaction' in config and config['autoCompaction'] is not raw.get('autoCompactionEnabled'):
            await self.rpc.request('set_auto_compaction', enabled=config['autoCompaction'])
            changed = True
        if changed:
            raw = await self._raw_state()
        if selector and _obj(self.model).get('id') != selector:
            raise OmpError('OMP 未切换到所选模型。')
        return self._state(raw)

    async def _publish_metrics(self, turn=None):
        raw = await self._raw_state()
        context = _context(raw.get('contextUsage'))
        if context:
            await self.emit('context.update', context)
        stats = _obj(await self.rpc.request('get_session_stats'))
        usage = {}
        if turn and turn.tokens:
            usage['turn'] = turn.tokens
        if tokens := _tokens(stats.get('tokens')):
            usage['session'] = tokens
        if (cost := _number(stats.get('cost'))) is not None:
            usage['cost'] = {'amount': cost, 'currency': 'USD', 'estimated': True, 'scope': 'session'}
        if usage:
            await self.emit('usage.update', usage)
        if turn and turn.cost is not None:
            await self.emit('usage.update', {**usage, 'cost': {
                'amount': turn.cost, 'currency': 'USD', 'estimated': True, 'scope': 'turn',
            }})

    async def _disconnected(self, error):
        turn = self._turn
        if turn:
            if not turn.result.done():
                turn.result.set_result(error)
            turn.settled.set()
        await self._clear_approvals('cancelled')
        with suppress(OSError):
            self.overlay.unlink(missing_ok=True)
        if self._closing is None:
            await self.emit('process.exit', {})

    async def _event(self, frame):
        kind = frame['type']
        turn = self._turn
        if kind == 'prompt_result':
            if turn and frame.get('id') == turn.id and not turn.result.done():
                turn.result.set_result(frame)
        elif kind == 'session_settled':
            if turn and turn.result.done():
                turn.settled.set()
        elif kind.startswith('message_'):
            await self._message(kind, frame)
        elif kind.startswith('tool_execution_') or kind == 'tool_stream_update':
            await self._tool(kind, frame)
        elif kind == 'extension_ui_request':
            await self._approval(frame)
        elif kind == 'queue_update':
            items = [{'text': _visible(item, 8000)} for k in ('steering', 'followUp')
                     for item in _list(frame.get(k)) if isinstance(item, str)]
            await self.emit('queue.update', {'items': items})
        elif kind in ('manual_compaction_start', 'auto_compaction_start'):
            await self.emit('compaction.start', {'status': 'running', 'automatic': kind.startswith('auto_')})
        elif kind in ('manual_compaction_end', 'auto_compaction_end'):
            result = self._compaction_result(frame.get('result'))
            outcome = ('cancelled' if frame.get('aborted') else 'skipped' if frame.get('skipped')
                       else 'completed' if isinstance(frame.get('result'), dict) else 'failed')
            await self.emit('compaction.end', {'status': outcome, 'outcome': outcome,
                                               'skipped': outcome == 'skipped', 'aborted': outcome == 'cancelled',
                                               'automatic': kind.startswith('auto_'), **result})
        elif kind == 'notice' and frame.get('source') == 'session-persistence':
            await self.emit('notice', {'level': 'error', 'message': 'OMP 原生历史未能保存。'})
        elif kind == 'rpc_frame_error':
            raise OmpError('OMP 超出逻辑帧上限，无法无损恢复本轮输出。')

    @staticmethod
    def _compaction_result(result):
        raw = _obj(result)
        return {key: count for key in ('tokensBefore', 'tokensAfter')
                if (count := _integer(raw.get(key))) is not None}

    async def _message(self, kind, frame):
        msg, mid = _obj(frame.get('message')), frame.get('messageId')
        # Workbench already stores user text, before OMP appends references.
        if msg.get('role') != 'assistant' or not isinstance(mid, str) or not re.fullmatch(r'msg-\d{1,18}', mid):
            return
        display_id = f'{self._prefix}:{mid}'
        common = {'role': 'assistant', 'messageId': display_id}
        if kind == 'message_start':
            if mid not in self._messages:
                self._messages[mid] = {}
                await self.emit('message.start', common)
        elif kind == 'message_update':
            event = _obj(frame.get('assistantMessageEvent'))
            index, delta = _integer(event.get('contentIndex')), event.get('delta')
            if mid in self._messages and index is not None:
                masks = self._messages[mid]
                if event.get('type') == 'text_delta' and isinstance(delta, str):
                    mask = masks.get(index)
                    if mask is None:
                        mask = masks[index] = _Mask()
                    if text := mask.feed(delta):
                        await self.emit('text.delta', {**common, 'text': text})
                elif event.get('type') == 'text_end' and (mask := masks.pop(index, None)):
                    if tail := mask.feed('', final=True):
                        await self.emit('text.delta', {**common, 'text': tail})
        elif kind == 'message_end' and mid in self._messages:
            for mask in self._messages.pop(mid).values():
                if tail := mask.feed('', final=True):
                    await self.emit('text.delta', {**common, 'text': tail})
            blocks = _list(msg.get('content'))
            for raw in blocks:
                block = _obj(raw)
                # Earlier reasoning events don't prove whether the block will be
                # a public summary. Only the finalized OMP summary bit does.
                if block.get('type') == 'thinking' and block.get('summary') is True and not block.get('redacted'):
                    if text := _visible(block.get('thinking'), 16000):
                        await self.emit('reasoning.summary', {'messageId': display_id, 'text': text})
            text = ''.join(block['text'] for raw in blocks if (block := _obj(raw)).get('type') == 'text'
                           and isinstance(block.get('text'), str))
            if self._turn:
                self._turn.add(msg.get('usage'))
            await self.emit('message.end', {**common, 'text': _visible(text)})

    def _file(self, value, *, exists=False):
        file = _within(self.cwd, value, strict=exists)
        if file is None or file.is_relative_to(self.state_dir) or exists and not file.is_file():
            return None
        relative = file.relative_to(self.cwd)
        if any(part.casefold() in {'.git', '.omp', '.ssh', '.aws', '.codex'}
               or part.casefold().startswith('.env') for part in relative.parts):
            return None
        if relative.name.casefold() in {'auth.json', 'auth.sqlite', 'credentials.json', 'secrets.yml', 'secrets.yaml'}:
            return None
        return relative.as_posix()

    async def _tool(self, kind, frame):
        cid, tool = frame.get('toolCallId'), frame.get('toolName')
        if not isinstance(cid, str) or not re.fullmatch(r'[a-zA-Z0-9_.:|/-]{1,256}', cid):
            return
        common = {'toolCallId': f'{self._prefix}:{cid}'}
        if kind == 'tool_execution_start':
            if tool not in _TOOLS or cid in self._calls:
                return
            args = _obj(frame.get('args'))
            path = self._file(args.get('path'), exists=tool == 'read')
            self._calls[cid] = (tool, path)
            public_args = {'path': path} if path else {}
            if path and tool == 'write' and isinstance(args.get('content'), str):
                public_args['content'] = _visible(args['content'], 8000)
            await self.emit('tool.start', {**common, 'name': tool, 'arguments': public_args})
            return
        known = self._calls.get(cid)
        if known is None:
            return
        tool, path = known
        result = _obj(frame.get('result', frame.get('partialResult')))
        if kind != 'tool_execution_end':
            data = {**common, 'name': tool}
            if path:
                data['result'] = self._tool_text(result)
            await self.emit('tool.update', data)
            return
        del self._calls[cid]
        is_error = frame.get('isError') is not False
        details = _obj(result.get('details'))
        content = self._tool_text(result) if path else ''
        if is_error:
            content = '工具调用被拒绝或执行失败。'
        data = {**common, 'name': tool, 'isError': is_error}
        if content:
            data['result'] = content
        await self.emit('tool.end', data)
        if tool == 'read' and path and not is_error:
            await self.emit('file.change', {'path': path, 'operation': 'read'})
        elif tool == 'write' and not is_error and not details.get('touchesNoFiles'):
            if target := self._file(details.get('resolvedPath'), exists=True):
                await self.emit('file.change', {'path': target, 'operation': 'write'})
        elif tool == 'edit':
            per_file = _list(details.get('perFileResults'))
            if not per_file and not is_error:
                per_file = [details]
            for raw in per_file:
                obj = _obj(raw)
                if obj.get('isError') or not (obj.get('diff') or obj.get('diffOmitted')
                                             or obj.get('op') in ('create', 'delete') or obj.get('move')):
                    continue
                op = obj.get('op') if obj.get('op') in ('create', 'delete') else 'edit'
                if obj.get('move') or obj.get('sourcePath'):
                    op = 'move'
                if target := self._file(obj.get('move') or obj.get('path'), exists=op != 'delete'):
                    await self.emit('file.change', {'path': target, 'operation': op})

    @staticmethod
    def _tool_text(result):
        return _visible('\n'.join(block['text'][:8000] for raw in _list(result.get('content'))[:4]
                                  if (block := _obj(raw)).get('type') == 'text'
                                  and isinstance(block.get('text'), str)), 8000)

    async def _approval(self, frame):
        method, ident = frame.get('method'), frame.get('id')
        if method == 'cancel':
            target = frame.get('targetId')
            if isinstance(target, str):
                await self._resolve_approval(target, 'cancelled')
            return
        if not isinstance(ident, str) or not re.fullmatch(r'[a-zA-Z0-9_.:-]{1,120}', ident):
            return
        if method not in {'select', 'confirm', 'input', 'editor', 'ask', 'form'}:
            return  # Fire-and-forget UI, including login links, is not workbench UI.
        title = frame.get('title')
        labels = _list(frame.get('options'))
        if (method != 'select' or not isinstance(title, str) or not _APPROVAL.match(title)
                or not labels or len(labels) > 12 or 'Deny' not in labels
                or any(not isinstance(x, str) or not x or len(x) > 512 for x in labels)):
            await self.rpc.send({'type': 'extension_ui_response', 'id': ident, 'cancelled': True})
            return
        if ident in self._approvals:
            raise OmpError('OMP 重复使用尚未结算的审批 ID。')
        native_timeout = _number(frame.get('timeout'))
        seconds = min(_APPROVAL_TIMEOUT, native_timeout / 1000) if native_timeout is not None else _APPROVAL_TIMEOUT
        deadline = asyncio.get_running_loop().time() + seconds
        approval = self._approvals[ident] = _Approval({str(i): label for i, label in enumerate(labels)}, deadline)
        await self.emit('approval.request', {
            'requestId': ident, 'description': _visible(title, 10000),
            'options': [{'id': key, 'label': _visible(label, 512)} for key, label in approval.options.items()],
            'expiresAt': (datetime.now(UTC) + timedelta(seconds=seconds)).isoformat(),
            'timeoutMs': int(seconds * 1000),
        })
        if self._approvals.get(ident) is approval:
            approval.timer = asyncio.create_task(self._expire(ident, max(0, deadline - asyncio.get_running_loop().time())))

    async def approve(self, request_id, option_id):
        approval = self._approvals.get(request_id) if isinstance(request_id, str) else None
        if approval is None:
            raise OmpError('OMP 审批已失效。')
        if asyncio.get_running_loop().time() >= approval.deadline:
            await self._expire(request_id, 0)
            raise OmpError('OMP 审批已过期。')
        value = approval.options.get(option_id) if isinstance(option_id, str) else None
        if value is None:
            raise OmpError('不是当前 OMP 审批的有效选项。')
        self._take_approval(request_id)
        try:
            await self.rpc.send({'type': 'extension_ui_response', 'id': request_id, 'value': value})
        except OmpError:
            await self.emit('approval.resolved', {'requestId': request_id, 'outcome': 'cancelled'})
            raise
        await self.emit('approval.resolved', {'requestId': request_id,
                                              'outcome': 'denied' if value == 'Deny' else 'approved'})

    def _take_approval(self, request_id):
        approval = self._approvals.pop(request_id, None)
        if approval and approval.timer and approval.timer is not asyncio.current_task():
            approval.timer.cancel()
        return approval

    async def _expire(self, request_id, seconds):
        if seconds:
            await asyncio.sleep(seconds)
        if self._take_approval(request_id):
            if self._turn is not None:
                self._turn.approval_expired = True
            with suppress(OmpError):
                await self.rpc.send({'type': 'extension_ui_response', 'id': request_id, 'cancelled': True})
            await self.emit('approval.resolved', {'requestId': request_id, 'outcome': 'expired'})

    async def _resolve_approval(self, request_id, outcome):
        if self._take_approval(request_id):
            await self.emit('approval.resolved', {'requestId': request_id, 'outcome': outcome})

    async def _clear_approvals(self, outcome):
        for request_id in list(self._approvals):
            await self._resolve_approval(request_id, outcome)


class OmpProvider:
    id = 'omp'
    commands = ('omp.exe', 'omp') if os.name == 'nt' else ('omp',)
    capabilities = dict.fromkeys((
        'streaming', 'modelSelection', 'modelSwitch', 'thinkingLevel', 'reasoningSummary', 'tools',
        'approval', 'contextUsage', 'contextContents', 'compact', 'resume', 'fork', 'interrupt',
        'queue', 'steer', 'fileReferences', 'images', 'usage', 'cost', 'rateLimits',
    ), True) | {'contextContents': False, 'rateLimits': False}
    fields = _fields()

    async def open(self, executable, cwd, state_dir, native_id, config, emit):
        config = _config(config)
        startup = {'approvalMode': config.pop('approvalMode', _DEFAULT_APPROVAL)}
        if 'maxCost' in config:
            startup['maxCost'] = config.pop('maxCost')
        try:
            roots = Path(cwd), Path(state_dir)
            if not all(path.is_absolute() for path in roots):
                raise OmpError('OMP 需要受信的绝对项目和会话目录。')
            cwd, state_dir = (path.resolve(strict=True) for path in roots)
            if not cwd.is_dir() or not state_dir.is_dir() or cwd == state_dir:
                raise OmpError('OMP 项目与会话目录无效。')
        except (OSError, ValueError):
            raise OmpError('OMP 项目或私有会话目录无法访问。') from None
        resume = _resume_file(state_dir, cwd, native_id) if native_id is not None else None
        try:
            with NamedTemporaryFile(mode='w', encoding='utf-8', dir=state_dir, prefix='.omp-workbench-',
                                    suffix='.yml', delete=False) as stream:
                overlay = Path(stream.name)
                stream.write(_OVERLAY)
        except OSError:
            raise OmpError('无法创建 OMP 私有启动配置。') from None
        flags = ['--mode', 'rpc-ui', '--approval-mode', startup['approvalMode'], '--offline', '--no-title',
                 '--no-prewalk', '--no-extensions', '--no-skills', '--no-tools', '--no-lsp', '--no-pty',
                 '--tools', ','.join(sorted(_TOOLS)), '--config', str(overlay), '--session-dir', str(state_dir)]
        if 'maxCost' in startup:
            flags.extend(('--max-cost', str(startup['maxCost'])))
        if resume:
            flags.extend(('--resume', str(resume)))
        else:
            if config.get('model'):
                flags.extend(('--model', config['model']))
            if config.get('thinking'):
                flags.extend(('--thinking', config['thinking']))
        driver = None
        try:
            process = await ChildProcess.start(Path(executable), flags, cwd=cwd, max_line_bytes=PHYSICAL)
            driver = OmpDriver(process, cwd, state_dir, overlay, emit, startup=startup)
            await driver.initialise(native_id, config)
            return driver
        except BaseException as error:
            if driver is not None:
                with suppress(OmpError):
                    await driver.close()
            with suppress(OSError):
                overlay.unlink(missing_ok=True)
            if isinstance(error, ProcessError):
                raise OmpError('无法启动受信的 OMP 原生程序。') from None
            raise


PROVIDER = OmpProvider()
