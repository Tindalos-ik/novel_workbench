from collections.abc import Mapping

from pydantic import TypeAdapter, ValidationError

from ..agents.text import redact
from ..errors import WorkbenchError, invalid
from ..models import Collection as C
from ..resources import Resources
from .schemas import ChapterRef, ResourceRefs, VolumeRef

_REFS = TypeAdapter(ResourceRefs)


def _worldbuilding(resources: Resources, kind: str | None):
    entries = resources.entries(C.WORLDBUILDING)
    for entry in sorted(entries.values(), key=lambda row: (row.document.order, row.document.id)):
        doc = entry.document
        if kind in ('category', 'worldbuilding'):
            if doc.kind == kind:
                yield C.WORLDBUILDING, entry
            continue
        if doc.kind != 'worldbuilding':
            continue
        if kind is None:
            yield C.WORLDBUILDING, entry
            continue
        wanted = kind.casefold()
        parent, seen = doc.parent_id, set()
        while parent is not None and parent in entries and parent not in seen:
            seen.add(parent)
            category = entries[parent].document
            if category.kind == 'category' and category.title.casefold() == wanted:
                yield C.WORLDBUILDING, entry
                break
            parent = category.parent_id


def _context(overrides, context, resource_refs):
    merged = dict(overrides)
    supplied = {} if context is None else context
    if not isinstance(supplied, Mapping):
        raise invalid('角色任务上下文必须是对象。')
    try:
        for key, schema in (('chapter', ChapterRef), ('volume', VolumeRef)):
            value = overrides.get(key, supplied.get(key))
            if value is not None:
                merged[key] = schema.model_validate(value).model_dump(mode='json')
        refs = {}
        for values in (overrides.get('resourceRefs', []), supplied.get('resourceRefs', []),
                       [] if resource_refs is None else resource_refs):
            for ref in _REFS.validate_python(values):
                refs.setdefault((ref.collection, ref.id), ref.model_dump(mode='json'))
        if len(refs) > 64:
            raise invalid('单次角色任务至多可明确引用 64 条小说资源。')
        if refs or 'resourceRefs' in overrides:
            merged['resourceRefs'] = list(refs.values())
    except ValidationError as exc:
        field = '.'.join(str(key) for key in exc.errors(include_input=False)[0]['loc'])
        raise invalid(f'角色任务资源上下文格式不正确{f"（{field}）" if field else ""}。') from None
    return merged


def resolve(snapshot: dict, resources: Resources | None, *, context=None, resource_refs=None, preview=False) -> dict:
    # Runtime imports RoleService, while workflow services depend on Runtime.
    from ..workflows.services import _select

    overrides = _context(snapshot['overrides'], context, resource_refs)
    warnings, errors = [], []
    found = {}
    valid_refs = {}
    requested = overrides.get('resourceRefs', [])
    if resources is None and requested:
        errors.append('显式小说资源引用需要当前小说项目。')
    elif resources is not None:
        for ref in requested:
            collection, ident = C(ref['collection']), ref['id']
            try:
                valid_refs[collection, ident] = resources.require(collection, ident)
            except WorkbenchError as exc:
                errors.append(f'任务资源 {collection.value}/{ident}：{exc.detail}')

    anchors = {}
    for name in ('chapter', 'volume'):
        if name not in overrides:
            continue
        ref = overrides[name]
        if resources is None:
            errors.append(f'任务上下文 {name} 需要当前小说项目。')
        else:
            try:
                anchors[name] = resources.require(C(ref['collection']), ref['id'])
            except WorkbenchError as exc:
                errors.append(f'任务上下文 {name}/{ref["id"]}：{exc.detail}')
    if 'chapter' in anchors and 'volume' in anchors:
        if anchors['chapter'].document.parent_id != anchors['volume'].document.id:
            errors.append('当前章节不属于指定分卷。')

    for index, rule in enumerate(snapshot['role']['resourceRules'], 1):
        selector = rule['selector']
        try:
            if resources is None:
                raise invalid('未选择当前小说项目。')
            if selector == 'task_references':
                collection = rule.get('collection')
                rows = [(group, entry) for (group, _), entry in valid_refs.items()
                        if collection is None or collection == group]
            elif selector == 'worldbuilding':
                rows = list(_worldbuilding(resources, rule.get('kind')))
            else:
                config = {'selector': selector}
                if (count := rule.get('count')) is not None:
                    config['count'] = count
                if selector in ('chapter', 'chapter_outline', 'previous_chapters') and 'chapter' not in anchors:
                    raise invalid('请选择当前章节。')
                if selector == 'volume_outline' and not anchors:
                    raise invalid('请选择当前分卷或章节。')
                rows = _select(resources, config, {key: overrides[key] for key in anchors})
            if not rows:
                raise invalid('当前上下文没有匹配的小说资源。')
        except WorkbenchError as exc:
            (errors if rule['required'] else warnings).append(f'资源规则 {index}（{selector}）：{exc.detail}')
        else:
            for group, entry in rows:
                found.setdefault((group, entry.document.id), (entry, rule['delivery']))
    for key, entry in valid_refs.items():
        found.setdefault(key, (entry, 'reference'))
    if len(found) > 64:
        errors.append('解析后的小说资源超过 64 条；请缩小规则范围或减少显式引用。')
    if errors and not preview:
        raise invalid('；'.join(errors))
    refs = [dict(collection=group.value, id=key) for group, key in found]
    details = [{**ref, 'delivery': delivery, 'title': redact(entry.document.title, 300), 'version': entry.revision}
               for ref, (entry, delivery) in zip(refs, found.values())]
    return {**snapshot, 'overrides': overrides, 'resourcesDeferred': False, 'resources': refs,
            'sources': {**snapshot['sources'], 'resources': 'rules+task' if requested else 'rules'},
            'resourceDetails': details, 'warnings': [*snapshot['warnings'], *warnings],
            'errors': [*snapshot['errors'], *errors]}
