from ..models import Collection
from .rules import Rule


DEFAULT_CATEGORIES = ("世界结构", "力量体系", "势力", "规则")
NODE = Rule(parent=(Collection.WORLDBUILDING, "category"))
RULES = {"category": NODE, "worldbuilding": NODE}
