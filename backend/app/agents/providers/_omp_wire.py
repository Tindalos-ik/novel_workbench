"""OMP 19.4 JSONL RPC. Only the provider sees raw wire objects."""

import asyncio
import base64
import binascii
import json
from collections.abc import Awaitable, Callable
from contextlib import suppress

from .. import DriverError
from ..process import ChildProcess, ProcessError

PHYSICAL = 1024 * 1024
LOGICAL = 64 * 1024 * 1024
CHUNK = 256 * 1024


class OmpError(DriverError):
    """User-facing OMP error. Never format native payloads into the message."""

    def __init__(self, message: str, *, code='omp_error'):
        super().__init__(code)
        self.args = (message,)


def _bad_constant(_):
    raise ValueError


def decode(raw: bytes | bytearray) -> dict:
    try:
        obj = json.loads(raw.decode('utf-8'), parse_constant=_bad_constant)
    except (ValueError, RecursionError):
        raise OmpError('OMP 返回了无效 JSON 帧。') from None
    if not isinstance(obj, dict) or not isinstance(obj.get('type'), str):
        raise OmpError('OMP 帧缺少类型。')
    return obj


class FrameDecoder:
    def __init__(self):
        self.negotiated = False
        self._key = None
        self._next = 0
        self._data = bytearray()

    def feed(self, line: bytes) -> dict | None:
        obj = decode(line)
        if obj['type'] != 'rpc_chunk':
            if self._key is not None:
                raise OmpError('OMP 大帧被其他帧打断。')
            return obj
        ident, index, count, size = (obj.get(k) for k in ('chunkId', 'index', 'count', 'byteLength'))
        if (not self.negotiated or not isinstance(ident, str) or not 0 < len(ident) <= 128
                or not all(type(n) is int for n in (index, count, size))
                or not PHYSICAL <= size <= LOGICAL or count != (size + CHUNK - 1) // CHUNK
                or not 0 <= index < count or index != self._next):
            raise OmpError('OMP 大帧元数据无效。')
        key = (ident, count, size)
        if self._key is not None and key != self._key:
            raise OmpError('OMP 大帧分片不属于同一帧。')
        data = obj.get('data')
        expected = min(CHUNK, size - index * CHUNK)
        if not isinstance(data, str) or len(data) != ((expected + 2) // 3) * 4:
            raise OmpError('OMP 大帧分片大小无效。')
        try:
            part = base64.b64decode(data, validate=True)
        except (ValueError, binascii.Error):
            raise OmpError('OMP 大帧分片编码无效。') from None
        if len(part) != expected or (expected % 3 and base64.b64encode(part).decode('ascii') != data):
            raise OmpError('OMP 大帧分片大小或编码无效。')
        self._data.extend(part)
        if index + 1 < count:
            self._key = key
            self._next += 1
            return None
        logical, self._data = self._data, bytearray()
        self._key, self._next = None, 0
        result = decode(logical)
        if result['type'] in {'rpc_chunk', 'ready'}:
            raise OmpError('OMP 大帧携带了无效的传输控制消息。')
        return result

    def eof(self):
        if self._key is not None:
            raise OmpError('OMP 在大帧传完之前退出。')


def command_error(command: str, frame: dict) -> OmpError:
    error = frame.get('error')
    if command == 'set_model' and isinstance(error, str) and error.startswith('Model not found:'):
        return OmpError('OMP 模型不在当前可用目录中。')
    if command == 'compact' and error in ('Nothing to compact (session too small)', 'Already compacted'):
        return OmpError('OMP 当前没有可压缩的历史。')
    if frame.get('code') == 'session_busy':
        return OmpError('OMP 会话忙，请等当前任务结束。')
    if frame.get('code') == 'entry_not_found' or command == 'fork' and error == 'Entry not found':
        return OmpError('OMP 未找到该历史条目。')
    return OmpError(f'OMP 未完成 {command} 操作。')


class Rpc:
    def __init__(
        self, process: ChildProcess, event: Callable[[dict], Awaitable[None]],
        disconnected: Callable[[OmpError], Awaitable[None]],
    ):
        self.process, self.event, self.disconnected = process, event, disconnected
        self._decoder = FrameDecoder()
        self._ready = asyncio.get_running_loop().create_future()
        self._requests: dict[str, tuple[str, asyncio.Future]] = {}
        self._seq = 0
        self._max_input = PHYSICAL
        self.error: OmpError | None = None
        self._closing = False
        self._reader = asyncio.create_task(self._read())

    def next_id(self) -> str:
        self._seq += 1
        return f'wb-{self._seq}'

    async def handshake(self):
        ready = await self._wait(self._ready, 20, '握手')
        physical, logical = ready.get('maxFrameBytes'), ready.get('maxReassembledFrameBytes')
        supported = ready.get('supportedProtocolVersions')
        if (ready.get('protocolVersion') != 1 or not isinstance(supported, list) or 2 not in supported
                or type(physical) is not int or physical != PHYSICAL or logical != LOGICAL):
            raise OmpError('此 OMP 未声明受支持的 JSONL RPC v2 传输规格。')
        answer = await self.request('negotiate_protocol', protocolVersion=2)
        if not isinstance(answer, dict) or answer.get('protocolVersion') != 2:
            raise OmpError('OMP 未接受 JSONL RPC v2。')
        self._max_input = physical

    async def _wait(self, future: asyncio.Future, timeout: float, operation: str):
        try:
            result = await asyncio.wait_for(asyncio.shield(future), timeout)
        except TimeoutError:
            error = OmpError(f'OMP {operation}超时，未自动重发。', code='timeout')
            await self._stop_failed(error)
            raise error from None
        if isinstance(result, OmpError):
            raise result
        return result

    async def request(self, command: str, *, rid: str | None = None, timeout: float = 20, **fields):
        rid = rid or self.next_id()
        future = asyncio.get_running_loop().create_future()
        self._requests[rid] = (command, future)
        try:
            await self.send(dict(type=command, id=rid, **fields))
            frame = await self._wait(future, timeout, command)
        finally:
            self._requests.pop(rid, None)
        if frame['success'] is not True:
            raise command_error(command, frame)
        return frame.get('data')

    async def send(self, frame: dict):
        if self.error or self._closing:
            raise self.error or OmpError('OMP 会话已关闭。')
        try:
            raw = json.dumps(frame, ensure_ascii=False, allow_nan=False, separators=(',', ':')).encode('utf-8')
        except (ValueError, TypeError, RecursionError):
            raise OmpError('OMP 请求包含无效字符或参数。') from None
        if len(raw) + 1 > self._max_input:
            raise OmpError('OMP 请求超过单行上限；请减少文本或图片。')
        try:
            await self.process.send_line(raw)
        except ProcessError:
            error = OmpError('与 OMP 的输入通道已失效。')
            await self._stop_failed(error)
            raise error from None

    def fail(self, error: OmpError):
        if self.error is None:
            self.error = error
        for future in (self._ready, *(f for _, f in self._requests.values())):
            if not future.done():
                future.set_result(self.error)

    async def _stop_failed(self, error):
        self.fail(error)
        with suppress(ProcessError):
            await self.process.close(grace=0)

    async def _read(self):
        error = None
        try:
            while (line := await self.process.read_line()) is not None:
                if not line:
                    continue
                frame = self._decoder.feed(line)
                if frame is None:
                    continue
                kind = frame['type']
                if not self._ready.done():
                    if kind == 'notice' and frame.get('source') == 'session-model-restore':
                        raise OmpError('OMP 无法恢复原会话的模型；未切换或新建会话。')
                    if kind != 'ready':
                        raise OmpError('OMP 在握手前发出了意外帧。')
                    self._ready.set_result(frame)
                elif kind == 'ready':
                    raise OmpError('OMP 重复握手。')
                elif kind == 'response':
                    self._response(frame)
                else:
                    await self.event(frame)
            self._decoder.eof()
            if not self._closing:
                error = OmpError('OMP 已退出；模型不可用、启动失败或连接中断。')
        except OmpError as exc:
            error = exc
        except ProcessError:
            error = OmpError('OMP 输出通道断开、行不完整或超长。')
        except Exception:
            error = OmpError('处理 OMP 事件失败。')
        finally:
            self._decoder = FrameDecoder()
            error = self.error or error or OmpError('OMP 会话已关闭。')
            self.fail(error)
            if not self._closing:
                with suppress(ProcessError):
                    await self.process.close(grace=0)
            with suppress(Exception):
                await self.disconnected(error)

    def _response(self, frame: dict):
        rid = frame.get('id')
        pending = self._requests.get(rid) if isinstance(rid, str) else None
        if pending is None:
            if frame.get('command') == 'parse':
                raise OmpError('OMP 未能解析请求。')
            return
        command, future = pending
        if future.done():
            return
        if frame.get('command') != command or type(frame.get('success')) is not bool:
            raise OmpError('OMP 响应与原请求不匹配。')
        if command == 'negotiate_protocol' and frame['success']:
            self._decoder.negotiated = True
        future.set_result(frame)

    async def close(self):
        failed_before_close = self.error is not None
        if not self._closing:
            self._closing = True
            self.fail(OmpError('OMP 会话已关闭。'))
        try:
            code = await self.process.close()
            if code != 0 and not failed_before_close:
                raise OmpError('OMP 关闭时非正常退出；会话可能未完整保存。')
        except ProcessError:
            raise OmpError('OMP 子进程未能正常收尾。') from None
        finally:
            if self._reader is not asyncio.current_task() and not self._reader.done():
                self._reader.cancel()
                with suppress(asyncio.CancelledError):
                    await self._reader
