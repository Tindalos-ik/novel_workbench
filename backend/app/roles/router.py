import json
from typing import Annotated

from fastapi import APIRouter, Depends, Header, Query, Request, Response
from pydantic import JsonValue, ValidationError

from ..agents.api import check_header
from ..errors import WorkbenchError, invalid
from ..models import Identifier
from . import skills
from .schemas import NamedCopy, Preview, Role, RoleDraft, RoleImport, SkillEdit, SkillId
from .service import RoleService
from .templates import TEMPLATES

_Project = Annotated[Identifier | None, Header(alias='X-Project-Id')]


def _unique_keys(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise invalid('角色导入文件含有重复 JSON 字段。')
        result[key] = value
    return result


def role_router(service: RoleService) -> APIRouter:
    router = APIRouter(prefix='/agents/roles', tags=['Agent Roles'], dependencies=[Depends(check_header)])

    @router.get('')
    async def list_roles(q: Annotated[str, Query(max_length=120)] = '', category: str | None = None,
                         tag: str | None = None, enabled: bool | None = None) -> list[Role]:
        return service.list(q=q, category=category, tag=tag, enabled=enabled)

    @router.post('', status_code=201)
    async def create_role(body: RoleDraft) -> Role:
        return service.create(body)

    @router.get('/templates')
    async def list_templates():
        return list(TEMPLATES.values())

    @router.post('/templates/{template_id}', status_code=201)
    async def create_template(template_id: str, body: NamedCopy | None = None) -> Role:
        return service.template(template_id, body.name if body else None)

    @router.get('/skills')
    async def list_skills():
        return skills.inventory(service.skill_root)

    @router.get('/skills/{skill_id}')
    async def get_skill(skill_id: SkillId):
        return skills.detail(service.skill_root, skill_id)

    @router.put('/skills/{skill_id}')
    async def update_skill(skill_id: SkillId, body: SkillEdit):
        return skills.update(service.skill_root, skill_id, body.content, body.version)

    @router.post('/preview')
    async def preview(body: Preview, project_id: _Project = None):
        return service.resolve(body.roleId, draft=body.roleDraft, overrides=body.roleOverrides, project_id=project_id,
                               test=body.roleTest, preview=True)

    @router.post('/import')
    async def import_role(request: Request):
        if request.headers.get('content-type', '').split(';', 1)[0].strip().lower() != 'application/json':
            raise invalid('角色导入仅接受 application/json。')
        payload = bytearray()
        async for chunk in request.stream():
            if len(payload) + len(chunk) > 512 * 1024:
                raise WorkbenchError(413, '角色导入文件超过 512 KiB。')
            payload.extend(chunk)
        try:
            data = json.loads(payload.decode('utf-8-sig'), object_pairs_hook=_unique_keys)
            body = RoleImport.model_validate(data)
        except ValidationError as exc:
            if any(error['loc'] == ('role', 'schemaVersion') for error in exc.errors(include_input=False)):
                raise invalid('不支持该角色文件的 schemaVersion，目前仅支持版本 1。') from None
            raise invalid('角色导入文件不是受支持的 JSON 角色定义。') from None
        except (ValueError, RecursionError):
            raise invalid('角色导入文件不是受支持的 JSON 角色定义。') from None
        return service.import_role(body.role, conflict=body.conflict, preview=body.preview)

    @router.get('/{role_id}')
    async def get_role(role_id: Identifier) -> Role:
        return service.get(role_id)

    @router.patch('/{role_id}')
    async def patch_role(role_id: Identifier, body: dict[str, JsonValue]) -> Role:
        return service.patch(role_id, body)

    @router.post('/{role_id}/copy', status_code=201)
    async def copy_role(role_id: Identifier, body: NamedCopy | None = None) -> Role:
        return service.copy(role_id, body.name if body else None)

    @router.get('/{role_id}/impact')
    async def get_role_impact(role_id: Identifier):
        return service.impact(role_id)

    @router.delete('/{role_id}', status_code=204)
    async def delete_role(role_id: Identifier, confirm: bool = False) -> Response:
        service.delete(role_id, confirm=confirm)
        return Response(status_code=204)

    @router.get('/{role_id}/export')
    async def export_role(role_id: Identifier):
        return service.export(role_id)

    return router
