import json
import os
import sqlite3
from contextlib import suppress
from pathlib import Path
from uuid import uuid4

from ..errors import WorkbenchError
from ..files import checked
from ..models import utcnow
from .definition import Definition

_SCHEMA = '''
CREATE TABLE IF NOT EXISTS definitions (
    project_id TEXT NOT NULL, id TEXT NOT NULL, updated_at TEXT NOT NULL, data TEXT NOT NULL,
    PRIMARY KEY (project_id, id)
);
CREATE INDEX IF NOT EXISTS definitions_by_project ON definitions(project_id, updated_at DESC);
CREATE TABLE IF NOT EXISTS runs (
    id TEXT PRIMARY KEY, project_id TEXT NOT NULL, workflow_id TEXT NOT NULL,
    status TEXT NOT NULL, created_at TEXT NOT NULL, revision INTEGER NOT NULL DEFAULT 0, data TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS runs_by_project ON runs(project_id, created_at DESC);
CREATE INDEX IF NOT EXISTS runs_by_status ON runs(status);
CREATE TABLE IF NOT EXISTS run_events (
    seq INTEGER PRIMARY KEY AUTOINCREMENT, execution_id TEXT NOT NULL REFERENCES runs(id),
    time TEXT NOT NULL, kind TEXT NOT NULL, data TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS events_by_run ON run_events(execution_id, seq);
CREATE TABLE IF NOT EXISTS artifacts (
    id TEXT PRIMARY KEY, project_id TEXT NOT NULL, execution_id TEXT NOT NULL REFERENCES runs(id),
    node_id TEXT NOT NULL, attempt_id TEXT NOT NULL, status TEXT NOT NULL,
    created_at TEXT NOT NULL, revision INTEGER NOT NULL DEFAULT 0, data TEXT NOT NULL,
    UNIQUE (execution_id, node_id, attempt_id)
);
CREATE INDEX IF NOT EXISTS artifacts_by_project ON artifacts(project_id, created_at DESC);
'''


def now() -> str:
    return utcnow().isoformat()


def dump(value) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(',', ':'), allow_nan=False)


def conflict() -> WorkbenchError:
    return WorkbenchError(409, '工作流状态已变化，请刷新后重试。')


class WorkflowStore:
    def __init__(self, directory: Path):
        self.directory = directory
        self._db: sqlite3.Connection | None = None

    def open(self):
        if self._db is not None:
            return
        self.directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        path = self.directory / 'workflows.sqlite3'
        with suppress(FileExistsError):
            os.close(os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600))
        checked(path, directory=False)
        db = sqlite3.connect(path, timeout=2)
        db.row_factory = sqlite3.Row
        try:
            db.execute('PRAGMA foreign_keys = ON')
            db.execute('PRAGMA journal_mode = WAL')
            db.executescript(_SCHEMA)
        except BaseException:
            db.close()
            raise
        self._db = db

    @property
    def db(self) -> sqlite3.Connection:
        if self._db is None:
            self.open()
        assert self._db is not None
        return self._db

    def close(self):
        if self._db is not None:
            self._db.close()
            self._db = None

    def definitions(self, project_id: str) -> list[Definition]:
        rows = self.db.execute('SELECT data FROM definitions WHERE project_id=? ORDER BY updated_at DESC, id',
                               (project_id,))
        return [Definition.model_validate_json(row['data']) for row in rows]

    def definition(self, project_id: str, workflow_id: str) -> Definition:
        row = self.db.execute('SELECT data FROM definitions WHERE project_id=? AND id=?',
                              (project_id, workflow_id)).fetchone()
        if row is None:
            raise WorkbenchError(404, '未找到该工作流。')
        return Definition.model_validate_json(row['data'])

    def save_definition(self, project_id: str, definition: Definition, workflow_id: str | None = None) -> Definition:
        stamp = utcnow()
        previous = self.definition(project_id, workflow_id) if workflow_id is not None else None
        value = definition.model_copy(update={
            'id': workflow_id if workflow_id is not None else uuid4().hex,
            'project_id': project_id,
            'created_at': previous.created_at if previous is not None else stamp,
            'updated_at': stamp,
        })
        with self.db as db:
            if workflow_id is None:
                db.execute('INSERT INTO definitions VALUES (?,?,?,?)',
                           (project_id, value.id, stamp.isoformat(), value.model_dump_json()))
            elif not db.execute('UPDATE definitions SET data=?, updated_at=? WHERE project_id=? AND id=?',
                                (value.model_dump_json(), stamp.isoformat(), project_id, workflow_id)).rowcount:
                raise WorkbenchError(404, '未找到该工作流。')
        return value

    def delete_definition(self, project_id: str, workflow_id: str):
        with self.db as db:
            if not db.execute('DELETE FROM definitions WHERE project_id=? AND id=?',
                              (project_id, workflow_id)).rowcount:
                raise WorkbenchError(404, '未找到该工作流。')

    def role_references(self, role_id: str) -> dict:
        query = """
            SELECT entry.project_id,entry.id,json_extract(entry.data, ?) AS name,
                   json_group_array(json_extract(node.value, '$.id')) AS nodes {extra}
            FROM {table} entry, json_each(entry.data, ?) node
            WHERE json_extract(node.value, '$.type') = 'agent' AND json_extract(node.value, '$.config.roleId') = ?
            GROUP BY entry.project_id,entry.id ORDER BY entry.{stamp} DESC,entry.id
        """
        workflows, executions = [], []
        for row in self.db.execute(query.format(table='definitions', extra='', stamp='updated_at'),
                                   ('$.name', '$.nodes', role_id)):
            workflows.append(dict(projectId=row['project_id'], id=row['id'], name=row['name'],
                                  nodeIds=json.loads(row['nodes'])))
        for row in self.db.execute(query.format(table='runs', extra=',workflow_id,status', stamp='created_at'),
                                   ('$.snapshot.name', '$.snapshot.nodes', role_id)):
            executions.append(dict(projectId=row['project_id'], id=row['id'], workflowId=row['workflow_id'],
                                   status=row['status'], name=row['name'], nodeIds=json.loads(row['nodes'])))
        active = {'pending', 'running', 'waiting_review', 'waiting_approval', 'paused'}
        return dict(workflows=workflows, executions=executions,
                    activeExecutions=[row for row in executions if row['status'] in active])

    def create_run(self, project_id: str, definition: Definition, inputs: dict, *, role_snapshots=None) -> dict:
        stamp = now()
        run = dict(id=uuid4().hex, workflow_id=definition.id, snapshot=definition.model_dump(mode='json'),
                   project_id=project_id, inputs=inputs, status='pending',
                   nodes={node.id: dict(status='pending', attempts=[], output=None, error=None, review=None)
                          for node in definition.nodes}, artifacts=[], created_at=stamp, updated_at=stamp,
                   finished_at=None, result=None, error=None, pause_requested=False)
        if role_snapshots:
            run['roleSnapshots'] = role_snapshots
        with self.db as db:
            db.execute('INSERT INTO runs (id,project_id,workflow_id,status,created_at,data) VALUES (?,?,?,?,?,?)',
                       (run['id'], project_id, definition.id, run['status'], stamp, dump(run)))
            self._event(db, run['id'], 'run.created', {'status': 'pending'})
        return run

    def run(self, project_id: str, execution_id: str) -> tuple[dict, int]:
        row = self.db.execute('SELECT data,revision FROM runs WHERE project_id=? AND id=?',
                              (project_id, execution_id)).fetchone()
        if row is None:
            raise WorkbenchError(404, '未找到该工作流运行。')
        return json.loads(row['data']), row['revision']

    def runs(self, project_id: str, *, workflow_id=None, status=None, limit=100, offset=0) -> list[dict]:
        sql, args = 'SELECT data FROM runs WHERE project_id=?', [project_id]
        for column, value in (('workflow_id', workflow_id), ('status', status)):
            if value is not None:
                sql += f' AND {column}=?'
                args.append(value)
        rows = self.db.execute(sql + ' ORDER BY created_at DESC, id LIMIT ? OFFSET ?', (*args, limit, offset))
        return [json.loads(row['data']) for row in rows]

    def recoverable(self) -> list[tuple[dict, int]]:
        rows = self.db.execute("SELECT data,revision FROM runs WHERE status IN ('pending','running','waiting_approval')")
        return [(json.loads(row['data']), row['revision']) for row in rows]

    def save_run(self, run: dict, revision: int, kind: str, data: dict, *,
                 artifact: dict | None = None, outdated: set[str] | None = None) -> bool:
        run['updated_at'] = now()
        with self.db as db:
            cursor = db.execute('UPDATE runs SET data=?, status=?, revision=revision+1 '
                                'WHERE id=? AND project_id=? AND revision=?',
                                (dump(run), run['status'], run['id'], run['project_id'], revision))
            if not cursor.rowcount:
                return False
            if artifact is not None:
                db.execute('INSERT INTO artifacts (id,project_id,execution_id,node_id,attempt_id,status,created_at,data) '
                           'VALUES (?,?,?,?,?,?,?,?)',
                           tuple(artifact[key] for key in ('id', 'project_id', 'execution_id', 'node_id',
                                                           'attempt_id', 'status', 'created_at')) + (dump(artifact),))
            if outdated:
                rows = db.execute('SELECT id,node_id,status,data FROM artifacts WHERE execution_id=? '
                                  "AND status != 'outdated'", (run['id'],)).fetchall()
                for row in rows:
                    if row['node_id'] not in outdated:
                        continue
                    if row['status'] in ('applying', 'apply_uncertain'):
                        raise WorkbenchError(409, '不能重跑仍在应用或写入结果未确认的产物。')
                    item = json.loads(row['data'])
                    item.update(status='outdated', updated_at=run['updated_at'])
                    db.execute("UPDATE artifacts SET data=?, status='outdated', revision=revision+1 WHERE id=?",
                               (dump(item), row['id']))
            self._event(db, run['id'], kind, {'status': run['status'], **data})
        return True

    @staticmethod
    def _event(db, execution_id: str, kind: str, data: dict):
        db.execute('INSERT INTO run_events (execution_id,time,kind,data) VALUES (?,?,?,?)',
                   (execution_id, now(), kind, dump(data)))

    def agent_event(self, run: dict, revision: int, data: dict) -> bool:
        with self.db as db:
            return bool(db.execute('INSERT INTO run_events (execution_id,time,kind,data) '
                                   'SELECT id,?,?,? FROM runs WHERE id=? AND revision=?',
                                   (now(), 'agent.event', dump(data), run['id'], revision)).rowcount)

    def events(self, execution_id: str, after: int, limit: int = 200) -> list[dict]:
        rows = self.db.execute('SELECT * FROM run_events WHERE execution_id=? AND seq>? ORDER BY seq LIMIT ?',
                               (execution_id, after, limit))
        events = []
        for row in rows:
            data = json.loads(row['data'])
            event = dict(seq=row['seq'], execution_id=execution_id, time=row['time'], kind=row['kind'], data=data)
            event.update((key, data[key]) for key in ('node_id', 'attempt_id') if key in data)
            events.append(event)
        return events

    def artifacts(self, project_id: str, *, execution_id=None, limit=100, offset=0) -> list[dict]:
        sql, args = 'SELECT data FROM artifacts WHERE project_id=?', [project_id]
        if execution_id is not None:
            sql += ' AND execution_id=?'
            args.append(execution_id)
        rows = self.db.execute(sql + ' ORDER BY created_at DESC, id LIMIT ? OFFSET ?', (*args, limit, offset))
        return [json.loads(row['data']) for row in rows]

    def artifact(self, project_id: str, artifact_id: str) -> tuple[dict, int]:
        row = self.db.execute('SELECT data,revision FROM artifacts WHERE project_id=? AND id=?',
                              (project_id, artifact_id)).fetchone()
        if row is None:
            raise WorkbenchError(404, '未找到该工作流产物。')
        return json.loads(row['data']), row['revision']

    def save_artifact(self, artifact: dict, revision: int, kind: str) -> dict:
        artifact['updated_at'] = now()
        with self.db as db:
            cursor = db.execute('UPDATE artifacts SET data=?,status=?,revision=revision+1 '
                                'WHERE id=? AND project_id=? AND revision=?',
                                (dump(artifact), artifact['status'], artifact['id'], artifact['project_id'], revision))
            if not cursor.rowcount:
                raise conflict()
            self._event(db, artifact['execution_id'], kind,
                        dict(artifact_id=artifact['id'], node_id=artifact['node_id'], status=artifact['status']))
        return artifact

    def recover_applications(self):
        rows = self.db.execute("SELECT data,revision FROM artifacts WHERE status='applying'").fetchall()
        for row in rows:
            artifact = json.loads(row['data'])
            artifact['status'] = 'apply_uncertain'
            self.save_artifact(artifact, row['revision'], 'artifact.apply_uncertain')
