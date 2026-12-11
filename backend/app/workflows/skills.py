import os
import re
from pathlib import Path, PureWindowsPath

from ..errors import WorkbenchError, invalid
from ..files import checked, read_bounded

_SKILL_ID = re.compile(r"[^\W_][\w-]{0,99}")
_SKILL_FILE = "SKILL.md"
_MAX_SKILL_BYTES = 24_000
_UNAVAILABLE = "所选工作台 Skill 已不存在或不可安全访问；请重新选择。"


def workbench_root() -> Path:
    if override := os.environ.get("NOVEL_WORKBENCH_ROOT"):
        root = Path(override)
        if not root.is_absolute():
            raise ValueError("NOVEL_WORKBENCH_ROOT 必须是绝对路径。")
        return root.resolve()
    return Path(__file__).resolve().parents[3]


def _valid_id(value) -> bool:
    return isinstance(value, str) and bool(_SKILL_ID.fullmatch(value)) and not PureWindowsPath(value).is_reserved()


def selected_skill(config: dict, node_type: str) -> str:
    if node_type != "agent" or config.get("provider") != "agy":
        raise invalid("仅 AGY Agent 节点可以选择工作台 Skill。")
    skill_id = config["skill"]
    if not _valid_id(skill_id):
        raise invalid("工作台 Skill 必须使用目录标识，不能使用路径或模板变量。")
    return skill_id


def _checked(path: Path, *, directory: bool) -> bool:
    try:
        return checked(path, directory=directory, missing=True)
    except (OSError, WorkbenchError):
        return False


def _entries(root: Path):
    agents = root / ".agents"
    directory = agents / "skills"
    if all(_checked(path, directory=True) for path in (root, agents, directory)):
        try:
            yield from directory.iterdir()
        except OSError:
            return


def _skill_file(entry: Path) -> Path | None:
    if _checked(entry, directory=True):
        path = entry / _SKILL_FILE
        if _checked(path, directory=False):
            return path
    return None


def list_skills(root: Path) -> list[dict[str, str]]:
    names = sorted(entry.name for entry in _entries(root) if _valid_id(entry.name) and _skill_file(entry) is not None)
    return [dict(id=name, name=name) for name in names]


def require_skill(root: Path, skill_id: str) -> Path:
    # Match the listed ID exactly, even on a case-insensitive filesystem.
    for entry in _entries(root):
        if entry.name == skill_id and (path := _skill_file(entry)) is not None:
            return path
    raise invalid(_UNAVAILABLE)


def read_skill(root: Path, skill_id: str) -> tuple[Path, str]:
    path = require_skill(root, skill_id)
    try:
        data = read_bounded(path, _MAX_SKILL_BYTES, too_large="所选工作台 SKILL.md 超过 24,000 字节。")
    except OSError:
        raise invalid(_UNAVAILABLE) from None
    encoding_error = "所选工作台 SKILL.md 必须是 UTF-8 文本。"
    try:
        body = data.decode("utf-8-sig")
    except UnicodeDecodeError:
        raise invalid(encoding_error) from None
    if "\x00" in body:
        raise invalid(encoding_error)
    return path, body
