import asyncio
import logging
from collections import defaultdict
from datetime import datetime
from uuid import uuid4

from ..errors import WorkbenchError, invalid
from .context import ExecutionContext, draft_revision_prompt, references
from .definition import UNSUPPORTED_RESOURCE_NODE, Definition, branch
from .nodes import execute
from .store import WorkflowStore, conflict, dump, now

log = logging.getLogger(__name__)
ACTIVE = {'running', 'waiting_approval'}
TERMINAL = {'completed', 'failed', 'cancelled', 'interrupted'}
SETTLED = {'completed', 'skipped'}
SCHEDULABLE = {'pending', 'running'}
RETRY_CONFIRMATION = '原生 Agent 可能已修改文件；本次不会自动重试，检查项目后可明确确认重试。'


def _has_unsupported_snapshot(run):
    return any(node['type'] == 'resource' for node in run['snapshot']['nodes'])


def _finish(run, status, error=None):
    run.update(status=status, finished_at=now(), error=error, pause_requested=False)


def _attempt_state(node, status, *, output=None, error=None):
    attempt = node['attempts'][-1]
    attempt.update(status=status, output=output, error=error, finished_at=now())
    node.update(status=status, output=output, error=error, approval=None)


def _reset(node):
    for key in ('branch', 'approval', 'revision_feedback', 'revision_from', 'revision_reviews', 'retry_requires_confirmation'):
        node.pop(key, None)
    node.update(status='pending', output=None, error=None, review=None, auto_retries=0)


def _add_refs(resources, refs):
    for ref in refs if isinstance(refs, list) else [refs]:
        if isinstance(ref, dict) and isinstance(ref.get('collection'), str) and isinstance(ref.get('id'), str):
            key = (ref['collection'], ref['id'])
            resources[key] = {**resources.get(key, {}), **{field: ref[field] for field in
                              ('collection', 'id', 'title', 'kind', 'path', 'version') if field in ref}}


def _refs(run, node_ids):
    resources = {}
    for value in run['inputs'].values():
        _add_refs(resources, value)
    for node_id in node_ids:
        node = run['nodes'][node_id]
        if node['status'] == 'completed' and node['attempts']:
            metadata = node['attempts'][-1].get('metadata') or {}
            _add_refs(resources, metadata.get('resources'))
            _add_refs(resources, metadata.get('references'))
            if node['review'] is not None:
                _add_refs(resources, node['review'].get('resources'))
    return resources


def _resource_reads(graph, states):
    for node_id, spec in graph.nodes.items():
        if spec.type == 'start' and 'resources' in spec.config:
            state = states[node_id]
            if state['status'] == 'completed':
                for result in state['output']['resources'].values():
                    yield from result['resources']
            return


def _compared_records(reference, start_id, named):
    # Only full text projected into the comparison proves display. Links resolve
    # the live document in the UI, and do not show a pinned revision.
    prefix = ('nodes', start_id, 'output', 'resources')
    for path in references(reference):
        if path[:4] != prefix or len(path) < 6 or path[4] not in named:
            continue
        records = named[path[4]]['resources']
        suffix = path[5:]
        if suffix == ('content',):
            shown = records if len(records) == 1 else (row for row in records if row['content'])
        elif len(suffix) == 3 and suffix[0] == 'resources' and suffix[2] == 'content':
            index = int(suffix[1])  # ExecutionContext resolves this list index before the review can be accepted.
            shown = (records[index],)
        else:
            continue
        for record in shown:
            if 'summary_available' not in record and 'excerpt_start' not in record:
                yield record


def _reviewed_resources(graph, states, node_id):
    """Return the latest accepted, displayed revision for each resource."""
    start_id = graph.refresh_start.id
    ancestors = graph.active_ancestors(node_id, states)
    latest = {key: states[key]['attempts'][-1] for key in ancestors}
    reads = {item['id']: item['resource_reads'] for item in latest.values() if 'resource_reads' in item}
    accepted = sorted(((key, item) for key, item in latest.items() if item.get('decision') in ('approve', 'edit')),
                      key=lambda pair: pair[1]['finished_at'])
    proven = {}
    for key, review in accepted:
        if review['review'].get('reference') is None:
            continue
        source = review.get('resource_source')
        named = reads[source] if source else states[start_id]['output']['resources']
        for record in _compared_records(graph.nodes[key].config.get('reference'), start_id, named):
            proven[record['collection'], record['id']] = record
    return proven


def _agent_usage(attempts):
    fields = {'input': 'input', 'output': 'output', 'total': 'total',
              'cacheRead': 'cache_read', 'cacheWrite': 'cache_write'}
    totals, sessions, reported = {}, {}, 0
    for attempt in attempts:
        usage = (attempt.get('metadata') or {}).get('usage', {})
        turn = {fields[key]: value for key, value in usage.get('turn', {}).items()
                if key in fields and type(value) is int}
        if turn:
            reported += 1
            for key, value in turn.items():
                totals[key] = totals.get(key, 0) + value
        if 'session' in usage and (sid := attempt.get('session_id')):
            # Shared turns report cumulative counts; keep the latest snapshot, never sum them.
            stamp = attempt['started_at']
            if sid not in sessions or stamp > sessions[sid][0]:
                sessions[sid] = stamp, {fields[key]: value for key, value in usage['session'].items()
                                        if key in fields and type(value) is int}
    return {'reported_turns': reported, 'turn_tokens': totals,
            'session_tokens': {key: value for key, (_, value) in sessions.items()}}


class Graph:
    def __init__(self, definition: Definition):
        self.nodes = {node.id: node for node in definition.nodes}
        # Copies get new workflow IDs. The Start flag is the persisted opt-in.
        self.refresh_start = next((node for node in definition.nodes
                                   if node.type == 'start' and 'resources' in node.config
                                   and node.config.get('refresh_resources') is True), None)
        self.automatic_chapter_resources = (self.refresh_start is not None
                                            and definition.uses_automatic_chapter_resources(self.refresh_start.config))
        self.incoming = defaultdict(list)
        self.outgoing = defaultdict(list)
        for edge in definition.edges:
            self.incoming[edge.target].append(edge)
            self.outgoing[edge.source].append(edge.target)

    def active(self, edge, states):
        state = states[edge.source]
        if state['status'] != 'completed':
            return False
        return self.nodes[edge.source].type != 'condition' or branch(edge) == state.get('branch')

    def inputs(self, node_id, states):
        ports = defaultdict(list)
        for edge in self.incoming[node_id]:
            if not self.active(edge, states):
                continue
            output = states[edge.source]['output']
            if isinstance(output, dict) and edge.source_port != 'out' and edge.source_port in output:
                output = output[edge.source_port]
            ports[edge.target_port].append(output)
        return {port: values[0] if len(values) == 1 else values for port, values in ports.items()}

    def active_ancestors(self, node_id, states):
        def sources(key):
            return (edge.source for edge in self.incoming[key] if self.active(edge, states))

        found = self._closure(node_id, sources)
        found.remove(node_id)
        return found

    def review_feedback(self, node_id, states, revision_reviews):
        notes = {}

        def collect(key, attempt):
            if (note := attempt.get('reviewer_feedback')) and note.strip():
                notes[attempt['id']] = (attempt.get('review_feedback_order', 0), attempt['finished_at'], key, note)

        def collect_revisions(reviews):
            for key, attempt_id in reviews:
                if attempt_id not in notes:
                    # A return is a causal link even after the old review path has been reset.
                    attempt = next(item for item in reversed(states[key]['attempts']) if item['id'] == attempt_id)
                    collect(key, attempt)

        for key in self.active_ancestors(node_id, states):
            attempt = states[key]['attempts'][-1]
            if attempt.get('decision') in ('approve', 'edit'):
                collect(key, attempt)
            collect_revisions(attempt.get('revision_reviews', ()))
        collect_revisions(revision_reviews)
        return [(key, note) for _, _, key, note in sorted(notes.values())]

    def descendants(self, node_id):
        return self._closure(node_id, self.outgoing.__getitem__)

    @staticmethod
    def _closure(root, neighbors):
        visited, pending = set(), [root]
        while pending:
            node_id = pending.pop()
            if node_id not in visited:
                visited.add(node_id)
                pending.extend(neighbors(node_id))
        return visited


class WorkflowEngine:
    def __init__(self, store: WorkflowStore, services):
        self.store = store
        self.services = services
        self.jobs: dict[str, asyncio.Task] = {}
        self.changed = asyncio.Event()
        self.closing = False

    def notify(self):
        self.changed.set()
        self.changed = asyncio.Event()

    def start(self):
        self.closing = False
        self.store.open()
        self.store.recover_applications()
        for run, revision in self.store.recoverable():
            if _has_unsupported_snapshot(run):
                continue  # Keep old runs read-only, including runs pending at upgrade.
            active = self._current(run, ACTIVE)
            if active:
                node_id, node = active
                error = '上一次节点执行已中断；未自动重试。'
                _attempt_state(node, 'interrupted', error=error)
                _finish(run, 'interrupted', error)
                self._save(run, revision, 'run.interrupted', node_id=node_id)
            else:
                if run['pause_requested']:
                    run.update(status='paused', pause_requested=False)
                    self._save(run, revision, 'run.paused')
                else:
                    self._schedule(run)

    async def shutdown(self):
        self.closing = True
        self.notify()
        jobs = tuple(self.jobs.values())
        for job in jobs:
            job.cancel()
        if jobs:
            await asyncio.gather(*jobs, return_exceptions=True)
        self.jobs.clear()
        self.store.close()

    def enqueue(self, project_id, definition, inputs, *, role_snapshots=None):
        if self.closing:
            raise WorkbenchError(503, '工作流服务正在关闭。')
        run = self.store.create_run(project_id, definition, inputs, role_snapshots=role_snapshots)
        self._schedule(run)
        return run

    def _schedule(self, run):
        execution_id = run['id']
        if self.closing or run['status'] not in SCHEDULABLE:
            return
        if (job := self.jobs.get(execution_id)) is not None and not job.done():
            return
        job = asyncio.create_task(self._drive(run['project_id'], execution_id))
        self.jobs[execution_id] = job

        def done(task):
            if self.jobs.get(execution_id) is task:
                self.jobs.pop(execution_id)
            if not task.cancelled() and (error := task.exception()) is not None:
                log.error('Workflow worker failed', exc_info=error)

        job.add_done_callback(done)

    def _save(self, run, revision, event_kind, *, artifact=None, outdated=None, **data):
        if not self.store.save_run(run, revision, event_kind, data, artifact=artifact, outdated=outdated):
            raise conflict()
        self.notify()

    @staticmethod
    def _current(run, statuses, node_id=None):
        if node_id is not None:
            node = run['nodes'].get(node_id)
            return (node_id, node) if node and node['status'] in statuses else None
        return next(((key, node) for key, node in run['nodes'].items() if node['status'] in statuses), None)

    def _context(self, run, **metadata):
        return ExecutionContext(
            workflow_id=run['workflow_id'], execution_id=run['id'], project_id=run['project_id'],
            inputs=run['inputs'], variables=metadata.get('node_inputs', {}),
            node_outputs={key: node['output'] for key, node in run['nodes'].items()
                          if node['status'] == 'completed'},
            artifacts=[{'id': key} for key in run['artifacts']], execution_metadata=metadata,
        )

    async def _drive(self, project_id, execution_id):
        run, _ = self.store.run(project_id, execution_id)
        definition = Definition.model_validate(run['snapshot'])
        graph = Graph(definition)
        try:
            while True:
                run, revision = self.store.run(project_id, execution_id)
                if self.closing or run['status'] not in SCHEDULABLE:
                    return
                if run['status'] == 'pending':
                    run['status'] = 'running'
                    self._save(run, revision, 'run.running')
                    continue
                if run['pause_requested']:
                    run.update(status='paused', pause_requested=False)
                    self._save(run, revision, 'run.paused')
                    return
                states = run['nodes']
                for node_id, node in states.items():
                    if node['status'] == 'ready':
                        await self._execute(run, revision, graph, node_id)
                        break
                    if node['status'] != 'pending':
                        continue
                    incoming = graph.incoming[node_id]
                    if any(states[edge.source]['status'] not in SETTLED for edge in incoming):
                        continue
                    status = 'ready' if not incoming or any(graph.active(edge, states) for edge in incoming) else 'skipped'
                    node['status'] = status
                    self._save(run, revision, f'node.{status}', node_id=node_id, node_status=status)
                    break
                else:
                    self._complete(run, revision, definition)
                    return
                await asyncio.sleep(0)
        except asyncio.CancelledError:
            run, revision = self.store.run(project_id, execution_id)
            active = self._current(run, ACTIVE)
            if run['status'] in ACTIVE and active:
                node_id, node = active
                error = '节点执行已中断；未自动重试。'
                _attempt_state(node, 'interrupted', error=error)
                _finish(run, 'interrupted', error)
                self._save(run, revision, 'run.interrupted', node_id=node_id)
            raise

    async def _bind_resources(self, graph, spec, states, context, attempt):
        start = graph.refresh_start
        meta = context.execution_metadata
        if spec.type == 'agent':
            named = await self.services.read_start_resources(start.config['resources'], context)
            attempt['resource_reads'] = named
        else:
            # A review displays its upstream Agent's snapshot, not a new read.
            ancestors = graph.active_ancestors(spec.id, states)
            candidates = (states[key]['attempts'][-1] for key in ancestors)
            source = max((item for item in candidates
                          if 'resource_reads' in item),
                         key=lambda item: item['finished_at'], default=None)
            if source is None:
                named = context.node_outputs[start.id]['resources']
            else:
                named = source['resource_reads']
                attempt['resource_source'] = source['id']
        start_output = {**context.node_outputs[start.id], 'resources': named}
        context.node_outputs[start.id] = start_output
        if any(edge.source == start.id for edge in graph.incoming[spec.id]):
            inputs = graph.inputs(spec.id, {**states, start.id: {**states[start.id], 'output': start_output}})
            attempt['inputs'] = context.variables = meta['node_inputs'] = inputs
        refs = {}
        _add_refs(refs, [record for result in named.values() for record in result['resources']])
        versions = list(refs.values())
        attempt['metadata'] = {'resources': versions}
        meta['bound_resource_versions'] = versions

    async def _execute(self, run, revision, graph, node_id):
        states = run['nodes']
        spec, state = graph.nodes[node_id], states[node_id]
        project_id, execution_id = run['project_id'], run['id']
        attempt_id = uuid4().hex
        inputs = graph.inputs(node_id, states)
        feedback = state.pop('revision_feedback', None)
        previous = state.pop('revision_from', None)
        revision_reviews = state.pop('revision_reviews', ())
        source = next((item for item in reversed(state['attempts']) if item['id'] == previous['id']), None) if previous else None
        attempt = dict(id=attempt_id, status='running', inputs=inputs, output=None, error=None,
                       started_at=now(), finished_at=None, feedback=feedback)
        if previous is not None:
            attempt['revision_from'] = previous
        if revision_reviews:
            attempt['revision_reviews'] = revision_reviews
        state['attempts'].append(attempt)
        state.update(status='running', error=None, output=None, review=None)

        async def emit(event):
            self._agent_event(project_id, execution_id, node_id, attempt_id, event)

        notes = graph.review_feedback(node_id, run['nodes'], revision_reviews) if spec.type == 'agent' else ()
        context = self._context(run, node_id=node_id, node_name=spec.name, attempt_id=attempt_id,
                                node_inputs=inputs, review_feedback=notes,
                                automatic_chapter_resources=graph.automatic_chapter_resources,
                                revision_feedback=feedback if not revision_reviews else None,
                                revision_from=previous, revision_source=source, emit=emit)
        timeout = None if spec.type == 'review' else spec.strategy.timeout_seconds
        try:
            try:
                if spec.type == 'output':
                    if graph.refresh_start is None:
                        context.execution_metadata['resource_reads'] = _resource_reads(graph, states)
                    else:
                        context.execution_metadata['reviewed_resources'] = _reviewed_resources(graph, states, node_id)
                elif graph.refresh_start is not None and spec.type in ('agent', 'review'):
                    await self._bind_resources(graph, spec, states, context, attempt)
                if spec.type == 'agent' and 'roleId' in spec.config:
                    frozen = run.get('roleSnapshots', {}).get(node_id)
                    if frozen is None:
                        raise WorkbenchError(409, '该角色节点缺少启动快照，未使用最新角色替代；请重新启动工作流。')
                    snapshot = self.services.resolve_node_role(spec.config, context, frozen)
                    attempt['roleSnapshot'] = context.execution_metadata['role_snapshot'] = snapshot
                    timeout = snapshot['timeout']
            finally:
                self._save(run, revision, 'node.running', node_id=node_id, attempt_id=attempt_id, node_status='running')
            async with asyncio.timeout(timeout):
                result = await execute(spec, context, self.services)
            artifact = result.artifact
            if artifact is not None:
                stamp = now()
                artifact = {**artifact, 'id': uuid4().hex, 'execution_id': execution_id, 'project_id': project_id,
                            'node_id': node_id, 'attempt_id': attempt_id, 'status': 'draft',
                            'created_at': stamp, 'updated_at': stamp}
            value = dict(output=result.output, branch=result.branch, review=result.review,
                         artifact=artifact, metadata=result.metadata)
        except TimeoutError:
            self._failed(project_id, execution_id, spec, attempt_id, '节点执行超时。')
        except WorkbenchError as exc:
            self._failed(project_id, execution_id, spec, attempt_id, exc.detail)
        except Exception:
            log.exception('Workflow node raised an unexpected error')
            self._failed(project_id, execution_id, spec, attempt_id, '节点执行失败，请查看应用日志。')
        else:
            self._succeeded(project_id, execution_id, node_id, attempt_id, value)

    def _active_attempt(self, project_id, execution_id, node_id, attempt_id):
        run, revision = self.store.run(project_id, execution_id)
        state = run['nodes'][node_id]
        if (run['status'] not in ACTIVE or state['status'] not in ACTIVE
                or state['attempts'][-1]['id'] != attempt_id):
            return None
        return run, revision, state

    def _agent_event(self, project_id, execution_id, node_id, attempt_id, event):
        kind = event['kind']
        if (current := self._active_attempt(project_id, execution_id, node_id, attempt_id)) is None:
            if kind == 'workflow.agent_dispatch':
                raise asyncio.CancelledError
            return
        run, revision, node = current
        attempt = node['attempts'][-1]
        changed = False
        for key in ('session_id', 'task_id'):
            if event.get(key) and event[key] != attempt.get(key):
                attempt[key] = event[key]
                changed = True
        status = event.get('status')
        if kind in ('approval.request', 'approval.requested'):
            approval = event.get('data', {})
            node['approval'] = approval
            status = 'waiting_approval'
            changed = True
        if kind == 'workflow.agent_dispatch' and not attempt.get('native_dispatch_started'):
            attempt['native_dispatch_started'] = True
            changed = True
        if kind == 'usage.update' and (usage := event.get('data')):
            metadata = attempt.setdefault('metadata', {})
            previous = metadata.get('usage', {})
            updated = {**previous, **usage}
            for scope in ('turn', 'session'):
                if scope in previous and scope in usage:
                    updated[scope] = {**previous[scope], **usage[scope]}
            if updated != previous:
                metadata['usage'] = updated
                changed = True
        if status in ACTIVE and node['status'] != status:
            node['status'] = attempt['status'] = run['status'] = status
            if status == 'running':
                node['approval'] = None
            changed = True
        data = {**event, 'node_id': node_id, 'attempt_id': attempt_id}
        if changed:
            self._save(run, revision, 'agent.event', **data)
        elif self.store.agent_event(run, revision, data):
            self.notify()

    def _failed(self, project_id, execution_id, spec, attempt_id, error):
        if (current := self._active_attempt(project_id, execution_id, spec.id, attempt_id)) is None:
            return
        run, revision, state = current
        _attempt_state(state, 'failed', error=error)
        attempt = state['attempts'][-1]
        retries = state.get('auto_retries', 0)
        needs_confirmation = spec.type == 'agent' and bool(attempt.get('native_dispatch_started') or attempt.get('task_id'))
        if needs_confirmation:
            state['retry_requires_confirmation'] = True
        if retries < spec.strategy.max_retries and not needs_confirmation:
            state.update(status='ready', auto_retries=retries + 1, revision_feedback=attempt['feedback'])
            if 'revision_from' in attempt:
                state['revision_from'] = attempt['revision_from']
            if 'revision_reviews' in attempt:
                state['revision_reviews'] = attempt['revision_reviews']
        elif spec.strategy.on_failure == 'skip':
            state['status'] = 'skipped'
        else:
            _finish(run, 'failed', f'{error} {RETRY_CONFIRMATION}' if needs_confirmation else error)
        if run['status'] in ACTIVE:
            run['status'] = 'running'
        self._save(run, revision, 'node.failed', node_id=spec.id, attempt_id=attempt_id,
                   node_status=state['status'], error=error)

    def _succeeded(self, project_id, execution_id, node_id, attempt_id, value):
        if (current := self._active_attempt(project_id, execution_id, node_id, attempt_id)) is None:
            return
        run, revision, state = current
        output, pending, artifact = value['output'], value['review'], value['artifact']
        attempt = state['attempts'][-1]
        if metadata := value['metadata']:
            if metadata.get('resources'):
                refs = {}
                _add_refs(refs, metadata['resources'])
                metadata = {**metadata, 'resources': list(refs.values())}
            attempt['metadata'] = {**metadata, **attempt.get('metadata', {})}
        state['branch'] = value['branch']
        if pending is not None:
            previous = sum(1 for history in state['attempts'] if history.get('decision') == 'revise')
            review = {**pending, 'revision_count': previous, 'attempt_id': attempt_id}
            attempt.update(status='waiting_review', review=review, output=output)
            state.update(status='waiting_review', review=review, output=output, approval=None)
            run.update(status='waiting_review')
        else:
            _attempt_state(state, 'completed', output=output)
            run['status'] = 'running'
        if artifact is not None:
            run['artifacts'].append(artifact['id'])
        self._save(run, revision, f"node.{state['status']}", artifact=artifact, node_id=node_id,
                   attempt_id=attempt_id, node_status=state['status'], artifact_id=artifact and artifact['id'])

    def _complete(self, run, revision, definition):
        states = run['nodes']
        if any(node['status'] not in SETTLED for node in states.values()):
            _finish(run, 'failed', '没有可调度的节点，但工作流尚未完成。')
            self._save(run, revision, 'run.failed', error=run['error'])
            return
        ends = {node.id: states[node.id]['output'] for node in definition.nodes
                if node.type == 'end' and states[node.id]['status'] == 'completed'}
        if not ends:
            _finish(run, 'failed', '本次执行未到达任何结束节点。')
            self._save(run, revision, 'run.failed', error=run['error'])
            return
        try:
            outputs = self._context(run).materialize(definition.outputs)
        except WorkbenchError as exc:
            _finish(run, 'failed', exc.detail)
            self._save(run, revision, 'run.failed', error=exc.detail)
            return
        _finish(run, 'completed')
        artifacts = [item for key in run['artifacts']
                     if (item := self.store.artifact(run['project_id'], key)[0])['status'] != 'outdated']
        resources = _refs(run, states)
        for artifact in artifacts:
            _add_refs(resources, artifact.get('resources'))
        counts = dict(completed=0, skipped=0, attempts=0, agent_attempts=0)
        agent_nodes = {node.id for node in definition.nodes if node.type == 'agent'}
        for node_id, node in states.items():
            counts[node['status']] += 1
            counts['attempts'] += len(node['attempts'])
            if node_id in agent_nodes:
                counts['agent_attempts'] += len(node['attempts'])
        duration = datetime.fromisoformat(run['finished_at']) - datetime.fromisoformat(run['created_at'])
        output = outputs if definition.outputs else next(iter(ends.values())) if len(ends) == 1 else ends
        agent_usage = _agent_usage(attempt for key in agent_nodes for attempt in states[key]['attempts'])
        run['result'] = dict(status='completed', output=output, outputs=outputs,
                             artifacts=[item['id'] for item in artifacts], agent_usage=agent_usage,
                             resources=list(resources.values()), statistics=counts, duration_seconds=duration.total_seconds(),
                             skipped_nodes=[key for key, node in states.items() if node['status'] == 'skipped'],
                             failed_nodes=[key for key, node in states.items() if node['error'] is not None])
        self._save(run, revision, 'run.completed')

    def control(self, project_id: str, execution_id: str, action: str, payload: dict) -> dict:
        run, revision = self.store.run(project_id, execution_id)
        if _has_unsupported_snapshot(run):
            raise WorkbenchError(409, UNSUPPORTED_RESOURCE_NODE)
        status = run['status']
        data = {}
        outdated = None
        if action == 'pause':
            if status not in {'pending', *ACTIVE} or run['pause_requested']:
                raise conflict()
            if self._current(run, ACTIVE):
                run['pause_requested'] = True
                data['pause_requested'] = True
            else:
                run['status'] = 'paused'
        elif action == 'resume':
            if status == 'paused':
                run['status'] = 'pending'
            elif not run['pause_requested'] or status not in ACTIVE:
                raise conflict()
            run['pause_requested'] = False
        elif action == 'cancel':
            if status in TERMINAL:
                raise conflict()
            self._cancel(run)
        elif action == 'retry':
            if status not in {'failed', 'interrupted'}:
                raise conflict()
            node_id, node = self._control_node(run, {status}, payload)
            graph = Graph(Definition.model_validate(run['snapshot']))
            last = node['attempts'][-1]
            needs_confirmation = (node.get('retry_requires_confirmation') or
                                  graph.nodes[node_id].type == 'agent' and
                                  (status == 'interrupted' or last.get('native_dispatch_started') or last.get('task_id')))
            if needs_confirmation and payload.get('confirm_side_effects') is not True:
                raise WorkbenchError(409, RETRY_CONFIRMATION)
            outdated = self._rewind(run, graph, node_id, last.get('feedback'), last.get('revision_from'),
                                    last.get('revision_reviews'))
            data.update(node_id=node_id, attempt_id=last['id'])
        elif action == 'review':
            if status != 'waiting_review':
                raise conflict()
            node_id, node = self._control_node(run, {'waiting_review'}, payload)
            data, outdated = self._review(run, node_id, node, payload)
        else:
            raise invalid('未知的工作流控制操作。')
        self._save(run, revision, f'run.{action}', outdated=outdated, **data)
        if run['status'] == 'cancelled' and (job := self.jobs.get(execution_id)) is not None:
            job.cancel()
        self._schedule(run)
        return run

    @classmethod
    def _control_node(cls, run, statuses, payload):
        node_id = payload.get('node_id')
        if node_id is not None and not isinstance(node_id, str):
            raise invalid('节点 ID 格式不正确。')
        if (current := cls._current(run, statuses, node_id)) is None:
            raise conflict()
        requested = payload.get('attempt_id')
        if requested is not None and requested != current[1]['attempts'][-1]['id']:
            raise conflict()
        return current

    @staticmethod
    def _cancel(run):
        for node in run['nodes'].values():
            status = node['status']
            if status in {'running', 'waiting_approval', 'waiting_review'}:
                _attempt_state(node, 'cancelled', output=node['output'])
            elif status in {'pending', 'ready'}:
                node['status'] = 'cancelled'
        _finish(run, 'cancelled')

    @staticmethod
    def _rewind(run, graph, node_id, feedback, revision_from=None, revision_reviews=None):
        outdated = graph.descendants(node_id)
        for key in outdated:
            _reset(run['nodes'][key])
        if feedback is not None:
            run['nodes'][node_id]['revision_feedback'] = feedback
        if revision_from is not None:
            run['nodes'][node_id]['revision_from'] = revision_from
        if revision_reviews:
            run['nodes'][node_id]['revision_reviews'] = revision_reviews
        run.update(status='pending', pause_requested=False, result=None, error=None, finished_at=None)
        return outdated

    def _review(self, run, node_id, node, payload):
        decision = payload.get('decision')
        if decision not in ('approve', 'edit', 'revise', 'reject', 'cancel'):
            raise invalid('请选择有效的审阅操作。')
        review = node['review']
        if decision != 'cancel' and review.get('actions') is not None and decision not in review['actions']:
            raise invalid('此节点不允许该审阅操作。')
        attempt = node['attempts'][-1]
        data = dict(node_id=node_id, attempt_id=attempt['id'], decision=decision)
        feedback = payload.get('feedback')
        if feedback is not None and not isinstance(feedback, str):
            raise invalid('审阅意见必须是文本。')
        attempt.update(decision=decision, reviewer_feedback=feedback)
        if decision in ('approve', 'edit', 'revise') and feedback and feedback.strip():
            order = run.get('review_feedback_order', 0) + 1
            run['review_feedback_order'] = attempt['review_feedback_order'] = order
        if decision == 'cancel':
            self._cancel(run)
        elif decision == 'reject':
            error = feedback or '作者拒绝了审阅结果。'
            _attempt_state(node, 'failed', output=node['output'], error=error)
            _finish(run, 'failed', error)
        elif decision == 'revise':
            source = review.get('revision_node')
            if not source or not feedback or not feedback.strip():
                raise invalid('退回修改需要指定上游 Agent 并填写意见。')
            if review['revision_count'] >= review['max_revisions']:
                raise WorkbenchError(409, '已达到此节点的最大退回次数。')
            graph = Graph(Definition.model_validate(run['snapshot']))
            if (source not in graph.nodes or graph.nodes[source].type != 'agent'
                    or source not in graph.active_ancestors(node_id, run['nodes'])):
                raise WorkbenchError(409, '退回节点不是已完成的上游 Agent。')
            _attempt_state(node, 'completed', output=node['output'])
            data['revision_node'] = source
            previous = None
            draft = run['nodes'][source]['attempts'][-1]
            revision_reviews = [*draft.get('revision_reviews', ()), (node_id, attempt['id'])]
            if draft_revision_prompt(graph.nodes[source].config, source):
                previous = dict(id=draft['id'], same_output=bool(draft['output']) and
                                dump(draft['output']) == dump(review['content']))
            return data, self._rewind(run, graph, source, feedback, previous, revision_reviews)
        else:
            if decision == 'edit' and 'content' not in payload:
                raise invalid('缺少编辑后的审阅内容。')
            _attempt_state(node, 'completed', output=payload.get('content', review['content']))
            run.update(status='paused' if run['pause_requested'] else 'pending', pause_requested=False)
        return data, None

    async def stream(self, project_id, execution_id, after):
        while not self.closing:
            changed = self.changed
            rows = self.store.events(execution_id, after)
            if rows:
                for event in rows:
                    after = event['seq']
                    yield f'id: {after}\ndata: {dump(event)}\n\n'
                continue
            run, _ = self.store.run(project_id, execution_id)
            if run['status'] in TERMINAL:
                return
            try:
                await asyncio.wait_for(changed.wait(), 15)
            except TimeoutError:
                yield ': keep-alive\n\n'
