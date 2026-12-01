"""SQLite adapter, coexisting with the legacy run tables in the same database.

Revisions are append-only. BEGIN IMMEDIATE makes the version check and insert a
single operation. Ownership is supplied by the application, never by upload JSON.
"""

from contextlib import closing
import json
from pathlib import Path
import sqlite3
import uuid

from .domain import ProjectError, Revision, digest


class SQLiteProjectRepository:
    def __init__(self, path: Path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with closing(self._connect()) as connection, connection:
            connection.execute("PRAGMA journal_mode=WAL")
            connection.executescript("""
                CREATE TABLE IF NOT EXISTS projects (
                    id TEXT PRIMARY KEY, owner TEXT NOT NULL, name TEXT NOT NULL,
                    latest_revision INTEGER NOT NULL, created_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS project_revisions (
                    project_id TEXT NOT NULL REFERENCES projects(id), number INTEGER NOT NULL,
                    content_hash TEXT NOT NULL, created_at TEXT NOT NULL, payload TEXT NOT NULL,
                    PRIMARY KEY (project_id, number)
                );
                CREATE TABLE IF NOT EXISTS project_commands (
                    scope TEXT NOT NULL, key TEXT NOT NULL, digest TEXT NOT NULL,
                    response TEXT NOT NULL, PRIMARY KEY (scope, key)
                );
            """)

    def _connect(self):
        connection = sqlite3.connect(self.path, timeout=15)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys=ON")
        return connection

    @staticmethod
    def _project(connection, project_id, owner):
        row = connection.execute("SELECT * FROM projects WHERE id=? AND owner=?", (project_id, owner)).fetchone()
        if row is None:
            raise ProjectError("PROJECT_NOT_FOUND", "Project is unavailable.", status=404)
        return row

    @staticmethod
    def _replay(connection, scope, key, body_hash):
        if key is None:
            return None
        row = connection.execute("SELECT digest, response FROM project_commands WHERE scope=? AND key=?", (scope, key)).fetchone()
        if row is None:
            return None
        if row["digest"] != body_hash:
            raise ProjectError("IDEMPOTENCY_CONFLICT", "Idempotency-Key was used for a different command.", status=409)
        return json.loads(row["response"])

    @staticmethod
    def _remember(connection, scope, key, body_hash, response):
        if key is not None:
            connection.execute("INSERT INTO project_commands VALUES (?, ?, ?, ?)",
                               (scope, key, body_hash, json.dumps(response)))

    @staticmethod
    def _insert(connection, project_id, revision):
        connection.execute("INSERT INTO project_revisions VALUES (?, ?, ?, ?, ?)",
                           (project_id, revision.number, revision.content_hash, revision.created_at,
                            json.dumps(revision.to_dict(), ensure_ascii=False)))

    @staticmethod
    def _snapshot(project, revision):
        return {"project_id": project["id"], "name": project["name"],
                "latest_revision": project["latest_revision"], "created_at": project["created_at"],
                "revision": revision}

    def create(self, name: str, revision: Revision, *, owner: str, key: str | None = None) -> dict:
        scope = f"project:create:{owner}"
        body_hash = digest(json.dumps([name, revision.content_hash]))
        with closing(self._connect()) as connection, connection:
            connection.execute("BEGIN IMMEDIATE")
            if (saved := self._replay(connection, scope, key, body_hash)) is not None:
                return saved
            project_id = uuid.uuid4().hex
            connection.execute("INSERT INTO projects VALUES (?, ?, ?, ?, ?)",
                               (project_id, owner, name, 1, revision.created_at))
            self._insert(connection, project_id, revision)
            result = self._snapshot(self._project(connection, project_id, owner), revision.to_dict())
            self._remember(connection, scope, key, body_hash, result)
            return result

    def get(self, project_id: str, *, owner: str, revision: int | None = None) -> dict:
        with closing(self._connect()) as connection:
            project = self._project(connection, project_id, owner)
            row = connection.execute("SELECT payload FROM project_revisions WHERE project_id=? AND number=?",
                                     (project_id, revision if revision is not None else project["latest_revision"])).fetchone()
            if row is None:
                raise ProjectError("REVISION_NOT_FOUND", "Revision is unavailable.", status=404)
            return self._snapshot(project, json.loads(row["payload"]))

    def history(self, project_id: str, *, owner: str) -> list[dict]:
        with closing(self._connect()) as connection:
            self._project(connection, project_id, owner)
            return [dict(row) for row in connection.execute(
                "SELECT number, content_hash, created_at FROM project_revisions WHERE project_id=? ORDER BY number",
                (project_id,))]

    def append(self, project_id: str, expected_revision: int, revision: Revision,
               *, owner: str, key: str | None = None) -> dict:
        scope = f"project:revise:{owner}:{project_id}"
        body_hash = digest(json.dumps([expected_revision, revision.content_hash]))
        with closing(self._connect()) as connection, connection:
            connection.execute("BEGIN IMMEDIATE")
            project = self._project(connection, project_id, owner)
            if (saved := self._replay(connection, scope, key, body_hash)) is not None:
                return saved
            if project["latest_revision"] != expected_revision:
                raise ProjectError("STALE_REVISION", "Project changed. Reload before applying this changeset.", status=409)
            if revision.parent != expected_revision or revision.number != expected_revision + 1:
                raise ValueError("Invalid revision sequence")
            self._insert(connection, project_id, revision)
            connection.execute("UPDATE projects SET latest_revision=? WHERE id=?", (revision.number, project_id))
            result = self._snapshot(self._project(connection, project_id, owner), revision.to_dict())
            self._remember(connection, scope, key, body_hash, result)
            return result
