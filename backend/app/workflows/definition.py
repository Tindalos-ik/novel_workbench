import re
from collections import Counter, defaultdict, deque
from datetime import datetime
from typing import Annotated, Any, Literal
from uuid import uuid4

from pydantic import Field, JsonValue, StringConstraints, model_validator

from ..errors import WorkbenchError, invalid
from ..models import Collection, Input, utcnow
from .context import KEY, chapter_read_entry, references, resource_read_config
from .skills import selected_skill

Key = Annotated[str, StringConstraints(pattern=rf"^{KEY}$", max_length=100)]
PortType = Literal["any", "string", "number", "boolean", "object", "array", "resource", "artifact"]
InputType = Literal["text", "long_text", "number", "boolean", "select", "multiselect", "chapter", "volume",
                    "outline", "worldbuilding", "character", "timeline", "foreshadowing", "corpus", "resource"]
InputCollection = {
    "chapter": "chapters", "volume": "volumes", "outline": "outlines", "worldbuilding": "worldbuilding",
    "character": "characters", "timeline": "timelines", "foreshadowing": "foreshadowing", "corpus": "corpus",
}
COLLECTION_NAMES = frozenset(c.value for c in Collection)
RESOURCE_ID = re.compile(r"[0-9a-f]{32}\Z")


class InputField(Input):
    id: Key
    label: str = ""
    type: InputType = "text"
    required: bool = True
    default: JsonValue = None
    options: list[str] = Field(default_factory=list)
    multiple: bool = False

    @model_validator(mode="before")
    @classmethod
    def _discard_legacy_description(cls, value: Any) -> Any:
        if isinstance(value, dict) and "description" in value:
            return {key: entry for key, entry in value.items() if key != "description"}
        return value


class Port(Input):
    id: Key
    type: PortType = "any"
    required: bool = False


class Position(Input):
    x: float = 0
    y: float = 0


class Strategy(Input):
    timeout_seconds: float | None = Field(default=None, gt=0, le=86400)
    max_retries: int = Field(default=0, ge=0, le=10)
    on_failure: Literal["fail", "skip"] = "fail"


class Node(Input):
    id: Key
    type: str
    name: str = ""
    description: str = ""
    config: dict[str, JsonValue] = Field(default_factory=dict)
    inputs: list[Port] = Field(default_factory=list)
    outputs: list[Port] = Field(default_factory=list)
    position: Position = Field(default_factory=Position)
    strategy: Strategy = Field(default_factory=Strategy)


class Edge(Input):
    id: str = Field(min_length=1)
    source: Key
    source_port: Key = "out"
    target: Key
    target_port: Key = "in"
    branch: Literal["true", "false"] | None = None


class Definition(Input):
    id: str = Field(default_factory=lambda: uuid4().hex, min_length=1)
    name: str = Field(min_length=1)
    description: str = ""
    project_id: str = ""
    category: str = "创作"
    inputs: list[InputField] = Field(default_factory=list)
    nodes: list[Node] = Field(default_factory=list)
    edges: list[Edge] = Field(default_factory=list)
    outputs: dict[str, JsonValue] = Field(default_factory=dict)
    layout: dict[str, JsonValue] = Field(default_factory=dict)
    version: Literal[1] = 1
    created_at: datetime = Field(default_factory=utcnow)
    updated_at: datetime = Field(default_factory=utcnow)

    def uses_automatic_chapter_resources(self, start_config: dict) -> bool:
        return start_config.get("refresh_resources") is True and any(
            field.id == "chapter" and field.type == "chapter" and field.required and not field.multiple
            for field in self.inputs
        )


def branch(edge: Edge) -> str | None:
    return edge.branch or (edge.source_port if edge.source_port in ("true", "false") else None)


def registry(default_provider: str) -> list[dict]:
    from .nodes import NODE_TYPES

    descriptors = [spec.describe() for spec in NODE_TYPES.values()]
    agent = next(spec for spec in descriptors if spec["type"] == "agent")
    next(field for field in agent["fields"] if field["id"] == "provider")["default"] = default_provider
    return descriptors


def is_type(value: Any, kind: str) -> bool:
    if kind == "any":
        return True
    if kind == "number":
        return type(value) in (int, float)
    if kind == "integer":
        return type(value) is int
    if kind == "null":
        return value is None
    if kind == "resource":
        return (isinstance(value, dict) and isinstance(value.get("collection"), str)
                and value["collection"] in COLLECTION_NAMES and isinstance(value.get("id"), str)
                and bool(RESOURCE_ID.fullmatch(value["id"])))
    if kind == "artifact":
        return isinstance(value, dict) and isinstance(value.get("artifact_id"), str)
    return type(value) is {"string": str, "object": dict, "array": list, "boolean": bool}.get(kind)


def accepts(field: InputField, value: JsonValue) -> bool:
    if value is None:
        return not field.required
    kind = field.type
    if kind in ("text", "long_text"):
        return isinstance(value, str) and (not field.required or bool(value.strip()))
    if kind in ("boolean", "number"):
        return is_type(value, kind)
    if kind == "select":
        return value in field.options
    if kind == "multiselect":
        return isinstance(value, list) and (bool(value) or not field.required) and all(v in field.options for v in value)
    values = value if field.multiple else [value]
    return (isinstance(values, list) and (bool(values) or not field.required)
            and all(is_type(item, "resource") and (kind == "resource" or item["collection"] == InputCollection[kind])
                    for item in values))


def validate_inputs(definition: Definition, raw: dict) -> dict:
    result = {}
    for field in definition.inputs:
        value = raw.get(field.id, field.default)
        # An explicit blank clears a scalar selector/control, rather than falling back to its default.
        if value == "" and field.type not in ("text", "long_text") and field.id in raw:
            value = None
        if value is None and not field.required and (field.multiple or field.type == "multiselect"):
            value = []
        if not accepts(field, value):
            raise invalid(f"工作流输入缺失或格式不正确：{field.label or field.id}。")
        result[field.id] = value
    if unknown := raw.keys() - result.keys():
        raise invalid(f"未定义的工作流输入：{', '.join(sorted(unknown))}。")
    return result


def closure(start: str, graph: dict[str, list[str]]) -> set[str]:
    seen = set()
    todo = list(graph.get(start, ()))
    while todo:
        node = todo.pop()
        if node not in seen:
            seen.add(node)
            todo.extend(graph.get(node, ()))
    return seen


UNSUPPORTED_RESOURCE_NODE = "不再支持独立小说资源节点。请删除旧工作流并重新创建，在开始节点中配置资源读取。"
UNSUPPORTED_RESOURCE_CODE = "unsupported_resource_node"


def unsupported_resource_nodes(definition: Definition) -> list[dict]:
    return [dict(code=UNSUPPORTED_RESOURCE_CODE, message=UNSUPPORTED_RESOURCE_NODE, node_id=node.id)
            for node in definition.nodes if node.type == "resource"]


def validate(definition: Definition, *, role_formats: dict | None = None) -> list[dict]:
    from .nodes import ROLE_MANUAL_FIELDS, NODE_TYPES, agent_format, role_mode

    issues = unsupported_resource_nodes(definition)
    if issues:
        return issues

    def issue(code: str, message: str, node: str | None = None):
        issues.append({"code": code, "message": message, "node_id": node})

    def duplicates(values):
        return (value for value, count in Counter(values).items() if count > 1)

    nodes = {node.id: node for node in definition.nodes}
    for value in duplicates(n.id for n in definition.nodes):
        issue("duplicate_node", "节点 ID 重复。", value)
    for value in duplicates(e.id for e in definition.edges):
        issue("duplicate_edge", f"连线 ID 重复：{value}。")
    starts = [n.id for n in nodes.values() if n.type == "start"]
    ends = [n.id for n in nodes.values() if n.type == "end"]
    if len(starts) != 1:
        issue("start", "工作流必须且只能包含一个开始节点。")
    if not ends:
        issue("end", "工作流至少需要一个结束节点。")
    input_fields = {field.id: field for field in definition.inputs}
    for value in duplicates(field.id for field in definition.inputs):
        issue("duplicate_input", f"输入 ID 重复：{value}。")
    for field in definition.inputs:
        if field.id.startswith("__"):
            issue("input_id", f"输入 ID 保留：{field.id}。")
        if field.type in ("select", "multiselect") and (not field.options or any(duplicates(field.options))):
            issue("input_options", f"选择输入需要非重复选项：{field.id}。")
        if field.default is not None and not accepts(field, field.default):
            issue("input_default", f"默认值类型不匹配：{field.id}。")

    start_resource_ids: dict[str, set[str]] = {}
    start_configs: dict[str, dict] = {}
    ports: dict[str, tuple[dict[str, Port], dict[str, Port]]] = {}
    for node in nodes.values():
        if node.id.startswith("__"):
            issue("node_id", "该节点 ID 为保留标识符。", node.id)
        spec = NODE_TYPES.get(node.type)
        if spec is None:
            issue("node_type", f"未知节点类型：{node.type}。", node.id)
            continue
        config = node.config
        if (node.type == "start" and isinstance(entries := config.get("resources"), list)
                and definition.uses_automatic_chapter_resources(config)):
            config = {**config, "resources": [chapter_read_entry(item) if isinstance(item, dict) else item
                                             for item in entries]}
            start_configs[node.id] = config
        for message in spec.check(config):
            issue("config", message, node.id)
        if "skill" in node.config and not (node.type == "agent" and role_mode(node.config)):
            try:
                selected_skill(node.config, node.type)
            except WorkbenchError as exc:
                issue("agent_skill", exc.detail, node.id)
        if node.type == "start" and "resources" in node.config:
            entries = node.config["resources"]
            start_resource_ids[node.id] = {
                item["id"] for item in entries if isinstance(item, dict) and isinstance(item.get("id"), str)
            } if isinstance(entries, list) else set()
            if "resources" in input_fields:
                issue("start_resource_input", "开始节点已配置小说资源读取，输入 ID resources 为保留名称。", node.id)
        groups = (node.inputs or spec.inputs, node.outputs or spec.outputs)
        for values in groups:
            for name in duplicates(p.id for p in values):
                issue("duplicate_port", f"端口 ID 重复：{name}。", node.id)
        ports[node.id] = ({p.id: p for p in groups[0]}, {p.id: p for p in groups[1]})

    outgoing: dict[str, list[str]] = defaultdict(list)
    incoming: dict[str, list[str]] = defaultdict(list)
    incoming_ports: dict[str, set[str]] = defaultdict(set)
    branches: dict[str, set[str]] = defaultdict(set)
    connections: set[tuple] = set()
    for edge in definition.edges:
        if edge.source not in ports or edge.target not in ports:
            issue("edge_node", f"连线 {edge.id} 引用了不存在或无效的节点。", edge.target if edge.target in nodes else None)
            continue
        source, target = nodes[edge.source], nodes[edge.target]
        condition = source.type == "condition"
        declared = branch(edge) if condition else None
        source_port = declared if condition and edge.source_port == "out" and declared else edge.source_port
        a = ports[source.id][1].get(source_port)
        b = ports[target.id][0].get(edge.target_port)
        if not a or not b or target.type == "start" or source.type == "end":
            issue("edge_port", f"连线 {edge.id} 的端口无效。", target.id)
            continue
        if (edge.branch and not condition) or (condition and (not declared or source_port != declared)):
            issue("edge_branch", f"连线 {edge.id} 的条件分支无效。", source.id)
            continue
        if "any" not in (a.type, b.type) and a.type != b.type:
            issue("edge_type", f"不兼容的端口类型：{a.type} → {b.type}。", target.id)
        connection = (source.id, target.id, source_port, edge.target_port)
        if connection in connections:
            issue("duplicate_connection", "同一对端口不能重复连接。", target.id)
            continue
        connections.add(connection)
        outgoing[source.id].append(target.id)
        incoming[target.id].append(source.id)
        incoming_ports[target.id].add(edge.target_port)
        if declared:
            branches[source.id].add(declared)

    indegree = {key: len(incoming[key]) for key in nodes}
    queue = deque(key for key, count in indegree.items() if count == 0)
    while queue:
        for successor in outgoing[queue.popleft()]:
            indegree[successor] -= 1
            if indegree[successor] == 0:
                queue.append(successor)
    if any(indegree.values()):
        issue("cycle", "工作流包含循环依赖。", next(key for key, count in indegree.items() if count))

    reachable = set(starts)
    for start in starts:
        reachable.update(closure(start, outgoing))
    finishable = set(ends)
    for end in ends:
        finishable.update(closure(end, incoming))

    def check_references(value, upstream, variables, node_id=None):
        try:
            for ref in references(value):
                root, key, *path = ref
                if root == "inputs":
                    field = input_fields.get(key)
                    if field is None:
                        issue("variable_input", f"未定义的工作流输入：{key}。", node_id)
                    elif path and field.type in ("text", "long_text", "number", "boolean", "select"):
                        issue("variable_field", f"工作流输入 {key} 没有子字段。", node_id)
                    elif path and (field.multiple or field.type == "multiselect") and not path[0].isdecimal():
                        issue("variable_field", f"多值输入 {key} 需要数字下标。", node_id)
                elif root == "variables" and key not in variables:
                    issue("variable_port", f"未连接的输入端口变量：{key}。", node_id)
                elif root == "nodes":
                    if key not in upstream:
                        issue("variable_node", f"变量只能引用上游节点：{key}。", node_id)
                    elif len(path) > 1:
                        source = nodes[key]
                        schema, format_ = None, None
                        if source.type == "agent":
                            format_ = agent_format(source.config)
                            schema = source.config.get("schema")
                            if role_mode(source.config) and format_ is None and isinstance(schema, dict):
                                format_ = "json"  # Inherited output format is verified by the resolver.
                            if role_formats is not None:
                                format_ = role_formats.get(key, format_)
                        field = path[1]
                        if source.type in ("condition", "prompt") or (source.type == "agent" and format_ != "json"):
                            issue("variable_field", f"上游节点 {key} 的输出没有子字段。", node_id)
                        elif isinstance(schema, dict):
                            if field not in schema:
                                issue("variable_field", f"上游节点 {key} 未声明输出字段 {field}。", node_id)
                            elif len(path) > 2 and schema[field] in ("string", "number", "integer", "boolean", "null"):
                                issue("variable_field", f"上游节点 {key} 的字段 {field} 没有子字段。", node_id)
                        elif source.type == "start":
                            if field == "resources" and key in start_resource_ids:
                                if len(path) > 2 and path[2] not in start_resource_ids[key]:
                                    issue("variable_field", f"开始节点没有名为 {path[2]} 的资源读取。", node_id)
                                elif len(path) > 3 and (path[3] not in ("content", "resources")
                                        or len(path) > 4 and (path[3] == "content" or not path[4].isdecimal())):
                                    issue("variable_field", f"开始节点的资源读取 {path[2]} 没有该输出路径。", node_id)
                            elif field not in input_fields:
                                issue("variable_field", f"开始节点没有输出字段 {field}。", node_id)
        except WorkbenchError as exc:
            issue("variable_syntax", exc.detail, node_id)

    for node in nodes.values():
        if node.id not in reachable and starts:
            issue("unreachable", "从开始节点无法到达该节点。", node.id)
        if node.id not in finishable and ends:
            issue("no_end_path", "该节点没有通往结束节点的路径。", node.id)
        if node.type == "condition" and branches[node.id] != {"true", "false"}:
            issue("branch_paths", "条件节点必须连接成立和不成立两条路径。", node.id)
        for port in ports.get(node.id, ({}, {}))[0].values():
            if port.required and port.id not in incoming_ports[node.id]:
                issue("required_port", f"缺少必要的输入端口连接：{port.id}。", node.id)
        upstream = closure(node.id, incoming) - {node.id}
        config = start_configs.get(node.id, node.config)
        if node.type == "agent" and role_mode(config):
            config = {key: value for key, value in config.items() if key not in ROLE_MANUAL_FIELDS}
        elif "skill" in config:
            config = {key: value for key, value in config.items() if key != "skill"}
        if node.id in start_resource_ids and isinstance(entries := config["resources"], list):
            check_references({key: value for key, value in config.items() if key != "resources"},
                             upstream, incoming_ports[node.id], node.id)
            for entry in entries:
                if isinstance(entry, dict):
                    check_references(resource_read_config(entry), upstream, incoming_ports[node.id], node.id)
        else:
            check_references(config, upstream, incoming_ports[node.id], node.id)
        target = node.config.get("revision_node") if node.type == "review" else None
        if target and (not isinstance(target, str) or target not in upstream or nodes[target].type != "agent"):
            issue("review_target", "退回目标必须是上游 Agent 节点。", node.id)
    check_references(definition.outputs, reachable & finishable, set())
    return issues
