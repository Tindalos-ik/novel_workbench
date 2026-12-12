import json
import re
from collections.abc import Awaitable, Callable, Iterable
from dataclasses import dataclass, field
from typing import Any

from ..errors import invalid
from .context import KEY, RESOURCE_SELECTORS, ExecutionContext, draft_revision_prompt, text
from .definition import Node, Port, is_type
from .skills import selected_skill


@dataclass(slots=True)
class NodeResult:
    output: Any = None
    branch: str | None = None
    review: dict | None = None
    artifact: dict | None = None
    metadata: dict = field(default_factory=dict)


def input_value(context: ExecutionContext) -> Any:
    incoming = context.execution_metadata.get("node_inputs", {})
    if "in" in incoming:
        return incoming["in"]
    return next(iter(incoming.values())) if len(incoming) == 1 else incoming or None


def value(config: dict, context: ExecutionContext, key: str, fallback: Callable = input_value) -> Any:
    return context.materialize(config[key]) if key in config else fallback(context)


async def start(config, context, services):
    if "resources" not in config:
        return NodeResult(context.inputs)
    named = await services.read_start_resources(config["resources"], context)
    return NodeResult({**context.inputs, "resources": named},
                      metadata={"resources": [record for item in named.values() for record in item["resources"]]})


async def prompt(config, context, services):
    return NodeResult(context.render(config["template"]))


JSON_TYPES = {"string", "number", "integer", "boolean", "object", "array", "null", "resource", "artifact", "any"}
JSON_FENCE = re.compile(r"```(?:json)?[ \t]*\r?\n(.*?)\r?\n```", re.IGNORECASE | re.DOTALL)


def structured(content: str, schema: dict) -> dict:
    source = content.strip()
    if match := JSON_FENCE.fullmatch(source):
        source = match[1]

    def pairs(items):
        result = {}
        for key, value in items:
            if key in result:
                raise ValueError("duplicate field")
            result[key] = value
        return result

    def invalid_constant(value):
        raise ValueError(value)

    def finite_number(value):
        result = float(value)
        if result in (float("inf"), float("-inf")):
            raise ValueError(value)
        return result

    try:
        output = json.loads(source, object_pairs_hook=pairs, parse_constant=invalid_constant, parse_float=finite_number)
    except (ValueError, RecursionError) as exc:
        raise invalid("Agent 响应不是有效的结构化 JSON。") from exc
    if not isinstance(output, dict):
        raise invalid("Agent 的结构化输出必须是 JSON 对象。")
    for name, kind in schema.items():
        if name not in output or not is_type(output[name], kind):
            raise invalid(f"Agent 结构化输出字段缺失或类型不正确：{name}（{kind}）。")
    return output


ROLE_RESOURCE_FIELDS = ("chapter", "volume", "resourceRefs")
ROLE_MANUAL_FIELDS = ("provider", "model", "thinking", "permission", "skill", "format")


def role_mode(config):
    return "roleId" in config


def agent_format(config):
    if not role_mode(config):
        return config.get("format")
    overrides = config.get("roleOverrides")
    return overrides.get("format") if isinstance(overrides, dict) else None


def json_schema(schema):
    return (isinstance(schema, dict) and schema
            and all(k and isinstance(v, str) and v in JSON_TYPES for k, v in schema.items()))


async def agent(config, context, services):
    if role_mode(config):
        resolved = context.materialize({key: item for key, item in config.items()
                                        if key not in ("roleId", "roleOverrides", *ROLE_MANUAL_FIELDS, "references")})
        resolved["format"] = context.execution_metadata["role_snapshot"]["format"] or "markdown"
    elif "skill" in config:
        skill_id = selected_skill(config, "agent")
        resolved = {key: context.materialize(item) for key, item in config.items() if key != "skill"}
        resolved["skill"] = skill_id
    else:
        resolved = context.materialize(config)
    task = text(resolved["prompt"] if "prompt" in resolved else input_value(context)).strip()
    if not task:
        raise invalid("Agent 任务提示词不能为空。")
    schema = resolved.get("schema", {})
    suffix = ("\n\n仅返回一个 JSON 对象，不要附加说明。必须包含以下字段及类型：\n" + text(schema)
              if resolved.get("format") == "json" else "")
    meta = context.execution_metadata
    if meta.get("revision_from") and (directive := draft_revision_prompt(resolved, meta.get("node_id"))):
        if task == directive or task.startswith(directive + "\n\n"):
            meta["compact_revision_prompt"] = (
                "根据作者意见修订本会话上一轮交付的同一稿件。保留原任务约束与无需修改的内容，返回完整修订稿。\n\n"
                + directive + suffix)
    resolved["prompt"] = task + suffix
    metadata = await services.run_agent(resolved, context)
    content = metadata["content"]
    if resolved.get("format") == "json":
        output = structured(content, schema)
        return NodeResult(output, metadata=metadata)
    return NodeResult(content, metadata={key: item for key, item in metadata.items() if key != "content"})


def empty(value: Any) -> bool:
    return value is None or (isinstance(value, (str, list, dict)) and not value)


def equal(left: Any, right: Any) -> bool:
    if type(left) is not type(right) and not (is_type(left, "number") and is_type(right, "number")):
        return False
    if isinstance(left, list):
        return len(left) == len(right) and all(equal(a, b) for a, b in zip(left, right))
    if isinstance(left, dict):
        return left.keys() == right.keys() and all(equal(v, right[k]) for k, v in left.items())
    return left == right


def compare(left: Any, op: str, right: Any) -> bool:
    if op in ("eq", "ne"):
        return equal(left, right) == (op == "eq")
    if op in ("empty", "not_empty"):
        return empty(left) == (op == "empty")
    if op in ("true", "false"):
        return left is (op == "true")
    if op in ("contains", "not_contains"):
        if isinstance(left, list):
            contains = any(equal(v, right) for v in left)
        elif isinstance(left, (str, dict)) and isinstance(right, str):
            contains = right in left
        else:
            raise invalid("包含条件需要文本、数组或对象，以及兼容的查找值。")
        return contains == (op == "contains")
    if not (is_type(left, "number") and is_type(right, "number")):
        raise invalid("大小比较条件仅支持数字。")
    if op == "gt":
        return left > right
    if op == "gte":
        return left >= right
    if op == "lt":
        return left < right
    if op == "lte":
        return left <= right
    raise invalid("未知条件运算符。")


async def condition(config, context, services):
    checks = (compare(context.materialize(item["left"]), item["op"], context.materialize(item.get("right")))
              for item in config["conditions"])
    passed = any(checks) if config.get("operator") == "or" else all(checks)
    return NodeResult(passed, "true" if passed else "false")


REVIEW_ACTIONS = ("approve", "edit", "revise", "reject", "cancel")


async def review(config, context, services):
    content = value(config, context, "content")
    return NodeResult(output=content, review={
        "content": content,
        "revision_node": config.get("revision_node"),
        "max_revisions": config.get("max_revisions", 3),
        "reference": context.materialize(config.get("reference")),
        "resources": context.materialize(config.get("resources", [])),
        "actions": config.get("actions", list(REVIEW_ACTIONS)),
    })


async def output(config, context, services):
    content = value(config, context, "content")
    if content is None:
        raise invalid("输出节点没有可保存的内容。")
    resolved = context.materialize({key: item for key, item in config.items() if key != "content"})
    target = resolved.get("target")
    mode = resolved.get("mode") or "artifact"
    reviewed = context.execution_metadata.get("reviewed_resources")
    proof = None
    references = []
    if is_type(target, "resource"):
        ref = {key: target[key] for key in ("collection", "id")}
        references.append(ref)
        if mode == "update":
            if reviewed is not None:
                proof = reviewed.get((ref["collection"], ref["id"]))
                revision = proof["version"] if proof is not None else None
            else:
                revision = target.get("version")
            if revision is None and reviewed is None:
                # Keep the revision the author actually reviewed, if the context read it earlier.
                revision = next((record["version"]
                                 for record in context.execution_metadata.get("resource_reads", ())
                                 if record.get("collection") == ref["collection"] and record.get("id") == ref["id"]
                                 and isinstance(record.get("version"), str)), None)
            target = {**ref, "version": revision} if revision is not None else ref
    elif mode == "update":
        raise invalid("更新正式资源需要合法的小说资源引用。")
    artifact = {
        "name": resolved.get("name") or context.execution_metadata.get("node_name") or "创作产物",
        "type": resolved.get("type") or "document",
        "format": resolved.get("format") or ("markdown" if isinstance(content, str) else "json"),
        "content": content,
        "status": "draft",
        "resources": references,
        "effect": {"mode": mode, "target": target, "resource": resolved.get("resource") if mode == "create" else None},
    }
    if mode == "update" and "version" not in target and reviewed is None:
        # For targets not read by the graph, take the baseline now, not when the author clicks Apply.
        artifact["effect"] = services.capture_effect({**artifact, "project_id": context.project_id})
    # An opted-in draft without comparison proof stays unpinned; Apply rejects it.
    return NodeResult(content, artifact=artifact, metadata={"resources": [proof]} if proof is not None else {})


async def end(config, context, services):
    return NodeResult(value(config, context, "summary"))


def condition_errors(config: dict) -> Iterable[str]:
    if config.get("operator", "and") not in ("and", "or"):
        yield "条件组合方式应为 AND 或 OR。"
    conditions = config.get("conditions")
    if not isinstance(conditions, list) or not conditions:
        yield "至少需要一条条件。"
        return
    unary = ("empty", "not_empty", "true", "false")
    binary = ("eq", "ne", "gt", "lt", "gte", "lte", "contains", "not_contains")
    for i, rule in enumerate(conditions, 1):
        if (not isinstance(rule, dict) or "left" not in rule
            or (rule.get("op") not in unary and (rule.get("op") not in binary or "right" not in rule))):
            yield f"第 {i} 条条件的操作或操作数无效。"


def resource_errors(config: dict) -> Iterable[str]:
    selector = config.get("selector")
    if selector is None or isinstance(selector, str) and not selector.strip():
        yield "缺少配置：选择方式。"
    elif not isinstance(selector, str) or selector not in RESOURCE_SELECTORS:
        yield "配置值无效：选择方式。"
    if "summary" in config and type(config["summary"]) is not bool:
        yield "配置类型不正确：仅使用已有摘要。"
    if selector == "selected" and "reference" not in config:
        yield "读取指定资源时需要资源引用。"
    if selector in ("chapter", "chapter_outline", "chapter_volume", "previous_chapters", "adjacent_outlines") and "chapter" not in config:
        yield "此资源选择方式需要目标章节。"
    if selector in ("volume_outline", "previous_volume") and not ("volume" in config or "chapter" in config):
        yield "此资源选择方式需要目标分卷或章节。"
    if "count" in config and (type(config["count"]) is not int or not 1 <= config["count"] <= 50):
        yield "前序章节数量应为 1–50 的整数。"


def start_errors(config: dict) -> Iterable[str]:
    if "resources" not in config:
        return
    entries = config["resources"]
    if not isinstance(entries, list):
        yield "开始节点的资源读取配置必须是数组。"
        return
    seen = set()
    for index, item in enumerate(entries, 1):
        if not isinstance(item, dict):
            yield f"开始节点的第 {index} 项资源读取配置必须是对象。"
            continue
        key, name = item.get("id"), item.get("name")
        if (not isinstance(key, str) or len(key) > 100
                or not re.fullmatch(KEY, key) or key.startswith("__")):
            yield f"开始节点的第 {index} 项资源读取 ID 无效。"
        elif key in seen:
            yield f"开始节点的资源读取 ID 重复：{key}。"
        else:
            seen.add(key)
        if not isinstance(name, str) or not name.strip():
            yield f"开始节点的第 {index} 项资源读取缺少名称。"
        for error in resource_errors(item):
            yield f"资源读取「{name or key or index}」：{error}"


def agent_errors(config: dict) -> Iterable[str]:
    if role_mode(config):
        role_id = config["roleId"]
        if not isinstance(role_id, str) or not role_id.strip() or "{{" in role_id:
            yield "请选择一个固定的 Agent 角色。"
        if "roleOverrides" in config and not isinstance(config["roleOverrides"], dict):
            yield "角色覆盖配置必须是对象。"
    if config.get("session") == "shared" and not (isinstance(config.get("session_key"), str) and config["session_key"].strip()):
        yield "共享会话需要会话组标识。"
    if agent_format(config) == "json" and not json_schema(config.get("schema")):
        yield "JSON 输出需要声明输出字段与基础类型。"


def review_errors(config: dict) -> Iterable[str]:
    if "max_revisions" in config and (type(config["max_revisions"]) is not int or not 0 <= config["max_revisions"] <= 20):
        yield "最大退回修改次数应为 0–20 的整数。"
    if "actions" in config and (not isinstance(config["actions"], list) or not config["actions"]
        or any(action not in REVIEW_ACTIONS for action in config["actions"])):
        yield "包含不支持的人工审阅操作。"


def output_errors(config: dict) -> Iterable[str]:
    if config.get("mode") == "update" and not config.get("target"):
        yield "更新正式资源必须指定目标资源。"
    if config.get("mode") == "create" and not config.get("resource"):
        yield "创建资源必须配置资源集合与类型。"
    target = config.get("target")
    if isinstance(target, dict) and not is_type(target, "resource"):
        yield "输出目标需要合法的小说资源引用。"


@dataclass(frozen=True, slots=True)
class ConfigField:
    id: str
    label: str
    type: str = "text"
    options: tuple[str, ...] = ()
    default: Any = None
    required: bool = False

    def describe(self) -> dict:
        return {"id": self.id, "label": self.label, "type": self.type, "options": list(self.options),
                "default": self.default, "required": self.required}


@dataclass(frozen=True, slots=True)
class NodeType:
    type: str
    name: str
    category: str
    description: str
    icon: str
    run: Callable[..., Awaitable[NodeResult]]
    fields: tuple[ConfigField, ...] = ()
    inputs: tuple[Port, ...] = (Port(id="in"),)
    outputs: tuple[Port, ...] = (Port(id="out"),)
    extra_errors: Callable[[dict], Iterable[str]] | None = None

    def check(self, config: dict) -> Iterable[str]:
        expected = {"text": str, "long_text": str, "number": (int, float), "boolean": bool}
        uses_role = self.type == "agent" and role_mode(config)
        for field in self.fields:
            if uses_role and field.id in ROLE_MANUAL_FIELDS:
                continue
            item = config.get(field.id)
            if item is None or isinstance(item, str) and not item.strip():
                if field.required:
                    yield f"缺少配置：{field.label}。"
                continue
            if field.options and item not in field.options:
                yield f"配置值无效：{field.label}。"
            elif field.type in expected and (not isinstance(item, expected[field.type])
                                             or (field.type == "number" and isinstance(item, bool))):
                yield f"配置类型不正确：{field.label}。"
        if self.extra_errors:
            yield from self.extra_errors(config)

    def describe(self) -> dict:
        return {"type": self.type, "name": self.name, "category": self.category, "description": self.description, "icon": self.icon,
                "fields": [field.describe() for field in self.fields], "inputs": [port.model_dump() for port in self.inputs],
                "outputs": [port.model_dump() for port in self.outputs]}


F = ConfigField
NODE_TYPES = {
    spec.type: spec for spec in (
        NodeType("start", "开始", "流程", "提供本次运行输入，并按顺序读取配置的小说资源。", "Play", start, (
            F("resources", "小说资源读取", "json"),
        ), inputs=(), outputs=(Port(id="out", type="object"),), extra_errors=start_errors),
        NodeType("prompt", "提示词", "创作", "安全地将文字、输入与上游数据组合为提示词。", "Text", prompt, (
            F("template", "提示词模板", "long_text", required=True),
        ), outputs=(Port(id="out", type="string"),)),
        NodeType("agent", "Agent", "创作", "让现有 Agent Runtime 执行创作任务。", "Bot", agent, (
            F("roleId", "Agent 角色"), F("roleOverrides", "节点角色覆盖", "json"),
            F("provider", "Agent Provider", required=True), F("model", "模型"), F("thinking", "思考强度"), F("permission", "原生权限", "json"),
            F("prompt", "任务提示词", "long_text"), F("references", "引用资源", "resource"),
            F("format", "输出格式", "select", ("markdown", "text", "json"), "markdown"), F("schema", "JSON 输出字段", "json"),
            F("session", "会话策略", "select", ("independent", "shared"), "independent"), F("session_key", "共享会话组"),
        ), extra_errors=agent_errors),
        NodeType("condition", "条件分支", "流程", "根据确定性条件选择后续路径。", "GitBranch", condition, (
            F("operator", "组合方式", "select", ("and", "or"), "and"), F("conditions", "条件列表", "json", required=True),
        ), outputs=(Port(id="true", type="boolean"), Port(id="false", type="boolean")), extra_errors=condition_errors),
        NodeType("review", "人工审阅", "创作", "等待作者阅读、编辑、确认或退回修改。", "ClipboardCheck", review, (
            F("content", "审阅内容", "expression"), F("revision_node", "退回 Agent"), F("max_revisions", "最多退回次数", "number", default=3),
            F("reference", "对照原文", "expression"), F("resources", "相关资源", "resource"), F("actions", "可用操作", "json"),
        ), extra_errors=review_errors),
        NodeType("output", "创作输出", "创作", "保存产物或草稿，正式变更必须单独确认。", "FileOutput", output, (
            F("name", "产物名称"), F("type", "产物类型"), F("format", "产物格式", "select", ("markdown", "text", "json")),
            F("content", "输出内容", "expression"), F("mode", "保存方式", "select", ("artifact", "draft", "create", "update"), "artifact"),
            F("target", "关联资源", "resource"), F("resource", "新资源配置", "json"),
        ), extra_errors=output_errors),
        NodeType("end", "结束", "流程", "返回工作流最终结果。", "CircleStop", end, (
            F("summary", "汇总输出", "expression"),
        ), outputs=()),
    )
}


async def execute(node: Node, context: ExecutionContext, services) -> NodeResult:
    return await NODE_TYPES[node.type].run(node.config, context, services)
