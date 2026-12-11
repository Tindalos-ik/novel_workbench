from datetime import datetime, timezone
from enum import StrEnum
from typing import Annotated, Literal, Self

from pydantic import BaseModel, ConfigDict, Field, JsonValue, StringConstraints, model_validator


class Collection(StrEnum):
    VOLUMES = "volumes"
    CHAPTERS = "chapters"
    OUTLINES = "outlines"
    WORLDBUILDING = "worldbuilding"
    CHARACTERS = "characters"
    TIMELINES = "timelines"
    FORESHADOWING = "foreshadowing"
    CORPUS = "corpus"


Kind = Literal["volume", "chapter", "outline", "category", "worldbuilding", "character",
               "timeline", "event", "foreshadowing", "corpus"]
Identifier = Annotated[str, StringConstraints(pattern=r"^[0-9a-f]{32}$")]
Version = Annotated[str, StringConstraints(min_length=1)]
Title = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]
Order = Annotated[float, Field(strict=True, allow_inf_nan=False)]
Meta = dict[str, JsonValue]


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def reject_null(*fields: str):
    @model_validator(mode="after")
    def validate(self: BaseModel) -> Self:
        if any(name in self.model_fields_set and getattr(self, name) is None for name in fields):
            raise ValueError("提交的字段不能为空。")
        return self

    return validate


class Input(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)


class ResourceCreate(Input):
    title: Title
    kind: Kind
    parent_id: Identifier | None = None
    order: Order | None = None
    body: str = ""
    meta: Meta = Field(default_factory=dict)
    tags: list[str] = Field(default_factory=list)

    _reject_null = reject_null("order")


class ResourcePatch(Input):
    version: Version
    title: Title | None = None
    parent_id: Identifier | None = None
    order: Order | None = None
    body: str | None = None
    meta: Meta | None = None
    tags: list[str] | None = None

    _reject_null = reject_null("title", "order", "body", "meta", "tags")


class Document(Input):
    id: Identifier
    title: Title
    kind: Kind
    parent_id: Identifier | None = None
    order: Order
    body: str = ""
    meta: Meta = Field(default_factory=dict)
    tags: list[str] = Field(default_factory=list)
    created_at: datetime
    updated_at: datetime


class Resource(Document):
    path: str
    version: Version
    words: int
