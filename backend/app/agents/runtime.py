import asyncio
from contextlib import suppress
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4

from . import DriverError
from ..errors import WorkbenchError
from ..files import checked, version, workbench_root
from ..models import Collection, utcnow
from ..roles.service import RoleService
from ..workflows.skills import read_skill
from .public import error_detail, model_catalog, public_event, public_state, redact
from .registry import Registry
from .resources import jump, prepare, relative_path
from .settings import Settings, capabilities, fields, validate_permissions
from .store import ACTIVE, Store, dump, role_snapshot, session, task
from .text import MAX_PUBLIC_TEXT, TextFilter


@dataclass(slots=True)
class Approval:
    public_id: str
    deadline: float
    options: set[str]
    timer: asyncio.Task
    answering: bool = False


@dataclass(slots=True)
class Slot:
    root: Path
    driver: object = None
    token: object = None
    executable: Path | None = None
    config: dict = field(default_factory=dict)
    state: dict = field(default_factory=dict)
    runner: asyncio.Task | None = None
    interrupt: asyncio.Task | None = None
    watcher: asyncio.Task | None = None
    busy: bool = False
    closing: bool = False
    cancel: str | None = None
    failure: str | None = None
    approvals: dict[str, Approval] = field(default_factory=dict)
    tid: str | None = None
    filters: dict[tuple[str, str], TextFilter] = field(default_factory=dict)
    text_bytes: int = 0
    snapshots: dict[str, int] = field(default_factory=dict)
    snapshot_bytes: int = 0
    finalizing: bool = False


_ROLE_FORMATS = {
    'markdown': '使用 Markdown 输出。',
    'text': '使用纯文本输出。',
    'json': '只输出有效 JSON，不添加代码围栏或其它说明。',
}
_ROLE_REUSE = ('role', 'provider', 'effective', 'skills', 'instructionMode', 'roleTest', 'draft')


def _role_prompt(snapshot, text, *, initial, skill_root):
    blocks, transmitted = [], []
    mode = 'none'
    if initial:
        instructions = snapshot['role']['instructions']
        if instructions.strip():
            blocks.append(f'【角色指令：职责与工作约束】\n{instructions}')
            mode = 'initial-user-message'
        if snapshot['provider'] == 'agy':
            for skill in snapshot['skills']:
                if skill['delivery'] != 'prompt' or skill['status'] != 'available':
                    continue
                ident = skill['id']
                try:
                    path, body = read_skill(skill_root, ident)
                except WorkbenchError:
                    raise WorkbenchError(409, f'角色 Skill「{ident}」已不可安全读取；请新建会话或重新启动工作流。') from None
                if version(body.encode('utf-8')) != skill['version']:
                    raise WorkbenchError(409, f'角色 Skill「{ident}」已变更；请新建会话或重新启动工作流。')
                blocks.append(f'【工作台 Skill：{ident}】\n真实文件：{dump(path.as_posix())}\n'
                              f'使用下附正文，不要改用同名 Skill。其附属资料和脚本以该文件的父目录为基准，'
                              f'继续遵守原生权限；Skill 不替代当前任务或输出要求。\n'
                              f'--- SKILL.md 正文 ---\n{body}\n--- SKILL.md 正文结束 ---')
                transmitted.append(ident)
    if blocks:
        blocks.append(f'【当前任务】\n{text}')
        text = '\n\n'.join(blocks)
    if snapshot.get('roleTest'):
        text += '\n\n【测试要求】仅回复测试结果，不主动修改小说文件。'
    if requirement := _ROLE_FORMATS.get(snapshot['format']):
        text += f'\n\n【输出格式】{requirement}'
    return text, dict(instructionMode=mode, transmittedSkills=transmitted) if initial else None


class Runtime:
    open_timeout = 25
    turn_timeout = 20 * 60
    approval_timeout = 120
    control_timeout = 8
    shutdown_timeout = 12

    def __init__(self, directory):
        self.store = Store(directory)
        self.registry = Registry(self.store)
        self.settings = Settings(self.store, self.registry)
        self.slots: dict[str, Slot] = {}
        self.roles = RoleService(directory, self.settings, self.registry, skill_root=workbench_root())
        self.roles.session_references = self.role_references
        self.changed = asyncio.Event()
        self.shutting_down = False

    def notify(self):
        self.changed.set()
        self.changed = asyncio.Event()

    def update(self, sid, status, slot):
        row = self.store.by_id(sid)
        if row['status'] != status or bool(row['connected']) != (slot.driver is not None):
            self.store.state(sid, status, slot.driver is not None)
            self.notify()

    def event(self, sid, tid, kind, data):
        self.store.add(sid, tid, kind, data)
        self.notify()

    def role_references(self, role_id):
        sessions = self.store.role_references(role_id)
        active = []
        for ref in sessions:
            slot = self.slots.get(ref['id'])
            if ref['status'] in ACTIVE or (slot is not None and (
                    slot.busy or slot.closing or slot.runner is not None or slot.interrupt is not None)):
                active.append(ref)
        return dict(sessions=sessions, activeSessions=active)

    @staticmethod
    def check_role_binding(row, root):
        if row['role_snapshot'] is None:
            return
        if Path(row['cwd']) != root:
            raise WorkbenchError(409, '小说根目录与角色会话快照不符；请新建会话。')
        if row['role_context'] == 'submitted':
            raise WorkbenchError(409, '首次角色上下文的原生提交未确认；请新建会话，原会话保留供查看。')
        if row['role_context'] == 'delivered' and row['native_id'] is None:
            raise WorkbenchError(409, '角色会话没有可恢复的原生上下文；请新建会话。')

    def slot_for(self, row, root):
        if self.shutting_down:
            raise WorkbenchError(503, '本地服务正在关闭。')
        if row['archived']:
            raise WorkbenchError(409, '请先取消归档再运行会话。')
        self.check_role_binding(row, root)
        if row['native_id'] is not None and Path(row['cwd']) != root:
            raise WorkbenchError(409, '小说根目录与原生会话绑定不符；未恢复也未重发。')
        sid = row['id']
        if (existing := self.slots.get(sid)) is not None:
            if existing.root != root:
                raise WorkbenchError(409, '小说根目录已变更，请先关闭原生连接。')
            return existing
        slot = self.slots[sid] = Slot(root)
        return slot

    def remove_unused(self, sid, slot):
        if (self.slots.get(sid) is slot and slot.driver is None and not slot.busy and not slot.closing
                and slot.runner is None and slot.interrupt is None):
            self.slots.pop(sid)

    def ensure_idle(self, sid):
        if (slot := self.slots.get(sid)) is not None and (
                slot.busy or slot.closing or slot.runner is not None or slot.interrupt is not None):
            raise WorkbenchError(409, '该会话已有活动操作。')

    def _native_dir(self, row):
        current = self.store.directory
        for part in ('sessions', row['project_id'], row['state_key']):
            current = current / part
            current.mkdir(exist_ok=True)
            checked(current, directory=True)
        return current

    async def _open(self, row, slot, *, frozen_config=None):
        sid, provider = row['id'], row['provider']
        adapter, executable = self.registry.require(provider, slot.root)
        config = frozen_config if frozen_config is not None else self.configure_view(row)['effective']
        validate_permissions(provider, config)
        if slot.driver is not None and (slot.config != config or slot.executable != executable):
            await self._disconnect(sid, slot, 'reconfigured')
        if slot.driver is not None:
            if row['native_id'] is not None and getattr(slot.driver, 'native_id', None) != row['native_id']:
                raise WorkbenchError(409, '原生 Agent 改变了已绑定会话；未发送消息。')
            return slot.driver
        native = row['native_id']
        if native and not capabilities(adapter)['resume']:
            raise WorkbenchError(409, '该 Agent 不支持恢复已有原生会话。')
        token = slot.token = object()
        slot.config, slot.executable = config, executable

        async def emit(kind, data):
            if slot.token is token and self.slots.get(sid) is slot:
                self._emit(sid, slot, token, kind, data)

        async with asyncio.timeout(self.open_timeout):
            driver = await adapter.open(executable, slot.root, self._native_dir(row), native, config, emit)
        slot.driver = driver
        if slot.failure is not None:
            raise WorkbenchError(502, slot.failure)
        opened = getattr(driver, 'native_id', None)
        if native is not None and opened != native:
            raise WorkbenchError(409, '原生 Agent 未恢复已绑定的会话；没有发送消息。')
        self._bind(sid, slot, opened)
        if callable(getattr(driver, 'wait_closed', None)):
            slot.watcher = asyncio.create_task(self._watch(sid, slot, token, driver))
        return driver

    def _bind(self, sid, slot, native):
        if isinstance(native, str) and 0 < len(native) <= 4096:
            row = self.store.by_id(sid)
            if row['native_id'] is None:
                self.store.set_native(sid, native, slot.root)

    async def _watch(self, sid, slot, token, driver):
        try:
            await driver.wait_closed()
        except asyncio.CancelledError:
            return
        except Exception:
            pass
        if slot.token is token:
            self._exited(sid, slot, token)

    def _exited(self, sid, slot, token):
        if slot.token is not token:
            return
        slot.failure = slot.failure or '原生 Agent 进程已退出。'
        self._clear_approvals(sid, slot, 'exited')
        if slot.runner and not slot.finalizing and slot.runner is not asyncio.current_task():
            slot.runner.cancel()
        elif not slot.busy and not slot.closing and slot.runner is None:
            slot.closing = True
            asyncio.create_task(self._idle_exit(sid, slot))

    async def _idle_exit(self, sid, slot):
        try:
            await self._safe_disconnect(sid, slot, 'exited')
            self.update(sid, 'failed', slot)
        finally:
            slot.closing = False
            self.remove_unused(sid, slot)

    def _emit(self, sid, slot, token, kind, raw):
        if not isinstance(raw, dict):
            return
        if kind in ('process.exit', 'process.exited'):
            self._exited(sid, slot, token)
            return
        if kind == 'approval.request':
            self._request(sid, slot, raw)
            return
        if kind == 'task.anchor' and slot.tid and isinstance(raw.get('anchor'), str) and 0 < len(raw['anchor']) <= 1024:
            self.store.save_anchor(sid, slot.tid, raw['anchor'])
            return
        if kind in ('approval.resolved', 'approval.cancelled'):
            rid = raw.get('requestId')
            if isinstance(rid, str):
                outcome = raw.get('outcome', 'native_resolved')
                if outcome not in ('approved', 'denied', 'cancelled', 'expired', 'selected', 'native_resolved'):
                    outcome = 'native_resolved'
                if outcome == 'expired' and rid in slot.approvals:
                    self.stop(self.store.by_id(sid), 'expired')
                else:
                    self._resolve(sid, slot, rid, outcome)
            return
        if kind in ('text.delta', 'message.end') and isinstance(raw.get('text'), str):
            lower = raw['text'][:800].lower()
            if ('#3501' in lower or 'eligibility check failed' in lower) and self.store.by_id(sid)['provider'] == 'agy':
                slot.failure = '当前账号没有原生 Agent 许可。'
                return
        payload = public_event(kind, raw)
        if payload is not None:
            if kind in ('message.start', 'text.delta', 'message.end', 'reasoning.delta', 'reasoning.summary'):
                if slot.tid is not None:
                    self._display(sid, slot, kind, raw, payload)
                return
            if kind.startswith('tool.') or kind == 'file.change':
                raw_path = raw.get('path')
                args = raw.get('arguments')
                if isinstance(args, dict) and isinstance(payload.get('arguments'), dict):
                    for name in ('path', 'file_path', 'absolutePath', 'TargetFile', 'AbsolutePath'):
                        if name not in args:
                            continue
                        if raw_path is None:
                            raw_path = args[name]
                        if (rel := relative_path(slot.root, args[name])) is None:
                            payload['arguments'].pop(name, None)
                        else:
                            payload['arguments'][name] = redact(rel.as_posix(), 2048)
                rel = relative_path(slot.root, raw_path)
                if rel is None:
                    if kind == 'file.change':
                        return
                    payload.pop('path', None)
                elif 'path' in payload:
                    payload['path'] = redact(rel.as_posix(), 2048)
                if rel is not None and (resource := jump(slot.root, rel.as_posix(), raw.get('line'))):
                    payload['resource'] = resource
            self.event(sid, slot.tid, kind, payload)

    def _display(self, sid, slot, kind, raw, payload):
        if slot.failure or slot.cancel:
            return
        value = raw.get('text')
        key = payload.get('messageId')
        key = key if isinstance(key, str) else ''
        if kind == 'message.end':
            self._flush(sid, slot, ('text.delta', key))
        if isinstance(value, str):
            size = len(value.encode('utf-8', errors='replace'))
            if kind == 'message.end':
                slot.snapshot_bytes += size - slot.snapshots.get(key, 0)
                slot.snapshots[key] = size
            else:
                slot.text_bytes += size
            if max(slot.snapshot_bytes, slot.text_bytes) > MAX_PUBLIC_TEXT or len(slot.snapshots) > 512:
                slot.failure = '原生回复超过工作台正文上限；已停止，没有标记为成功。'
                self.stop(self.store.by_id(sid), 'limit')
                return
            if kind.endswith('.delta'):
                fx_key = (kind, key)
                sanitizer = slot.filters.get(fx_key)
                if sanitizer is None:
                    if len(slot.filters) >= 64:
                        slot.failure = '原生 Agent 返回过多并行正文流。'
                        self.stop(self.store.by_id(sid), 'limit')
                        return
                    sanitizer = slot.filters[fx_key] = TextFilter()
                payload['text'] = sanitizer.feed(value)
                if not payload['text']:
                    return
            else:
                payload['text'] = TextFilter().feed(value, final=True)
        self.event(sid, slot.tid, kind, payload)

    def _flush(self, sid, slot, key):
        kind, message = key
        sanitizer = slot.filters.pop(key, None)
        if sanitizer is not None and (tail := sanitizer.feed('', final=True)):
            payload = dict(messageId=message, text=tail) if message else dict(text=tail)
            self.event(sid, slot.tid, kind, payload)

    async def _disconnect(self, sid, slot, outcome):
        self._clear_approvals(sid, slot, outcome)
        slot.token = None
        watcher, slot.watcher = slot.watcher, None
        if watcher is not None and watcher is not asyncio.current_task():
            watcher.cancel()
        driver, slot.driver = slot.driver, None
        slot.state = {}
        if driver is not None:
            async with asyncio.timeout(self.shutdown_timeout):
                await driver.close()

    def start(self, row, root, message):
        if row['workflow'] is not None:
            raise WorkbenchError(409, '工作流会话只能由关联工作流发送消息。')
        refs = ((ref.collection, ref.id) for ref in message.resourceRefs)
        return self._start(row, root, message.text, refs, message.attachments, None)

    def start_workflow(self, row, root, text, refs, origin, *, role_snapshot=None):
        return self._start(row, root, text, refs, (), origin, turn_snapshot=role_snapshot)

    def _start(self, row, root, text, refs, uploads, origin, *, turn_snapshot=None):
        sid = row['id']
        self.ensure_idle(sid)
        self.check_role_binding(row, root)
        snapshot = role_snapshot(row)
        if turn_snapshot is not None:
            if snapshot is None or any(snapshot.get(key) != turn_snapshot.get(key) for key in _ROLE_REUSE):
                raise WorkbenchError(409, '共享会话的角色上下文或原生配置不兼容；未发送当前任务。')
            snapshot = turn_snapshot
        excerpts = ()
        if snapshot is not None:
            combined = dict.fromkeys((Collection(ref['collection']), ref['id']) for ref in snapshot['resources'])
            for ref in refs:
                combined[ref] = None
            refs = combined
            excerpts = {(Collection(ref['collection']), ref['id']) for ref in snapshot.get('resourceDetails', ())
                        if ref['delivery'] == 'excerpt'}
        adapter, _ = self.registry.require(row['provider'], root)
        text, attachments, record = prepare(root, text, refs, uploads, capabilities(adapter)['images'],
                                            workflow=origin is not None, excerpts=excerpts)
        context = None
        if snapshot is not None:
            text, context = _role_prompt(snapshot, text, initial=row['role_context'] == 'pending',
                                         skill_root=self.roles.skill_root)
        slot = self.slot_for(row, root)
        if origin is not None:
            record['workflow'] = origin
        slot.failure = slot.cancel = None
        slot.text_bytes = slot.snapshot_bytes = 0
        slot.finalizing = False
        slot.snapshots.clear()
        created = self.store.start(sid, record, slot.driver is not None)
        slot.tid = created['id']
        slot.runner = asyncio.create_task(self._run(row, slot, text, attachments, origin is not None,
                                                    snapshot=snapshot, role_context=context))
        self.notify()
        return task(created)

    async def _run(self, row, slot, text, attachments, workflow, *, snapshot, role_context):
        sid, tid = row['id'], slot.tid
        status, error = 'failed', None
        role_timeout = snapshot['timeout'] if snapshot is not None else None
        deadline = asyncio.timeout(role_timeout)
        try:
            if slot.cancel:
                return
            async with deadline:
                driver = await self._open(row, slot, frozen_config=snapshot['effective'] if snapshot is not None else None)
                if slot.cancel:
                    return
                self.update(sid, 'waiting_approval' if slot.approvals else 'running', slot)
                if role_context is not None:
                    self.store.role_context_submitted(sid)
                if role_timeout is None:
                    deadline.reschedule(asyncio.get_running_loop().time() + self.turn_timeout)
                await driver.send(text, attachments)
            if workflow and not slot.failure and not slot.cancel:
                # Read the actual native settings, not the requested defaults. Missing telemetry isn't turn failure.
                with suppress(WorkbenchError, TimeoutError):
                    async with asyncio.timeout(2):
                        state = public_state(await self._driver_action(driver, 'state', {}),
                                             self.registry.adapter(row['provider']))
                    actual = {key: state[key] for key in ('modelId', 'thinkingLevel')
                              if isinstance(state.get(key), str) and state[key]}
                    if 'modelId' not in actual:
                        model = state.get('model')
                        if isinstance(model, dict):
                            model = model.get('modelId') or model.get('id')
                        if isinstance(model, str) and model:
                            actual['modelId'] = model
                    if actual:
                        self.event(sid, tid, 'workflow.agent_state', actual)
            saved = self.store.by_id(sid)['native_id']
            if saved is not None and getattr(driver, 'native_id', None) != saved:
                slot.failure = '原生 Agent 改变了已绑定会话。'
            if slot.failure:
                error = slot.failure
            elif not slot.cancel:
                if role_context is not None:
                    self.store.role_context_delivered(sid, tid, role_context)
                    self.notify()
                status = 'completed'
        except asyncio.CancelledError:
            error = slot.failure or (None if slot.cancel else '原生 Agent 回合被中断。')
        except WorkbenchError as exc:
            error = exc.detail
        except TimeoutError:
            error = ('角色会话达到执行时限；未标记为成功。' if role_timeout is not None and deadline.expired()
                     else '原生 Agent 操作超时。')
        except Exception as exc:
            error = error_detail(exc, '原生 Agent 未完成该回合。')
        finally:
            slot.finalizing = True
            if slot.failure:
                status, error = 'failed', slot.failure
            elif slot.cancel:
                status, error = ('failed' if slot.cancel == 'expired' else 'cancelled'), (
                    '审批已超时；未授予许可。' if slot.cancel == 'expired' else None)
            self._clear_approvals(sid, slot, slot.cancel or 'turn_finished')
            if status == 'completed':
                for key in tuple(slot.filters):
                    self._flush(sid, slot, key)
            else:
                slot.filters.clear()
            if slot.driver is not None:
                self._bind(sid, slot, getattr(slot.driver, 'native_id', None))
            if workflow or status == 'failed' or (status == 'cancelled' and slot.driver is not None and not slot.token):
                # A settled workflow turn must not occupy a native process during review or between runs.
                closed = await self._safe_disconnect(sid, slot, 'workflow_settled' if workflow else 'failed')
                if workflow and not closed and status != 'failed':
                    status, error = 'failed', slot.failure
            if status == 'failed' and error is None:
                error = '原生 Agent 未完成该回合。'
            final = 'failed' if status == 'failed' else ('ready' if slot.driver is not None else 'closed')
            self.store.finish(sid, tid, status, error, slot.driver is not None, final)
            slot.tid = None
            slot.runner = None
            self.notify()
            self.remove_unused(sid, slot)

    async def _safe_disconnect(self, sid, slot, outcome):
        try:
            await self._disconnect(sid, slot, outcome)
            return True
        except Exception:
            slot.failure = '未能确认原生进程正常关闭。'
            return False

    def stop(self, row, reason='cancelled'):
        sid = row['id']
        slot = self.slots.get(sid)
        if slot is None or slot.runner is None or slot.cancel is not None or slot.finalizing:
            return session(self.store.by_id(sid))
        slot.cancel = reason
        self._clear_approvals(sid, slot, reason)
        self.update(sid, 'cancelling', slot)
        slot.interrupt = asyncio.create_task(self._interrupt(sid, slot, slot.runner))
        return session(self.store.by_id(sid))

    async def stop_task(self, sid, tid):
        slot = self.slots.get(sid)
        if slot is not None and slot.tid == tid:
            self.stop(self.store.by_id(sid))
            pending = slot.interrupt or slot.runner
            if pending is not None:
                await asyncio.shield(pending)

    async def _interrupt(self, sid, slot, runner):
        try:
            if slot.driver is None:
                runner.cancel()
            else:
                async with asyncio.timeout(self.control_timeout):
                    await slot.driver.cancel()
        except Exception:
            if not runner.done():
                # Poison the connection: abrupt cancellation is not evidence that the native turn stopped.
                slot.token = None
                runner.cancel()
        try:
            await asyncio.wait_for(asyncio.shield(runner), self.control_timeout)
        except TimeoutError:
            slot.token = None
            if not slot.finalizing:
                runner.cancel()
            with suppress(asyncio.CancelledError):
                await runner
        except asyncio.CancelledError:
            if not runner.done():
                raise
        finally:
            slot.interrupt = None
            self.remove_unused(sid, slot)

    async def close(self, row, *, shutdown=False):
        sid = row['id']
        slot = self.slots.get(sid)
        if slot is None:
            if row['status'] != 'closed':
                self.store.state(sid, 'closed', False)
                self.notify()
        else:
            if slot.closing or (slot.busy and not shutdown):
                raise WorkbenchError(409, '会话正在执行另一个操作。')
            slot.closing = True
            try:
                # If the task already reached its finalizer, let it close or settle first.
                self.stop(row)
                if slot.interrupt is not None:
                    await asyncio.shield(slot.interrupt)
                elif slot.runner is not None:
                    await asyncio.shield(slot.runner)
                ok = await self._safe_disconnect(sid, slot, 'closed')
                self.update(sid, 'closed' if ok else 'failed', slot)
                if not ok:
                    raise WorkbenchError(502, '未能确认原生进程正常关闭。')
            finally:
                slot.closing = False
                self.remove_unused(sid, slot)
        return session(self.store.by_id(sid))

    async def resume(self, row, root):
        if row['workflow'] is not None:
            raise WorkbenchError(409, '工作流会话只在关联节点执行时连接原生 Agent。')
        if not row['native_id']:
            raise WorkbenchError(409, '该会话还没有可恢复的原生记录。')
        sid = row['id']
        self.ensure_idle(sid)
        slot = self.slot_for(row, root)
        slot.busy, slot.failure = True, None
        try:
            self.update(sid, 'starting', slot)
            await self._open(row, slot)
            self.update(sid, 'ready', slot)
        except (Exception, asyncio.CancelledError) as exc:
            await self._safe_disconnect(sid, slot, 'failed')
            self.update(sid, 'failed', slot)
            if isinstance(exc, (WorkbenchError, asyncio.CancelledError)):
                raise
            raise WorkbenchError(502, error_detail(exc, '原生会话恢复失败；未创建新会话。')) from None
        finally:
            slot.busy = False
            self.remove_unused(sid, slot)
        return session(self.store.by_id(sid))

    def _request(self, sid, slot, raw):
        rid, opts = raw.get('requestId'), raw.get('options')
        if slot.tid is None or slot.cancel or not isinstance(rid, str) or not 0 < len(rid) <= 200 or rid in slot.approvals:
            return
        choices = []
        if isinstance(opts, list):
            for opt in opts[:32]:
                if isinstance(opt, dict) and isinstance(opt.get('id'), str) and 0 < len(opt['id']) <= 120:
                    label = opt.get('label')
                    choices.append(dict(id=opt['id'], label=redact(label, 200) if isinstance(label, str) else opt['id']))
        if not choices or len({o['id'] for o in choices}) != len(choices):
            self.stop(self.store.by_id(sid), 'expired')
            return
        stamp = utcnow()
        ttl = self.approval_timeout
        if type(raw.get('timeoutMs')) in (float, int) and 0 <= raw['timeoutMs'] < ttl * 1000:
            ttl = raw['timeoutMs'] / 1000
        if isinstance(raw.get('expiresAt'), str):
            with suppress(ValueError, TypeError):
                remaining = (datetime.fromisoformat(raw['expiresAt'].replace('Z', '+00:00')) - stamp).total_seconds()
                ttl = min(ttl, max(0, remaining))
        if ttl <= 0:
            self.stop(self.store.by_id(sid), 'expired')
            return
        expires = (stamp + timedelta(seconds=ttl)).isoformat()
        description = raw.get('description')
        public_id = uuid4().hex
        data = dict(requestId=public_id, options=choices, expiresAt=expires,
                    description=redact(description, 8000) if isinstance(description, str) else '原生 Agent 请求审批。')
        if resource := jump(slot.root, raw.get('path'), raw.get('line')):
            data['resource'] = resource
        deadline = asyncio.get_running_loop().time() + ttl
        slot.approvals[rid] = Approval(public_id, deadline, {o['id'] for o in choices},
                                      asyncio.create_task(self._expire(sid, slot, rid, deadline)))
        self.event(sid, slot.tid, 'approval.request', data)
        self.update(sid, 'waiting_approval', slot)

    async def _expire(self, sid, slot, rid, deadline):
        await asyncio.sleep(max(0, deadline - asyncio.get_running_loop().time()))
        if rid in slot.approvals:
            self.stop(self.store.by_id(sid), 'expired')

    def _resolve(self, sid, slot, rid, outcome):
        if (pending := slot.approvals.pop(rid, None)) is not None:
            if pending.timer is not asyncio.current_task():
                pending.timer.cancel()
            self.event(sid, slot.tid, 'approval.resolved', dict(requestId=pending.public_id, outcome=outcome))
            if not slot.approvals and slot.cancel is None and slot.failure is None and not slot.finalizing and slot.runner:
                self.update(sid, 'running', slot)

    def _clear_approvals(self, sid, slot, outcome):
        for rid in tuple(slot.approvals):
            self._resolve(sid, slot, rid, outcome)

    async def approve(self, row, rid, option):
        sid = row['id']
        slot = self.slots.get(sid)
        native, pending = next(((key, p) for key, p in slot.approvals.items() if p.public_id == rid),
                               (None, None)) if slot else (None, None)
        if pending is None or pending.answering or slot.driver is None or slot.cancel or slot.failure:
            raise WorkbenchError(409, '该审批已过期或不再等待选择。')
        remaining = pending.deadline - asyncio.get_running_loop().time()
        if remaining <= 0:
            self.stop(row, 'expired')
            raise WorkbenchError(409, '该审批已过期。')
        if option not in pending.options:
            raise WorkbenchError(422, '审批选项不属于该原生请求。')
        pending.answering = True
        try:
            async with asyncio.timeout(min(self.control_timeout, remaining)):
                await slot.driver.approve(native, option)
        except TimeoutError:
            self.stop(row, 'expired')
            raise WorkbenchError(409, '该审批未在截止前得到原生确认。') from None
        except Exception as exc:
            self.stop(row)
            raise WorkbenchError(409, error_detail(exc, '原生 Agent 未接受该审批。')) from None
        if slot.cancel or slot.failure:
            raise WorkbenchError(409, '该审批已失效。')
        if slot.approvals.get(native) is pending:
            self._resolve(sid, slot, native, 'selected')

    async def stream(self, sid, after):
        while not self.shutting_down:
            changed = self.changed
            events = self.store.events(sid, after, 200)
            if events:
                for evt in events:
                    after = evt['seq']
                    yield f'id: {after}\ndata: {dump(evt)}\n\n'
                continue
            if self.store.by_id(sid) is None:
                return
            try:
                await asyncio.wait_for(changed.wait(), 15)
            except TimeoutError:
                yield ': keep-alive\n\n'

    async def shutdown(self):
        self.shutting_down = True
        self.notify()
        jobs = [self.close(self.store.by_id(sid), shutdown=True) for sid in tuple(self.slots)]
        if jobs:
            await asyncio.gather(*jobs, return_exceptions=True)
        self.store.close()

    async def temporary(self, provider, action):
        adapter, path = self.registry.require(provider)
        if provider in self.registry.connecting:
            raise WorkbenchError(409, '该 Agent 正在进行连接检查。')
        self.registry.connecting.add(provider)

        async def discard(kind, data):
            return None

        try:
            with TemporaryDirectory(prefix='agent-check-', dir=self.store.directory) as tmp:
                root = Path(tmp)
                state = root / 'state'
                state.mkdir()
                driver = None
                try:
                    async with asyncio.timeout(self.open_timeout):
                        driver = await adapter.open(path, root, state, None, {}, discard)
                        result = await driver.action(action, {})
                finally:
                    if driver is not None:
                        async with asyncio.timeout(self.shutdown_timeout):
                            await driver.close()
            return path, result
        finally:
            self.registry.connecting.remove(provider)

    async def connection(self, provider):
        self.registry.check(provider)
        path = self.registry.resolve(provider)
        if path is None or self.registry.adapter(provider) is None:
            return self.registry.record_connection(provider, 'unavailable', path, 'Agent 适配器或本机程序不可用。')
        try:
            path, _ = await self.temporary(provider, 'state')
        except WorkbenchError:
            raise
        except Exception as exc:
            return self.registry.record_connection(provider, 'failed', path, error_detail(exc, '原生连接未就绪。'))
        return self.registry.record_connection(provider, 'ready', path)

    def configure_view(self, row):
        pid, provider, sid = row['project_id'], row['provider'], row['id']
        dynamic = self.store.fields(sid)
        if (snapshot := role_snapshot(row)) is not None:
            config = snapshot['effective']
            return dict(values=config, effective=config, sources=dict.fromkeys(config, 'session'),
                        fields=list(fields(self.registry.adapter(provider), dynamic).values()))
        return self.settings.view(provider, 'session', pid, row, dynamic)

    async def configure(self, row, values):
        if row['workflow'] is not None:
            raise WorkbenchError(409, '请在工作流节点中配置此会话。')
        if row['role_snapshot'] is not None:
            raise WorkbenchError(409, '角色会话配置已冻结；请使用所需配置新建会话。')
        sid, provider, pid = row['id'], row['provider'], row['project_id']
        self.ensure_idle(sid)
        slot = self.slots.get(sid)
        previous = self.configure_view(row)
        schema = {f['id']: f for f in previous['fields']}
        self.settings.replace(provider, 'session', values, pid, row, previous['fields'], persist=False)
        inherited = self.settings.view(provider, 'project', pid, dynamic=previous['fields'])['effective']
        target = {**inherited, **values}
        requested = {k for k in previous['effective'].keys() | target.keys()
                     if previous['effective'].get(k) != target.get(k)}
        if row['native_id'] and any(schema[k]['apply'] == 'newSession' for k in requested):
            raise WorkbenchError(409, '这项配置只适用于新建会话。')
        baseline = slot.config if slot and slot.driver is not None else previous['effective']
        changed = {k for k in baseline.keys() | target.keys() if baseline.get(k) != target.get(k)}
        if (slot and slot.driver is not None and changed and changed <= target.keys()
                and all(schema.get(k, {}).get('apply') in ('immediate', 'nextTurn') for k in changed)):
            slot.busy = True
            try:
                reply = await self._driver_action(slot.driver, 'configure', {'values': {k: target[k] for k in changed}})
                slot.config = target
                if isinstance(reply, dict) and 'fields' in reply:
                    self._remember_state(sid, slot, reply, self.registry.adapter(provider))
            except WorkbenchError:
                # A partially applied native configuration must not become the next turn's configuration.
                await self._safe_disconnect(sid, slot, 'configure_failed')
                self.update(sid, 'failed', slot)
                raise
            finally:
                slot.busy = False
                self.remove_unused(sid, slot)
        self.store.save_session_settings(sid, values)
        return self.configure_view(self.store.by_id(sid))

    def _remember_state(self, sid, slot, value, adapter):
        slot.state = public_state(value, adapter)
        if 'fields' in slot.state:
            self.store.save_fields(sid, slot.state['fields'])
        return dict(slot.state)

    async def _driver_action(self, driver, name, data):
        try:
            deadline = 190 if name == 'compact' else self.open_timeout if name == 'models' else self.control_timeout
            async with asyncio.timeout(deadline):
                return await driver.action(name, data)
        except NotImplementedError:
            raise WorkbenchError(409, '原生 Agent 不支持该操作。') from None
        except DriverError as exc:
            status = {'unsupported': 409, 'session_busy': 409, 'invalid_input': 422, 'attachment_too_large': 413,
                      'invalid_session': 409, 'model_unavailable': 409}.get(exc.code, 502)
            raise WorkbenchError(status, error_detail(exc, '原生 Agent 未完成该操作。')) from None
        except Exception as exc:
            raise WorkbenchError(502, error_detail(exc, '原生 Agent 未完成该操作。')) from None

    async def models(self, provider, row=None, root=None):
        if row is not None and row['provider'] != provider:
            raise WorkbenchError(404, '会话不属于该 Provider。')
        adapter, _ = self.registry.require(provider, root)
        if not capabilities(adapter)['modelSelection']:
            raise WorkbenchError(409, '该 Agent 不提供模型目录。')
        slot = self.slots.get(row['id']) if row is not None else None
        if slot and slot.driver and not slot.closing and not slot.busy and slot.token:
            return model_catalog(await self._driver_action(slot.driver, 'models', {}))
        try:
            _, result = await self.temporary(provider, 'models')
        except WorkbenchError:
            raise
        except Exception as exc:
            raise WorkbenchError(502, error_detail(exc, '原生模型目录不可用。')) from None
        return model_catalog(result)

    async def action(self, row, root, name, data):
        sid, provider = row['id'], row['provider']
        if name not in ('models', 'state', 'configure', 'compact', 'fork', 'queue', 'steer'):
            raise WorkbenchError(404, '未知 Agent 操作。')
        workflow = row['workflow'] is not None
        if workflow and name not in ('models', 'state'):
            raise WorkbenchError(409, '此会话的上下文由关联工作流管理。')
        role = row['role_snapshot'] is not None
        if role and name == 'fork':
            raise WorkbenchError(409, '角色会话不能分叉原生上下文；请新建会话。')
        if name == 'configure':
            if set(data) != {'values'} or not isinstance(data['values'], dict):
                raise WorkbenchError(422, '需要提供配置 values 对象。')
            return await self.configure(row, data['values'])
        if name in ('models', 'state') and data:
            raise WorkbenchError(422, '该操作不接受附加参数。')
        if name == 'models':
            return await self.models(provider, row, root)
        adapter = self.registry.adapter(provider)
        caps = capabilities(adapter)
        if name == 'state':
            slot = self.slots.get(sid)
            if slot and slot.driver and not slot.closing and not slot.busy and slot.token:
                value = await self._driver_action(slot.driver, 'state', {})
                if self.slots.get(sid) is not slot or not slot.token:
                    raise WorkbenchError(409, '原生会话已关闭。')
                state = self._remember_state(sid, slot, value, adapter)
            else:
                state = {}
            offered = state.get('actions', {})
            active = row['active_task'] is not None and row['status'] in ('running', 'waiting_approval')
            idle_native = row['native_id'] is not None and not row['archived'] and row['status'] not in (
                'starting', 'running', 'waiting_approval', 'cancelling')
            state['actions'] = {k: bool(not workflow and caps[k] and (not role or k != 'fork') and
                                        (idle_native if k in ('compact', 'fork') else active)
                                        and offered.get(k, True)) for k in ('compact', 'fork', 'queue', 'steer')}
            state['actions']['forkBefore'] = bool(state['actions']['fork'] and offered.get('forkBefore') is True
                                                 and self.store.has_anchors(sid))
            return state
        if not caps.get(name):
            raise WorkbenchError(409, '该 Agent 不支持当前操作。')
        if name in ('steer', 'queue'):
            if set(data) != {'text'} or not isinstance(data['text'], str) or not 0 < len(data['text'].strip()) <= 24000:
                raise WorkbenchError(422, '请提供有效的追加文本。')
            slot = self.slots.get(sid)
            if not slot or not slot.driver or not slot.runner or slot.cancel or slot.closing:
                raise WorkbenchError(409, '当前没有可以追加指令的回合。')
            native_state = public_state(await self._driver_action(slot.driver, 'state', {}), adapter)
            if native_state.get('actions', {}).get(name) is False or not slot.runner or slot.cancel:
                raise WorkbenchError(409, '原生会话当前不提供此操作。')
            await self._driver_action(slot.driver, name, data)
            return {'accepted': True}
        anchor = None
        if name == 'fork':
            if set(data) == {'beforeTaskId'} and isinstance(data['beforeTaskId'], str):
                anchor = self.store.anchor(sid, data['beforeTaskId'])
                if anchor is None:
                    raise WorkbenchError(409, '当前没有可用于定点分叉的原生任务锚点。')
            elif data:
                raise WorkbenchError(422, '分叉参数无效。')
        elif (set(data) - {'customInstructions'} or 'customInstructions' in data and
              (not isinstance(data['customInstructions'], str) or len(data['customInstructions']) > 8192)):
            raise WorkbenchError(422, '无效的压缩指示。')
        if not row['native_id']:
            raise WorkbenchError(409, '此操作需要已有原生会话。')
        self.ensure_idle(sid)
        slot = self.slot_for(row, root)
        slot.busy, slot.failure = True, None
        try:
            if slot.driver is None:
                self.update(sid, 'starting', slot)
            driver = await self._open(row, slot)
            self.update(sid, 'ready', slot)
            slot.state = public_state(await self._driver_action(driver, 'state', {}), adapter)
            actions = slot.state.get('actions', {})
            if actions.get(name) is False or (anchor is not None and actions.get('forkBefore') is not True):
                raise WorkbenchError(409, '原生会话当前不提供此操作。')
            old = row['native_id']
            response = await self._driver_action(driver, name, {'beforeAnchor': anchor} if anchor is not None else data)
            if name == 'compact':
                return {'skipped': response.get('skipped', False)} if isinstance(response, dict) else None
            native = response.get('nativeId') if isinstance(response, dict) else None
            native = native or getattr(driver, 'native_id', None)
            if not isinstance(native, str) or not 0 < len(native) <= 4096 or native == old:
                raise WorkbenchError(502, '原生 Agent 未返回新的分叉标识。')
            branch = self.store.fork(row, native)
            ok = await self._safe_disconnect(sid, slot, 'forked')
            self.update(sid, 'closed' if ok else 'failed', slot)
            return session(branch)
        except (Exception, asyncio.CancelledError) as exc:
            if name == 'fork' or slot.driver is None or slot.failure:
                await self._safe_disconnect(sid, slot, 'failed')
                self.update(sid, 'failed', slot)
            if isinstance(exc, (WorkbenchError, asyncio.CancelledError)):
                raise
            raise WorkbenchError(502, error_detail(exc, '原生 Agent 操作失败。')) from None
        finally:
            slot.busy = False
            self.remove_unused(sid, slot)
