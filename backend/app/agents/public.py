import math
import re

from .settings import fields
from .text import redact


_PRIVATE = re.compile(r'stderr|authorization|password|secret|api.?key|credential|cookie|(?:access|refresh|id).?token|'
                      r'system.?prompt|hidden|private|chain.?of.?thought|thinking.?signature|request.?headers|^env$|'
                      r'^config(?:uration)?$|oauth|^traceback$', re.I)


def clean(value, depth=0):
    if depth > 5:
        return None
    if isinstance(value, str):
        return redact(value)
    if isinstance(value, dict):
        return {redact(k, 120): clean(v, depth + 1) for k, v in list(value.items())[:80]
                if isinstance(k, str) and not _PRIVATE.search(k)}
    if isinstance(value, (list, tuple)):
        return [clean(v, depth + 1) for v in value[:100]]
    if value is None or isinstance(value, bool):
        return value
    if type(value) is int and abs(value) < 2**53 or type(value) is float and math.isfinite(value):
        return value
    return None


def pick(value, names):
    return {k: clean(value[k]) for k in names if k in value}


EVENT_FIELDS = {
    'message.start': ('messageId', 'role', 'text'), 'text.delta': ('messageId', 'text'),
    'message.end': ('messageId', 'role', 'text'),
    'reasoning.delta': ('messageId', 'text'), 'reasoning.summary': ('messageId', 'text'),
    'tool.start': ('toolCallId', 'name', 'title', 'status', 'arguments', 'path', 'line'),
    'tool.update': ('toolCallId', 'name', 'title', 'status', 'arguments', 'result', 'path', 'line'),
    'tool.end': ('toolCallId', 'name', 'title', 'status', 'arguments', 'result', 'isError', 'path', 'line'),
    'file.change': ('path', 'operation', 'line'),
    'notice': ('level', 'code', 'text', 'message'),
    'compaction.start': ('status',), 'compaction.end': ('status', 'skipped', 'aborted', 'text'),
    'context.update': ('usedTokens', 'maxTokens', 'estimated'),
    'queue.update': ('items',),
}


def usage(value):
    out = {}
    for k, names in [('turn', ('input', 'output', 'cacheRead', 'cacheWrite', 'total')),
                     ('session', ('input', 'output', 'cacheRead', 'cacheWrite', 'total')),
                     ('cost', ('amount', 'currency', 'estimated', 'scope'))]:
        if isinstance(value.get(k), dict):
            out[k] = pick(value[k], names)
    if isinstance(value.get('rateLimits'), list):
        out['rateLimits'] = [pick(r, ('label', 'usedPercent', 'resetsAt'))
                             for r in value['rateLimits'][:100] if isinstance(r, dict)]
    return out


def public_event(kind, raw):
    if kind == 'usage.update':
        return usage(raw)
    names = EVENT_FIELDS.get(kind)
    if names is not None:
        if kind == 'notice':
            # Diagnostics are not the provider's public answer, even if native transports print them as text.
            return {'level': 'warning', 'message': '原生 Agent 返回通知。'}
        if kind == 'queue.update':
            items = raw.get('items')
            return {'items': [pick(item, ('id', 'text')) for item in items[:100]
                              if isinstance(item, dict)] if isinstance(items, list) else []}
        if kind in ('message.start', 'text.delta', 'message.end', 'reasoning.delta', 'reasoning.summary'):
            if raw.get('role') not in (None, 'assistant'):
                return None
            return pick(raw, ('messageId', 'role'))
        return pick(raw, names)
    return None


def model_catalog(value):
    records = value if isinstance(value, list) else value.get('models', []) if isinstance(value, dict) else []
    if not isinstance(records, list):
        return {'models': []}
    out = []
    for raw in records[:4000]:
        if not isinstance(raw, dict):
            continue
        key = raw.get('id', raw.get('modelId', raw.get('model')))
        if not isinstance(key, str) or not key:
            continue
        label = raw.get('label', raw.get('name', raw.get('displayName', key)))
        data = pick(raw, ('provider', 'efforts', 'modalities', 'isDefault'))
        model = dict(id=redact(key, 220), label=redact(label if isinstance(label, str) else key, 220), **data)
        out.append(model)
    return {'models': out}


def public_state(value, adapter):
    if not isinstance(value, dict):
        return {}
    out = pick(value, ('modelId', 'thinkingLevel', 'mode', 'connected', 'status'))
    if isinstance(value.get('context'), dict):
        out['context'] = pick(value['context'], EVENT_FIELDS['context.update'])
    if isinstance(value.get('usage'), dict):
        out['usage'] = usage(value['usage'])
    raw_fields = value.get('fields')
    allowed = fields(adapter, raw_fields if isinstance(raw_fields, list) else ())
    if isinstance(value.get('values'), dict):
        out['values'] = pick(value['values'], allowed)
    if isinstance(value.get('model'), str):
        out['model'] = redact(value['model'], 220)
    elif isinstance(value.get('model'), dict):
        out['model'] = pick(value['model'], ('id', 'modelId', 'provider', 'name', 'label'))
    if isinstance(value.get('fields'), list):
        out['fields'] = [clean(f) for f in allowed.values()]
    if isinstance(value.get('actions'), dict):
        out['actions'] = {k: value['actions'][k] is True for k in ('compact', 'fork', 'queue', 'steer', 'forkBefore')
                          if k in value['actions']}
    return out


_ERROR_DETAILS = {
    'authentication_required': '原生 Agent 需要登录。',
    'auth_required': '原生鉴权失败；请在 CLI 中检查登录或重新授权。',
    'license': '当前账号没有原生 Agent 许可。',
    'eligibility': '当前账号不符合原生 Agent 使用资格。',
    'access_denied': '原生服务拒绝访问；请检查账号许可和模型访问权限。',
    'quota': '原生服务限流或配额不足；请等待额度恢复或检查订阅。',
    'network': '原生模型服务暂不可达；请检查网络和服务状态。',
    'timeout': '原生 Agent 响应超时；请检查服务状态后再手动发起。',
    'cost_cap': '已达到 OMP 会话估算费用上限；请检查该会话的预算设置。',
    'restart_required': '此原生设置需要重连后生效。',
    'unsupported': '原生 Agent 不支持该操作。',
    'invalid_input': '原生 Agent 不接受该输入。',
    'attachment_too_large': '该原生 Agent 的单条消息或附件超出协议限制。',
    'invalid_session': '原生 Agent 拒绝恢复该会话。',
    'model_unavailable': '原生模型或请求端点不可用；请检查模型 ID 和访问权限。未自动切换。',
    'unsafe_permissions': '原生 Agent 实际权限不符合请求；未继续运行。',
    'session_busy': '原生 Agent 当前仍在运行。',
    'process_exit': '原生 Agent 进程已退出。',
}


def error_detail(exc, fallback):
    from . import DriverError

    if isinstance(exc, DriverError):
        return _ERROR_DETAILS.get(exc.code, fallback)
    # Classify, never echo exception strings (often carry account-verification URLs or stderr).
    msg = str(exc).lower()
    if '#3501' in msg or 'valid license' in msg or 'eligibility check failed' in msg:
        return _ERROR_DETAILS['license']
    if 'missing bearer' in msg or 'authentication required' in msg:
        return _ERROR_DETAILS['auth_required']
    if isinstance(exc, TimeoutError):
        return _ERROR_DETAILS['timeout']
    return fallback
