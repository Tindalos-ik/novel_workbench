from collections.abc import AsyncIterator
from typing import Annotated, Literal

from fastapi import APIRouter, Body, Depends, Header, Query, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.responses import StreamingResponse
from pydantic import Field, JsonValue, StrictBool, StringConstraints, ValidationError, model_validator

from ..errors import WorkbenchError
from ..models import Collection, Identifier, Input, reject_null
from ..repository import Repository
from ..resources import Resources
from ..roles.schemas import RoleDraft, RoleOverrides
from .public import redact
from .resources import instructions, lookup, search
from .store import session, task


Project = Annotated[Identifier, Header(alias='X-Project-Id')]
OptionalProject = Annotated[Identifier | None, Header(alias='X-Project-Id')]
Limit = Annotated[int, Query(ge=1, le=500)]
Offset = Annotated[int, Query(ge=0, le=100_000)]
Cursor = Annotated[int, Query(ge=0, le=9223372036854775807)]
Title = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=160)]
Group = Annotated[str, StringConstraints(strip_whitespace=True, max_length=120)]
Scope = Literal['global', 'project']
ProviderId = Literal['omp', 'codex', 'agy']


class Executable(Input):
    path: str | None = Field(max_length=1024)


class Config(Input):
    values: dict[str, JsonValue] = Field(max_length=64)


class Preferences(Input):
    defaultProvider: ProviderId | None


class CreateSession(Input):
    provider: ProviderId | None = None
    title: Title = '新会话'
    group: Group = ''
    config: dict[str, JsonValue] = Field(default_factory=dict, max_length=64)
    roleId: Identifier | None = None
    roleOverrides: RoleOverrides | None = None
    roleDraft: RoleDraft | None = None
    roleTest: StrictBool = False

    _reject_null = reject_null('provider')

    @model_validator(mode='after')
    def role_source(self):
        if self.roleId is not None or self.roleDraft is not None:
            if ((self.roleDraft is not None and (self.roleId is not None or not self.roleTest))
                    or self.provider is not None or self.config):
                raise ValueError('角色会话必须使用单一角色来源和 roleOverrides；草稿仅可用于角色测试。')
        elif self.roleTest or self.roleOverrides is not None:
            raise ValueError('请指定要使用的角色。')
        return self


class PatchSession(Input):
    title: Title | None = None
    group: Group | None = None
    archived: bool | None = None
    _reject_null = reject_null('title', 'group', 'archived')


class ResourceRef(Input):
    collection: Collection
    id: Identifier


class Attachment(Input):
    name: str = Field(min_length=1, max_length=200)
    mimeType: str = Field(min_length=1, max_length=60)
    data: str = Field(min_length=1, max_length=2_796_204)


class Message(Input):
    text: str = Field(max_length=24000)
    resourceRefs: list[ResourceRef] = Field(default_factory=list, max_length=12)
    attachments: list[Attachment] = Field(default_factory=list, max_length=4)


class Action(Input):
    data: dict[str, JsonValue] = Field(default_factory=dict, max_length=16)


class ApprovalChoice(Input):
    optionId: str = Field(min_length=1, max_length=120)


class Instruction(Input):
    text: str = Field(max_length=24000)
    version: Annotated[str, StringConstraints(pattern=r'^[0-9a-f]{64}$')] | None


async def check_header(request: Request):
    if request.headers.get('x-workbench-agent') != '1':
        raise WorkbenchError(403, '缺少工作台 Agent 请求头。')


async def read_message(request: Request) -> Message:
    if request.headers.get('content-type', '').split(';', 1)[0].strip().lower() != 'application/json':
        raise WorkbenchError(422, '发送消息需要 application/json。')
    upload = bytearray()
    async for chunk in request.stream():
        if len(upload) + len(chunk) > 6 * 1024**2:
            raise WorkbenchError(413, '消息超过 6 MiB。')
        upload.extend(chunk)
    try:
        return Message.model_validate_json(upload)
    except ValidationError as exc:
        raise RequestValidationError([dict(e, loc=('body', *e['loc'])) for e in exc.errors(include_input=False)]) from None


def markdown(store, sid, title, until):
    yield f'# {title.replace(chr(10), " ")}\n'
    after, pending, order, current_task = 0, {}, [], None

    def flush():
        for key in order:
            parts = pending[key]
            if parts:
                yield '\n## 助手\n\n' + ''.join(parts) + '\n'
        pending.clear()
        order.clear()

    while after < until:
        events = store.events(sid, after, 200)
        if not events:
            break
        for evt in events:
            after = evt['seq']
            if after > until:
                break
            kind, data = evt['kind'], evt['data']
            if current_task != evt['taskId'] and kind in ('message.user', 'message.start', 'text.delta', 'message.end'):
                yield from flush()
                current_task = evt['taskId']
            if kind == 'message.user':
                yield '\n## 用户\n\n' + data['text'] + '\n'
            elif kind in ('message.start', 'text.delta', 'message.end') and data.get('role') not in ('user', 'tool'):
                key = data.get('messageId', '')
                if not isinstance(key, str):
                    continue
                if key not in pending:
                    pending[key] = []
                    order.append(key)
                if isinstance(data.get('text'), str):
                    if kind == 'message.end':
                        pending[key] = [data['text']]
                    else:
                        pending[key].append(data['text'])
    yield from flush()


def agent_router(runtime, projects):
    async def ensure_storage():
        try:
            runtime.store.db
        except (OSError, WorkbenchError):
            raise WorkbenchError(503, 'Agent 本地记录不可用；请检查状态目录。小说功能不受影响。') from None

    router = APIRouter(prefix='/agents', tags=['Agent'], dependencies=[Depends(ensure_storage)])
    regular = APIRouter(dependencies=[Depends(check_header)])
    db = runtime.store
    registry = runtime.registry

    def root(pid):
        with projects.lock:
            path, _, _ = projects.locate(pid)
        state = db.directory
        if path.is_relative_to(state) or state.is_relative_to(path):
            raise WorkbenchError(409, '小说目录必须与工作台私有状态目录分开。')
        return path

    def scoped(pid, sid):
        return root(pid), db.get(pid, sid)

    @regular.get('/providers')
    async def providers():
        return [registry.describe(provider) for provider in ('omp', 'codex', 'agy')]

    @regular.put('/providers/{provider}/executable')
    async def executable(provider: str, value: Executable):
        return registry.override(provider, value.path)

    @regular.post('/providers/{provider}/probe')
    async def probe(provider: str):
        return await registry.probe(provider)

    @regular.post('/providers/{provider}/connection')
    async def connection(provider: str):
        return await runtime.connection(provider)

    @regular.get('/providers/{provider}/models')
    async def models(provider: str, pid: Project, session_id: Identifier | None = None):
        cwd = root(pid)
        row = db.get(pid, session_id) if session_id else None
        return await runtime.models(provider, row, cwd)

    def setting_scope(scope, pid):
        if scope == 'project':
            if pid is None:
                raise WorkbenchError(422, '项目配置需要 X-Project-Id。')
            root(pid)
            return pid
        return None

    @regular.get('/preferences')
    async def preferences(scope: Scope, pid: OptionalProject = None):
        return runtime.settings.preferences(setting_scope(scope, pid))

    @regular.put('/preferences')
    async def save_preferences(scope: Scope, config: Preferences, pid: OptionalProject = None):
        return runtime.settings.save_preferences(setting_scope(scope, pid), config.defaultProvider)

    @regular.get('/settings/{provider}')
    async def settings(provider: str, scope: Scope, pid: OptionalProject = None):
        return runtime.settings.view(provider, scope, setting_scope(scope, pid))

    @regular.put('/settings/{provider}')
    async def save_settings(provider: str, scope: Scope, config: Config, pid: OptionalProject = None):
        pid = setting_scope(scope, pid)
        runtime.settings.replace(provider, scope, config.values, pid)
        return runtime.settings.view(provider, scope, pid)

    @regular.get('/sessions')
    async def sessions(pid: Project, archived: bool = False, group: Annotated[Group | None, Query()] = None,
                       q: Annotated[str | None, Query(max_length=200)] = None,
                       limit: Limit = 100, offset: Offset = 0):
        root(pid)
        return [session(row) for row in db.list(pid, archived=archived, group=group, q=q, limit=limit, offset=offset)]

    @regular.get('/groups')
    async def groups(pid: Project, archived: bool = False):
        root(pid)
        return {'groups': db.groups(pid, archived)}

    @regular.post('/sessions', status_code=201)
    async def create(pid: Project, body: CreateSession):
        cwd = root(pid)
        snapshot = None
        if body.roleId is not None or body.roleDraft is not None:
            with projects.lock:
                snapshot = runtime.roles.resolve(
                    body.roleId, draft=body.roleDraft, overrides=body.roleOverrides, project_id=pid,
                    resources=Resources(Repository(cwd)), test=body.roleTest)
            provider, config = snapshot['provider'], snapshot['effective']
        else:
            provider = body.provider or runtime.settings.preferences(pid)['effectiveDefaultProvider']
            config = body.config
        registry.require(provider, cwd, new_session=True)
        if snapshot is None:
            runtime.settings.replace(provider, 'session', config, pid, persist=False)
        title = (snapshot['role']['name'] if snapshot is not None and 'title' not in body.model_fields_set
                 else body.title)
        row = db.create(pid, provider, cwd, redact(title, 160), redact(body.group, 120), config,
                        role_snapshot=snapshot)
        return session(row)

    @regular.get('/sessions/{sid}')
    async def get(pid: Project, sid: Identifier):
        return session(scoped(pid, sid)[1])

    @regular.patch('/sessions/{sid}')
    async def patch(pid: Project, sid: Identifier, body: PatchSession):
        cwd, row = scoped(pid, sid)
        if body.archived is True:
            runtime.ensure_idle(sid)
            if row['connected']:
                await runtime.close(row)
        return session(db.patch(sid, title=redact(body.title, 160) if body.title else None,
                                group=redact(body.group, 120) if body.group is not None else None,
                                archived=body.archived))

    @regular.delete('/sessions/{sid}', status_code=204)
    async def delete(pid: Project, sid: Identifier):
        _, row = scoped(pid, sid)
        if row['workflow'] is not None:
            raise WorkbenchError(409, '工作流会话保留为执行历史，可以归档但不能删除。')
        runtime.ensure_idle(sid)
        await runtime.close(row)
        db.delete(sid)
        runtime.notify()
        return Response(status_code=204)

    @regular.get('/sessions/{sid}/settings')
    async def session_settings(pid: Project, sid: Identifier):
        return runtime.configure_view(scoped(pid, sid)[1])

    @regular.put('/sessions/{sid}/settings')
    async def save_session_settings(pid: Project, sid: Identifier, config: Config):
        return await runtime.configure(scoped(pid, sid)[1], config.values)

    @regular.post('/sessions/{sid}/messages', status_code=202)
    async def message(pid: Project, sid: Identifier, request: Request):
        body = await read_message(request)
        cwd, row = scoped(pid, sid)
        return runtime.start(row, cwd, body)

    @regular.get('/sessions/{sid}/tasks')
    async def tasks(pid: Project, sid: Identifier, limit: Limit = 100, offset: Offset = 0):
        scoped(pid, sid)
        return [task(row) for row in db.tasks(sid, limit, offset)]

    @regular.get('/sessions/{sid}/tasks/{tid}')
    async def get_task(pid: Project, sid: Identifier, tid: Identifier):
        scoped(pid, sid)
        return task(db.get_task(sid, tid))

    @regular.post('/sessions/{sid}/stop')
    async def stop(pid: Project, sid: Identifier):
        return runtime.stop(scoped(pid, sid)[1])

    @regular.post('/sessions/{sid}/close')
    async def close(pid: Project, sid: Identifier):
        return await runtime.close(scoped(pid, sid)[1])

    @regular.post('/sessions/{sid}/resume')
    async def resume(pid: Project, sid: Identifier):
        cwd, row = scoped(pid, sid)
        return await runtime.resume(row, cwd)

    @regular.post('/sessions/{sid}/approvals/{request_id}', status_code=204)
    async def approve(pid: Project, sid: Identifier, request_id: str, body: ApprovalChoice):
        await runtime.approve(scoped(pid, sid)[1], request_id, body.optionId)
        return Response(status_code=204)

    @regular.post('/sessions/{sid}/actions/{name}')
    async def action(pid: Project, sid: Identifier, name: str, body: Annotated[Action | None, Body()] = None):
        cwd, row = scoped(pid, sid)
        return {'result': await runtime.action(row, cwd, name, body.data if body is not None else {})}

    @regular.get('/sessions/{sid}/history')
    async def history(pid: Project, sid: Identifier, after: Cursor = 0,
                      before: Cursor | None = None, latest: bool = False, limit: Limit = 200):
        scoped(pid, sid)
        if sum((after != 0, before is not None, latest)) > 1:
            raise WorkbenchError(422, '历史游标只能使用 after、before 或 latest 之一。')
        return db.history(sid, after, before, latest, limit)

    @router.get('/sessions/{sid}/events')
    async def events(sid: Identifier, project_id: Identifier, request: Request, after: Cursor = 0):
        scoped(project_id, sid)
        value = request.headers.get('last-event-id')
        if value:
            if not value.isascii() or not value.isdigit() or len(value) > 19 or int(value) > 9223372036854775807:
                raise WorkbenchError(422, 'SSE 序号无效。')
            after = int(value)
        return StreamingResponse(runtime.stream(sid, after), media_type='text/event-stream',
                                 headers={'Cache-Control': 'no-cache, no-transform', 'X-Accel-Buffering': 'no'})

    @regular.get('/sessions/{sid}/export')
    async def export(pid: Project, sid: Identifier):
        _, row = scoped(pid, sid)
        until = db.history(sid, 0, None, True, 1)['asOfSeq']

        async def stream() -> AsyncIterator[str]:
            for block in markdown(db, sid, row['title'], until):
                yield block

        return StreamingResponse(stream(), media_type='text/markdown',
                                 headers={'Content-Disposition': 'attachment; filename="agent-session.md"'})

    @regular.get('/resources')
    async def resources(pid: Project, collection: Collection | None = None,
                        q: Annotated[str | None, Query(max_length=200)] = None, limit: Limit = 50):
        cwd = root(pid)
        with projects.lock:
            return {'resources': search(cwd, collection, q, limit)}

    @regular.get('/resources/{collection}/{ident}')
    async def resource(pid: Project, collection: Collection, ident: Identifier):
        cwd = root(pid)
        with projects.lock:
            return lookup(cwd, collection, ident, body=True)

    @regular.get('/instructions/{provider}')
    async def get_instruction(pid: Project, provider: str):
        cwd = root(pid)
        with projects.lock:
            return instructions(cwd, provider)

    @regular.put('/instructions/{provider}')
    async def save_instruction(pid: Project, provider: str, body: Instruction):
        cwd = root(pid)
        with projects.lock:
            return instructions(cwd, provider, update=body)

    router.include_router(regular)
    return router
