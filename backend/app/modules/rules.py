from collections.abc import Callable, Iterable
from dataclasses import dataclass
from typing import Annotated

from pydantic import AfterValidator

from ..models import Collection, Document, Identifier, Input


Reference = tuple[Collection, str, str]
Lookup = Callable[[Collection, str], Document | None]
AllIn = Callable[[Collection], Iterable[Document]]


@dataclass(frozen=True, slots=True)
class Rule:
    schema: type[Input] = Input
    parent: tuple[Collection, str] | None = None
    needs_parent: str | None = None
    references: Callable[[Document], Iterable[Reference]] | None = None
    references_to: tuple[Collection, ...] = ()
    validate: Callable[[Document, Lookup, AllIn, Document | None], None] | None = None


def unique(values: list[str]) -> list[str]:
    if len(values) != len(set(values)):
        raise ValueError("关联 ID 不得重复。")
    return values


IdList = Annotated[list[Identifier], AfterValidator(unique)]
