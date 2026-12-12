import re
from datetime import datetime
from typing import Annotated, Literal, Self

from pydantic import AfterValidator, Field, StrictBool, StrictFloat, StrictInt, StringConstraints, model_validator

from ..models import Collection, Identifier, Input, reject_null
from ..workflows.skills import _valid_id

Provider = Literal['agy', 'omp', 'codex']
Format = Literal['markdown', 'text', 'json']
Timeout = Annotated[int, Field(strict=True, ge=1, le=86_400)]
SchemaVersion = Annotated[int, Field(strict=True, ge=1, le=1)]
RuleSelector = Literal['total_outline', 'volume_outline', 'chapter_outline', 'chapter', 'previous_chapters',
                       'worldbuilding', 'task_references']
_CONTROL = re.compile(r'[\x00-\x08\x0b\x0c\x0e-\x1f\x7f\ud800-\udfff]')


def _text(value: str) -> str:
    if _CONTROL.search(value):
        raise ValueError('文本包含不受支持的字符。')
    return value


def _skill_id(value: str) -> str:
    if not _valid_id(value):
        raise ValueError('Skill 必须使用已有的工作台目录标识，不接受路径。')
    return value


Name = Annotated[str, StringConstraints(strict=True, strip_whitespace=True, min_length=1, max_length=120),
                 AfterValidator(_text)]
SkillId = Annotated[str, StringConstraints(strict=True, max_length=100), AfterValidator(_skill_id)]
Skills = Annotated[list[SkillId], Field(max_length=32)]
ConfigKey = Annotated[str, StringConstraints(strict=True, pattern=r'^[a-zA-Z][a-zA-Z0-9_-]{0,63}$')]
ConfigText = Annotated[str, StringConstraints(strict=True, min_length=1, max_length=300), AfterValidator(_text)]
Values = Annotated[dict[ConfigKey, ConfigText | StrictBool | StrictInt | StrictFloat], Field(max_length=64)]
Category = Annotated[str, StringConstraints(strict=True, strip_whitespace=True, max_length=80), AfterValidator(_text)]
Tag = Annotated[str, StringConstraints(strict=True, strip_whitespace=True, min_length=1, max_length=60),
                AfterValidator(_text)]


class ResourceRef(Input):
    collection: Collection
    id: Identifier


class ChapterRef(ResourceRef):
    collection: Literal['chapters']


class VolumeRef(ResourceRef):
    collection: Literal['volumes']


class ResourceRule(Input):
    selector: RuleSelector
    required: StrictBool = False
    delivery: Literal['reference', 'excerpt'] = 'reference'
    count: Annotated[int, Field(strict=True, ge=1, le=50)] | None = None
    kind: Category | None = None
    collection: Collection | None = None

    @model_validator(mode='after')
    def validate_options(self) -> Self:
        if self.count is not None and self.selector != 'previous_chapters':
            raise ValueError('仅此前章节规则支持 count。')
        if self.kind is not None and (self.selector != 'worldbuilding' or not self.kind):
            raise ValueError('仅世界观资源规则支持非空的 kind。')
        if self.collection is not None and self.selector != 'task_references':
            raise ValueError('仅任务引用规则支持 collection。')
        return self


class RoleDraft(Input):
    name: Name
    description: Annotated[str, StringConstraints(strict=True, max_length=4_000), AfterValidator(_text)] = ''
    icon: Annotated[str, StringConstraints(strict=True, max_length=64), AfterValidator(_text)] = ''
    color: Annotated[str, StringConstraints(strict=True, max_length=32), AfterValidator(_text)] = ''
    category: Category = ''
    tags: list[Tag] = Field(default_factory=list, max_length=32)
    enabled: StrictBool = True
    schemaVersion: SchemaVersion = 1
    instructions: Annotated[str, StringConstraints(strict=True, max_length=64_000), AfterValidator(_text)] = ''
    provider: Provider | None = None
    config: Values = Field(default_factory=dict)
    skills: Skills = Field(default_factory=list)
    resourceRules: list[ResourceRule] = Field(default_factory=list, max_length=32)
    timeout: Timeout | None = None
    format: Format | None = None

    @model_validator(mode='after')
    def unique(self) -> Self:
        self.tags = list(dict.fromkeys(self.tags))
        self.skills = list(dict.fromkeys(self.skills))
        return self


class Role(RoleDraft):
    schemaVersion: SchemaVersion
    id: Identifier
    createdAt: datetime
    updatedAt: datetime


# Task-specific resource references are never stored in RoleDraft.
ResourceRefs = Annotated[list[ResourceRef], Field(max_length=64)]


class RoleOverrides(Input):
    provider: Provider | None = None
    config: Values = Field(default_factory=dict)
    addSkills: Skills = Field(default_factory=list)
    removeSkills: Skills = Field(default_factory=list)
    timeout: Timeout | None = None
    format: Format | None = None
    resourceRefs: ResourceRefs = Field(default_factory=list)
    chapter: ChapterRef | None = None
    volume: VolumeRef | None = None

    _reject_null = reject_null('provider', 'chapter', 'volume')


class Preview(Input):
    roleId: Identifier | None = None
    roleDraft: RoleDraft | None = None
    roleOverrides: RoleOverrides | None = None
    roleTest: StrictBool = False


class NamedCopy(Input):
    name: Name | None = None


class RoleImport(Input):
    role: Role
    conflict: Literal['new', 'replace'] | None = None
    preview: StrictBool = False


class SkillEdit(Input):
    content: Annotated[str, StringConstraints(strict=True, max_length=24_000), AfterValidator(_text)]
    version: Annotated[str, StringConstraints(strict=True, pattern=r'^[0-9a-f]{64}$')]
