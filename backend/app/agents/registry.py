import asyncio
import importlib
import os
import platform
import re
from pathlib import Path

from ..errors import WorkbenchError
from .process import ChildProcess, ProcessError
from .settings import capabilities, fields
from .store import Store, now


IDS = ('omp', 'codex', 'agy')
VERSION = re.compile(rb'(?:omp[/ ]|codex-cli |codex |agy )?(\d+\.\d+\.\d+(?:[-+][A-Za-z0-9.-]{1,40})?)')


def valid_executable(path: Path) -> bool:
    if not path.is_absolute():
        return False
    if os.name == 'nt' and (path.suffix.lower() != '.exe' or path.drive.startswith('\\\\')):
        return False
    if not path.is_file():
        return False
    if os.name == 'nt':
        try:
            with path.open('rb') as stream:
                return stream.read(2) == b'MZ'
        except OSError:
            return False
    return os.access(path, os.X_OK)


def path_entries():
    for entry in os.get_exec_path():
        path = Path(entry)
        if path.is_absolute():
            yield path


def candidates(provider, commands):
    if os.name == 'nt':
        if provider == 'omp':
            yield Path.home() / '.omp-bin' / 'omp.exe'
        if provider == 'agy' and os.getenv('LOCALAPPDATA'):
            yield Path(os.environ['LOCALAPPDATA']) / 'agy' / 'bin' / 'agy.exe'
    for directory in path_entries():
        for command in commands:
            name = Path(command)
            if name.name != command:
                continue
            if os.name == 'nt' and not name.suffix:
                name = name.with_suffix('.exe')
            yield directory / name
        if os.name == 'nt' and provider == 'codex':
            arch = {'amd64': 'x64', 'x86_64': 'x64', 'arm64': 'arm64', 'aarch64': 'arm64'}.get(platform.machine().lower())
            if arch:
                triple = f'{"x86_64" if arch == "x64" else "aarch64"}-pc-windows-msvc'
                prefix = directory / 'node_modules' / '@openai'
                for vendor in (prefix / f'codex-win32-{arch}' / 'vendor',
                               prefix / 'codex' / 'node_modules' / '@openai' / f'codex-win32-{arch}' / 'vendor',
                               prefix / 'codex' / 'vendor'):
                    yield vendor / triple / 'codex' / 'codex.exe'
                    yield vendor / triple / 'bin' / 'codex.exe'


async def probe_version(path, cwd, *, timeout=4):
    child = None
    try:
        async with asyncio.timeout(timeout):
            child = await ChildProcess.start(path, ['--version'], cwd=cwd,
                                             max_line_bytes=4096, launch_timeout=timeout)
            output = await child.read_line()
            trailing = await child.read_line()
            if output is None or trailing is not None:
                return 'failed', None
            code = await child.close(grace=0.1)
            match = VERSION.fullmatch(output.strip())
            return ('ok', match[1].decode('ascii')) if code == 0 and match else ('failed', None)
    except TimeoutError:
        return 'timeout', None
    except (ProcessError, OSError):
        return 'failed', None
    finally:
        if child is not None:
            await child.close(grace=0.1)


class Registry:
    def __init__(self, store: Store):
        self.store = store
        self.adapters = {}
        self.adapter_errors = {}
        self.versions = {}
        self.connections = {}
        self.probing = set()
        self.connecting = set()

    def check(self, provider):
        if provider not in IDS:
            raise WorkbenchError(404, '未知 Agent Provider。')

    def adapter(self, provider):
        self.check(provider)
        if provider not in self.adapters:
            name = f'{__package__}.providers.{provider}'
            try:
                module = importlib.import_module(name)
                adapter = module.PROVIDER
                if adapter.id != provider:
                    self.adapter_errors[provider] = 'invalid'
                    return None
                self.adapters[provider] = adapter
                self.adapter_errors.pop(provider, None)
            except ModuleNotFoundError as exc:
                self.adapter_errors[provider] = ('missing' if exc.name in (name, f'{__package__}.providers') else 'invalid')
                return None
            except (ImportError, AttributeError, SyntaxError):
                self.adapter_errors[provider] = 'invalid'
                return None
        return self.adapters[provider]

    def resolve(self, provider):
        adapter = self.adapter(provider)
        if override := self.store.executable(provider):
            path = Path(override)
            return path if valid_executable(path) else None
        commands = getattr(adapter, 'commands', (provider,))
        for path in candidates(provider, commands):
            if valid_executable(path) and valid_executable(resolved := path.resolve()):
                return resolved
        return None

    def override(self, provider, value):
        self.check(provider)
        if value is None:
            path = None
        else:
            path = Path(value)
            if not valid_executable(path):
                raise WorkbenchError(422, '请选择本机绝对路径上的原生可执行程序。')
            path = path.resolve()
            if not valid_executable(path):
                raise WorkbenchError(422, '请选择本机绝对路径上的原生可执行程序。')
        self.store.save_executable(provider, path)
        return self.describe(provider)

    def _checks(self, provider, path):
        probed_path, status, version = self.versions.get(provider, (path, 'unchecked', None))
        connection_path, connection = self.connections.get(provider, (path, None))
        if probed_path != path:
            status, version = 'unchecked', None
        if connection_path != path:
            connection = None
        failed = status in ('failed', 'timeout') or (
            connection is not None and connection['status'] in ('failed', 'unavailable'))
        return status, version, connection, failed

    def describe(self, provider):
        adapter, path = self.adapter(provider), self.resolve(provider)
        status, version, connection, failed = self._checks(provider, path)
        return dict(id=provider, path=str(path) if path else None,
                    available=adapter is not None and path is not None and not failed,
                    adapterAvailable=adapter is not None,
                    adapterStatus='ready' if adapter is not None else self.adapter_errors.get(provider, 'missing'),
                    version=version,
                    probeStatus=status if path else 'missing', connection=connection,
                    capabilities=capabilities(adapter), fields=list(fields(adapter).values()))

    async def probe(self, provider):
        path = self.resolve(provider)
        if path is not None and provider not in self.probing:
            self.probing.add(provider)
            try:
                status, version = await probe_version(path, self.store.directory)
                self.versions[provider] = (path, status, version)
            finally:
                self.probing.remove(provider)
        return self.describe(provider)

    def require(self, provider, root=None, *, new_session=False):
        adapter, path = self.adapter(provider), self.resolve(provider)
        if adapter is None or path is None:
            detail = 'Agent 适配器或本机程序不可用。'
            if new_session:
                detail = f'Agent Provider（{provider}）不可用，请选择其他可用的 Agent Provider，或检查本机安装。'
            raise WorkbenchError(503, detail)
        if root and path.is_relative_to(root):
            raise WorkbenchError(422, '不可从当前小说目录执行 Agent 程序。')
        if new_session:
            _, _, _, failed = self._checks(provider, path)
            if failed:
                raise WorkbenchError(503, 'Agent 最近的版本探测或连接检查失败；请重新检查或选择其他可用的 Agent Provider。')
        return adapter, path

    def record_connection(self, provider, status, path=None, detail=None):
        result = dict(status=status, checkedAt=now(), detail=detail)
        self.connections[provider] = (path, result)
        return result
