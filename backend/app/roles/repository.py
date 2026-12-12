import os
import sqlite3
from contextlib import closing, contextmanager, suppress
from pathlib import Path

from ..errors import WorkbenchError
from ..files import checked
from .schemas import Role


class RoleRepository:
    def __init__(self, directory: Path):
        self.path = directory / 'roles.sqlite3'

    @contextmanager
    def connection(self):
        self.path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        checked(self.path.parent, directory=True)
        with suppress(FileExistsError):
            os.close(os.open(self.path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600))
        checked(self.path, directory=False)
        with closing(sqlite3.connect(self.path, timeout=2)) as db, db:
            db.execute('CREATE TABLE IF NOT EXISTS roles (id TEXT PRIMARY KEY, data TEXT NOT NULL)')
            yield db

    def list(self) -> list[Role]:
        with self.connection() as db:
            return [Role.model_validate_json(data) for (data,) in db.execute('SELECT data FROM roles')]

    def find(self, role_id: str) -> Role | None:
        with self.connection() as db:
            row = db.execute('SELECT data FROM roles WHERE id=?', (role_id,)).fetchone()
        return Role.model_validate_json(row[0]) if row is not None else None

    def get(self, role_id: str) -> Role:
        if (role := self.find(role_id)) is None:
            raise WorkbenchError(404, '未找到该 Agent 角色；请选择其他角色。')
        return role

    def insert(self, role: Role) -> Role:
        with self.connection() as db:
            if not db.execute('INSERT OR IGNORE INTO roles VALUES (?, ?)',
                              (role.id, role.model_dump_json())).rowcount:
                raise WorkbenchError(409, '角色 ID 已存在；请选择作为新角色导入或确认覆盖。')
        return role

    def replace(self, previous: Role, role: Role) -> Role:
        with self.connection() as db:
            if not db.execute('UPDATE roles SET data=? WHERE id=? AND data=?',
                              (role.model_dump_json(), previous.id, previous.model_dump_json())).rowcount:
                raise WorkbenchError(409, '角色已更改，请重新加载后再试。')
        return role

    def delete(self, role: Role) -> None:
        with self.connection() as db:
            if not db.execute('DELETE FROM roles WHERE id=? AND data=?', (role.id, role.model_dump_json())).rowcount:
                raise WorkbenchError(409, '角色已更改，请重新加载后再试。')
