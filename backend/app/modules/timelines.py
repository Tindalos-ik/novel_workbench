from pydantic import Field

from ..errors import WorkbenchError, invalid
from ..models import Collection as C
from ..models import Document, Identifier, Input
from .rules import AllIn, IdList, Lookup, Rule


class TimelineMeta(Input):
    current_event_id: Identifier | None = None


class EventMeta(Input):
    time: str = ""
    location: str = ""
    character_ids: IdList = Field(default_factory=list)
    chapter_ids: IdList = Field(default_factory=list)


def marker(document: Document):
    if (event_id := document.meta["current_event_id"]) is not None:
        yield C.TIMELINES, event_id, "event"


def event_links(document: Document):
    for person in document.meta["character_ids"]:
        yield C.CHARACTERS, person, "character"
    for chapter in document.meta["chapter_ids"]:
        yield C.CHAPTERS, chapter, "chapter"


def validate_timeline(document: Document, lookup: Lookup, _all_in: AllIn, _previous: Document | None):
    if (event_id := document.meta["current_event_id"]) is not None:
        event = lookup(C.TIMELINES, event_id)
        if event is None or event.parent_id != document.id:
            raise invalid("当前剧情位置只能指向本时间线中的事件。")


def validate_event(document: Document, lookup: Lookup, _all_in: AllIn, previous: Document | None):
    if previous is not None and previous.parent_id is not None and previous.parent_id != document.parent_id:
        timeline = lookup(C.TIMELINES, previous.parent_id)
        if timeline is not None and timeline.meta["current_event_id"] == document.id:
            raise WorkbenchError(409, f"「{timeline.title}」的当前剧情位置指向该事件，请先清除标记。")


RULES = {
    "timeline": Rule(TimelineMeta, references=marker, references_to=(C.TIMELINES,), validate=validate_timeline),
    "event": Rule(EventMeta, parent=(C.TIMELINES, "timeline"), needs_parent="事件必须选择时间线。",
                  references=event_links, references_to=(C.CHARACTERS, C.CHAPTERS), validate=validate_event),
}
