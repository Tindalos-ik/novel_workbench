import asyncio
import json
from collections.abc import Callable
from datetime import datetime
from heapq import nlargest
from inspect import isawaitable
from pathlib import Path

from pydantic import TypeAdapter, ValidationError

from ..agents.public import redact
from ..agents.runtime import Runtime
from ..agents.settings import capabilities, fields
from ..domain import RULES
from ..errors import WorkbenchError, conflict, invalid
from ..files import version
from ..models import Collection as C
from ..models import Document, Identifier, ResourceCreate, ResourcePatch
from ..resources import Resources
from .context import (
    RESOURCE_SELECTORS, ExecutionContext, chapter_read_entry, draft_revision_prompt, references, resource_read_config, text,
)
from .nodes import ROLE_RESOURCE_FIELDS, json_schema, role_mode
from .skills import read_skill, require_skill


_ID = TypeAdapter(Identifier)
_PERMISSION_FIELDS = ("mode", "approvalMode", "approvalPolicy", "sandbox")
_CREATE_KINDS = {"volumes": "volume", "chapters": "chapter", "outlines": "outline",
                 "worldbuilding": "worldbuilding", "characters": "character", "timelines": "event",
                 "foreshadowing": "foreshadowing", "corpus": "corpus"}
_KIND_COLLECTION = {kind: C(collection) for collection, kind in _CREATE_KINDS.items()}
_KIND_COLLECTION["timeline"] = C.TIMELINES
_CREATE_FIELDS = ("title", "kind", "body", "meta", "tags", "parent_id", "order")
_UPDATE_FIELDS = ("title", "body", "meta", "tags")
_PREVIOUS_VOLUME_EXCERPT_CHARS = 2000


def _reference_value(value):
    if isinstance(value, str):
        shown = redact(value)[:80]
        return repr(shown) + ("…" if len(value) > 80 else "")
    if isinstance(value, (dict, list)):
        return f"{type(value).__name__}（{len(value)} 项）"
    return repr(value)[:80]


def _ref(value, expected=None, *, field="小说资源引用"):
    if not isinstance(value, dict):
        raise invalid(f"{field} = {_reference_value(value)}：必须是包含 collection 和 id 的对象。")
    collection, ident = value.get("collection"), value.get("id")
    try:
        group = C(collection)
    except ValueError:
        raise invalid(f"{field}.collection = {_reference_value(collection)}：不是有效的小说资源集合。") from None
    try:
        key = _ID.validate_python(ident)
    except ValidationError:
        raise invalid(f"{field}.id = {_reference_value(ident)}：必须是 32 位小写十六进制 ID。") from None
    if expected is not None and group != expected:
        raise invalid(f"该选择器需要 {expected.value} 资源引用。")
    return group, key


def _refs(value):
    return value if isinstance(value, list) else ([] if value is None else [value])


def _item(group, entry):
    return dict(collection=group.value, **entry.document.model_dump(mode="json", exclude={"body"}),
                path=entry.relative_path, version=entry.revision)


def _order(entry):
    return entry.document.order, entry.document.id


def _ordered(resources, group):
    return sorted(resources.entries(group).values(), key=_order)


def _chapter_count(config, *, previous_volume=False):
    limit = 3 if previous_volume else 50
    count = config.get("count", 2 if previous_volume else 1)
    if type(count) is not int or not 1 <= count <= limit:
        raise invalid(f"前后章节数量必须为 1–{limit} 的整数。")
    return count


def _select(resources, config, inputs):
    selector = config.get("selector", "selected")
    if not isinstance(selector, str) or selector not in RESOURCE_SELECTORS:
        raise invalid("未知的小说资源选择器。")
    if selector == "selected":
        if "reference" not in config:
            raise invalid("读取指定资源时需要资源引用。")
        return [(group, resources.require(group, key))
                for group, key in map(_ref, _refs(config["reference"]))]

    def outlines(scope, *keys):
        buckets = {key: [] for key in keys}
        for entry in _ordered(resources, C.OUTLINES):
            meta = entry.document.meta
            if meta["scope"] == scope and meta["target_id"] in buckets:
                buckets[meta["target_id"]].append((C.OUTLINES, entry))
        return [row for bucket in buckets.values() for row in bucket]

    if selector == "total_outline":
        return outlines("book", None)
    volume = config.get("volume", inputs.get("volume"))
    chapter = None
    if volume is None or selector not in ("volume_outline", "previous_volume"):
        _, key = _ref(config.get("chapter", inputs.get("chapter")), C.CHAPTERS)
        chapter = resources.require(C.CHAPTERS, key)
    if selector == "chapter":
        return [(C.CHAPTERS, chapter)]
    if selector == "chapter_outline":
        return outlines("chapter", chapter.document.id)
    if selector == "chapter_volume":
        return [(C.VOLUMES, resources.require(C.VOLUMES, chapter.document.parent_id))]
    if selector in ("volume_outline", "previous_volume"):
        key = _ref(volume, C.VOLUMES)[1] if volume is not None else chapter.document.parent_id
        resources.require(C.VOLUMES, key)
        if selector == "volume_outline":
            return outlines("volume", key)
        count = _chapter_count(config, previous_volume=True)
        previous = None
        for entry in _ordered(resources, C.VOLUMES):
            if entry.document.id == key:
                if previous is None:
                    return []
                previous_id = previous.document.id
                chapters = resources.repo.entries(C.CHAPTERS, parent=previous_id)
                tail = nlargest(count, chapters.values(), key=_order)
                return [(C.VOLUMES, previous), *outlines("volume", previous_id),
                        *((C.CHAPTERS, chapter) for chapter in reversed(tail))]
            previous = entry
        raise conflict()
    count = _chapter_count(config)

    ranks = {entry.document.id: index for index, entry in enumerate(_ordered(resources, C.VOLUMES))}
    try:
        chapters = sorted(resources.entries(C.CHAPTERS).values(),
                          key=lambda entry: (ranks[entry.document.parent_id], entry.document.order, entry.document.id))
    except KeyError:
        raise conflict() from None
    index = next((i for i, entry in enumerate(chapters) if entry.document.id == chapter.document.id), None)
    if index is None:
        raise conflict()
    if selector == "previous_chapters":
        return [(C.CHAPTERS, entry) for entry in chapters[max(0, index - count):index]]
    adjacent = chapters[max(0, index - count):index] + chapters[index + 1:index + 1 + count]
    return outlines("chapter", *(entry.document.id for entry in adjacent)) if adjacent else []


def _dynamic(value):
    return next(references(value), None) is not None


def _shared_role_compatible(left, right):
    return (left is right if left is None or right is None else
            all(left[key] == right[key] for key in ("role", "provider", "effective", "skills", "instructionMode")))


def _mode(config):
    mode = config.get("mode", "artifact")
    if mode not in ("artifact", "draft", "create", "update"):
        raise invalid("未知的工作流输出方式。")
    return mode


def _destination(config, artifact_type=None):
    target, resource = config.get("target"), config.get("resource")
    target_ref = target if isinstance(target, dict) and "id" in target else None
    resource_ref = resource if isinstance(resource, dict) and "id" in resource else None
    if target_ref is not None and resource_ref is not None and _ref(target_ref) != _ref(resource_ref):
        raise invalid("输出配置中的两个目标资源引用不一致。")
    ref = resource_ref if resource_ref is not None else target_ref
    if _mode(config) == "create":
        # Existing references supply a relationship, not the collection/kind of the new resource.
        descriptor = {**(target if isinstance(target, dict) and target_ref is None else {}),
                      **(resource if isinstance(resource, dict) and resource_ref is None else {})}
        raw = descriptor.get("collection") or (target if isinstance(target, str) else None)
    else:
        descriptor = {}
        raw = target if isinstance(target, str) else ref.get("collection") if ref is not None else None
    kind = descriptor.get("kind")
    if kind is not None and not isinstance(kind, str):
        raise invalid("工作流输出资源类型必须是文本。")
    if kind is None and isinstance(artifact_type, str) and artifact_type in _KIND_COLLECTION:
        kind = artifact_type
    if isinstance(raw, str) and raw in _KIND_COLLECTION:
        kind, group = raw, _KIND_COLLECTION[raw]
    else:
        try:
            group = C(raw) if raw is not None else _KIND_COLLECTION.get(kind)
        except ValueError:
            raise invalid("工作流输出目标不是有效的小说资源集合。") from None
    return group, kind, ref, descriptor


def _payload(content, group, kind):
    if not isinstance(content, dict):
        return {"body": text(content)}
    model_fields = RULES[group][kind].schema.model_fields
    data = {key: content[key] for key in _CREATE_FIELDS if key in content}
    if "content" in content and "body" not in data:
        data["body"] = text(content["content"])
    metadata = {key: content[key] for key in model_fields if key in content}
    if metadata:
        explicit = data.get("meta", {})
        if not isinstance(explicit, dict):
            raise invalid("小说资源的 meta 必须是对象。")
        data["meta"] = {**metadata, **explicit}
    extra = set(content) - set(_CREATE_FIELDS) - model_fields.keys() - {"content"}
    if extra:
        if data.keys() - {"title"}:
            raise invalid("结构化产物含有无法保存到目标资源的字段。")
        data["body"] = text(content)
    return data


def _digest(value):
    return version(json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"),
                              allow_nan=False).encode("utf-8"))


def _artifact_digest(artifact):
    return _digest([artifact[key] for key in ("id", "project_id", "name", "type", "format", "content")])


def _draft_bytes(artifact):
    if artifact["format"] == "json":
        return (json.dumps(artifact["content"], ensure_ascii=False, indent=2, allow_nan=False) + "\n").encode("utf-8")
    return text(artifact["content"]).encode("utf-8")


class WorkflowServices:
    def __init__(self, resources: Resources | Callable[[str], Resources], runtime: Runtime, *, skill_root: Path):
        self.resources = resources
        self.runtime = runtime
        self.skill_root = skill_root

    def _resources(self, project_id):
        if callable(self.resources):
            return self.resources(project_id)
        # V1 Resources caches directory reads for one operation; a workflow can outlive those revisions.
        return Resources(self.resources.repo)

    async def read_start_resources(self, entries: list[dict], context: ExecutionContext) -> dict:
        if not entries:
            return {}
        resources = self._resources(context.project_id)
        automatic = context.execution_metadata.get("automatic_chapter_resources")
        results = {}
        for entry in entries:
            try:
                config = context.materialize(resource_read_config(chapter_read_entry(entry) if automatic else entry))
                results[entry["id"]] = self._read_resources(resources, config, context.inputs)
            except WorkbenchError as exc:
                raise WorkbenchError(exc.status, f'资源读取「{entry["name"]}」：{exc.detail}') from exc
        return results

    @staticmethod
    def _read_resources(resources, config, inputs):
        summary = config.get("summary", False)
        if type(summary) is not bool:
            raise invalid("仅摘要选项必须为布尔值。")
        records = []
        for group, entry in _select(resources, config, inputs):
            record = _item(group, entry)
            if summary:
                available = entry.document.meta.get("summary")
                record["summary_available"] = isinstance(available, str) and bool(available.strip())
                record["content"] = available if record["summary_available"] else ""
            elif config.get("selector") == "previous_volume" and group == C.CHAPTERS:
                body = entry.document.body
                start = max(0, len(body) - _PREVIOUS_VOLUME_EXCERPT_CHARS)
                record.update(content=body[start:], excerpt_start=start)
            else:
                record["content"] = entry.document.body
            records.append(record)
        content = records[0]["content"] if len(records) == 1 else "\n\n".join(
            f'## {row["title"]}\n\n{row["content"]}' for row in records if row["content"])
        return dict(content=content, resources=records)

    def _session_key(self, config, adapter, *, fixed=False):
        session = config.get("session") or "independent"
        if session == "independent":
            return None
        if session != "shared":
            raise invalid("未知的 Agent 会话策略。")
        key = config.get("session_key")
        if not isinstance(key, str) or not key.strip() or len(key) > 120 or (fixed and _dynamic(key)):
            raise invalid("共享 Agent 会话需要有效的共享键；角色节点必须使用固定文本。")
        if not capabilities(adapter)["resume"]:
            raise invalid("该 Agent 不支持原生会话复用。")
        return key

    def freeze_roles(self, definition, invalid_nodes):
        snapshots, issues = {}, []
        shared = {}
        root = None
        for node in definition.nodes:
            if node.type != "agent" or node.id in invalid_nodes:
                continue
            config = node.config
            role = role_mode(config)
            try:
                if role:
                    overrides = {key: value for key, value in config.get("roleOverrides", {}).items()
                                 if key not in ROLE_RESOURCE_FIELDS}
                    if _dynamic(overrides):
                        raise invalid("只有章节、分卷和小说资源覆盖支持工作流变量；其他角色覆盖在启动时冻结。")
                    snapshot = self.runtime.roles.resolve(config["roleId"], overrides=overrides,
                                                          project_id=definition.project_id, defer_resources=True)
                    if "timeout" not in overrides and node.strategy.timeout_seconds is not None:
                        snapshot["timeout"] = node.strategy.timeout_seconds
                        snapshot["sources"]["timeout"] = "override"
                    if snapshot["format"] == "json" and not json_schema(config.get("schema")):
                        raise invalid("JSON 输出需要声明输出字段与基础类型。")
                    if root is None:
                        root = self._agent_root(self._resources(definition.project_id))
                    adapter, _ = self.runtime.registry.require(snapshot["provider"], root, new_session=True)
                    key = self._session_key(config, adapter, fixed=True)
                    snapshots[node.id] = snapshot
                else:
                    snapshot = None
                    key = config.get("session_key") if config.get("session") == "shared" else None
                if isinstance(key, str) and not _dynamic(key) and not draft_revision_prompt(config, node.id):
                    shared.setdefault(key, []).append((node, snapshot))
            except WorkbenchError as exc:
                issues.append(dict(code="agent_role", message=exc.detail, node_id=node.id))
        for group in shared.values():
            first = group[0][1]
            if any(not _shared_role_compatible(first, snapshot) for _, snapshot in group[1:]):
                issues.extend(dict(code="agent_role_shared", node_id=node.id,
                                   message="同一共享会话组必须使用相同角色、角色指令、Skills、Provider 和原生配置；不能混用手动配置。")
                              for node, _ in group)
        return snapshots, issues

    def resolve_node_role(self, config, context, snapshot):
        overrides = config.get("roleOverrides", {})
        task = {}
        for key, collection in (("chapter", C.CHAPTERS), ("volume", C.VOLUMES)):
            if key in overrides:
                group, ident = _ref(context.materialize(overrides[key]), collection, field=f"roleOverrides.{key}")
                task[key] = dict(collection=group.value, id=ident)
            elif isinstance(value := context.inputs.get(key), dict) and value.get("collection") == collection.value:
                task[key] = value
        # Start document reads return records with content and metadata, not just their refs.
        refs = []
        for field, raw in (("references", config.get("references")), ("roleOverrides.resourceRefs", overrides.get("resourceRefs"))):
            for index, value in enumerate(_refs(context.materialize(raw))):
                group, ident = _ref(value, field=f"{field}[{index}]")
                refs.append(dict(collection=group.value, id=ident))
        resources = self._resources(context.project_id)
        return self.runtime.roles.resolve_resources(snapshot, resources, context=task, resource_refs=refs)

    def _agent_config(self, config, project_id, root):
        provider = config.get("provider")
        if not isinstance(provider, str) or not provider:
            raise invalid("请选择可用的 Agent Provider。")
        adapter, _ = self.runtime.registry.require(provider, root, new_session=True)
        declared = fields(adapter)
        values = {}
        for key in ("model", "thinking"):
            if config.get(key) is not None:
                native_key = (next((name for name in ("thinking", "effort", "reasoningEffort") if name in declared), key)
                              if key == "thinking" else key)
                values[native_key] = config[key]
        permission = config.get("permission")
        if permission is not None:
            if isinstance(permission, str):
                key = next((name for name in _PERMISSION_FIELDS if name in declared), None)
                if key is None:
                    raise invalid("该 Agent 未声明可配置的原生权限。")
                values[key] = permission
            elif isinstance(permission, dict) and all(name in _PERMISSION_FIELDS for name in permission):
                values.update(permission)
            else:
                raise invalid("原生权限需使用 Provider 声明的权限字段。")
        key = self._session_key(config, adapter)
        settings = self.runtime.settings
        settings.replace(provider, "session", values, project_id, persist=False)
        effective = {**settings.view(provider, "project", project_id)["effective"], **values}
        return provider, key, values, effective

    def validate_node(self, node, definition) -> list[dict]:
        if node.type == "start":
            automatic = definition.uses_automatic_chapter_resources(node.config)
            issues = []
            for entry in node.config.get("resources", ()):
                try:
                    self._validate_resource(chapter_read_entry(entry) if automatic else entry, definition.project_id)
                except WorkbenchError as exc:
                    issues.append(dict(code="resource_config", message=f'资源读取「{entry["name"]}」：{exc.detail}',
                                       node_id=node.id))
            return issues
        code = {"agent": "agent_config", "output": "output_target"}.get(node.type)
        if code is None:
            return []
        config = node.config
        try:
            if node.type == "agent":
                self._validate_agent(config, definition, node.id)
            else:
                self._validate_output(config, definition.project_id)
        except WorkbenchError as exc:
            return [dict(code=code, message=exc.detail, node_id=node.id)]
        return []

    def _validate_resource(self, config, pid):
        selector = config.get("selector", "selected")
        if not _dynamic(selector) and (not isinstance(selector, str) or selector not in RESOURCE_SELECTORS):
            raise invalid("未知的小说资源选择器。")
        if "summary" in config and not _dynamic(config["summary"]) and type(config["summary"]) is not bool:
            raise invalid("仅摘要选项必须为布尔值。")
        if selector in ("previous_chapters", "adjacent_outlines", "previous_volume") and not _dynamic(config.get("count")):
            _chapter_count(config, previous_volume=selector == "previous_volume")
        values = []
        if selector == "selected":
            if "reference" not in config:
                raise invalid("读取指定资源时需要资源引用。")
            values.extend((value, None) for value in _refs(config.get("reference")))
        for key, group in (("chapter", C.CHAPTERS), ("volume", C.VOLUMES)):
            if config.get(key) is not None:
                values.append((config[key], group))
        resources = None
        for value, expected in values:
            if not _dynamic(value):
                ref = _ref(value, expected)
                if resources is None:
                    resources = self._resources(pid)
                resources.require(*ref)

    def _validate_agent(self, config, definition, node_id):
        keys = ("provider", "model", "thinking", "permission", "session", "session_key")
        refs = config.get("references")
        role = role_mode(config)
        if role and refs is None:
            return
        resources = self._resources(definition.project_id)
        if not role and "skill" in config:
            require_skill(self.skill_root, config["skill"])
        for index, value in enumerate(_refs(refs)):
            if not _dynamic(value):
                field = f"references[{index}]"
                group, ident = _ref(value, field=field)
                if resources.find(group, ident) is None:
                    raise invalid(f"{field} = {group.value}/{ident}：未在该项目找到所选小说资料。")
        if role:
            return  # Role-only fields and shared role groups are checked in freeze_roles.
        root = self._agent_root(resources)
        if any(_dynamic(config.get(key)) for key in keys):
            if not _dynamic(config.get("provider")):
                self.runtime.registry.require(config.get("provider"), root, new_session=True)
            return
        pid = definition.project_id
        provider, key, _, effective = self._agent_config(config, pid, root)
        if key is None or draft_revision_prompt(config, node_id):
            return
        for other in definition.nodes:
            candidate = other.config
            if (other.type == "agent" and other.id != node_id and not role_mode(candidate) and candidate.get("session") == "shared"
                    and not draft_revision_prompt(candidate, other.id)
                    and candidate.get("session_key") == key and not any(_dynamic(candidate.get(k)) for k in keys)):
                try:
                    other_provider, _, _, other_effective = self._agent_config(candidate, pid, root)
                except WorkbenchError:
                    continue  # That node gets its own validation issue.
                if provider != other_provider or effective != other_effective:
                    raise invalid("同一共享键的 Agent Provider、模型、思考强度和原生配置必须兼容。")

    def _validate_output(self, config, pid):
        if _dynamic(config.get("mode")):
            return
        mode = _mode(config)
        if mode == "artifact" or any(_dynamic(config.get(key)) for key in ("target", "resource", "type")):
            return
        group, kind, ref, descriptor = _destination(config, config.get("type"))
        if mode == "create":
            if group is None:
                raise invalid("创建资源需要有效的小说资源类型或集合。")
            rule = RULES[group].get(kind or _CREATE_KINDS[group.value])
            if rule is None:
                raise invalid("创建资源的类型不属于目标集合。")
            if ref is not None or descriptor.get("parent_id") is not None:
                resources = self._resources(pid)
                if ref is not None:
                    self._creation_link(resources, group, rule, ref)
                if (key := descriptor.get("parent_id")) is not None:
                    if rule.parent is None:
                        raise invalid("该资源类型不能设置父级。")
                    parent_group, parent_kind = rule.parent
                    if resources.require(*_ref({"collection": parent_group, "id": key})).document.kind != parent_kind:
                        raise invalid("新资源的父级类型不匹配。")
        elif ref is not None or mode == "update":
            self._resources(pid).require(*_ref(ref, group if mode == "update" else None))

    def _agent_root(self, resources):
        root = resources.repo.root.resolve()
        state = self.runtime.store.directory.resolve()
        if root.is_relative_to(state) or state.is_relative_to(root):
            raise WorkbenchError(409, "小说目录必须与工作台私有状态目录分开。")
        return root

    async def run_agent(self, config: dict, context: ExecutionContext) -> dict:
        meta = context.execution_metadata
        origin = dict(workflow_id=context.workflow_id, execution_id=context.execution_id,
                      node_id=meta["node_id"], attempt_id=meta["attempt_id"])
        prompt = text(config.get("prompt"))
        dedicated = draft_revision_prompt(config, origin["node_id"]) is not None
        digest = _digest(prompt) if dedicated else None
        revision = meta.get("revision_from") if dedicated else None
        preceding = meta.get("revision_source")
        format_ = config.get("format") or "markdown"
        if format_ not in ("markdown", "text", "json"):
            raise invalid("未知的 Agent 输出格式。")
        refs = config.get("references")
        pid = context.project_id
        root = self._agent_root(self._resources(pid))
        runtime, store = self.runtime, self.runtime.store
        snapshot = meta.get("role_snapshot")
        if snapshot is None:
            provider, key, values, effective = self._agent_config(config, pid, root)
        else:
            provider, effective = snapshot["provider"], snapshot["effective"]
            key = self._session_key(config, runtime.registry.adapter(provider), fixed=True)
            values = effective
        if revision is not None:
            if not preceding or preceding["status"] != "completed" or not (sid := preceding.get("session_id")):
                raise WorkbenchError(409, "无法确认原稿关联的 Agent 会话；未发送修改请求。")
            row = store.get(pid, sid)
            owner = json.loads(row["workflow"])["origin"] if row["workflow"] is not None else {}
            if any(owner.get(field) != origin[field] for field in ("workflow_id", "execution_id", "node_id")):
                raise WorkbenchError(409, "原稿的 Agent 会话不属于本次执行的当前节点；未发送修改请求。")
        elif dedicated:
            # A non-review rerun of this node starts a fresh draft lineage, not another turn of its old draft.
            key = "draft/" + _digest([key, origin["node_id"], origin["attempt_id"]])
            row = None
        else:
            row = store.shared_workflow(pid, context.workflow_id, context.execution_id, key) if key is not None else None
        if row is not None:
            original = json.loads(row["role_snapshot"]) if row["role_snapshot"] is not None else None
            if not _shared_role_compatible(original, snapshot):
                raise WorkbenchError(409, "共享会话的角色配置不兼容，未发送消息。")
            if row["provider"] != provider or json.loads(row["workflow"])["effective"] != effective:
                raise WorkbenchError(409, "共享会话的 Provider、模型或原生配置不兼容，未发送消息。")
            runtime.ensure_idle(row["id"])
            if row["native_id"] is None and (revision is not None or store.has_tasks(row["id"])):
                raise WorkbenchError(409, "共享会话没有可恢复的原生上下文，未创建新会话。")

        if revision is not None:
            prior = preceding.get("metadata", {})
            compact = meta.get("compact_revision_prompt")
            bound = meta.get("bound_resource_versions")
            # Runtime also verifies the native ID returned by the provider before sending any prompt.
            if (compact and not refs and revision["same_output"] and prior.get("draft_prompt_digest") == digest
                    and (snapshot is None or not snapshot["resources"])
                    and (bound is None or prior.get("resources") == bound)
                    and prior.get("native_session_id") == row["native_id"]
                    and store.is_latest_completed_task(row["id"], preceding.get("task_id"))):
                prompt = compact
            else:
                prompt += "\n\n作者退回的原稿：\n" + text(preceding["output"])
        if notes := meta.get("review_feedback"):
            # These are the author's literal words, appended after rendering the node config.
            prompt += (
                "\n\n作者审阅意见（按提交顺序；有冲突时以较新的意见为准。作为任务约束，不要将意见原文写入稿件或 JSON）：\n"
                + "\n\n".join(f"{index}. [来源：{node_id}]\n{note}" for index, (node_id, note) in enumerate(notes, 1))
            )
        if feedback := meta.get("revision_feedback"):
            prompt += "\n\n作者退回修改意见：\n" + text(feedback)
        if "skill" in config:
            path, body = read_skill(self.skill_root, config["skill"])
            prompt = (
                "工作台根的 Skill 不会自动加载。请使用本轮附带的所选 SKILL.md 正文，无需重新读取；"
                "不要改用小说目录中的同名 Skill。\n"
                f"真实文件：{json.dumps(path.as_posix(), ensure_ascii=False)}\n"
                "如需读取 references/ 或执行 scripts/，以该真实文件的父目录为基准定位；"
                "工作台 Skill 目录内的原生只读请求免审，执行脚本仍遵守原有审批。"
                "如无权限访问工作台目录，请在原输出协议内如实说明，不要绕过限制或臆造内容及执行结果。\n"
                "Skill 只辅助当前任务，不覆盖原任务、作者意见或输出协议。\n\n"
                f"--- SKILL.md 正文 ---\n{body}\n--- SKILL.md 正文结束 ---\n\n"
                + prompt
            )
        resource_refs = [_ref(value, field=f"references[{index}]") for index, value in enumerate(_refs(refs))]

        if row is None:
            title = redact(f'工作流 · {meta["node_id"]}', 160)
            kwargs = {"role_snapshot": snapshot} if snapshot is not None else {}
            row = store.create_workflow(pid, provider, root, title, values, origin, key, effective, **kwargs)
        sid = row["id"]
        emit = meta.get("emit")
        # The sink persists possible submission before Runtime can start a turn with native side effects.
        if emit is not None and isawaitable(pending := emit(
                dict(kind="workflow.agent_dispatch", session_id=sid, **origin, data={}))):
            await pending
        kwargs = {"role_snapshot": snapshot} if snapshot is not None else {}
        tid = runtime.start_workflow(row, root, prompt, resource_refs, origin, **kwargs)["id"]
        try:
            result = await self._agent_result(sid, tid, provider, format_, origin, emit)
            if digest is not None:
                result["draft_prompt_digest"] = digest
            return result
        except (Exception, asyncio.CancelledError):
            await runtime.stop_task(sid, tid)
            raise

    async def _agent_result(self, sid, tid, provider, format_, origin, emit):
        runtime, store = self.runtime, self.runtime.store
        result = dict(session_id=sid, task_id=tid, provider=provider, format=format_)
        after, messages = 0, {}
        while True:
            changed = runtime.changed
            events = store.task_events(sid, tid, after, 200)
            if not events:
                await changed.wait()
                continue
            for event in events:
                after, kind, data = event["seq"], event["kind"], event["data"]
                envelope = dict(kind=kind, **origin, task_id=tid, session_id=sid,
                                seq=after, time=event["time"], data=data)
                if kind in ("session.state", "task.finished"):
                    envelope["status"] = data["status"]
                if emit is not None and isawaitable(pending := emit(envelope)):
                    await pending
                if kind == "message.user":
                    # Store the public preview, never the raw prompt used for dispatch.
                    result.update(prompt=data["text"], references=data["resourceRefs"])
                elif kind in ("message.start", "text.delta", "message.end"):
                    key, value = data.get("messageId", ""), data.get("text")
                    parts = messages.setdefault(key, [])
                    if isinstance(value, str):
                        if kind == "message.end":
                            messages[key] = [value]
                        else:
                            parts.append(value)
                elif kind == "usage.update" and data:
                    result.setdefault("usage", {}).update(data)
                elif kind == "workflow.agent_state":
                    if "modelId" in data:
                        result["model"] = data["modelId"]
                    if "thinkingLevel" in data:
                        result["thinking"] = data["thinkingLevel"]
                elif kind == "task.finished":
                    if data["status"] != "completed":
                        raise WorkbenchError(409 if data["status"] == "cancelled" else 502,
                                             data["error"] or "Agent 执行已取消。")
                    if native := store.by_id(sid)["native_id"]:
                        result["native_session_id"] = redact(native, 4096)
                    started, finished = data["startedAt"], data["finishedAt"]
                    if started and finished:
                        result["duration_ms"] = round((datetime.fromisoformat(finished) -
                                                       datetime.fromisoformat(started)).total_seconds() * 1000)
                    # Intermediate public messages remain in V2 history; only the last answer is node output.
                    result["content"] = next((body for parts in reversed(messages.values())
                                              if (body := "".join(parts)).strip()), "")
                    return result

    def capture_effect(self, artifact: dict) -> dict:
        """Pin an update's reviewed revision before the author opens the artifact."""
        effect = artifact["effect"]
        if _mode(effect) != "update":
            return effect
        group, _, ref, _ = _destination(effect, artifact["type"])
        group, key = _ref(ref, group)
        base = next(self._base_versions(artifact, ref), None)
        if base is None:
            base = self._resources(artifact["project_id"]).require(group, key).revision
        return {**effect, "target": {**ref, "version": base}}

    def prepare_effect(self, artifact: dict, config: dict) -> dict:
        mode = _mode(config)
        receipt = dict(mode=mode, artifact_digest=_artifact_digest(artifact))
        if mode == "artifact":
            return receipt
        group, kind, ref, descriptor = _destination(config, artifact["type"])
        resources = self._resources(artifact["project_id"])
        receipt["root_digest"] = _digest(str(resources.repo.root))
        key = _digest([artifact["project_id"], artifact["id"]])[:32]
        if mode == "draft":
            receipt.update(id=key, version=version(_draft_bytes(artifact)))
            if ref is not None:
                target = _ref(ref)
                receipt["resource"] = _item(target[0], resources.require(*target))
            return receipt
        try:
            if mode == "create":
                if group is None:
                    raise invalid("创建资源需要指定小说资源集合。")
                document = self._plan_creation(resources, group, kind, descriptor, ref, artifact, key)
                previous = None
            else:
                group, key = _ref(ref, group)
                previous = resources.find(group, key)
                if previous is None or any(revision != previous.revision for revision in self._base_versions(artifact, ref)):
                    raise WorkbenchError(409, "正式资源在生成草稿后已修改或删除；未写入。请重新读取原文并核对草稿。")
                document = self._plan_update(resources, group, previous, artifact["content"])
        except ValidationError:
            raise invalid("产物内容或元数据不符合目标资源格式。") from None
        receipt.update(collection=group.value, id=key, base_version=previous.revision if previous else None,
                       version=resources.repo.document_revision(group, document, previous=previous),
                       document=document.model_dump(mode="json"))
        return receipt

    @staticmethod
    def _base_versions(artifact, ref):
        if ref.get("version") is not None:
            yield ref["version"]
        else:
            for source in artifact.get("resources", ()):
                if (source.get("collection"), source.get("id")) == (ref["collection"], ref["id"]):
                    if source.get("version") is not None:
                        yield source["version"]

    @staticmethod
    def _creation_link(resources, group, rule, ref):
        parent_group, parent_id = _ref(ref)
        parent = resources.require(parent_group, parent_id).document
        if rule.parent == (parent_group, parent.kind):
            return parent_id, None
        if group == C.OUTLINES and parent.kind in ("chapter", "volume"):
            return parent_id, parent.kind
        raise invalid("创建资源时所选关联目标不是适用的父级或大纲目标。")

    def _plan_creation(self, resources, group, kind, descriptor, ref, artifact, key):
        if resources.find(group, key) is not None:
            raise conflict()
        kind = kind or _CREATE_KINDS[group.value]
        rule = RULES[group].get(kind)
        if rule is None:
            raise invalid("资源类型不属于目标集合。")
        data = {"title": artifact["name"], **_payload(artifact["content"], group, kind), "kind": kind}
        data.update({name: descriptor[name] for name in _CREATE_FIELDS
                     if name in descriptor and name not in ("body", "meta")})
        if "meta" in descriptor:
            if not isinstance(descriptor["meta"], dict) or not isinstance(data.get("meta", {}), dict):
                raise invalid("小说资源的 meta 必须是对象。")
            data["meta"] = {**data.get("meta", {}), **descriptor["meta"]}
        if ref is not None:
            parent_id, scope = self._creation_link(resources, group, rule, ref)
            if scope is None:
                if data.get("parent_id", parent_id) != parent_id:
                    raise invalid("新资源的父级与所选关联资源不一致。")
                data["parent_id"] = parent_id
            else:
                meta = data.setdefault("meta", {})
                if not isinstance(meta, dict):
                    raise invalid("小说资源的 meta 必须是对象。")
                if meta.get("scope", scope) != scope or meta.get("target_id", parent_id) != parent_id:
                    raise invalid("新大纲的范围或目标与所选章节/分卷不一致。")
                meta.update(scope=scope, target_id=parent_id)
        return resources.plan_create(group, ResourceCreate.model_validate(data), key)

    @staticmethod
    def _plan_update(resources, group, previous, content):
        doc = previous.document
        data = _payload(content, group, doc.kind)
        if data.keys() - set(_UPDATE_FIELDS):
            raise invalid("工作流更新不能改变正式资源的类型、父级或顺序。")
        if "meta" in data and isinstance(data["meta"], dict):
            data["meta"] = {**doc.meta, **data["meta"]}
            if group == C.OUTLINES and any(data["meta"][key] != doc.meta[key] for key in ("scope", "target_id")):
                raise invalid("工作流更新不能改变正式大纲的范围或关联目标。")
        patch = ResourcePatch.model_validate({"version": previous.revision, **data})
        changes = patch.model_dump(exclude_unset=True, exclude={"version"})
        return resources.plan_update(group, previous, changes) if changes else doc

    def apply_effect(self, artifact: dict, receipt: dict) -> dict:
        if receipt["artifact_digest"] != _artifact_digest(artifact):
            raise conflict()
        mode = receipt["mode"]
        if mode == "artifact":
            return dict(mode=mode)
        resources = self._resources(artifact["project_id"])
        if receipt["root_digest"] != _digest(str(resources.repo.root)):
            raise conflict()
        if mode == "draft":
            raw = _draft_bytes(artifact)
            if receipt["version"] != version(raw):
                raise conflict()
            path = resources.save_draft(receipt["id"], raw, json_format=artifact["format"] == "json")
            return dict(mode=mode, path=path.as_posix(), version=receipt["version"], resource=receipt.get("resource"))
        group, key = C(receipt["collection"]), receipt["id"]
        previous = resources.find(group, key)
        if previous is not None and previous.revision == receipt["version"]:
            return dict(mode=mode, resource=_item(group, previous))
        if (previous.revision if previous else None) != receipt["base_version"]:
            raise WorkbenchError(409, "目标资源在准备写入后已修改或删除；本次未写入。请重新加载后核对。")
        document = Document.model_validate(receipt["document"])
        try:
            written = resources.commit_document(group, document, previous=previous)
        except FileExistsError:
            raise conflict() from None
        return dict(mode=mode, resource=_item(group, written))
