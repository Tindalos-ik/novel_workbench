from pydantic import Field

from ..models import Collection, Document, Identifier, Input, Title
from .rules import Rule


class Relationship(Input):
    character_id: Identifier
    type: Title
    description: str = ""


class CharacterMeta(Input):
    aliases: list[str] = Field(default_factory=list)
    identity: str = ""
    faction: str = ""
    summary: str = ""
    relationships: list[Relationship] = Field(default_factory=list)


def references(document: Document):
    for relationship in document.meta["relationships"]:
        yield Collection.CHARACTERS, relationship["character_id"], "character"


RULES = {"character": Rule(CharacterMeta, references=references, references_to=(Collection.CHARACTERS,))}
