from collections.abc import Iterable
from datetime import datetime, timezone
from typing import Annotated

from pydantic import AwareDatetime, ConfigDict, StringConstraints, field_validator

from ..errors import invalid
from ..models import Collection, Document, Identifier, Input, Title
from .rules import Rule


class CorpusMeta(Input):
    source: str = ""
    notes: str = ""


# Shared files do not carry creation time or manual ordering.
SHARED_CREATED_AT = datetime(1970, 1, 1, tzinfo=timezone.utc)
SHARED_ORDER = 0


class SharedCorpus(Input):
    model_config = ConfigDict(strict=True)

    shared_id: Identifier
    title: Title
    category_path: list[Annotated[str, StringConstraints(pattern=r"\S")]]
    tags: list[str]
    source: str
    notes: str
    contributor: str
    updated_at: AwareDatetime

    @field_validator("updated_at", mode="before")
    @classmethod
    def parse_timestamp(cls, value):
        return datetime.fromisoformat(value) if isinstance(value, str) else value

    def document(self, body: str) -> Document:
        return Document(id=self.shared_id, title=self.title, kind="corpus", order=SHARED_ORDER,
                        body=body, meta={"source": self.source, "notes": self.notes}, tags=self.tags,
                        created_at=SHARED_CREATED_AT, updated_at=self.updated_at)


class CategoryPaths:
    def __init__(self, documents: Iterable[Document]):
        self.categories: dict[str, Document] = {}
        self.children: dict[tuple[str | None, str], str | None] = {}
        for doc in documents:
            if doc.kind == "category":
                self.categories[doc.id] = doc
                key = (doc.parent_id, doc.title)
                self.children[key] = None if key in self.children else doc.id

    def resolve(self, names: list[str]) -> str | None:
        parent = None
        for name in names:
            parent = self.children.get((parent, name))
            if parent is None:
                break
        return parent

    def names_for(self, parent: str | None) -> list[str]:
        names = []
        seen = set()
        key = parent
        while key is not None:
            category = self.categories.get(key)
            if category is None or key in seen:
                raise invalid("共享语料的目标分类没有有效的分类路径。")
            seen.add(key)
            names.append(category.title)
            key = category.parent_id
        names.reverse()
        if self.resolve(names) != parent:
            raise invalid("共享语料的目标分类路径不唯一。")
        return names


DEFAULT_CATEGORIES = ("人物描写", "场景描写", "战斗描写", "心理描写", "对话范例", "氛围描写",
                      "诗词典故", "写作技巧", "参考资料", "其他素材")
PARENT = (Collection.CORPUS, "category")
RULES = {"category": Rule(parent=PARENT), "corpus": Rule(CorpusMeta, parent=PARENT)}
