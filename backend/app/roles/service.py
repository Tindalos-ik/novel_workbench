from pathlib import Path
from uuid import uuid4

from pydantic import ValidationError

from ..agents.registry import IDS
from ..agents.settings import fields, validate, validate_permissions
from ..agents.text import controls, redact
from ..errors import WorkbenchError, invalid
from ..models import utcnow
from . import resources as role_resources, skills as role_skills
from .repository import RoleRepository
from .schemas import Role, RoleDraft, RoleOverrides
from .templates import TEMPLATES

_IMPACT = ('workflows', 'sessions', 'executions', 'activeSessions', 'activeExecutions')
_PROSE = ('name', 'description', 'icon', 'color', 'category', 'tags', 'instructions')
_TEST_SETTINGS = {'codex': {'sandbox': 'read-only', 'approvalPolicy': 'never'},
                  'agy': {'mode': 'plan'}, 'omp': {'approvalMode': 'always-ask'}}
_PERMISSION_KEYS = frozenset(key for overrides in _TEST_SETTINGS.values() for key in overrides)
_PERMISSION_LEVELS = {
    'sandbox': ('read-only', 'workspace-write'),
    'approvalPolicy': ('never', 'on-request'),
    'mode': ('plan', 'default'),
}


def _model(schema, value):
    try:
        return schema.model_validate(value)
    except ValidationError as exc:
        path = exc.errors(include_input=False)[0]['loc']
        path = '.'.join(str(field) for field in path if field in schema.model_fields or isinstance(field, int))
        raise invalid(f'角色配置的字段或值无效{f"（{path}）" if path else ""}。') from None


def _validate_config(provider, values, allowed):
    for key, value in values.items():
        try:
            validate({key: value}, allowed)
        except WorkbenchError:
            if key in allowed:
                raise invalid(f'{provider} 的配置字段「{key}」不支持该值。') from None
            raise invalid(f'{provider} 不支持该角色配置字段。') from None
    validate_permissions(provider, values)


def _redacted_prose(value):
    if isinstance(value, list):
        return [redact(item) for item in value]
    return redact(value, limit=len(value))


def _portable_definition(role: Role) -> tuple[dict, bool]:
    result = role.model_dump(mode='json')
    credentials = False
    for key in _PROSE:
        value = result[key]
        cleaned = _redacted_prose(value)
        baseline = list(map(controls, value)) if isinstance(value, list) else controls(value)
        credentials |= cleaned != baseline
        result[key] = cleaned

    # Reference identifiers must stay usable; remove rather than inventing a redacted ID or broadening a rule.
    original_skills = result['skills']
    result['skills'] = [skill for skill in original_skills if redact(skill) == skill]
    original_rules = result['resourceRules']
    result['resourceRules'] = [rule for rule in original_rules
                               if rule['kind'] is None or redact(rule['kind']) == controls(rule['kind'])]
    credentials |= len(original_skills) != len(result['skills']) or len(original_rules) != len(result['resourceRules'])
    return result, credentials


class RoleService:
    def __init__(self, directory, settings, registry, *, skill_root: Path, resources=None):
        self.repository = RoleRepository(directory)
        self.settings = settings
        self.registry = registry
        self.skill_root = skill_root
        self.resources = resources
        self.session_references = None
        self.workflow_references = None

    def list(self, *, q: str = '', category: str | None = None, tag: str | None = None,
             enabled: bool | None = None) -> list[Role]:
        query = q.strip().casefold()
        return sorted((role for role in self.repository.list()
                       if (enabled is None or role.enabled == enabled)
                       and (category is None or role.category == category)
                       and (tag is None or tag in role.tags)
                       and (not query or any(query in v.casefold() for v in
                                             (role.name, role.description, role.category, *role.tags)))),
                      key=lambda role: (role.name.casefold(), role.id))

    def get(self, role_id: str) -> Role:
        return self.repository.get(role_id)

    def _check_draft(self, draft: RoleDraft) -> None:
        if not draft.config:
            return
        if draft.provider is not None:
            _validate_config(draft.provider, draft.config, fields(self.registry.adapter(draft.provider)))
            return
        if draft.config.keys() & _PERMISSION_KEYS:
            raise invalid('设置原生权限时必须绑定角色的 Provider。')
        for provider in IDS:
            try:
                _validate_config(provider, draft.config, fields(self.registry.adapter(provider)))
            except WorkbenchError:
                continue
            return
        raise invalid('未绑定 Provider 的配置没有匹配的原生字段或值。')

    @staticmethod
    def _definition(draft: RoleDraft, *, previous: Role | None = None, ident: str | None = None,
                    enabled: bool | None = None) -> Role:
        stamp = utcnow()
        values = draft.model_dump(include=set(RoleDraft.model_fields))
        if enabled is not None:
            values['enabled'] = enabled
        return Role(**values, id=previous.id if previous is not None else ident or uuid4().hex,
                    createdAt=previous.createdAt if previous is not None else stamp, updatedAt=stamp)

    def create(self, draft: RoleDraft) -> Role:
        self._check_draft(draft)
        return self.repository.insert(self._definition(draft))

    def patch(self, role_id: str, changes: dict) -> Role:
        previous = self.get(role_id)
        if not changes:
            return previous
        base = previous.model_dump(include=set(RoleDraft.model_fields))
        draft = _model(RoleDraft, {**base, **changes})
        self._check_draft(draft)
        return self.repository.replace(previous, self._definition(draft, previous=previous))

    def copy(self, role_id: str, name: str | None) -> Role:
        role = self.get(role_id)
        return self.create(role.model_copy(update={'name': name or role.name[:115] + '（副本）'}))

    def template(self, template_id: str, name: str | None) -> Role:
        if (template := TEMPLATES.get(template_id)) is None:
            raise WorkbenchError(404, '未找到该角色模板。')
        draft = template['draft']
        if name is not None:
            draft = draft.model_copy(update={'name': name})
        return self.create(draft)

    def _impact(self, role_id: str) -> dict:
        result = {key: [] for key in _IMPACT}
        for fetch in (self.session_references, self.workflow_references):
            if fetch is not None:
                result.update(fetch(role_id))
        return result

    def impact(self, role_id: str) -> dict:
        self.get(role_id)
        return self._impact(role_id)

    def delete(self, role_id: str, *, confirm: bool) -> None:
        previous = self.get(role_id)
        impact = self._impact(role_id)
        if not confirm and any(impact[key] for key in ('workflows', 'activeSessions', 'activeExecutions')):
            raise WorkbenchError(409, '角色被工作流引用或仍有任务运行；请查看影响并确认保留原引用。')
        self.repository.delete(previous)

    def export(self, role_id: str) -> dict:
        role = self.get(role_id)
        self._check_draft(role)
        result, _ = _portable_definition(role)
        return result

    def import_role(self, role: Role, *, conflict: str | None, preview: bool) -> dict:
        previous = self.repository.find(role.id)
        warnings = ['导入的角色默认禁用；请检查指令、权限及依赖后再启用。']
        errors = []
        portable, contains_credentials = _portable_definition(role)
        if contains_credentials:
            errors.append('导入内容包含疑似凭据或敏感认证信息，请移除后重试。')
        try:
            self._check_draft(role)
        except WorkbenchError as exc:
            errors.append(exc.detail)
            # Never reflect rejected native parameters or guessed credential fields.
            portable['config'] = {}
        if role.provider is None:
            warnings.append('此角色未绑定 Agent Provider，运行前需选择。')
        elif not self.registry.describe(role.provider)['available']:
            warnings.append(f'Agent Provider（{role.provider}）当前不可用，未切换到其他 Provider。')
        elif 'model' in role.config:
            warnings.append('离线导入只验证模型字段，模型是否存在由原生 Provider 运行时确认。')
        role_skills.resolve(self.skill_root, portable['skills'], role.provider, warnings)
        if preview:
            portable['enabled'] = False
            return dict(role=portable, warnings=warnings, errors=errors, conflict=previous is not None)
        if errors:
            raise invalid('；'.join(errors))
        if previous is not None and conflict is None:
            raise WorkbenchError(409, '角色 ID 已存在；请选择作为新角色导入或确认覆盖。')
        if previous is not None and conflict == 'replace':
            result = self.repository.replace(previous, self._definition(role, previous=previous, enabled=False))
        else:
            ident = None if previous is not None else role.id
            result = self.repository.insert(self._definition(role, ident=ident, enabled=False))
        return dict(role=result, warnings=warnings, errors=errors, conflict=previous is not None)

    def resolve(self, role_id=None, *, draft=None, overrides=None, project_id=None, resources=None, context=None,
                test=False, preview=False, defer_resources=False, dynamic=()) -> dict:
        if role_id is None and draft is None:
            raise invalid('请选择 Agent 角色或提供角色草稿。')
        previous = self.get(role_id) if role_id is not None else None
        if draft is None:
            role = previous
        else:
            if not (test or preview):
                raise invalid('未保存角色草稿仅能用于预览或角色测试。')
            role = self._definition(_model(RoleDraft, draft), previous=previous)
        overrides = _model(RoleOverrides, {} if overrides is None else overrides).model_dump(mode='json',
                                                                                         exclude_unset=True)
        warnings, errors, sources = [], [], {}

        def fail(detail, status=422):
            if not preview:
                raise WorkbenchError(status, detail)
            errors.append(detail)

        if not role.enabled:
            fail('该 Agent 角色已禁用；请启用或选择其他角色。', 409)
        provider = overrides.get('provider', role.provider)
        sources['provider'] = 'override' if 'provider' in overrides else 'role' if provider else 'unset'
        effective = {}
        if provider is None:
            fail('此角色未绑定 Agent Provider，请选择 Provider。')
        else:
            description = self.registry.describe(provider)
            if not description['available']:
                fail(f'Agent Provider（{provider}）不可用，请检查安装或显式选择其他 Provider。', 503)
            view = self.settings.view(provider, 'project' if project_id is not None else 'global', project_id,
                                      dynamic=dynamic)
            allowed = {field['id']: field for field in view['fields']}
            effective = view['effective']
            sources.update(view['sources'])
            role_config = role.config
            if role.provider is not None and 'provider' in overrides and provider != role.provider:
                if role_config:
                    warnings.append(f'已显式切换到 {provider}；不继承 {role.provider} 的原生配置。')
                role_config = {}
            for label, values in (('role', role_config), ('override', overrides.get('config', {}))):
                try:
                    _validate_config(provider, values, allowed)
                except WorkbenchError as exc:
                    fail(exc.detail, exc.status)
                else:
                    for key, value in values.items():
                        if key in _PERMISSION_KEYS and effective.get(key) != value:
                            inherited, origin = effective.get(key), sources.get(key)
                            levels = _PERMISSION_LEVELS.get(key, ())
                            if (not test and origin in ('global', 'project', 'role') and inherited in levels
                                    and value in levels and levels.index(value) > levels.index(inherited)):
                                fail(f'角色配置不能放宽 {provider} 已显式设置的原生权限「{key}」。')
                                continue
                            warnings.append(f'原生权限字段「{key}」由{"角色" if label == "role" else "任务覆盖"}显式设置；'
                                            '实际能力仍由 Provider 原生机制限制。')
                        effective[key], sources[key] = value, label
            if test:
                restrictions = _TEST_SETTINGS[provider]
                effective.update(restrictions)
                sources.update(dict.fromkeys(restrictions, 'test'))
                if provider != 'codex':
                    warnings.append(f'{provider} 测试使用现有保护模式，但无法保证只读；仍需检查原生权限审批。')
            try:
                _validate_config(provider, effective, allowed)
            except WorkbenchError as exc:
                fail(exc.detail, exc.status)
            native_choices = [key for key in ('model', 'thinking') if key in allowed]
            if any(key in effective and not allowed[key].get('options') for key in native_choices):
                warnings.append(f'{provider} 没有本次配置对应的离线选项目录；模型与思考强度由原生连接校验。')
            if any(key not in effective for key in native_choices):
                warnings.append(f'{provider} 未显式配置的模型或思考强度使用原生默认值，工作台无法冻结该默认值。')
        skill_ids = dict.fromkeys([*role.skills, *overrides.get('addSkills', [])])
        for skill_id in overrides.get('removeSkills', []):
            skill_ids.pop(skill_id, None)
        sources['skills'] = 'role+override' if 'addSkills' in overrides or 'removeSkills' in overrides else 'role'
        skills = role_skills.resolve(self.skill_root, list(skill_ids), provider, warnings)
        timeout, fmt = overrides.get('timeout', role.timeout), overrides.get('format', role.format)
        sources.update({key: 'override' if key in overrides else 'role' for key in ('timeout', 'format')},
                       instructions='role', resources='rules+task' if overrides.get('resourceRefs') else 'rules')
        instruction_mode = 'none'
        if role.instructions.strip() and provider is not None:
            instruction_mode = 'userMessage'
            warnings.append('角色指令通过普通用户消息传递，不具有系统提示词优先级，也不是权限限制。')
        snapshot = dict(role=role.model_dump(mode='json'), provider=provider, effective=effective, sources=sources,
                        overrides=overrides, skills=skills, resources=[], resourceDetails=[], timeout=timeout, format=fmt,
                        warnings=warnings, errors=errors, draft=draft is not None, roleTest=test,
                        instructionMode=instruction_mode, resourcesDeferred=defer_resources, projectId=project_id)
        if defer_resources:
            return snapshot
        resources = self._project_resources(project_id, resources)
        return role_resources.resolve(snapshot, resources, context=context, preview=preview)

    def _project_resources(self, project_id, supplied):
        if project_id is None or self.resources is None:
            return supplied
        selected = self.resources(project_id)
        if supplied is not None:
            if selected.repo.root != supplied.repo.root:
                raise WorkbenchError(409, '角色资源解析项目与会话或工作流所属项目不符。')
            return supplied
        return selected

    def resolve_resources(self, snapshot, resources, *, context=None, resource_refs=None) -> dict:
        resources = self._project_resources(snapshot.get('projectId'), resources)
        return role_resources.resolve(snapshot, resources, context=context, resource_refs=resource_refs)
