import json
import os
import sqlite3
from contextlib import suppress
from pathlib import Path
from uuid import uuid4

from ..files import checked
from ..errors import WorkbenchError
from ..models import utcnow


ACTIVE = ('starting', 'running', 'waiting_approval', 'cancelling')


def now() -> str:
    return utcnow().isoformat()


def dump(value) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(',', ':'), allow_nan=False)


_SCHEMA = '''
CREATE TABLE IF NOT EXISTS sessions (
    id TEXT PRIMARY KEY, project_id TEXT NOT NULL, provider TEXT NOT NULL, cwd TEXT NOT NULL,
    title TEXT NOT NULL, group_name TEXT NOT NULL, archived INTEGER NOT NULL DEFAULT 0,
    status TEXT NOT NULL DEFAULT 'idle', connected INTEGER NOT NULL DEFAULT 0,
    native_id TEXT, state_key TEXT NOT NULL, active_task TEXT, config TEXT NOT NULL,
    created TEXT NOT NULL, updated TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS by_project ON sessions(project_id, archived, updated);
CREATE TABLE IF NOT EXISTS session_roles (
    sid TEXT PRIMARY KEY REFERENCES sessions(id) ON DELETE CASCADE,
    role_id TEXT, snapshot TEXT NOT NULL, context_state TEXT NOT NULL DEFAULT 'pending'
);
CREATE INDEX IF NOT EXISTS by_session_role ON session_roles(role_id);
CREATE TABLE IF NOT EXISTS workflow_sessions (
    sid TEXT PRIMARY KEY REFERENCES sessions(id) ON DELETE CASCADE,
    workflow_id TEXT NOT NULL, execution_id TEXT NOT NULL, shared_key TEXT, data TEXT NOT NULL,
    UNIQUE (workflow_id, execution_id, shared_key)
);
CREATE TABLE IF NOT EXISTS tasks (
    id TEXT PRIMARY KEY, sid TEXT NOT NULL REFERENCES sessions(id) ON DELETE CASCADE,
    status TEXT NOT NULL, created TEXT NOT NULL, started TEXT, finished TEXT, error TEXT
);
CREATE INDEX IF NOT EXISTS by_session_task ON tasks(sid, created);
CREATE TABLE IF NOT EXISTS events (
    seq INTEGER PRIMARY KEY AUTOINCREMENT, sid TEXT NOT NULL REFERENCES sessions(id) ON DELETE CASCADE,
    task TEXT, time TEXT NOT NULL, kind TEXT NOT NULL, data TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS by_session_event ON events(sid, seq);
CREATE INDEX IF NOT EXISTS by_task_event ON events(sid, task, seq);
CREATE TABLE IF NOT EXISTS approvals (
    sid TEXT NOT NULL REFERENCES sessions(id) ON DELETE CASCADE,
    request_id TEXT NOT NULL, task TEXT NOT NULL, seq INTEGER NOT NULL,
    expires TEXT NOT NULL, data TEXT NOT NULL, PRIMARY KEY(sid,request_id)
);
CREATE TABLE IF NOT EXISTS task_anchors (
    sid TEXT NOT NULL REFERENCES sessions(id) ON DELETE CASCADE,
    task TEXT NOT NULL REFERENCES tasks(id) ON DELETE CASCADE, anchor TEXT NOT NULL, PRIMARY KEY(sid,task)
);
CREATE TABLE IF NOT EXISTS session_fields (
    sid TEXT PRIMARY KEY REFERENCES sessions(id) ON DELETE CASCADE, data TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS settings (
    scope TEXT NOT NULL, provider TEXT NOT NULL, data TEXT NOT NULL, PRIMARY KEY(scope, provider)
);
CREATE TABLE IF NOT EXISTS executables (provider TEXT PRIMARY KEY, path TEXT NOT NULL);
'''
_SESSIONS = """SELECT sessions.*, (SELECT data FROM workflow_sessions WHERE sid=sessions.id) AS workflow,
                      session_roles.snapshot AS role_snapshot, session_roles.context_state AS role_context
               FROM sessions LEFT JOIN session_roles ON session_roles.sid=sessions.id"""


def role_snapshot(row):
    return json.loads(row['role_snapshot']) if row['role_snapshot'] is not None else None


def session(row) -> dict:
    origin = json.loads(row['workflow'])['origin'] if row['workflow'] is not None else None
    result = dict(id=row['id'], projectId=row['project_id'], provider=row['provider'], title=row['title'],
                  group=row['group_name'], archived=bool(row['archived']), cwd=row['cwd'], status=row['status'],
                  connected=bool(row['connected']), hasNativeSession=row['native_id'] is not None,
                  activeTaskId=row['active_task'], createdAt=row['created'], updatedAt=row['updated'],
                  source='workflow' if origin is not None else 'chat')
    if origin is not None:
        result['workflow'] = origin
    if (snapshot := role_snapshot(row)) is not None:
        result['roleSnapshot'] = snapshot
        if snapshot.get('roleTest'):
            result['roleTest'] = True
    return result


def task(row) -> dict:
    return dict(id=row['id'], sessionId=row['sid'], status=row['status'], createdAt=row['created'],
                startedAt=row['started'], finishedAt=row['finished'], error=row['error'])


def event(row) -> dict:
    return dict(seq=row['seq'], sessionId=row['sid'], taskId=row['task'], time=row['time'],
                kind=row['kind'], data=json.loads(row['data']))


class Store:
    def __init__(self, state_dir: Path):
        self.directory = state_dir
        self._db: sqlite3.Connection | None = None

    def open(self):
        self.directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        path = self.directory / 'agents.sqlite3'
        with suppress(FileExistsError):
            os.close(os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600))
        checked(path, directory=False)
        db = sqlite3.connect(path, timeout=2)
        db.row_factory = sqlite3.Row
        try:
            db.execute('PRAGMA foreign_keys = ON')
            db.execute('PRAGMA journal_mode = WAL')
            db.executescript('BEGIN; ' + _SCHEMA)
            self._db = db
            with db:
                self._recover()
        except BaseException:
            self._db = None
            db.close()
            raise

    def close(self):
        if self._db is not None:
            self._db.close()
            self._db = None

    @property
    def db(self):
        if self._db is None:
            self.open()
        return self._db

    def _recover(self):
        sql = "SELECT * FROM sessions WHERE connected = 1 OR status IN (?,?,?,?)"
        for row in list(self.db.execute(sql, ACTIVE)):
            sid, tid = row['id'], row['active_task']
            for item in list(self.db.execute('SELECT request_id FROM approvals WHERE sid=?', (sid,))):
                self._event(sid, tid, 'approval.resolved', dict(requestId=item[0], outcome='interrupted'))
            if tid is not None:
                self._finish(sid, tid, 'failed', '服务已重启；上一次运行中断。', False, 'failed')
            else:
                self._state(sid, None, 'failed' if row['status'] in ACTIVE else 'closed', False)

    def add(self, sid, tid, kind, data):
        with self.db:
            self._event(sid, tid, kind, data)

    def _event(self, sid, tid, kind, data):
        payload = dump(data)
        seq = self.db.execute('INSERT INTO events(sid,task,time,kind,data) VALUES (?,?,?,?,?)',
                              (sid, tid, now(), kind, payload)).lastrowid
        if kind == 'approval.request':
            self.db.execute('INSERT INTO approvals(sid,request_id,task,seq,expires,data) VALUES (?,?,?,?,?,?)',
                            (sid, data['requestId'], tid, seq, data['expiresAt'], payload))
        elif kind == 'approval.resolved':
            self.db.execute('DELETE FROM approvals WHERE sid=? AND request_id=?', (sid, data['requestId']))

    def by_id(self, sid):
        return self.db.execute(_SESSIONS + ' WHERE id = ?', (sid,)).fetchone()

    def get(self, pid, sid):
        row = self.db.execute(_SESSIONS + ' WHERE project_id = ? AND id = ?', (pid, sid)).fetchone()
        if row is None:
            raise WorkbenchError(404, '未找到该 Agent 会话。')
        return row

    def create(self, pid, provider, cwd, title, group, config, *, native=None, state_key=None,
               role_snapshot=None):
        with self.db:
            sid = self._create(pid, provider, cwd, title, group, config, native, state_key)
            if role_snapshot is not None:
                self._create_role(sid, provider, role_snapshot)
        return self.by_id(sid)

    def _create(self, pid, provider, cwd, title, group, config, native=None, state_key=None):
        sid, stamp = uuid4().hex, now()
        self.db.execute('''INSERT INTO sessions(id,project_id,provider,cwd,title,group_name,native_id,state_key,
                        config,created,updated) VALUES (?,?,?,?,?,?,?,?,?,?,?)''',
                        (sid, pid, provider, str(cwd), title, group, native, state_key or sid, dump(config), stamp, stamp))
        return sid

    def _create_role(self, sid, provider, snapshot):
        if snapshot['provider'] != provider:
            raise WorkbenchError(409, '会话 Provider 与角色快照不一致。')
        role_id = None if snapshot.get('draft') else snapshot['role']['id']
        self.db.execute('INSERT INTO session_roles(sid,role_id,snapshot) VALUES (?,?,?)',
                        (sid, role_id, dump(snapshot)))

    def create_workflow(self, pid, provider, cwd, title, values, origin, shared_key, effective, *,
                        role_snapshot=None):
        with self.db as db:
            sid = self._create(pid, provider, cwd, title, '工作流', values)
            db.execute('INSERT INTO workflow_sessions(sid,workflow_id,execution_id,shared_key,data) VALUES (?,?,?,?,?)',
                       (sid, origin['workflow_id'], origin['execution_id'], shared_key,
                        dump(dict(origin=origin, effective=effective))))
            if role_snapshot is not None:
                if role_snapshot['effective'] != effective:
                    raise WorkbenchError(409, '工作流原生配置与角色快照不一致。')
                self._create_role(sid, provider, role_snapshot)
        return self.by_id(sid)

    def role_references(self, role_id):
        rows = self.db.execute('''SELECT sessions.id, project_id, title, status,
                                  (SELECT data FROM workflow_sessions WHERE sid=sessions.id) AS workflow
                                  FROM session_roles JOIN sessions ON sessions.id=session_roles.sid
                                  WHERE role_id=? ORDER BY updated DESC, id''', (role_id,))
        result = []
        for row in rows:
            ref = dict(id=row['id'], projectId=row['project_id'], title=row['title'], status=row['status'])
            if row['workflow'] is not None:
                ref['workflow'] = json.loads(row['workflow'])['origin']
            result.append(ref)
        return result

    def role_context_submitted(self, sid):
        with self.db as db:
            db.execute("UPDATE session_roles SET context_state='submitted' WHERE sid=?", (sid,))

    def role_context_delivered(self, sid, tid, data):
        with self.db as db:
            db.execute("UPDATE session_roles SET context_state='delivered' WHERE sid=?", (sid,))
            self._event(sid, tid, 'role.context', data)

    def shared_workflow(self, pid, workflow_id, execution_id, key):
        return self.db.execute(_SESSIONS + ''' WHERE project_id=? AND id=(
            SELECT sid FROM workflow_sessions WHERE workflow_id=? AND execution_id=? AND shared_key=?
        )''', (pid, workflow_id, execution_id, key)).fetchone()

    def has_tasks(self, sid):
        return self.db.execute('SELECT 1 FROM tasks WHERE sid=? LIMIT 1', (sid,)).fetchone() is not None

    def is_latest_completed_task(self, sid, tid):
        if not tid:
            return False
        latest = self.db.execute("SELECT task FROM events WHERE sid=? AND kind='task.started' ORDER BY seq DESC LIMIT 1",
                                 (sid,)).fetchone()
        return latest is not None and latest['task'] == tid and self.get_task(sid, tid)['status'] == 'completed'

    def fork(self, row, native):
        if self.db.execute('SELECT 1 FROM sessions WHERE project_id=? AND provider=? AND native_id=?',
                           (row['project_id'], row['provider'], native)).fetchone() is not None:
            raise WorkbenchError(409, '原生分叉标识已经绑定到一个会话。')
        return self.create(row['project_id'], row['provider'], row['cwd'], (row['title'][:155] + '（分支）'),
                           row['group_name'], json.loads(row['config']), native=native, state_key=row['state_key'])

    def list(self, pid, *, archived, group, q, limit, offset):
        clauses, values = ['project_id = ?', 'archived = ?'], [pid, archived]
        if group is not None:
            clauses.append('group_name = ?')
            values.append(group)
        if q:
            clauses.append('''(instr(lower(title),lower(?)) OR instr(lower(group_name),lower(?)) OR EXISTS (
                SELECT 1 FROM events WHERE sid = sessions.id AND kind IN ('message.user','text.delta','message.end')
                AND instr(lower(json_extract(data, '$.text')),lower(?))))''')
            values.extend((q, q, q))
        sql = _SESSIONS + ' WHERE ' + ' AND '.join(clauses) + ' ORDER BY updated DESC, id LIMIT ? OFFSET ?'
        return self.db.execute(sql, (*values, limit, offset)).fetchall()

    def groups(self, pid, archived):
        return [row[0] for row in self.db.execute('''SELECT DISTINCT group_name FROM sessions
                WHERE project_id=? AND archived=? AND group_name<>'' ORDER BY group_name''', (pid, archived))]

    def patch(self, sid, *, title=None, group=None, archived=None):
        with self.db as db:
            db.execute('''UPDATE sessions SET title=COALESCE(?,title), group_name=COALESCE(?,group_name),
                archived=COALESCE(?,archived), updated=? WHERE id=?''', (title, group, archived, now(), sid))
        return self.by_id(sid)

    def delete(self, sid):
        with self.db as db:
            db.execute('DELETE FROM sessions WHERE id=?', (sid,))

    def set_native(self, sid, native, cwd):
        with self.db as db:
            db.execute('UPDATE sessions SET native_id=?,cwd=? WHERE id=?', (native, str(cwd), sid))

    def _state(self, sid, tid, status, connected):
        self.db.execute('UPDATE sessions SET status=?,connected=?,active_task=?,updated=? WHERE id=?',
                        (status, connected, tid, now(), sid))
        self._event(sid, tid, 'session.state', dict(status=status, connected=connected, activeTaskId=tid))

    def state(self, sid, status, connected):
        with self.db:
            tid = self.by_id(sid)['active_task']
            if tid is not None:
                self.db.execute('UPDATE tasks SET status=? WHERE id=?', (status, tid))
            self._state(sid, tid, status, connected)

    def start(self, sid, message, connected):
        tid, stamp = uuid4().hex, now()
        with self.db as db:
            db.execute('INSERT INTO tasks(id,sid,status,created,started) VALUES (?,?,?,?,?)',
                       (tid, sid, 'starting', stamp, stamp))
            self._state(sid, tid, 'starting', connected)
            row = self.get_task(sid, tid)
            self._event(sid, tid, 'task.started', task(row))
            self._event(sid, tid, 'message.user', message)
        return row

    def finish(self, sid, tid, status, error, connected, session_status):
        with self.db:
            self._finish(sid, tid, status, error, connected, session_status)

    def _finish(self, sid, tid, status, error, connected, session_status):
        changed = self.db.execute('UPDATE tasks SET status=?,error=?,finished=? WHERE sid=? AND id=? AND finished IS NULL',
                                  (status, error, now(), sid, tid)).rowcount
        if changed:
            self._state(sid, None, session_status, connected)
            self._event(sid, tid, 'task.finished', task(self.get_task(sid, tid)))

    def get_task(self, sid, tid):
        row = self.db.execute('SELECT * FROM tasks WHERE sid=? AND id=?', (sid, tid)).fetchone()
        if row is None:
            raise WorkbenchError(404, '未找到该 Agent 任务。')
        return row

    def save_anchor(self, sid, tid, anchor):
        with self.db as db:
            db.execute('INSERT OR IGNORE INTO task_anchors(sid,task,anchor) VALUES (?,?,?)', (sid, tid, anchor))

    def anchor(self, sid, tid):
        row = self.db.execute('SELECT anchor FROM task_anchors WHERE sid=? AND task=?', (sid, tid)).fetchone()
        return row[0] if row else None

    def has_anchors(self, sid):
        return self.db.execute('SELECT 1 FROM task_anchors WHERE sid=? LIMIT 1', (sid,)).fetchone() is not None

    def save_fields(self, sid, fields):
        with self.db as db:
            db.execute('INSERT OR REPLACE INTO session_fields(sid,data) VALUES (?,?)', (sid, dump(fields)))

    def fields(self, sid):
        row = self.db.execute('SELECT data FROM session_fields WHERE sid=?', (sid,)).fetchone()
        return json.loads(row[0]) if row else []

    def tasks(self, sid, limit, offset):
        return self.db.execute('SELECT * FROM tasks WHERE sid=? ORDER BY created DESC,id LIMIT ? OFFSET ?',
                               (sid, limit, offset)).fetchall()

    def _page(self, sql, params, limit):
        cursor = self.db.execute(sql, (*params, limit + 1))
        selected, size = [], 0
        try:
            for row in cursor:
                size += len(row['data'])
                if len(selected) == limit or (selected and size > 8 * 1024**2):
                    return selected, True
                selected.append(event(row))
            return selected, False
        finally:
            cursor.close()

    def events(self, sid, after, limit):
        return self._page('SELECT * FROM events WHERE sid=? AND seq>? ORDER BY seq LIMIT ?', (sid, after), limit)[0]

    def task_events(self, sid, tid, after, limit):
        return self._page('SELECT * FROM events WHERE sid=? AND task=? AND seq>? ORDER BY seq LIMIT ?',
                          (sid, tid, after), limit)[0]

    def history(self, sid, after, before, latest, limit):
        db = self.db
        # The cursor and pending approvals must describe the same committed snapshot.
        db.execute('BEGIN')
        try:
            if latest:
                events, earlier = self._page('SELECT * FROM events WHERE sid=? ORDER BY seq DESC LIMIT ?', (sid,), limit)
                events.reverse()
            elif before is not None:
                events, earlier = self._page('SELECT * FROM events WHERE sid=? AND seq<? ORDER BY seq DESC LIMIT ?',
                                             (sid, before), limit)
                events.reverse()
            else:
                events = self.events(sid, after, limit)
                earlier = db.execute('SELECT 1 FROM events WHERE sid=? AND seq<=? LIMIT 1', (sid, after)).fetchone() is not None
            result = dict(events=events, nextAfter=events[-1]['seq'] if events else after, hasEarlier=earlier)
            if latest:
                result['asOfSeq'] = result['nextAfter']
                row = self.by_id(sid)
                result['sessionState'] = dict(status=row['status'], connected=bool(row['connected']),
                                              activeTaskId=row['active_task'])
                result['pendingApprovals'] = [{**json.loads(row['data']), 'taskId': row['task']}
                                              for row in db.execute('''SELECT data,task FROM approvals
                                                  WHERE sid=? AND expires>? ORDER BY seq''', (sid, now()))]
            return result
        finally:
            db.rollback()

    def setting(self, scope, provider):
        row = self.db.execute('SELECT data FROM settings WHERE scope=? AND provider=?', (scope, provider)).fetchone()
        return json.loads(row[0]) if row else {}

    def save_settings(self, scope, provider, values):
        with self.db as db:
            db.execute('INSERT OR REPLACE INTO settings(scope,provider,data) VALUES (?,?,?)', (scope, provider, dump(values)))

    def save_session_settings(self, sid, values):
        with self.db as db:
            db.execute('UPDATE sessions SET config=?,updated=? WHERE id=?', (dump(values), now(), sid))

    def executable(self, provider):
        row = self.db.execute('SELECT path FROM executables WHERE provider=?', (provider,)).fetchone()
        return row[0] if row else None

    def save_executable(self, provider, path):
        with self.db as db:
            if path is None:
                db.execute('DELETE FROM executables WHERE provider=?', (provider,))
            else:
                db.execute('INSERT OR REPLACE INTO executables(provider,path) VALUES (?,?)', (provider, str(path)))
