from collections.abc import Iterable

from pydantic import ValidationError

from .errors import invalid
from .models import Collection as C
from .models import Document
from .modules import chapters, characters, corpus, foreshadowing, outlines, timelines, worldbuilding
from .modules.rules import AllIn, Lookup, Reference


RULES = {
    C.VOLUMES: chapters.VOLUMES,
    C.CHAPTERS: chapters.CHAPTERS,
    C.OUTLINES: outlines.RULES,
    C.WORLDBUILDING: worldbuilding.RULES,
    C.CHARACTERS: characters.RULES,
    C.TIMELINES: timelines.RULES,
    C.FORESHADOWING: foreshadowing.RULES,
    C.CORPUS: corpus.RULES,
}

DEFAULT_CATEGORIES = {
    C.WORLDBUILDING: worldbuilding.DEFAULT_CATEGORIES,
    C.CORPUS: corpus.DEFAULT_CATEGORIES,
}

DEPENDENTS = {
    target: tuple(source for source, rules in RULES.items() if any(
        target in rule.references_to or (rule.parent is not None and rule.parent[0] == target)
        for rule in rules.values()
    ))
    for target in C
}


def normalize(collection: C, document: Document) -> Document:
    rule = RULES[collection].get(document.kind)
    if rule is None:
        raise invalid("资源类型不属于该集合。")
    try:
        meta = rule.schema.model_validate(document.meta).model_dump(mode="json")
    except ValidationError as exc:
        error = exc.errors()[0]
        if error["type"].startswith("domain_"):
            raise invalid(error["msg"]) from exc
        field = ".".join(map(str, error["loc"]))
        raise invalid(f"资源元数据格式不正确{f'：{field}' if field else '。'}") from exc
    if document.parent_id is None and rule.needs_parent is not None:
        raise invalid(rule.needs_parent)
    if document.parent_id is not None and rule.parent is None:
        raise invalid("该资源不能设置父级。")
    return document.model_copy(update={"meta": meta})


def references(collection: C, document: Document) -> Iterable[Reference]:
    rule = RULES[collection][document.kind]
    if document.parent_id is not None and rule.parent is not None:
        group, kind = rule.parent
        yield group, document.parent_id, kind
    if rule.references is not None:
        yield from rule.references(document)


def validate_links(collection: C, document: Document, lookup: Lookup, all_in: AllIn,
                   previous: Document | None = None) -> None:
    rule = RULES[collection][document.kind]
    for group, target_id, kind in references(collection, document):
        if target_id == document.id:
            raise invalid("资源不能关联自身。")
        target = lookup(group, target_id)
        if target is None or target.kind != kind:
            raise invalid(f"关联资源不存在、类型不匹配或不在当前项目中：{target_id}。")
    if rule.parent == (collection, document.kind) and document.parent_id is not None:
        visited = {document.id}
        parent_id = document.parent_id
        while parent_id is not None:
            if parent_id in visited:
                raise invalid("分类不能移动到自身或后代分类下。")
            visited.add(parent_id)
            node = lookup(collection, parent_id)
            if node is None or node.kind != document.kind:
                raise invalid("上级分类不存在或不正确。")
            parent_id = node.parent_id
    if rule.validate is not None:
        rule.validate(document, lookup, all_in, previous)
