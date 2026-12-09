from typing import Literal

from pydantic import model_validator
from pydantic_core import PydanticCustomError

from ..errors import WorkbenchError
from ..models import Collection as C
from ..models import Document, Identifier, Input
from .rules import AllIn, Lookup, Rule


class OutlineMeta(Input):
    scope: Literal["book", "volume", "chapter"]
    target_id: Identifier | None = None

    @model_validator(mode="after")
    def validate_scope(self):
        if (self.scope == "book") != (self.target_id is None):
            raise PydanticCustomError("domain_outline_target", "总纲不能关联目标，分卷大纲和章节细纲必须关联目标。")
        return self


def references(document: Document):
    scope, target = document.meta["scope"], document.meta["target_id"]
    if target is not None:
        yield C.VOLUMES if scope == "volume" else C.CHAPTERS, target, scope


def validate(document: Document, _lookup: Lookup, all_in: AllIn, _previous: Document | None):
    if document.meta["scope"] == "book" and any(
        node.id != document.id and node.meta["scope"] == "book" for node in all_in(C.OUTLINES)
    ):
        raise WorkbenchError(409, "一个项目只能有一份总纲。")


RULES = {"outline": Rule(OutlineMeta, references=references, references_to=(C.VOLUMES, C.CHAPTERS), validate=validate)}
