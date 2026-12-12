import re
import sqlite3
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Annotated

from fastapi import APIRouter, FastAPI, Header, Query, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, StreamingResponse
from starlette.exceptions import HTTPException

from . import events
from .agents.api import agent_router
from .agents.runtime import Runtime
from .errors import WorkbenchError
from .files import workbench_root
from .models import Collection, Identifier, Resource, ResourceCreate, ResourcePatch, Version
from .projects import Project, ProjectCreate, ProjectOpen, ProjectPatch, Projects, default_state_dir
from .repository import Repository, initialize
from .resources import Resources
from .roles.router import role_router
from .workflows.api import workflow_router
from .workflows.engine import WorkflowEngine
from .workflows.services import WorkflowServices
from .workflows.store import WorkflowStore


LOOPBACK_HOST = re.compile(r"(?:localhost|127\.0\.0\.1|\[::1\])(?::[0-9]{1,5})?", re.IGNORECASE)
DEV_ORIGINS = [f"http://{host}:{port}" for host in ("localhost", "127.0.0.1", "[::1]")
               for port in (4173, 5173)]
ProjectId = Annotated[Identifier, Header(alias="X-Project-Id")]


def problem(status: int, detail: str, headers: dict[str, str] | None = None) -> JSONResponse:
    return JSONResponse({"detail": detail}, status_code=status, headers=headers)


def create_app(state_dir: Path | None = None) -> FastAPI:
    directory = (state_dir or default_state_dir()).resolve()
    projects = Projects(directory, initialize)
    agents = Runtime(directory)

    def resources(project_id: str) -> Resources:
        with projects.lock:
            root, _, _ = projects.locate(project_id)
        return Resources(Repository(root))

    workflows = WorkflowEngine(WorkflowStore(directory), WorkflowServices(resources, agents, skill_root=workbench_root()))

    def role_resources(project_id: str) -> Resources:
        selected = resources(project_id)
        root = selected.repo.root
        if root.is_relative_to(directory) or directory.is_relative_to(root):
            raise WorkbenchError(409, "小说目录必须与工作台私有状态目录分开。")
        return selected

    agents.roles.resources = role_resources
    agents.roles.workflow_references = workflows.store.role_references

    @asynccontextmanager
    async def lifespan(_app):
        agents.shutting_down = False
        try:
            workflows.start()
            yield
        finally:
            try:
                await workflows.shutdown()
            finally:
                await agents.shutdown()

    app = FastAPI(title="小说创作工作台", version="0.1.0", docs_url=None, redoc_url=None, lifespan=lifespan)
    app.state.agents = agents
    app.state.workflows = workflows
    api = APIRouter(prefix="/api/v1")
    app.add_middleware(CORSMiddleware, allow_origins=DEV_ORIGINS,
                       allow_methods=["GET", "POST", "PATCH", "PUT", "DELETE"],
                       allow_headers=["Content-Type", "X-Project-Id", "X-Workbench-Agent", "Last-Event-ID"])

    @app.middleware("http")
    async def local_only(request: Request, call_next):
        host = request.headers.get("host", "")
        if not LOOPBACK_HOST.fullmatch(host):
            return problem(403, "只允许通过本机回环地址访问工作台。")
        origin = request.headers.get("origin")
        if origin is not None:
            if origin not in DEV_ORIGINS and origin != f"{request.url.scheme}://{host}":
                return problem(403, "不允许此来源访问本地工作台。")
        elif request.headers.get("sec-fetch-site") in ("same-site", "cross-site"):
            return problem(403, "不允许此来源访问本地工作台。")
        return await call_next(request)

    @app.exception_handler(WorkbenchError)
    async def business_error(_, exc: WorkbenchError):
        return problem(exc.status, exc.detail)

    @app.exception_handler(RequestValidationError)
    async def validation_error(request, exc: RequestValidationError):
        location = ".".join(map(str, exc.errors()[0]["loc"][1:]))
        if request.url.path.startswith("/api/v1/agents/") or not re.fullmatch(r"[A-Za-z_][A-Za-z_0-9.-]{0,80}", location):
            location = ""
        return problem(422, f"请求字段缺失或格式不正确{f'：{location}' if location else '。'}")

    @app.exception_handler(HTTPException)
    async def http_error(_, exc: HTTPException):
        messages = {404: "接口不存在。", 405: "该接口不支持此请求方法。"}
        return problem(exc.status_code, messages.get(exc.status_code, "请求失败。"), exc.headers)

    @app.exception_handler(OSError)
    async def disk_error(_, exc: OSError):
        if isinstance(exc, PermissionError):
            return problem(403, "没有访问项目文件或目录的权限，或文件正被其他程序占用。")
        if isinstance(exc, FileNotFoundError):
            return problem(404, "项目文件或目录已不存在。")
        if isinstance(exc, FileExistsError):
            return problem(409, "同名文件或目录已存在，未覆盖磁盘内容。")
        return problem(500, "无法访问本地磁盘，请检查项目目录、文件占用和剩余空间。")

    @app.exception_handler(sqlite3.Error)
    async def storage_error(request, _exc):
        if request.url.path.startswith("/api/workflows"):
            return problem(503, "工作流本地记录不可用；请检查数据库和状态目录。")
        return problem(503, "Agent 本地记录不可用；请检查数据库和状态目录。小说功能不受影响。")

    @api.get("/health")
    def health() -> dict[str, str]:
        return {"status": "ok"}

    @api.post("/projects", status_code=201)
    def create_project(body: ProjectCreate) -> Project:
        return projects.create(body)

    @api.post("/projects/open")
    def open_project(body: ProjectOpen) -> Project:
        return projects.open(body)

    @api.get("/projects/recent")
    def recent_projects() -> list[Project]:
        return projects.recent()

    @api.patch("/projects/{project_id}")
    def update_project(project_id: Identifier, body: ProjectPatch) -> Project:
        return projects.update(project_id, body)

    @api.get("/events")
    def watch_project(project_id: Annotated[Identifier, Query()]):
        with projects.lock:
            root, _, _ = projects.locate(project_id)
            watched = events.directories(root)
        return StreamingResponse(events.stream(root, watched), media_type="text/event-stream",
                                 headers={"Cache-Control": "no-cache, no-transform", "X-Accel-Buffering": "no"})

    api.include_router(agent_router(agents, projects))
    api.include_router(role_router(agents.roles))

    @api.get("/{collection}")
    def list_resources(collection: Collection, project_id: ProjectId) -> list[Resource]:
        with projects.lock:
            return resources(project_id).list(collection)

    @api.get("/{collection}/{resource_id}")
    def get_resource(collection: Collection, resource_id: Identifier, project_id: ProjectId) -> Resource:
        with projects.lock:
            return resources(project_id).get(collection, resource_id)

    @api.post("/{collection}", status_code=201)
    def create_resource(collection: Collection, body: ResourceCreate, project_id: ProjectId) -> Resource:
        with projects.lock:
            return resources(project_id).create(collection, body)

    @api.patch("/{collection}/{resource_id}")
    def update_resource(collection: Collection, resource_id: Identifier,
                        body: ResourcePatch, project_id: ProjectId) -> Resource:
        with projects.lock:
            return resources(project_id).update(collection, resource_id, body)

    @api.delete("/{collection}/{resource_id}", status_code=204)
    def delete_resource(collection: Collection, resource_id: Identifier, project_id: ProjectId,
                        version: Annotated[Version, Query()]) -> Response:
        with projects.lock:
            resources(project_id).delete(collection, resource_id, version)
        return Response(status_code=204)

    app.include_router(api)
    app.include_router(workflow_router(workflows, projects, resources))
    return app


app = create_app()
