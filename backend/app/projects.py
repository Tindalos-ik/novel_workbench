import os
from collections.abc import Callable
from datetime import datetime
from pathlib import Path
from threading import RLock
from uuid import uuid4

from pydantic import BaseModel, Field, ValidationError

from .errors import WorkbenchError, conflict
from .files import PROJECT_FILE, checked, json_bytes, project_path, read_bytes, version, write_atomic
from .models import Identifier, Input, Title, Version, reject_null, utcnow


class ProjectFields(Input):
    title: Title
    author: str = ""
    description: str = ""


class ProjectCreate(ProjectFields):
    path: str = Field(min_length=1)


class ProjectOpen(Input):
    path: str = Field(min_length=1)


class ProjectPatch(Input):
    title: Title | None = None
    author: str | None = None
    description: str | None = None
    version: Version

    _reject_null = reject_null("title", "author", "description")


class ProjectDisk(ProjectFields):
    id: Identifier
    created_at: datetime
    updated_at: datetime
    format_version: int = 1


class Project(BaseModel):
    id: Identifier
    path: str
    title: Title
    author: str
    description: str
    created_at: datetime
    updated_at: datetime
    version: Version


class RecentProjects(Input):
    paths: list[str]


class Projects:
    def __init__(self, state_dir: Path, initialize: Callable[[Path], None]):
        self.state_dir = state_dir
        self.initialize = initialize
        self.paths: dict[str, Path] = {}
        self.lock = RLock()

    def _read(self, root: Path) -> tuple[ProjectDisk, str]:
        try:
            raw = read_bytes(root / PROJECT_FILE)
        except FileNotFoundError as exc:
            raise WorkbenchError(404, "该目录不是有效的小说项目（缺少 project.json）。") from exc
        try:
            data = ProjectDisk.model_validate_json(raw)
            if data.format_version != 1:
                raise ValueError
        except ValueError as exc:
            raise WorkbenchError(409, "项目配置损坏或项目格式版本不受支持。") from exc
        return data, version(raw)

    @staticmethod
    def _response(root: Path, data: ProjectDisk, revision: str) -> Project:
        return Project(**data.model_dump(exclude={"format_version"}), path=str(root), version=revision)

    def _state(self) -> tuple[list[str], str | None]:
        self.state_dir.mkdir(parents=True, exist_ok=True)
        registry = self.state_dir / "recent.json"
        if not checked(registry, directory=False, missing=True):
            return [], None
        raw = read_bytes(registry)
        try:
            return RecentProjects.model_validate_json(raw).paths, version(raw)
        except ValidationError as exc:
            raise WorkbenchError(409, "最近项目记录格式错误。") from exc

    def _check_identity(self, root: Path, data: ProjectDisk) -> None:
        other = self.paths.get(data.id)
        if other is not None and other != root:
            try:
                existing, _ = self._read(project_path(str(other)))
            except (OSError, WorkbenchError):
                return
            if existing.id == data.id:
                raise WorkbenchError(409, "另一个目录已使用同一项目 ID，不能同时打开两个副本。")

    def _register(self, root: Path, data: ProjectDisk, revision: str,
                  state: tuple[list[str], str | None]) -> Project:
        self._check_identity(root, data)
        paths, old = state
        if not paths or paths[0] != str(root):
            updated = [str(root), *(path for path in paths if path != str(root))][:30]
            write_atomic(self.state_dir / "recent.json", json_bytes({"paths": updated}), expected=old)
        self.paths[data.id] = root
        return self._response(root, data, revision)

    def create(self, request: ProjectCreate) -> Project:
        with self.lock:
            root = project_path(request.path)
            state_path = self.state_dir.resolve()
            if root == state_path or root in state_path.parents or state_path in root.parents:
                raise WorkbenchError(422, "项目目录与工作台配置目录必须分开。")
            state = self._state()
            root.mkdir(parents=True, exist_ok=True)
            if next(root.iterdir(), None) is not None:
                raise WorkbenchError(409, "目标目录非空；请选择空目录或打开已有项目。")
            data = ProjectDisk(**request.model_dump(exclude={"path"}), id=uuid4().hex,
                               created_at=utcnow(), updated_at=utcnow())
            raw = json_bytes(data.model_dump(mode="json"))
            self.initialize(root)
            write_atomic(root / PROJECT_FILE, raw)
            return self._register(root, data, version(raw), state)

    def open(self, request: ProjectOpen) -> Project:
        with self.lock:
            root = project_path(request.path)
            data, revision = self._read(root)
            return self._register(root, data, revision, self._state())

    def recent(self) -> list[Project]:
        with self.lock:
            paths, _ = self._state()
            projects = []
            for path in paths:
                try:
                    root = project_path(path)
                    data, revision = self._read(root)
                    self._check_identity(root, data)
                except (OSError, WorkbenchError):
                    continue
                self.paths[data.id] = root
                projects.append(self._response(root, data, revision))
            return projects

    def locate(self, project_id: str) -> tuple[Path, ProjectDisk, str]:
        root = self.paths.get(project_id)
        if root is None:
            self.recent()
            root = self.paths.get(project_id)
        if root is None:
            raise WorkbenchError(404, "未找到该项目，请先打开项目。")
        root = project_path(str(root))
        data, revision = self._read(root)
        if data.id != project_id:
            raise WorkbenchError(409, "磁盘上的项目 ID 已更改，请重新打开项目。")
        return root, data, revision

    def update(self, project_id: str, request: ProjectPatch) -> Project:
        with self.lock:
            root, data, revision = self.locate(project_id)
            if request.version != revision:
                raise conflict()
            changes = request.model_dump(exclude_unset=True, exclude={"version"})
            if not changes:
                return self._response(root, data, revision)
            data = data.model_copy(update={**changes, "updated_at": utcnow()})
            raw = json_bytes(data.model_dump(mode="json"))
            write_atomic(root / PROJECT_FILE, raw, expected=revision)
            return self._response(root, data, version(raw))


def default_state_dir() -> Path:
    if override := os.environ.get("NOVEL_WORKBENCH_STATE_DIR"):
        return Path(override).absolute()
    if local := os.environ.get("LOCALAPPDATA"):
        return Path(local) / "NovelWorkbench"
    return Path(os.environ.get("XDG_STATE_HOME") or Path.home() / ".local" / "state") / "novel-workbench"
