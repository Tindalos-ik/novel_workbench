import re
from pathlib import Path
from threading import Lock

from ..errors import WorkbenchError, conflict, invalid
from ..files import read_bounded, version, write_atomic
from ..workflows.skills import _entries, _MAX_SKILL_BYTES, _skill_file, _valid_id, read_skill, require_skill

_TOO_LARGE = '所选工作台 SKILL.md 超过 24,000 字节。'
_ENCODING = '所选工作台 SKILL.md 必须是 UTF-8 文本。'
_DISABLED = re.compile(r'enabled:\s*false(?:\s+#.*)?', re.IGNORECASE)
_EDIT_LOCK = Lock()


def enabled(body: str) -> bool:
    lines = body.splitlines()
    if not lines or lines[0].rstrip() != '---':
        return True
    try:
        end = lines.index('---', 1)
    except ValueError:
        return True
    return not any(_DISABLED.fullmatch(line.rstrip()) for line in lines[1:end])


def _read(path: Path) -> tuple[bytes, str]:
    raw = read_bounded(path, _MAX_SKILL_BYTES, too_large=_TOO_LARGE)
    try:
        content = raw.decode('utf-8-sig')
    except UnicodeDecodeError:
        raise invalid(_ENCODING) from None
    if '\x00' in content:
        raise invalid(_ENCODING)
    return raw, content


def _detail(skill_id: str, raw: bytes, content: str) -> dict:
    return dict(id=skill_id, name=skill_id, version=version(raw), content=content, enabled=enabled(content))


def inventory(root: Path) -> list[dict]:
    items = []
    for entry in _entries(root):
        if not _valid_id(entry.name) or (path := _skill_file(entry)) is None:
            continue
        try:
            _, content = _read(path)
            items.append(dict(id=entry.name, name=entry.name, enabled=enabled(content), readable=True))
        except (OSError, WorkbenchError):
            items.append(dict(id=entry.name, name=entry.name, enabled=False, readable=False))
    return sorted(items, key=lambda item: item['id'])


def detail(root: Path, skill_id: str) -> dict:
    raw, content = _read(require_skill(root, skill_id))
    return _detail(skill_id, raw, content)


def update(root: Path, skill_id: str, content: str, expected: str) -> dict:
    raw = content.encode('utf-8')
    if len(raw) > _MAX_SKILL_BYTES:
        raise WorkbenchError(413, _TOO_LARGE)
    with _EDIT_LOCK:
        path = require_skill(root, skill_id)
        previous, _ = _read(path)
        if version(previous) != expected:
            raise conflict()
        write_atomic(path, raw, expected=expected)
    return _detail(skill_id, raw, content)


def resolve(root: Path, skill_ids: list[str], provider: str | None, warnings: list[str]) -> list[dict]:
    items = []
    for skill_id in skill_ids:
        item = dict(id=skill_id, delivery='none')
        try:
            _, body = read_skill(root, skill_id)
        except WorkbenchError as exc:
            # Existing safe lookup distinguishes a missing or unsafe path from unreadable content.
            try:
                require_skill(root, skill_id)
            except WorkbenchError:
                item['status'] = 'missing'
                warnings.append(f'Skill「{skill_id}」不存在或不可安全访问，未传递。')
            else:
                item['status'] = 'unreadable'
                warnings.append(f'Skill「{skill_id}」不可读取，未传递：{exc.detail}')
        else:
            item['version'] = version(body.encode('utf-8'))
            if not enabled(body):
                item['status'] = 'disabled'
                warnings.append(f'Skill「{skill_id}」已禁用，未传递。')
            elif provider is None:
                item['status'] = 'unresolved'
            elif provider != 'agy':
                item['status'] = 'incompatible'
                warnings.append(f'{provider} 没有工作台 Skill 注入接口；仅记录「{skill_id}」绑定。')
            else:
                item.update(status='available', delivery='prompt')
        items.append(item)
    if any(item['delivery'] == 'prompt' for item in items):
        warnings.append('工作台 Skill 按顺序通过用户消息传递；不代表 Provider 已加载或调用。执行前会检查正文版本。')
    return items
