import json
import re
from collections.abc import Iterator
from dataclasses import dataclass, field
from typing import Any

from ..errors import invalid

KEY = r"[A-Za-z_][A-Za-z0-9_-]*"
PATH = re.compile(rf"(?:inputs\.{KEY}|variables\.{KEY}|nodes\.{KEY}\.output)(?:\.(?:{KEY}|[0-9]+))*\Z")
MARKER = re.compile(r"\{\{(.*?)\}\}|\{\{", re.DOTALL)
RESOURCE_SELECTORS = frozenset({"selected", "total_outline", "chapter", "chapter_outline", "chapter_volume",
                                "volume_outline", "previous_chapters", "adjacent_outlines", "previous_volume"})


def segments(expression: str) -> tuple[str, ...]:
    path = expression.strip()
    parts = tuple(path.split("."))
    if not PATH.fullmatch(path) or any(part.startswith("__") for part in parts):
        raise invalid(f"无效的工作流变量：{path or '空表达式'}。")
    return parts


def references(value: Any) -> Iterator[tuple[str, ...]]:
    if isinstance(value, str):
        for match in MARKER.finditer(value):
            yield segments(match[1] or "")
    elif isinstance(value, list):
        for item in value:
            yield from references(item)
    elif isinstance(value, dict):
        for item in value.values():
            yield from references(item)


def text(value: Any) -> str:
    if isinstance(value, str):
        return value
    if value is None:
        return ""
    return json.dumps(value, ensure_ascii=False, indent=2)


def resource_read_config(entry: dict) -> dict:
    return {key: value for key, value in entry.items() if key not in ("id", "name")}


def chapter_read_entry(entry: dict) -> dict:
    """Effective binding for the six automatic reads in a chapter-writing Start."""
    selector = entry.get("selector")
    if selector not in ("total_outline", "volume_outline", "chapter_volume", "chapter_outline",
                        "previous_chapters", "chapter"):
        return entry
    config = {key: value for key, value in entry.items() if key not in ("chapter", "volume")}
    if selector != "total_outline":
        config["chapter"] = "{{inputs.chapter}}"
    if selector == "volume_outline":
        # A copied graph may also declare inputs.volume. Use the chapter's current parent instead.
        config["volume"] = None
    return config


def draft_revision_prompt(config: dict, node_id: str | None) -> str | None:
    prompt = config.get("revision_prompt")
    if (node_id is not None and config.get("session") == "shared" and config.get("session_key") == f"draft:{node_id}"
            and isinstance(prompt, str) and prompt.strip()):
        return prompt
    return None


@dataclass(slots=True)
class ExecutionContext:
    workflow_id: str
    execution_id: str
    project_id: str
    inputs: dict[str, Any]
    variables: dict[str, Any] = field(default_factory=dict)
    node_outputs: dict[str, Any] = field(default_factory=dict)
    artifacts: list[dict] = field(default_factory=list)
    execution_metadata: dict[str, Any] = field(default_factory=dict)

    def resolve(self, expression: str) -> Any:
        path = segments(expression)
        if path[0] == "nodes":
            value = self.node_outputs
            rest = (path[1], *path[3:])
        else:
            value = self.inputs if path[0] == "inputs" else self.variables
            if path[0] == "variables":
                incoming = self.execution_metadata.get("node_inputs", {})
                if path[1] in incoming:
                    value = incoming
            rest = path[1:]
        for key in rest:
            if isinstance(value, dict) and key in value:
                value = value[key]
            elif isinstance(value, list) and key.isascii() and key.isdecimal() and len(key) <= 16 and int(key) < len(value):
                value = value[int(key)]
            else:
                raise invalid(f"缺少工作流变量：{expression.strip()}。")
        return value

    def render(self, value: str, *, preserve_value: bool = False) -> Any:
        if preserve_value and (match := MARKER.fullmatch(value)):
            return self.resolve(match[1] or "")
        # Do not interpret tokens from substituted output a second time.
        return MARKER.sub(lambda match: text(self.resolve(match[1] or "")), value)

    def materialize(self, value: Any) -> Any:
        if isinstance(value, str):
            return self.render(value, preserve_value=True)
        if isinstance(value, list):
            return [self.materialize(item) for item in value]
        if isinstance(value, dict):
            return {key: self.materialize(item) for key, item in value.items()}
        return value
