from ..models import Collection
from .rules import Rule


VOLUMES = {"volume": Rule()}
CHAPTERS = {"chapter": Rule(parent=(Collection.VOLUMES, "volume"), needs_parent="章节必须选择分卷。")}
