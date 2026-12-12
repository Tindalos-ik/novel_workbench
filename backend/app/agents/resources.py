import base64
import binascii
from pathlib import Path

from ..errors import WorkbenchError
from ..files import checked, read_bounded, version, write_atomic
from ..models import Collection
from ..repository import Repository
from .public import redact
from .text import TextFilter


_INSTRUCTIONS = {'omp': '.omp/AGENTS.md', 'codex': 'AGENTS.md', 'agy': 'AGENTS.md'}
_TEXT = {'text/plain', 'text/markdown'}
_IMAGES = {'image/png', 'image/jpeg', 'image/webp', 'image/gif'}
_WORKFLOW_PROMPT_PREVIEW_CHARS = 24_000
_RESOURCE_EXCERPT_CHARS = 4_000


def item(root, collection, stored, *, body=False):
    doc = stored.document
    result = dict(collection=collection.value, id=doc.id, title=doc.title, kind=doc.kind,
                  path=stored.path.relative_to(root).as_posix(), version=stored.revision)
    if body:
        result['text'] = doc.body
    return result


def lookup(root, collection, ident, *, body=False):
    stored = Repository(root).find(collection, ident)
    if stored is None:
        raise WorkbenchError(404, '未在该项目找到所选小说资料。')
    return item(root, collection, stored, body=body)


def search(root, collection, q, limit):
    repo = Repository(root)
    query = q.casefold() if q else ''
    found = []
    for group in [collection] if collection else Collection:
        for stored in repo.entries(group).values():
            if query in stored.document.title.casefold():
                found.append(item(root, group, stored))
                if len(found) == limit:
                    return found
    return found


def relative_path(root, raw):
    if not isinstance(raw, str) or not raw or len(raw) > 2048 or any(ord(c) < 32 for c in raw):
        return None
    try:
        path = Path(raw)
        rel = path.relative_to(root) if path.is_absolute() else path
        if rel.anchor or not rel.parts or any(part == '..' or ':' in part for part in rel.parts):
            return None
        return rel
    except ValueError:
        return None


def jump(root, raw, line=None):
    rel = relative_path(root, raw)
    if rel is None or not 2 <= len(rel.parts) <= 3:
        return None
    try:
        if rel.parts[0] == 'chapters' and rel.name == 'volume.json':
            group, ident = Collection.VOLUMES, rel.parts[1]
        else:
            group, ident = Collection(rel.parts[0]), rel.stem
        if len(ident) != 32 or any(c not in '0123456789abcdef' for c in ident):
            return None
        ref = lookup(root, group, ident)
        if Path(ref['path']) != rel:
            return None
        result = {k: ref[k] for k in ('collection', 'id', 'path')}
        if type(line) is int and line > 0:
            result['line'] = line
        return result
    except (ValueError, OSError, WorkbenchError):
        return None


def _valid_image(media, data):
    if media == 'image/png':
        return data.startswith(b'\x89PNG\r\n\x1a\n') and len(data) >= 24 and data[12:16] == b'IHDR'
    if media == 'image/jpeg':
        return data.startswith(b'\xff\xd8\xff')
    if media == 'image/gif':
        return data[:6] in (b'GIF87a', b'GIF89a') and len(data) >= 10
    return data.startswith(b'RIFF') and data[8:12] == b'WEBP'


def prepare(root, text, refs, uploads, images, *, workflow, excerpts=()):
    blocks, metadata, image_list, ref_list = [], [], [], []
    total = 0
    seen = set()
    for index, key in enumerate(refs):
        collection, ident = key
        if key in seen:
            if workflow:
                raise WorkbenchError(422, f'references[{index}] = {collection.value}/{ident}：同一条小说资料不能重复引用。')
            raise WorkbenchError(422, '同一条小说资料不能重复引用。')
        seen.add(key)
        try:
            record = lookup(root, collection, ident, body=True)
        except WorkbenchError as exc:
            if not workflow:
                raise
            raise WorkbenchError(exc.status, f'references[{index}] = {collection.value}/{ident}：{exc.detail}') from None
        body = record.pop('text')
        label = '用户选取的小说资料'
        if key in excerpts:
            label = '用户选取的小说资料摘录'
            record['delivery'] = 'excerpt'
            if len(body) > _RESOURCE_EXCERPT_CHARS:
                body = body[:_RESOURCE_EXCERPT_CHARS] + '\n[资料正文已截断]'
        if not workflow:
            size = len(body.encode('utf-8'))
            total += size
            if size > 128 * 1024 or total > 256 * 1024:
                raise WorkbenchError(413, '引用正文过长，请减少引用或发送摘录。')
        blocks.append(f'{label}：{record["title"]} ({record["path"]})\n{body}')
        ref_list.append({k: redact(v) for k, v in record.items()})
    total = 0
    for upload in uploads:
        name, media, encoded = upload.name, upload.mimeType, upload.data
        if name in ('.', '..') or any(c in name for c in ('/', '\\', ':', '\x00', '\r', '\n')):
            raise WorkbenchError(422, '附件只接受文件名，不接受路径。')
        try:
            data = base64.b64decode(encoded, validate=True)
        except (binascii.Error, ValueError):
            raise WorkbenchError(422, '附件必须是有效 Base64。') from None
        total += len(data)
        if not data:
            raise WorkbenchError(422, '附件不能为空。')
        if len(data) > 2 * 1024**2 or total > 4 * 1024**2:
            raise WorkbenchError(413, '附件超出允许大小。')
        if media in _TEXT:
            try:
                content = data.decode('utf-8')
                if '\x00' in content:
                    raise ValueError
            except (UnicodeError, ValueError):
                raise WorkbenchError(422, '文本附件必须为 UTF-8 文本。') from None
            blocks.append(f'用户附加的文本：{name}\n{content}')
        elif media in _IMAGES:
            if not images:
                raise WorkbenchError(409, '该 Agent 不支持图片附件。')
            if not _valid_image(media, data):
                raise WorkbenchError(422, '附件内容与声明的图像格式不符。')
            image_list.append(dict(type='image', name=name, mimeType=media, data=encoded))
        else:
            raise WorkbenchError(422, '不支持该附件类型。')
        metadata.append(dict(name=redact(name, 200), mimeType=media, size=len(data)))
    if not text.strip() and not blocks and not image_list:
        raise WorkbenchError(422, '请输入消息或选择要提交的资料。')
    # Only the history projection is bounded. Leave any partial credential at the preview boundary unpublished.
    if workflow and len(text) > _WORKFLOW_PROMPT_PREVIEW_CHARS:
        preview = TextFilter().feed(text[:_WORKFLOW_PROMPT_PREVIEW_CHARS]) + '\n\n[提示词预览已截断]'
    else:
        preview = redact(text)
    prompt = '\n\n'.join([text, *blocks]) if blocks else text
    return prompt, image_list, dict(text=preview, resourceRefs=ref_list, attachments=metadata)


def instructions(root, provider, *, update=None):
    if provider not in _INSTRUCTIONS:
        raise WorkbenchError(404, '未知 Agent Provider。')
    rel = _INSTRUCTIONS[provider]
    path = root / rel
    parent_exists = path.parent == root or checked(path.parent, directory=True, missing=True)
    present = parent_exists and checked(path, directory=False, missing=True)
    if present:
        data = read_bounded(path, 24000, too_large='项目指令文件超过 24,000 字节。')
        try:
            text = data.decode('utf-8')
        except UnicodeError:
            raise WorkbenchError(409, '项目指令文件不是 UTF-8 文本。') from None
        revision = version(data)
    else:
        text, revision = '', None
    if update is not None:
        if update.version != revision:
            raise WorkbenchError(409, '项目指令已有变化，请重新读取。')
        data = update.text.encode('utf-8')
        if len(data) > 24000 or '\x00' in update.text:
            raise WorkbenchError(422, '项目指令应是 24,000 字节内的 UTF-8 文本。')
        if not parent_exists:
            path.parent.mkdir(exist_ok=True)
            checked(path.parent, directory=True)
        write_atomic(path, data, expected=revision)
        text, revision = update.text, version(data)
    return dict(path=rel, text=text, version=revision)
