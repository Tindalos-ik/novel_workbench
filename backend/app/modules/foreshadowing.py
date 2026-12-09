from typing import Literal

from pydantic import Field

from ..models import Collection as C
from ..models import Document, Identifier, Input
from .rules import IdList, Rule


class ForeshadowMeta(Input):
    status: Literal["planned", "planted", "partial", "resolved", "discarded"] = "planned"
    setup_location: str = ""
    setup_chapter_id: Identifier | None = None
    payoff_plan: str = ""
    planned_payoff_chapter_id: Identifier | None = None
    actual_payoff_chapter_id: Identifier | None = None
    character_ids: IdList = Field(default_factory=list)
    notes: str = ""


def references(document: Document):
    for person in document.meta["character_ids"]:
        yield C.CHARACTERS, person, "character"
    for key in ("setup_chapter_id", "planned_payoff_chapter_id", "actual_payoff_chapter_id"):
        if (target := document.meta[key]) is not None:
            yield C.CHAPTERS, target, "chapter"


RULES = {"foreshadowing": Rule(ForeshadowMeta, references=references, references_to=(C.CHARACTERS, C.CHAPTERS))}
