import json
from collections.abc import AsyncIterator
from contextlib import aclosing
from itertools import chain
from pathlib import Path
from time import monotonic

from watchfiles import Change, awatch

from .errors import WorkbenchError
from .files import PROJECT_FILE, checked
from .models import Collection
from .repository import ID_NAME, OUTLINE_SCOPES

FILE_COLLECTIONS = {
    collection: (".md", ".json") if collection == Collection.TIMELINES else (".md",)
    for collection in Collection
    if collection not in (Collection.CHAPTERS, Collection.VOLUMES, Collection.OUTLINES)
}


def directories(root: Path) -> tuple[Path, ...]:
    result = []

    def add(path: Path) -> bool:
        try:
            if checked(path, directory=True, missing=True):
                result.append(path)
                return True
        except WorkbenchError:
            # Unsafe entries must not be watched, even if present at the expected name.
            pass
        return False

    if not add(root):
        return ()
    if add(root / "chapters"):
        for entry in (root / "chapters").iterdir():
            if ID_NAME(entry.name):
                add(entry)
    if add(root / "outlines"):
        for name in OUTLINE_SCOPES:
            add(root / "outlines" / name)
    for collection in Collection:
        if collection not in (Collection.CHAPTERS, Collection.VOLUMES, Collection.OUTLINES):
            add(root / collection)
    return tuple(sorted(result))


def affected(root: Path, changes: set[tuple[Change, str]], topology: set[Path]) -> tuple[set[Collection], bool]:
    collections: set[Collection] = set()
    project = False
    for change, path in chain(((kind, Path(name)) for kind, name in changes), ((None, p) for p in topology)):
        if not path.is_relative_to(root):
            continue
        parts = path.relative_to(root).parts
        if not parts:
            return set(Collection), True
        if parts == (PROJECT_FILE,):
            project = True
        elif parts[0] == "chapters":
            volume_file = len(parts) == 3 and ID_NAME(parts[1]) and parts[2] == "volume.json"
            chapter_file = len(parts) == 3 and ID_NAME(parts[1]) and path.suffix == ".md" and ID_NAME(path.stem)
            if change is None or chapter_file or (volume_file and change != Change.modified):
                collections.update((Collection.VOLUMES, Collection.CHAPTERS))
            elif volume_file:
                collections.add(Collection.VOLUMES)
        elif parts[0] == "outlines":
            if change is None or (len(parts) == 3 and parts[1] in OUTLINE_SCOPES
                                  and path.suffix == ".md" and ID_NAME(path.stem)):
                collections.add(Collection.OUTLINES)
        elif parts[0] in FILE_COLLECTIONS:
            collection = Collection(parts[0])
            if change is None or (len(parts) == 2 and path.suffix in FILE_COLLECTIONS[collection]
                                  and ID_NAME(path.stem)):
                collections.add(collection)
    return collections, project


async def stream(root: Path, watched: tuple[Path, ...]) -> AsyncIterator[str]:
    connected = False
    last_send = monotonic()
    while watched:
        try:
            async with aclosing(awatch(*watched, recursive=False, debounce=200, step=50,
                                       rust_timeout=1000, yield_on_timeout=True)) as watch:
                async for changes in watch:
                    if not connected:
                        connected = True
                        yield ": 已连接\n\n"
                    current = directories(root)
                    topology = set(current).symmetric_difference(watched) if current != watched else set()
                    collections, project = affected(root, changes, topology)
                    if collections or project:
                        data = json.dumps({"collections": [name for name in Collection if name in collections],
                                           "project": project}, separators=(",", ":"))
                        yield f"data: {data}\n\n"
                        last_send = monotonic()
                    elif monotonic() - last_send >= 15:
                        yield ": 心跳\n\n"
                        last_send = monotonic()
                    if current != watched:
                        watched = current
                        break
        except (OSError, RuntimeError, WorkbenchError):
            # The client reconnects and revalidates the project when a watch is lost.
            yield "event: error\ndata: {\"detail\":\"项目文件监听已断开。\"}\n\n"
            return
