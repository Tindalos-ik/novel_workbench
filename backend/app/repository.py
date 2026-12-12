import re
from dataclasses import dataclass
from pathlib import Path

import yaml

from .domain import DEFAULT_CATEGORIES, normalize
from .errors import WorkbenchError, invalid
from .files import checked, compare, move_atomic, read_bytes, version, write_atomic
from .markdown import count_words, dump, dump_markdown, load
from .models import Collection as C
from .models import Document, Resource, utcnow
from .modules.corpus import SHARED_ORDER, CategoryPaths, SharedCorpus


ID_NAME = re.compile(r"[0-9a-f]{32}").fullmatch
OUTLINE_SCOPES = ("book", "volume", "chapter")
DIRECTORIES = ("chapters", "outlines", *OUTLINE_SCOPES, "worldbuilding", "characters",
               "timelines", "foreshadowing", "corpus", ".workspace")
ORDER_STEP = 1024


@dataclass(slots=True)
class Stored:
    path: Path
    relative_path: str
    document: Document
    disk_version: str
    shared: SharedCorpus | None = None

    @property
    def revision(self) -> str:
        # A third-party move changes the revision even with identical bytes. A change in
        # shared category resolution also invalidates a previously read parent_id.
        identity = f"{self.disk_version}:{self.relative_path}"
        if self.shared is not None:
            identity += f":{self.document.parent_id or ''}"
        return version(identity.encode())

    def resource(self, *, words: int | None = None) -> Resource:
        return Resource(**self.document.model_dump(), path=self.relative_path, version=self.revision,
                        words=count_words(self.document.body) if words is None else words)


class Repository:
    def __init__(self, root: Path):
        self.root = root

    def location(self, collection: C, document: Document) -> Path:
        if collection == C.VOLUMES:
            return self.root / "chapters" / document.id / "volume.json"
        if collection == C.CHAPTERS:
            return self.root / "chapters" / document.parent_id / f"{document.id}.md"
        if collection == C.OUTLINES:
            return self.root / "outlines" / document.meta["scope"] / f"{document.id}.md"
        suffix = ".json" if document.kind == "timeline" else ".md"
        return self.root / collection / f"{document.id}{suffix}"

    def _stored(self, path: Path, document: Document, raw: bytes, shared: SharedCorpus | None = None) -> Stored:
        return Stored(path, path.relative_to(self.root).as_posix(), document, version(raw), shared)

    def _read(self, collection: C, path: Path) -> Stored:
        raw = read_bytes(path)
        shared = None
        try:
            if path.suffix == ".json":
                document = Document.model_validate_json(raw)
            else:
                meta, body = load(raw)
                if collection == C.CORPUS and "shared_id" in meta:
                    shared = SharedCorpus.model_validate(meta)
                    document = shared.document(body)
                else:
                    if collection == C.CHAPTERS:
                        meta["parent_id"] = path.parent.name
                    document = Document.model_validate({**meta, "body": body})
            document = normalize(collection, document)
            expected = self.location(collection, document)
            if (path.name != expected.name if collection == C.OUTLINES else path != expected):
                raise ValueError("document name or directory differs from metadata")
        except (ValueError, yaml.YAMLError, WorkbenchError, RecursionError) as exc:
            raise WorkbenchError(409, f"资源文件格式不正确：{path.relative_to(self.root).as_posix()}。") from exc
        return self._stored(path, document, raw, shared)

    @staticmethod
    def _entries(directory: Path):
        if checked(directory, directory=True, missing=True):
            yield from directory.iterdir()

    def _files(self, directory: Path, *suffixes: str, key: str | None = None):
        if key is None:
            for entry in self._entries(directory):
                if entry.suffix in suffixes and ID_NAME(entry.stem):
                    yield entry
        elif checked(directory, directory=True, missing=True):
            for suffix in suffixes:
                entry = directory / f"{key}{suffix}"
                if checked(entry, directory=False, missing=True):
                    yield entry

    def _paths(self, collection: C, key: str | None = None, *, parent: str | None = None):
        if collection in (C.VOLUMES, C.CHAPTERS):
            chapters = self.root / "chapters"
            volume_id = key if collection == C.VOLUMES else parent
            if volume_id is None:
                volumes = self._entries(chapters)
            elif checked(chapters, directory=True, missing=True):
                volumes = (chapters / volume_id,)
            else:
                return
            for volume in volumes:
                if not ID_NAME(volume.name) or not checked(volume, directory=True, missing=True):
                    continue
                config = volume / "volume.json"
                exists = checked(config, directory=False, missing=True)
                if collection == C.VOLUMES:
                    if exists:
                        yield config
                else:
                    for chapter in self._files(volume, ".md", key=key):
                        if not exists:
                            raise WorkbenchError(409, "章节所在的分卷缺少 volume.json。")
                        yield chapter
        elif collection == C.OUTLINES:
            outlines = self.root / "outlines"
            if checked(outlines, directory=True, missing=True):
                for scope in OUTLINE_SCOPES:
                    yield from self._files(outlines / scope, ".md", key=key)
        else:
            suffixes = (".md", ".json") if collection == C.TIMELINES else (".md",)
            yield from self._files(self.root / collection, *suffixes, key=key)

    def _scan(self, collection: C, key: str | None = None, *, parent: str | None = None, omit: Path | None = None):
        for path in self._paths(collection, key, parent=parent):
            if path == omit:
                continue
            try:
                stored = self._read(collection, path)
            except FileNotFoundError:
                # An external editor removed the entry after enumeration.
                continue
            yield stored

    def entries(self, collection: C, key: str | None = None, *, parent: str | None = None) -> dict[str, Stored]:
        entries = {}
        book_outline = False
        for stored in self._scan(collection, key, parent=parent):
            ident = stored.document.id
            if ident in entries:
                raise WorkbenchError(409, f"集合中存在重复的资源 ID：{ident}。")
            if collection == C.OUTLINES and stored.document.meta["scope"] == "book":
                if book_outline:
                    raise WorkbenchError(409, "一个项目只能有一份总纲。")
                book_outline = True
            entries[ident] = stored
        if collection == C.CORPUS:
            categories = None
            for stored in entries.values():
                if stored.shared is None or not stored.shared.category_path:
                    continue
                if categories is None:
                    source = entries.values() if key is None else self._scan(C.CORPUS, omit=stored.path)
                    categories = CategoryPaths(row.document for row in source)
                if parent_id := categories.resolve(stored.shared.category_path):
                    stored.document = stored.document.model_copy(update={"parent_id": parent_id})
        return entries

    def find(self, collection: C, key: str) -> Stored | None:
        return self.entries(collection, key).get(key)

    def _serialized(self, document: Document, path: Path, previous: Stored | None) -> tuple[bytes, SharedCorpus | None]:
        if previous is None or previous.shared is None:
            return dump(document, path), None
        if document.order != SHARED_ORDER:
            raise invalid("共享语料格式不支持自定义顺序。")
        shared = previous.shared
        category_path = shared.category_path
        if document.parent_id != previous.document.parent_id:
            if document.parent_id is None:
                category_path = []
            else:
                categories = CategoryPaths(row.document for row in self._scan(C.CORPUS, omit=previous.path))
                category_path = categories.names_for(document.parent_id)
        shared = shared.model_copy(update={
            "title": document.title, "category_path": category_path, "tags": document.tags,
            "source": document.meta["source"], "notes": document.meta["notes"], "updated_at": document.updated_at,
        })
        return dump_markdown(shared.model_dump(mode="json"), document.body), shared

    def document_revision(self, collection: C, document: Document, *, previous: Stored | None = None) -> str:
        path = self.location(collection, document)
        raw, shared = self._serialized(document, path, previous)
        return self._stored(path, document, raw, shared).revision

    def save(self, collection: C, document: Document, previous: Stored | None = None) -> Stored:
        path = self.location(collection, document)
        for part in reversed(path.parent.relative_to(self.root).parents):
            checked(self.root / part, directory=True)
        if previous is None and collection == C.VOLUMES:
            # A durable creation intent may retry after the directory was made but before volume.json.
            path.parent.mkdir(exist_ok=True)
        checked(path.parent, directory=True)
        raw, shared = self._serialized(document, path, previous)
        if previous is None:
            write_atomic(path, raw)
        elif path == previous.path:
            write_atomic(path, raw, expected=previous.disk_version)
        else:
            checked(previous.path.parent, directory=True)
            move_atomic(previous.path, path, raw, expected=previous.disk_version)
        return self._stored(path, document, raw, shared)

    def delete(self, collection: C, stored: Stored) -> None:
        path = stored.path
        checked(path.parent, directory=True)
        if collection == C.VOLUMES and any(entry != path for entry in path.parent.iterdir()):
            raise WorkbenchError(409, "分卷目录仍有其他文件，请移走相关文件后再删除分卷。")
        compare(path, stored.disk_version)
        path.unlink()
        if collection == C.VOLUMES:
            try:
                path.parent.rmdir()
            except OSError:
                # An external editor may have added an unrelated file; never remove it.
                pass


def initialize(root: Path) -> None:
    from uuid import uuid4

    for name in DIRECTORIES:
        directory = root / "outlines" / name if name in OUTLINE_SCOPES else root / name
        directory.mkdir(exist_ok=False)
    repo = Repository(root)
    stamp = utcnow()
    for collection, titles in DEFAULT_CATEGORIES.items():
        for index, title in enumerate(titles, 1):
            doc = Document(id=uuid4().hex, title=title, kind="category", order=index * ORDER_STEP,
                           created_at=stamp, updated_at=stamp)
            repo.save(collection, doc)
