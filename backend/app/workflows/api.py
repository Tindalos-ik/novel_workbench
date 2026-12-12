from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Header, Query, Request, Response
from fastapi.responses import JSONResponse, StreamingResponse
from pydantic import Field, JsonValue, StrictBool, StringConstraints

from ..errors import WorkbenchError, invalid
from ..models import Collection, Identifier, Input, reject_null
from .definition import UNSUPPORTED_RESOURCE_CODE, Definition, registry, unsupported_resource_nodes, validate, validate_inputs
from .engine import WorkflowEngine
from .skills import list_skills
from .store import conflict, now
from .templates import templates

ProjectId = Annotated[Identifier, Header(alias='X-Project-Id')]
Limit = Annotated[int, Query(ge=1, le=500)]
Offset = Annotated[int, Query(ge=0)]
Cursor = Annotated[int, Query(ge=0, le=9223372036854775807)]
ArtifactStatus = Literal['draft', 'pending_review', 'approved', 'rejected']
EDITABLE_ARTIFACTS = {'draft', 'pending_review', 'approved', 'rejected'}


class DefinitionBody(Definition):
    # A list/open response can be resubmitted; the diagnostic is never stored.
    unsupported_nodes: list[dict[str, JsonValue]] | None = Field(default=None, exclude=True)


def _public_definition(definition: Definition):
    if errors := unsupported_resource_nodes(definition):
        return {**definition.model_dump(mode='json'), 'unsupported_nodes': errors}
    return definition


def _invalid_definition(errors):
    specific = {UNSUPPORTED_RESOURCE_CODE, 'agent_role', 'agent_role_shared'}
    detail = next((entry['message'] for entry in errors if entry['code'] in specific), '工作流验证失败。')
    return JSONResponse({'detail': detail, 'errors': errors}, status_code=422)


class Start(Input):
    inputs: dict[str, JsonValue] = Field(default_factory=dict)


class Control(Input):
    action: Literal['pause', 'resume', 'cancel', 'retry', 'review']
    payload: dict[str, JsonValue] = Field(default_factory=dict)


class ArtifactPatch(Input):
    name: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)] | None = None
    content: JsonValue = None
    status: ArtifactStatus | None = None
    updated_at: str | None = None

    _reject_null = reject_null('name', 'status', 'updated_at')


class Apply(Input):
    confirmed: StrictBool = False
    updated_at: str | None = None


def _check_version(artifact, version):
    if version is not None and version != artifact['updated_at']:
        raise conflict()


def _public_artifact(artifact):
    return {key: value for key, value in artifact.items() if key != 'receipt'} if 'receipt' in artifact else artifact


def workflow_router(engine: WorkflowEngine, projects, resources):
    store, services = engine.store, engine.services

    async def scope(project_id: ProjectId) -> str:
        with projects.lock:
            projects.locate(project_id)
        return project_id

    Project = Annotated[str, Depends(scope)]
    router = APIRouter(prefix='/api/workflows')

    def issues(project_id: str, body: Definition):
        definition = body.model_copy(update={'project_id': project_id})
        errors = validate(definition)
        if errors and errors[0]['code'] == UNSUPPORTED_RESOURCE_CODE:
            return errors, {}
        invalid_nodes = {entry['node_id'] for entry in errors if 'node_id' in entry}
        with projects.lock:
            for node in definition.nodes:
                if node.id not in invalid_nodes:
                    node_errors = services.validate_node(node, definition)
                    if node_errors:
                        invalid_nodes.add(node.id)
                        errors.extend(node_errors)
            snapshots, role_errors = services.freeze_roles(definition, invalid_nodes)
        errors.extend(role_errors)
        if not errors and snapshots:
            errors = validate(definition, role_formats={node: snapshot['format'] for node, snapshot in snapshots.items()})
        return errors, snapshots

    def save(project_id: str, body: Definition, workflow_id: str | None = None):
        if errors := unsupported_resource_nodes(body):
            return _invalid_definition(errors)
        return store.save_definition(project_id, body, workflow_id)

    @router.get('')
    async def definitions(project_id: Project):
        return [_public_definition(definition) for definition in store.definitions(project_id)]

    @router.post('', status_code=201)
    async def create(project_id: Project, body: DefinitionBody):
        return save(project_id, body)

    @router.get('/skills')
    def available_skills(project_id: Annotated[Identifier, Query()]) -> list[dict[str, str]]:
        with projects.lock:
            projects.locate(project_id)
        return list_skills(services.skill_root)

    @router.get('/templates')
    async def available_templates(project_id: Project):
        return templates(project_id, services.runtime.settings.preferences(project_id)['effectiveDefaultProvider'])

    @router.get('/registry')
    async def registry_specs(project_id: Project):
        return registry(services.runtime.settings.preferences(project_id)['effectiveDefaultProvider'])

    @router.post('/validate')
    async def report(project_id: Project, body: DefinitionBody):
        errors, _ = issues(project_id, body)
        return {'valid': not errors, 'errors': errors}

    @router.get('/runs')
    async def runs(project_id: Project, workflow_id: Identifier | None = None, status: str | None = None,
                   limit: Limit = 100, offset: Offset = 0):
        return store.runs(project_id, workflow_id=workflow_id, status=status, limit=limit, offset=offset)

    @router.get('/runs/{execution_id}')
    async def get_run(project_id: Project, execution_id: Identifier):
        return store.run(project_id, execution_id)[0]

    @router.post('/runs/{execution_id}/control')
    async def control(project_id: Project, execution_id: Identifier, body: Control):
        return engine.control(project_id, execution_id, body.action, body.payload)

    @router.get('/runs/{execution_id}/events')
    async def events(project_id: Project, execution_id: Identifier, request: Request, after: Cursor = 0,
                     limit: Limit = 200, stream: bool = False):
        store.run(project_id, execution_id)
        if cursor := request.headers.get('last-event-id'):
            if not cursor.isascii() or not cursor.isdigit() or len(cursor) > 19 or int(cursor) > 9223372036854775807:
                raise invalid('工作流事件序号无效。')
            after = int(cursor)
        if stream or 'text/event-stream' in request.headers.get('accept', ''):
            return StreamingResponse(engine.stream(project_id, execution_id, after), media_type='text/event-stream',
                                     headers={'Cache-Control': 'no-cache, no-transform', 'X-Accel-Buffering': 'no'})
        return store.events(execution_id, after, limit)

    @router.get('/artifacts')
    async def artifacts(project_id: Project, execution_id: Identifier | None = None,
                        limit: Limit = 100, offset: Offset = 0):
        return [_public_artifact(item) for item in store.artifacts(project_id, execution_id=execution_id,
                                                                  limit=limit, offset=offset)]

    @router.get('/artifacts/{artifact_id}')
    async def get_artifact(project_id: Project, artifact_id: Identifier):
        return _public_artifact(store.artifact(project_id, artifact_id)[0])

    @router.patch('/artifacts/{artifact_id}')
    async def patch_artifact(project_id: Project, artifact_id: Identifier, body: ArtifactPatch):
        artifact, revision = store.artifact(project_id, artifact_id)
        _check_version(artifact, body.updated_at)
        if artifact['status'] not in EDITABLE_ARTIFACTS:
            raise WorkbenchError(409, '该产物不能再编辑。')
        changes = body.model_dump(exclude_unset=True, exclude={'updated_at'})
        if not changes:
            return artifact
        if ('content' in changes or 'name' in changes) and 'status' not in changes:
            changes['status'] = 'draft'
        artifact.update(changes)
        store.save_artifact(artifact, revision, 'artifact.updated')
        engine.notify()
        return artifact

    @router.post('/artifacts/{artifact_id}/apply')
    async def apply_artifact(project_id: Project, artifact_id: Identifier, body: Apply):
        artifact, revision = store.artifact(project_id, artifact_id)
        if artifact['status'] == 'applied':
            return artifact
        _check_version(artifact, body.updated_at)
        if artifact['status'] not in {'draft', 'pending_review', 'approved', 'apply_uncertain'}:
            raise WorkbenchError(409, '该产物不能应用。')
        effect = artifact['effect']
        if effect['mode'] in ('create', 'update') and not body.confirmed:
            raise invalid('创建或更新正式小说资源前必须明确确认。')
        if effect['mode'] == 'update' and artifact['status'] != 'apply_uncertain':
            target, resource = effect.get('target'), effect.get('resource')
            # Older drafts pinned the existing reference under resource instead of target.
            refs = [ref for ref in (target, resource) if isinstance(ref, dict) and 'id' in ref]
            if len(refs) == 2 and any(refs[0].get(key) != refs[1].get(key) for key in ('collection', 'id')):
                raise WorkbenchError(409, '产物中的目标资源引用不一致；请重新生成产物。')
            pinned = [ref for ref in refs if isinstance(ref.get('version'), str) and ref['version']]
            if not pinned:
                raise WorkbenchError(409, '产物未记录目标资源版本；请重新生成产物。')
            if len(pinned) == 2 and pinned[0]['version'] != pinned[1]['version']:
                raise WorkbenchError(409, '产物中的目标资源版本不一致；请重新生成产物。')
            effect = {'mode': 'update', 'target': pinned[0]}
        with projects.lock:
            receipt = (artifact['receipt'] if artifact['status'] == 'apply_uncertain' else
                       services.prepare_effect(artifact, effect))
            artifact.update(status='applying', receipt=receipt)
            store.save_artifact(artifact, revision, 'artifact.applying')
            try:
                result = services.apply_effect(artifact, receipt)
            except Exception:
                artifact['status'] = 'apply_uncertain'
                store.save_artifact(artifact, revision + 1, 'artifact.apply_uncertain')
                raise
            else:
                artifact.pop('receipt')
                artifact.update(status='applied', applied_at=now(), application=result)
                if path := result.get('path'):
                    artifact['path'] = path
                if resource := result.get('resource'):
                    artifact['applied_resource'] = resource
                store.save_artifact(artifact, revision + 1, 'artifact.applied')
            finally:
                engine.notify()
        return artifact

    @router.get('/{workflow_id}')
    async def get_definition(project_id: Project, workflow_id: Identifier):
        return _public_definition(store.definition(project_id, workflow_id))

    @router.put('/{workflow_id}')
    async def replace(project_id: Project, workflow_id: Identifier, body: DefinitionBody):
        return save(project_id, body, workflow_id)

    @router.delete('/{workflow_id}', status_code=204)
    async def remove(project_id: Project, workflow_id: Identifier):
        store.delete_definition(project_id, workflow_id)
        return Response(status_code=204)

    @router.post('/{workflow_id}/runs', status_code=202)
    async def start(project_id: Project, workflow_id: Identifier, body: Start):
        definition = store.definition(project_id, workflow_id)
        errors, snapshots = issues(project_id, definition)
        if errors:
            return _invalid_definition(errors)
        inputs = validate_inputs(definition, body.inputs)
        with projects.lock:
            project_resources = None
            for field in definition.inputs:
                if field.type not in {'chapter', 'volume', 'outline', 'worldbuilding', 'character', 'timeline',
                                      'foreshadowing', 'corpus', 'resource'}:
                    continue
                value = inputs[field.id]
                for ref in value if isinstance(value, list) else [value] if value is not None else []:
                    if project_resources is None:
                        project_resources = resources(project_id)
                    try:
                        resource = project_resources.get(Collection(ref['collection']), ref['id'])
                    except WorkbenchError as exc:
                        if exc.status != 404:
                            raise
                        raise invalid(f'工作流输入引用了不存在的资源：{field.label}。') from None
                    if field.type == 'timeline' and resource.kind != 'event':
                        raise invalid(f'工作流输入需要一个时间线事件：{field.label}。')
        return engine.enqueue(project_id, definition, inputs, role_snapshots=snapshots)

    return router
