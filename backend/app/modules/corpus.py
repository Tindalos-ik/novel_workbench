from ..models import Collection, Input
from .rules import Rule


class CorpusMeta(Input):
    source: str = ""
    notes: str = ""


DEFAULT_CATEGORIES = ("人物描写", "场景描写", "战斗描写", "心理描写", "对话范例", "氛围描写",
                      "诗词典故", "写作技巧", "参考资料", "其他素材")
PARENT = (Collection.CORPUS, "category")
RULES = {"category": Rule(parent=PARENT), "corpus": Rule(CorpusMeta, parent=PARENT)}
