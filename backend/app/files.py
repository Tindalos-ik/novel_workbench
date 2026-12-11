import hashlib
import json
import os
import stat
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from tempfile import NamedTemporaryFile

from .errors import WorkbenchError, conflict, invalid

PROJECT_FILE = "project.json"


def workbench_root() -> Path:
    if override := os.environ.get("NOVEL_WORKBENCH_ROOT"):
        root = Path(override)
        if not root.is_absolute():
            raise ValueError("NOVEL_WORKBENCH_ROOT 必须是绝对路径。")
        return root.resolve()
    return Path(__file__).resolve().parents[2]


def version(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def json_bytes(data: dict) -> bytes:
    return (json.dumps(data, ensure_ascii=False, indent=2) + "\n").encode("utf-8")


def checked(path: Path, *, directory: bool, missing: bool = False) -> bool:
    """Inspect this entry itself; callers also check every managed ancestor."""
    try:
        info = path.lstat()
    except FileNotFoundError:
        if missing:
            return False
        raise
    if stat.S_ISLNK(info.st_mode) or (
        getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
    ):
        raise WorkbenchError(403, "不允许访问符号链接、目录联接或重解析点。")
    expected = stat.S_ISDIR if directory else stat.S_ISREG
    if not expected(info.st_mode):
        raise WorkbenchError(409, "项目内的文件或目录类型不正确。")
    if not directory and info.st_nlink > 1:
        raise WorkbenchError(403, "不允许访问带有硬链接的项目文件。")
    return True


def project_path(value: str) -> Path:
    path = Path(value)
    if (
        not path.is_absolute()
        or path == Path(path.anchor)
        or ".." in path.parts
        or (os.name == "nt" and path.drive.startswith("\\"))
        or (os.name != "nt" and path.anchor != "/")
    ):
        raise invalid("项目路径必须是本机的绝对目录路径，且不能包含上级路径。")
    for part in path.parts[1:]:
        if any(c in part for c in ('\x00', ':', '*', '?', '"', '<', '>', '|')) or (
            os.name == "nt" and (Path(part).is_reserved() or part.endswith((" ", ".")))
        ):
            raise invalid("项目路径包含非法目录名。")
    for parent in reversed(path.parents):
        if checked(parent, directory=True, missing=True) and (
            parent / PROJECT_FILE
        ).exists():
            raise invalid("不能在已有小说项目中打开或创建另一个项目。")
    if checked(path, directory=True, missing=True):
        return path.resolve(strict=True)
    return path


def read_bytes(path: Path) -> bytes:
    checked(path, directory=False)
    return path.read_bytes()


def read_bounded(path: Path, max_bytes: int, *, too_large: str) -> bytes:
    """Read at most max_bytes + 1 bytes from an already checked file."""
    with path.open("rb") as stream:
        data = stream.read(max_bytes + 1)
    if len(data) > max_bytes:
        raise WorkbenchError(413, too_large)
    return data


def compare(path: Path, expected: str) -> None:
    try:
        if version(read_bytes(path)) == expected:
            return
    except FileNotFoundError:
        pass
    raise conflict()


@contextmanager
def staged_write(path: Path, raw: bytes) -> Iterator[Path]:
    with NamedTemporaryFile(dir=path.parent, prefix=".novel-", suffix=".tmp", delete=False) as stream:
        temporary = Path(stream.name)
        try:
            stream.write(raw)
            stream.flush()
            os.fsync(stream.fileno())
        except BaseException:
            stream.close()
            temporary.unlink(missing_ok=True)
            raise
    try:
        yield temporary
    finally:
        temporary.unlink(missing_ok=True)


def write_atomic(path: Path, raw: bytes, *, expected: str | None = None) -> None:
    with staged_write(path, raw) as temporary:
        if expected is None:
            if os.name == "nt":
                # Windows rename fails if the destination already exists.
                temporary.rename(path)
            else:
                os.link(temporary, path)
        else:
            compare(path, expected)
            os.replace(temporary, path)


def move_atomic(source: Path, target: Path, raw: bytes, *, expected: str) -> None:
    # Keep a complete document even if interrupted between moving and replacing it.
    with staged_write(target, raw) as temporary:
        compare(source, expected)
        if checked(target, directory=False, missing=True):
            raise WorkbenchError(409, "目标目录已存在同一资源。")
        source.rename(target)
        try:
            compare(target, expected)
            os.replace(temporary, target)
        except OSError:
            compare(target, expected)
            if not checked(source, directory=False, missing=True):
                target.rename(source)
            raise
