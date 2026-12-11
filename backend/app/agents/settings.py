import json
import math
import re

from ..errors import WorkbenchError
from .text import redact


CAPABILITIES = ('streaming', 'modelSelection', 'modelSwitch', 'thinkingLevel', 'reasoningSummary',
                'tools', 'approval', 'contextUsage', 'contextContents', 'compact', 'resume', 'fork',
                'interrupt', 'queue', 'steer', 'fileReferences', 'images', 'usage', 'cost', 'rateLimits')
ALIASES = {'modelSelection': ('models',), 'modelSwitch': ('models', 'configure'),
           'thinkingLevel': ('effort', 'thinking'), 'reasoningSummary': ('thinkingSummary', 'summary', 'reasoning'),
           'contextUsage': ('context',), 'interrupt': ('cancel',), 'fileReferences': ('files',), 'images': ('attachments',)}
SECRET_KEY = re.compile(r'auth|password|secret|api[_-]?key|credential|cookie|access.?token|refresh.?token|'
                        r'stderr|system.?prompt|private|config(?:uration)?(?:file|path)|environment|executable|^env$', re.I)
KEY = re.compile(r'[a-zA-Z][a-zA-Z0-9_-]{0,63}\Z')

_PREFERENCES = '@workbench'
_DEFAULT_PROVIDER = 'agy'


def capabilities(adapter):
    c = getattr(adapter, 'capabilities', {})
    return {key: c[key] is True if key in c else any(c.get(k) is True for k in ALIASES.get(key, ()))
            for key in CAPABILITIES}


def options(items):
    out = []
    if not isinstance(items, (tuple, list)):
        return out
    for item in items[:256]:
        if isinstance(item, str):
            value, label = item, item
        elif isinstance(item, dict):
            value = item.get('value', item.get('id'))
            label = item.get('label', item.get('name', value))
        else:
            continue
        if (isinstance(value, str) and 0 < len(value) <= 300 and redact(value, 300) == value
                and isinstance(label, str)):
            out.append(dict(value=value, label=redact(label, 200)))
    return out


def fields(adapter, dynamic=()):
    declarations = {}
    for item in (*getattr(adapter, 'fields', ()), *dynamic):
        if not isinstance(item, dict):
            continue
        key = item.get('id', item.get('key'))
        if not isinstance(key, str) or not KEY.fullmatch(key) or SECRET_KEY.search(key):
            continue
        base = declarations.get(key, {})
        f = {**base, **item}
        kind = {'enum': 'select', 'bool': 'boolean', 'int': 'integer'}.get(f.get('type'), f.get('type', 'string'))
        if kind not in ('string', 'select', 'boolean', 'integer', 'number'):
            continue
        apply = f.get('apply', 'restart')
        apply = {'runtime': 'immediate', 'session': 'newSession', 'turn': 'nextTurn'}.get(apply, apply)
        if apply not in ('immediate', 'nextTurn', 'restart', 'newSession'):
            apply = 'restart'
        label = f.get('label', f.get('name', key))
        declarations[key] = dict(id=key, label=redact(label, 200) if isinstance(label, str) else key,
                                 type=kind, apply=apply)
        d = declarations[key]
        default = f.get('default')
        if ('default' in f and
                (default is None or type(default) is bool or type(default) is int and abs(default) <= 10**9
                 or type(default) is float and math.isfinite(default)
                 or isinstance(default, str) and len(default) <= 300 and redact(default, 300) == default)):
            d['default'] = default
        if opts := options(f.get('options', f.get('values'))):
            d['options'] = opts
        for k in ('min', 'max'):
            if type(f.get(k)) in (int, float) and -10**9 <= f[k] <= 10**9:
                d[k] = f[k]
        if f.get('allowCustom') is True:
            d['allowCustom'] = True
        if isinstance(f.get('description'), str):
            d['description'] = redact(f['description'], 800)
    return declarations


def validate(values, allowed):
    def bad():
        raise WorkbenchError(422, '配置字段或值不受该 Agent 支持。')

    for key, val in values.items():
        f = allowed.get(key)
        if f is None:
            bad()
        kind = f['type']
        if kind in ('string', 'select'):
            if not isinstance(val, str) or not val or len(val) > 300 or redact(val, 300) != val:
                bad()
        elif kind == 'boolean':
            if not isinstance(val, bool):
                bad()
        elif type(val) not in ((int,) if kind == 'integer' else (int, float)) or not -10**9 <= val <= 10**9:
            bad()
        if kind in ('number', 'integer') and not f.get('min', -10**9) <= val <= f.get('max', 10**9):
            bad()
        if f.get('options') and val not in [o['value'] for o in f['options']] and not f.get('allowCustom'):
            bad()
    return values


def validate_permissions(provider, values):
    # Own the combination checks, not execution policy. Native approvals remain native.
    dangerous = {'yolo', 'dangerfullaccess', 'alwaysproceed', 'dangerouslyskippermissions',
                 'bypasspermissions', 'turbo', 'unrestricted'}
    sensitivity = {'approval', 'approvalmode', 'approvalpolicy', 'sandbox', 'sandboxmode', 'permissionmode',
                   'toolpermission', 'mode', 'agentmode', 'permissions', 'permissionpreset'}

    def normalized(word):
        return re.sub(r'[^a-z0-9]', '', word.lower())

    choices = {normalized(k): normalized(v) for k, v in values.items() if isinstance(v, str)}
    if any(choices.get(k) in dangerous for k in sensitivity):
        raise WorkbenchError(422, '工作台不提供跳过原生审批或禁用原生防护的设置。')
    sandbox = choices.get('sandbox', choices.get('sandboxmode'))
    approval = choices.get('approvalpolicy', choices.get('approval', choices.get('approvalmode')))
    if provider == 'codex' and approval == 'never' and sandbox not in (None, 'readonly'):
        raise WorkbenchError(422, 'Codex 无审批组合必须使用原生只读模式。')


class Settings:
    def __init__(self, store, registry):
        self.store = store
        self.registry = registry

    def preferences(self, pid=None):
        chosen = self.store.setting(pid or '', _PREFERENCES).get('defaultProvider')
        inherited = self.store.setting('', _PREFERENCES).get('defaultProvider') if pid and chosen is None else None
        return dict(defaultProvider=chosen, effectiveDefaultProvider=chosen or inherited or _DEFAULT_PROVIDER)

    def save_preferences(self, pid, provider):
        self.store.save_settings(pid or '', _PREFERENCES, {'defaultProvider': provider})
        return self.preferences(pid)

    def view(self, provider, scope, pid=None, row=None, dynamic=()):
        adapter = self.registry.adapter(provider)
        allowed = fields(adapter, dynamic)
        effective = {k: f['default'] for k, f in allowed.items() if f.get('default') is not None}
        sources = dict.fromkeys(effective, 'default')
        layers = {'global': self.store.setting('', provider)}
        if pid is not None:
            layers['project'] = self.store.setting(pid, provider)
        if row is not None:
            layers['session'] = json.loads(row['config'])
        for layer, values in layers.items():
            keys = values.keys() & allowed.keys()
            effective.update((k, values[k]) for k in keys)
            sources.update(dict.fromkeys(keys, layer))
        selected = layers[scope]
        return dict(values={k: v for k, v in selected.items() if k in allowed}, effective=effective,
                    fields=list(allowed.values()), sources=sources)

    def replace(self, provider, scope, values, pid=None, row=None, dynamic=(), *, persist=True):
        allowed = fields(self.registry.adapter(provider), dynamic)
        validate(values, allowed)
        lower = (dict() if scope == 'global' else
                 self.view(provider, 'global' if scope == 'project' else 'project',
                           pid if scope == 'session' else None, dynamic=dynamic)['effective'])
        defaults = {k: f['default'] for k, f in allowed.items() if f.get('default') is not None}
        validate_permissions(provider, {**defaults, **lower, **values})
        if persist:
            if scope == 'session':
                self.store.save_session_settings(row['id'], values)
            else:
                self.store.save_settings(pid if scope == 'project' else '', provider, values)
        return values
