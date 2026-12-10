"""Narrow shared helpers: project bindings, public approval lifecycle, and input limits."""

import asyncio
import base64
import binascii
import json
import os
import re
import stat
from contextlib import suppress
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from hashlib import sha256
from pathlib import Path
from tempfile import NamedTemporaryFile
from uuid import uuid4

from ..text import redact
from ._jsonrpc import NativeError

_MEDIA = {'image/png', 'image/jpeg', 'image/webp', 'image/gif'}
_NATIVE_ID = re.compile(r'[A-Za-z0-9][A-Za-z0-9._:-]{0,159}\Z')
_PRIVATE = {'.git', '.omp', '.codex', '.ssh', '.aws', '.agents', 'auth.json', 'credentials.json', 'secrets.yml', 'secrets.yaml'}


def native_id(value):
    if not isinstance(value, str) or not _NATIVE_ID.fullmatch(value):
        raise NativeError('invalid_session')
    return value


def roots(cwd, state_dir):
    try:
        paths = Path(cwd), Path(state_dir)
        if not all(p.is_absolute() for p in paths):
            raise NativeError('invalid_session')
        root, state = (p.resolve(strict=True) for p in paths)
        if root == state or not root.is_dir() or not state.is_dir():
            raise NativeError('invalid_session')
        return root, state
    except (OSError, ValueError, RuntimeError) as exc:
        if isinstance(exc, NativeError):
            raise
        raise NativeError('invalid_session') from None


def matching_cwd(value, root):
    try:
        return isinstance(value, str) and Path(value).is_absolute() and Path(value).resolve(strict=True) == root
    except (ValueError, OSError, RuntimeError):
        return False


def binding(provider, state, root, executable, sid, *, create=False, metadata=None):
    # Some CLIs store native history in their normal profile. The private
    # Workbench directory holds only IDs it created, tied to project and binary.
    sid = native_id(sid)
    key = sha256(sid.encode('ascii')).hexdigest()
    path = state / f'{provider}-{key}.json'
    expected = {'id': sid, 'cwd': os.path.normcase(str(root)),
                'exe': os.path.normcase(str(executable)), 'provider': provider}
    try:
        if path.exists():
            info = path.lstat()
            if (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1
                    or getattr(info, 'st_file_attributes', 0) & 0x400 or info.st_size > 4096):
                raise NativeError('invalid_session')
            with path.open('rb') as stream:
                actual = json.loads(stream.read(4097))
            if not isinstance(actual, dict) or any(actual.get(k) != v for k, v in expected.items()):
                raise NativeError('invalid_session')
            if not create or not metadata:
                return actual
        elif not create:
            raise NativeError('invalid_session')
        with NamedTemporaryFile('w', encoding='utf-8', dir=state, prefix=f'.{provider}-', delete=False) as file:
            temp = Path(file.name)
            json.dump(expected | (metadata or {}), file)
        try:
            os.replace(temp, path)
        finally:
            temp.unlink(missing_ok=True)
        return expected | (metadata or {})
    except (OSError, ValueError, RecursionError):
        raise NativeError('invalid_session') from None


def safe_path(root, state, value, *, exists=False):
    if not isinstance(value, str) or not value or '://' in value or any(ord(c) < 32 for c in value):
        return None
    try:
        path = Path(os.path.abspath(root / value))
        if not path.is_relative_to(root) or path == root or path.is_relative_to(state):
            return None
        relative = path.relative_to(root)
        if any(p.casefold() in _PRIVATE or p.casefold().startswith('.env') for p in relative.parts):
            return None
        for target in (path, *path.parents):
            if target == root:
                break
            try:
                info = target.lstat()
            except FileNotFoundError:
                if exists:
                    return None
                continue
            if (stat.S_ISLNK(info.st_mode) or getattr(info, 'st_file_attributes', 0) & 0x400
                    or stat.S_ISREG(info.st_mode) and info.st_nlink != 1):
                return None
        return relative.as_posix() if path.resolve(strict=exists) == path and (not exists or path.is_file()) else None
    except (OSError, RuntimeError, ValueError):
        return None


def image_inputs(text, attachments, enabled):
    if (not isinstance(text, str) or not isinstance(attachments, (list, tuple)) or len(attachments) > 4
            or not (text.strip() or attachments) or text.lstrip().startswith('/')):
        raise NativeError('invalid_input')
    if attachments and not enabled:
        raise NativeError('unsupported')
    total = 0
    images = []
    for item in attachments:
        if (not isinstance(item, dict) or item.keys() - {'type', 'name', 'mimeType', 'data'}
                or item.get('type') != 'image' or item.get('mimeType') not in _MEDIA
                or not isinstance(item.get('data'), str) or len(item['data']) > 2_796_208):
            raise NativeError('invalid_input')
        mime = item['mimeType']
        try:
            raw = base64.b64decode(item['data'], validate=True)
        except (ValueError, binascii.Error):
            raise NativeError('invalid_input') from None
        total += len(raw)
        if len(raw) > 2 * 1024**2 or total > 4 * 1024**2:
            raise NativeError('attachment_too_large')
        valid = (raw.startswith(b'\x89PNG\r\n\x1a\n') if mime == 'image/png' else
                 raw.startswith(b'\xff\xd8\xff') if mime == 'image/jpeg' else
                 raw.startswith((b'GIF87a', b'GIF89a')) if mime == 'image/gif' else
                 raw.startswith(b'RIFF') and raw[8:12] == b'WEBP')
        if not valid:
            raise NativeError('invalid_input')
        images.append((mime, item['data']))
    return images


def config_field(key, label, *, kind='select', options=(), default=None, apply='nextTurn', description=''):
    return {'id': key, 'label':label, 'type':kind, 'options': [{'value': key, 'label': label} for key,label in options],
            'default':default, 'apply': apply, 'description': description}


def integer(value):
    return value if type(value) is int and 0 <= value < 2**53 else None


@dataclass
class _Pending:
    rpc_id: int | str
    options: dict
    cancelled: dict
    deadline: float
    timer: asyncio.Task | None = None


class Approvals:
    def __init__(self, rpc, emit, expired):
        self.rpc, self.emit, self.expired = rpc, emit, expired
        self._pending: dict[str, _Pending] = {}

    async def offer(self, rpc_id, description, choices, cancelled, path=None):
        if not choices or len(choices) > 24 or any(row.rpc_id == rpc_id for row in self._pending.values()):
            await self.rpc.reply(rpc_id, cancelled)
            return
        duration = 90
        key = uuid4().hex
        pending = self._pending[key] = _Pending(rpc_id, {key_: value for key_, _, value in choices},
                                                 cancelled, asyncio.get_running_loop().time() + duration)
        data = {'requestId': key, 'description': redact(description, 8000),
                'options': [{'id': option, 'label': redact(label, 200)} for option, label, _ in choices],
                'timeoutMs': duration * 1000, 'expiresAt': (datetime.now(UTC) + timedelta(seconds=duration)).isoformat()}
        if path:
            data['path'] = path
        await self.emit('approval.request', data)
        if key in self._pending:
            pending.timer = asyncio.create_task(self._expire(key, duration))

    def _take(self, key):
        pending = self._pending.pop(key, None)
        if pending and pending.timer and pending.timer is not asyncio.current_task():
            pending.timer.cancel()
        return pending

    async def _finish(self, key, result, outcome):
        pending = self._take(key)
        if pending is None:
            return
        try:
            if result is not None:
                await self.rpc.reply(pending.rpc_id, result)
        finally:
            await self.emit('approval.resolved', {'requestId':key,'outcome':outcome})

    async def _expire(self, key, duration):
        if duration:
            await asyncio.sleep(duration)
        if pending := self._pending.get(key):
            self.expired()
            with suppress(NativeError):
                await self._finish(key, pending.cancelled, 'expired')

    async def approve(self, key, option):
        pending = self._pending.get(key) if isinstance(key, str) else None
        if pending is None:
            raise NativeError('approval_closed')
        if asyncio.get_running_loop().time() >= pending.deadline:
            await self._expire(key, 0)
            raise NativeError('approval_closed')
        if not isinstance(option, str) or option not in pending.options:
            raise NativeError('invalid_input')
        await self._finish(key, pending.options[option], 'selected')

    async def resolved(self, rpc_id):
        for key, pending in tuple(self._pending.items()):
            if pending.rpc_id == rpc_id:
                await self._finish(key, None, 'cancelled')
                return

    async def clear(self, *, answer=False):
        for key, pending in tuple(self._pending.items()):
            with suppress(NativeError):
                await self._finish(key, pending.cancelled if answer else None, 'cancelled')
