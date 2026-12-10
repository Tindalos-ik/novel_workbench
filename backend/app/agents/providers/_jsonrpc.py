"""Bounded bidirectional stdio for JSON-RPC 2.0 and Codex's versionless dialect."""

import asyncio
import json
from contextlib import suppress

from .. import DriverError
from ..process import ChildProcess, ProcessError

LINE_LIMIT = 8 * 1024 * 1024  # accommodates the public 4 MiB combined base64 attachment budget


def obj(value):
    return value if isinstance(value, dict) else {}


def items(value):
    return value if isinstance(value, list) else []


def ident(value):
    return (type(value) is int and abs(value) <= 2**53 - 1
            or isinstance(value, str) and 0 < len(value) <= 200)


class NativeError(DriverError):
    def __init__(self, code='native_error'):
        super().__init__(code)


class Rejected(NativeError):
    def __init__(self, number, code):
        super().__init__(code)
        self.number = number


def failure(raw):
    """Classify the native error in memory. No message, data or URL escapes."""
    error = obj(raw)
    text = error.get('message')
    text = text.lower() if isinstance(text, str) else ''
    info = error.get('codexErrorInfo')
    structured = obj(info)
    statuses = [error.get('httpStatusCode'), *(obj(val).get('httpStatusCode') for val in structured.values())]
    if any(word in text for word in ('#3501', 'valid license', 'eligibility check failed')):
        code = 'license'
    elif 401 in statuses or error.get('code') == -32000 or any(word in text for word in ('missing bearer', 'unsupported authentication', 'authentication required', 'not authenticated')):
        code = 'auth_required'
    elif info == 'usageLimitExceeded' or 429 in statuses or any(word in text for word in ('usage limit', 'rate limit', 'quota exceeded')):
        code = 'quota'
    elif 403 in statuses:
        code = 'license'
    elif error.get('code') == -32601:
        code = 'unsupported'
    else:
        code = 'native_error'
    return Rejected(error.get('code') if type(error.get('code')) is int else None, code)


def _reject_constant(_):
    raise ValueError


class JsonRpc:
    def __init__(self, child, *, versioned, dispatch, disconnected):
        self.child = child
        self._prefix = {'jsonrpc': '2.0'} if versioned else {}
        self._dispatch, self._disconnected = dispatch, disconnected
        self._pending: dict[int, asyncio.Future] = {}
        self._serial = 0
        self.error = None
        self._closing = False
        self._reaper = None
        self._reader = asyncio.create_task(self._read())

    async def _send(self, frame):
        if self.error is not None or self._closing:
            raise self.error or NativeError('process_exit')
        try:
            raw = json.dumps(self._prefix | frame, allow_nan=False, separators=(',', ':')).encode('ascii')
        except (ValueError, TypeError, RecursionError):
            raise NativeError('invalid_input') from None
        if len(raw) + 1 > self.child.max_line_bytes:
            raise NativeError('attachment_too_large')
        try:
            await self.child.send_line(raw)
        except ProcessError:
            self.break_connection(NativeError('process_exit'))
            raise self.error from None

    async def call(self, method, params=None, *, timeout=15, on_result=None, optional_read=False):
        self._serial += 1
        rid = self._serial
        future = asyncio.get_running_loop().create_future()
        self._pending[rid] = (future, on_result)
        try:
            await self._send({'id': rid, 'method': method, 'params': params or {}})
            async with asyncio.timeout(timeout):
                value = await asyncio.shield(future)
            if isinstance(value, NativeError):
                raise value
            return value
        except TimeoutError:
            error = NativeError('timeout')
            if not optional_read:
                self.break_connection(error)
            raise error from None
        except asyncio.CancelledError:
            # Requests may have mutated the remote state before cancellation.
            # Do not reuse an indeterminate connection or reissue the call.
            if not optional_read:
                self.break_connection(NativeError('cancelled'))
            raise
        finally:
            self._pending.pop(rid, None)

    async def notify(self, method, params=None):
        await self._send({'method': method, 'params': params or {}})

    async def reply(self, rid, result):
        await self._send({'id': rid, 'result': result})

    async def reject(self, rid):
        await self._send({'id': rid, 'error': {'code': -32601, 'message': 'Not supported by this client'}})

    def _fail(self, error):
        if self.error is None:
            self.error = error
        for future, _ in self._pending.values():
            if not future.done():
                future.set_result(self.error)

    def break_connection(self, error):
        self._fail(error)
        if self._reaper is None:
            self._reaper = asyncio.create_task(self._terminate())

    async def _terminate(self):
        with suppress(ProcessError):
            await self.child.close(grace=0)

    async def _read(self):
        error = NativeError('process_exit')
        try:
            while (raw := await self.child.read_line()) is not None:
                try:
                    frame = json.loads(raw.decode('utf-8'), parse_constant=_reject_constant)
                except (ValueError, RecursionError):
                    raise NativeError('bad_frame') from None
                if not isinstance(frame, dict) or frame.get('jsonrpc') != self._prefix.get('jsonrpc'):
                    raise NativeError('bad_frame')
                method = frame.get('method')
                rid = frame.get('id')
                if isinstance(method, str):
                    if 'id' in frame and not ident(rid):
                        raise NativeError('bad_frame')
                    await self._dispatch(method, obj(frame.get('params')), rid)
                    continue
                if (type(rid) not in (int, str) or ('result' in frame) == ('error' in frame)):
                    raise NativeError('bad_frame')
                # bool equals int in Python, but it isn't a JSON-RPC request ID.
                pending = self._pending.get(rid) if type(rid) is int else None
                if pending:
                    future, on_result = pending
                    if not future.done():
                        value = failure(frame['error']) if 'error' in frame else frame['result']
                        if on_result is not None and not isinstance(value, NativeError):
                            on_result(value)
                        future.set_result(value)
        except ProcessError:
            error = NativeError('bad_frame')
        except NativeError as exc:
            error = exc
        except Exception:
            error = NativeError('bad_frame')
        finally:
            self._fail(error)
            if not self._closing:
                with suppress(Exception):
                    await self._disconnected(self.error)
                await self._terminate()

    async def close(self):
        self._closing = True
        failed = self.error is not None
        self._fail(NativeError('process_exit'))
        try:
            code = await self.child.close()
            if code != 0 and not failed:
                raise NativeError('process_exit')
        except ProcessError:
            raise NativeError('process_exit') from None
        finally:
            if not self._reader.done() and self._reader is not asyncio.current_task():
                self._reader.cancel()
                with suppress(asyncio.CancelledError):
                    await self._reader


async def launch(executable, argv, *, cwd):
    try:
        return await ChildProcess.start(executable, argv, cwd=cwd, max_line_bytes=LINE_LIMIT)
    except ProcessError:
        raise NativeError('launch_failed') from None
