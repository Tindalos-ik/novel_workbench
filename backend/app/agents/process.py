"""Bounded stdio for a trusted executable; no shell or protocol assumptions."""

import asyncio
import os
import signal
import subprocess
from collections.abc import Mapping, Sequence
from contextlib import suppress
from pathlib import Path


class ProcessError(RuntimeError):
    """Safe to report; never includes argv, environment or pipe contents."""


class ChildProcess:
    """One reader; concurrent writes serialize. Line limits include the newline.

    read_line returns bytes without the trailing LF (or CRLF), or None at EOF.
    Close sends EOF, drains the pipes, then reaps the owned tree even when the
    leader already exited. Don't start new reads or writes while closing.
    """

    def __init__(self, process: asyncio.subprocess.Process, limit: int, job):
        self._process = process
        self._job = job
        self.max_line_bytes = limit
        self._read_lock = asyncio.Lock()
        self._write_lock = asyncio.Lock()
        self._stderr = asyncio.create_task(self._discard(process.stderr))
        self._closing: asyncio.Task | None = None

    @classmethod
    async def start(
        cls, executable: Path, argv: Sequence[str], *, cwd: Path,
        env: Mapping[str, str] | None = None, max_line_bytes: int = 1024 * 1024,
        launch_timeout: float = 15,
    ) -> 'ChildProcess':
        executable = Path(executable)
        if not executable.is_absolute() or not Path(cwd).is_absolute() or max_line_bytes < 2:
            raise ProcessError('An absolute executable and working directory are required.')
        if os.name == 'nt' and executable.suffix.lower() != '.exe':
            raise ProcessError('Windows requires a native .exe, not a shell wrapper.')

        async def spawn():
            job = None
            child = None
            try:
                if os.name == 'nt':
                    job = _WindowsJob()
                    # Assign to our job before user code can spawn any descendants.
                    options = {'creationflags': subprocess.CREATE_NO_WINDOW | 0x00000004}  # CREATE_SUSPENDED
                else:
                    options = {'start_new_session': True}
                process = await asyncio.create_subprocess_exec(
                    str(executable), *argv, cwd=cwd, env=env,
                    stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
                    stderr=asyncio.subprocess.PIPE, limit=max_line_bytes, **options,
                )
                child = cls(process, max_line_bytes, job)
                if job:
                    job.attach_and_resume(process.pid)
                return child
            except (OSError, ValueError, NotImplementedError):
                if child:
                    # An assignment failure can leave the suspended leader outside the job.
                    with suppress(ProcessLookupError):
                        process.kill()
                    await child.close(grace=0)
                elif job:
                    job.close()
                raise ProcessError('Could not start an isolated CLI process.') from None

        launch = asyncio.create_task(spawn())
        try:
            return await asyncio.wait_for(asyncio.shield(launch), launch_timeout)
        except (TimeoutError, asyncio.CancelledError) as error:
            # The OS spawn can complete after cancellation. Keep ownership of its result.
            def reap(task):
                if not task.cancelled() and task.exception() is None:
                    asyncio.create_task(task.result().close(grace=0))

            launch.add_done_callback(reap)
            if isinstance(error, TimeoutError):
                raise ProcessError('CLI process launch timed out.') from None
            raise

    @property
    def returncode(self) -> int | None:
        return self._process.returncode

    async def read_line(self) -> bytes | None:
        async with self._read_lock:
            try:
                line = await self._process.stdout.readuntil(b'\n')
            except asyncio.IncompleteReadError as error:
                if error.partial:
                    raise ProcessError('CLI ended in the middle of a line.') from None
                return None
            except asyncio.LimitOverrunError:
                raise ProcessError('CLI output exceeded the line limit.') from None
            except OSError:
                raise ProcessError('Could not read CLI output.') from None
            if len(line) > self.max_line_bytes:
                raise ProcessError('CLI output exceeded the line limit.')
            return line[:-2] if line.endswith(b'\r\n') else line[:-1]

    async def send_line(self, payload: bytes, *, timeout: float = 10) -> None:
        if b'\n' in payload or b'\r' in payload or len(payload) + 1 > self.max_line_bytes:
            raise ProcessError('Invalid or oversized CLI input line.')
        try:
            async with asyncio.timeout(timeout):
                async with self._write_lock:
                    if self._closing is not None:
                        raise ProcessError('CLI is closing.')
                    writer = self._process.stdin
                    writer.write(payload + b'\n')
                    await writer.drain()
        except TimeoutError:
            raise ProcessError('CLI input timed out.') from None
        except (OSError, RuntimeError) as error:
            if isinstance(error, ProcessError):
                raise
            raise ProcessError('Could not write CLI input.') from None

    @staticmethod
    async def _discard(reader: asyncio.StreamReader) -> None:
        # Do not retain, format or log stderr, including on startup failure.
        with suppress(OSError):
            while await reader.read(65536):
                pass

    async def close(self, *, grace: float = 3) -> int:
        if self._closing is None:
            self._closing = asyncio.create_task(self._close(grace))
        return await asyncio.shield(self._closing)

    async def _close(self, grace: float) -> int:
        process = self._process
        process.stdin.close()

        async def drain_stdout():
            async with self._read_lock:
                await self._discard(process.stdout)

        stdout = asyncio.create_task(drain_stdout())
        reaped = asyncio.create_task(process.wait())
        streams = asyncio.gather(reaped, stdout, self._stderr)
        try:
            await asyncio.wait({streams}, timeout=grace)
        finally:
            if self._job:
                self._job.close()  # KILL_ON_JOB_CLOSE includes descendants of an exited leader.
            else:
                with suppress(ProcessLookupError):
                    os.killpg(process.pid, signal.SIGKILL)
        try:
            await asyncio.wait_for(asyncio.shield(streams), 5)
        except TimeoutError:
            streams.cancel()
            with suppress(asyncio.CancelledError):
                await streams
            # A program that escapes a POSIX process group can retain inherited
            # fds. Release this process's pipes; never wait on someone else's tree.
            process._transport.close()
            raise ProcessError('CLI process or pipe did not close after termination.') from None
        return process.returncode


if os.name == 'nt':
    import ctypes as ct
    from ctypes import wintypes as wt

    class _JobLimits(ct.Structure):
        _fields_ = [
            ('PerProcessUserTimeLimit', ct.c_int64), ('PerJobUserTimeLimit', ct.c_int64),
            ('LimitFlags', wt.DWORD), ('MinimumWorkingSetSize', ct.c_size_t),
            ('MaximumWorkingSetSize', ct.c_size_t), ('ActiveProcessLimit', wt.DWORD),
            ('Affinity', ct.c_size_t), ('PriorityClass', wt.DWORD), ('SchedulingClass', wt.DWORD),
        ]

    class _JobInfo(ct.Structure):
        _fields_ = [
            ('BasicLimitInformation', _JobLimits), ('IoInfo', ct.c_uint64 * 6),
            ('ProcessMemoryLimit', ct.c_size_t), ('JobMemoryLimit', ct.c_size_t),
            ('PeakProcessMemoryUsed', ct.c_size_t), ('PeakJobMemoryUsed', ct.c_size_t),
        ]

    class _ThreadEntry(ct.Structure):
        _fields_ = [(name, wt.DWORD) for name in (
            'size', 'usage', 'thread_id', 'process_id', 'base_priority', 'delta_priority', 'flags',
        )]

    _kernel = ct.WinDLL('kernel32', use_last_error=True)

    def _api(name, result, *parameters):
        func = getattr(_kernel, name)
        func.restype, func.argtypes = result, parameters
        return func

    _new_job = _api('CreateJobObjectW', wt.HANDLE, ct.c_void_p, wt.LPCWSTR)
    _set_job = _api('SetInformationJobObject', wt.BOOL, wt.HANDLE, ct.c_int, ct.c_void_p, wt.DWORD)
    _open_process = _api('OpenProcess', wt.HANDLE, wt.DWORD, wt.BOOL, wt.DWORD)
    _assign_job = _api('AssignProcessToJobObject', wt.BOOL, wt.HANDLE, wt.HANDLE)
    _snapshot = _api('CreateToolhelp32Snapshot', wt.HANDLE, wt.DWORD, wt.DWORD)
    _thread_first = _api('Thread32First', wt.BOOL, wt.HANDLE, ct.POINTER(_ThreadEntry))
    _thread_next = _api('Thread32Next', wt.BOOL, wt.HANDLE, ct.POINTER(_ThreadEntry))
    _open_thread = _api('OpenThread', wt.HANDLE, wt.DWORD, wt.BOOL, wt.DWORD)
    _resume_thread = _api('ResumeThread', wt.DWORD, wt.HANDLE)
    _close_handle = _api('CloseHandle', wt.BOOL, wt.HANDLE)

    class _WindowsJob:
        def __init__(self):
            self.handle = _new_job(None, None)
            if not self.handle:
                raise ct.WinError(ct.get_last_error())
            info = _JobInfo()
            info.BasicLimitInformation.LimitFlags = 0x2000  # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
            if not _set_job(self.handle, 9, ct.byref(info), ct.sizeof(info)):  # ExtendedLimitInformation
                error = ct.WinError(ct.get_last_error())
                self.close()
                raise error

        def attach_and_resume(self, pid):
            process = _open_process(0x101, False, pid)  # PROCESS_SET_QUOTA | PROCESS_TERMINATE
            if not process:
                raise ct.WinError(ct.get_last_error())
            try:
                if not _assign_job(self.handle, process):
                    raise ct.WinError(ct.get_last_error())
            finally:
                _close_handle(process)
            # subprocess.Popen closes the primary thread handle. The process has
            # not run; recover its only thread using the documented Toolhelp API.
            snap = _snapshot(4, 0)  # TH32CS_SNAPTHREAD
            if snap == ct.c_void_p(-1).value:
                raise ct.WinError(ct.get_last_error())
            entry = _ThreadEntry(size=ct.sizeof(_ThreadEntry))
            try:
                present = _thread_first(snap, ct.byref(entry))
                while present:
                    if entry.process_id == pid:
                        thread = _open_thread(2, False, entry.thread_id)  # THREAD_SUSPEND_RESUME
                        if not thread:
                            raise ct.WinError(ct.get_last_error())
                        try:
                            if _resume_thread(thread) != 1:
                                raise OSError('Could not resume the initial CLI thread.')
                            return
                        finally:
                            _close_handle(thread)
                    entry.size = ct.sizeof(entry)
                    present = _thread_next(snap, ct.byref(entry))
                raise OSError('Could not find the initial CLI thread.')
            finally:
                _close_handle(snap)

        def close(self):
            if self.handle:
                _close_handle(self.handle)
                self.handle = None
