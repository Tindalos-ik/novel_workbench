from collections.abc import Iterable
from pathlib import Path
from uuid import uuid4

from .domain import DEPENDENTS, normalize, references, validate_links
from .errors import WorkbenchError, conflict, invalid
from .files import checked, read_bytes, write_atomic
from .markdown import count_words
from .models import Collection as C
from .models import Document, Resource, ResourceCreate, ResourcePatch, utcnow
from .repository import ID_NAME, ORDER_STEP, Repository, Stored


class Resources:
    def __init__(self, repo: Repository):
        self.repo = repo
        self.groups: dict[C, dict[str, Stored]] = {}

    def entries(self, collection: C) -> dict[str, Stored]:
        if collection not in self.groups:
            self.groups[collection] = self.repo.entries(collection)
        return self.groups[collection]

    def documents(self, collection: C) -> Iterable[Document]:
        return (entry.document for entry in self.entries(collection).values())

    def find(self, collection: C, key: str) -> Stored | None:
        if collection in self.groups:
            return self.groups[collection].get(key)
        return self.repo.find(collection, key)

    def lookup(self, collection: C, key: str) -> Document | None:
        found = self.find(collection, key)
        return found.document if found else None

    def require(self, collection: C, key: str) -> Stored:
        if found := self.find(collection, key):
            return found
        raise WorkbenchError(404, "未找到该资源。")

    def _volume_words(self, volume_id: str | None = None) -> dict[str, int]:
        words: dict[str, int] = {}
        chapters = self.documents(C.CHAPTERS) if volume_id is None else (
            entry.document for entry in self.repo.entries(C.CHAPTERS, parent=volume_id).values()
        )
        for chapter in chapters:
            key = chapter.parent_id
            words[key] = words.get(key, 0) + count_words(chapter.body)
        return words

    def _response(self, stored: Stored) -> Resource:
        doc = stored.document
        if doc.kind == "volume":
            return stored.resource(words=self._volume_words(doc.id).get(doc.id, 0))
        return stored.resource()

    def list(self, collection: C) -> list[Resource]:
        items = sorted(self.entries(collection).values(), key=lambda row: (row.document.order, row.document.id))
        if collection == C.VOLUMES and items:
            words = self._volume_words()
            return [row.resource(words=words.get(row.document.id, 0)) for row in items]
        return [row.resource() for row in items]

    def get(self, collection: C, key: str) -> Resource:
        return self._response(self.require(collection, key))

    def create(self, collection: C, request: ResourceCreate) -> Resource:
        document = self.plan_create(collection, request, uuid4().hex)
        return self._response(self.repo.save(collection, document))

    def plan_create(self, collection: C, request: ResourceCreate, key: str) -> Document:
        stamp = utcnow()
        document = Document(**request.model_dump(exclude={"order"}), order=0 if request.order is None else request.order,
                            id=key, created_at=stamp, updated_at=stamp)
        document = normalize(collection, document)
        validate_links(collection, document, self.lookup, self.documents)
        if request.order is None:
            siblings = (node.order for node in self.documents(collection) if node.parent_id == document.parent_id)
            last = max(siblings, default=None)
            if last is not None:
                step = 1 if document.kind == "event" else ORDER_STEP
                document = document.model_copy(update={"order": last + step})
        return document

    def update(self, collection: C, key: str, request: ResourcePatch) -> Resource:
        old = self.find(collection, key)
        if old is None or old.revision != request.version:
            raise conflict()
        changes = request.model_dump(exclude_unset=True, exclude={"version"})
        if not changes:
            return self._response(old)
        if old.shared is not None and "order" in changes:
            if changes.get("parent_id", old.document.parent_id) == old.document.parent_id:
                raise invalid("共享语料格式不支持自定义顺序。")
            # The library move form sends a sibling order even when the format cannot store it.
            del changes["order"]
        document = self.plan_update(collection, old, changes)
        return self._response(self.repo.save(collection, document, previous=old))

    def plan_update(self, collection: C, old: Stored, changes: dict) -> Document:
        document = normalize(collection, old.document.model_copy(update={**changes, "updated_at": utcnow()}))
        validate_links(collection, document, self.lookup, self.documents, old.document)
        return document

    def commit_document(self, collection: C, document: Document, *, previous: Stored | None = None) -> Stored:
        validate_links(collection, document, self.lookup, self.documents, previous.document if previous else None)
        return self.repo.save(collection, document, previous=previous)

    def save_draft(self, key: str, raw: bytes, *, json_format: bool) -> Path:
        if not ID_NAME(key):
            raise ValueError("invalid draft ID")
        directory = self.repo.root / ".workspace" / "workflow-drafts"
        checked(directory.parent, directory=True)
        directory.mkdir(exist_ok=True)
        checked(directory, directory=True)
        path = directory / (key + (".json" if json_format else ".md"))
        if not checked(path, directory=False, missing=True):
            try:
                write_atomic(path, raw)
                return path.relative_to(self.repo.root)
            except FileExistsError:
                pass
        if read_bytes(path) != raw:
            raise conflict()
        return path.relative_to(self.repo.root)

    def delete(self, collection: C, key: str, revision: str) -> None:
        old = self.find(collection, key)
        if old is None or old.revision != revision:
            raise conflict()
        for group in DEPENDENTS[collection]:
            for node in self.documents(group):
                if node.id != key and any(
                    target_group == collection and target == key for target_group, target, _ in references(group, node)
                ):
                    raise WorkbenchError(409, f"无法删除：资源「{node.title}」仍依赖此项。请先解除关联或移走子项。")
        self.repo.delete(collection, old)
