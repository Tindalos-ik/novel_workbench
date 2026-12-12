import re
from html.parser import HTMLParser
from pathlib import Path

import yaml
from markdown_it import MarkdownIt
from markdown_it.token import Token
from yaml.composer import ComposerError
from yaml.constructor import ConstructorError
from yaml.events import AliasEvent

from .models import Document


class FrontMatterLoader(yaml.SafeLoader):
    def compose_node(self, parent, index):
        if self.check_event(AliasEvent):
            event = self.peek_event()
            raise ComposerError(None, None, "YAML aliases are not supported", event.start_mark)
        return super().compose_node(parent, index)

    def construct_mapping(self, node, deep=False):
        keys = set()
        for key_node, _ in node.value:
            key = self.construct_object(key_node, deep=deep)
            if not isinstance(key, str) or key in keys:
                raise ConstructorError(None, None, "YAML keys must be unique strings", key_node.start_mark)
            keys.add(key)
        return super().construct_mapping(node, deep=deep)


FRONT_START = re.compile(r"\A---\r?\n")
FRONT_END = re.compile(r"^---[ \t]*(?:\r?\n|\Z)", re.MULTILINE)
MARKDOWN = MarkdownIt("commonmark")
WORDS = re.compile(
    r"[\u3007\u3400-\u4DBF\u4E00-\u9FFF\uF900-\uFAFF\U00020000-\U0002EE5F"
    r"\U0002F800-\U0002FA1F\U00030000-\U000323AF]|[A-Za-z]+|\d+"
)


def load(raw: bytes) -> tuple[dict, str]:
    text = raw.decode("utf-8-sig")
    start = FRONT_START.match(text)
    end = FRONT_END.search(text, start.end()) if start else None
    if end is None:
        raise ValueError("missing YAML front matter")
    meta = yaml.load(text[start.end():end.start()], Loader=FrontMatterLoader)
    if not isinstance(meta, dict) or "body" in meta:
        raise ValueError("invalid YAML front matter")
    return meta, text[end.end():]


def dump(document: Document, path: Path) -> bytes:
    exclude = {"parent_id"} if document.kind == "chapter" else set()
    if path.suffix == ".json":
        # JSON configurations still carry the generic resource's optional body.
        from .files import json_bytes

        return json_bytes(document.model_dump(mode="json", exclude=exclude))
    return dump_markdown(document.model_dump(mode="json", exclude={"body", *exclude}), document.body)


def dump_markdown(metadata: dict, body: str) -> bytes:
    front = yaml.safe_dump(metadata, allow_unicode=True, sort_keys=False, default_flow_style=False)
    return f"---\n{front}---\n{body}".encode("utf-8")


class VisibleHTML(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []
        self.hidden: list[str] = []

    def handle_starttag(self, tag, attrs):
        if tag in {"script", "style"}:
            self.hidden.append(tag)
        elif tag in {"br", "p", "div", "li", "tr", "td"}:
            self.parts.append(" ")

    def handle_endtag(self, tag):
        if self.hidden and self.hidden[-1] == tag:
            self.hidden.pop()
        elif tag in {"p", "div", "li", "tr", "td"}:
            self.parts.append(" ")

    def handle_data(self, data):
        if not self.hidden:
            self.parts.append(data)


def inline_text(tokens: list[Token]) -> str:
    parts = []
    for token in tokens:
        if token.type in ("text", "code_inline"):
            parts.append(token.content)
        elif token.type in ("softbreak", "hardbreak"):
            parts.append(" ")
        elif token.type == "image" and token.children:
            parts.extend((" ", inline_text(token.children), " "))
        elif token.type == "html_inline" and token.content.startswith("<br"):
            parts.append(" ")
    return "".join(parts)


def count_words(body: str) -> int:
    count = 0
    for token in MARKDOWN.parse(body):
        if token.type == "inline":
            text = inline_text(token.children or [])
        elif token.type in ("code_block", "fence"):
            text = token.content
        elif token.type == "html_block":
            html = VisibleHTML()
            html.feed(token.content)
            html.close()
            text = "".join(html.parts)
        else:
            continue
        count += sum(1 for _ in WORDS.finditer(text))
    return count
