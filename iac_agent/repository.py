"""Transactional SQLite persistence and idempotency for generation runs."""

from contextlib import closing, contextmanager
import hashlib
import json
from pathlib import Path
import sqlite3
import uuid
from .conversation import conversation
from .contracts import MAX_ANSWERS, TERMINAL, RequestError, snapshot, submission


def _encode(value) -> str:
    return json.dumps(value, sort_keys=True, ensure_ascii=False)


class RunStore:
    def __init__(self, path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with closing(self._connect()) as conn, conn:
            conn.execute("PRAGMA journal_mode=WAL")
            conn.executescript("""
                CREATE TABLE IF NOT EXISTS runs (
                    id TEXT PRIMARY KEY,
                    payload TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS idempotency (
                    scope TEXT NOT NULL,
                    key TEXT NOT NULL,
                    body_sha TEXT NOT NULL,
                    response TEXT NOT NULL,
                    PRIMARY KEY (scope, key)
                );
                CREATE TABLE IF NOT EXISTS run_trace_links (
                    run_id TEXT NOT NULL,
                    job INTEGER NOT NULL,
                    payload TEXT NOT NULL,
                    PRIMARY KEY (run_id, job)
                );
            """)

    def _connect(self):
        return sqlite3.connect(self.path, timeout=15)

    def trace_link(self, run_id, job, value=None):
        """IDs only; separate metadata must not change a run's optimistic version."""
        with closing(self._connect()) as conn, conn:
            if value:
                conn.execute('INSERT OR REPLACE INTO run_trace_links VALUES (?, ?, ?)',
                             (run_id, job, _encode(value)))
            row = conn.execute('SELECT payload FROM run_trace_links WHERE run_id=? AND job=?',
                               (run_id, job)).fetchone()
            return json.loads(row[0]) if row else {}

    @contextmanager
    def _write(self):
        with closing(self._connect()) as conn, conn:
            conn.execute("BEGIN IMMEDIATE")
            yield conn

    @staticmethod
    def _read(conn, run_id):
        row = conn.execute(
            "SELECT payload FROM runs WHERE id = ?", (run_id,)
        ).fetchone()
        if not row:
            raise RequestError(404, "RUN_NOT_FOUND", "Không tìm thấy run.")
        return json.loads(row[0])

    @staticmethod
    def _save(conn, run):
        conn.execute(
            "UPDATE runs SET payload = ? WHERE id = ?", (_encode(run), run["run_id"])
        )

    def get(self, run_id):
        with closing(self._connect()) as conn:
            return self._read(conn, run_id)

    def unfinished(self):
        with closing(self._connect()) as conn:
            return [
                run
                for (payload,) in conn.execute("SELECT payload FROM runs")
                if (run := json.loads(payload))["status"]
                not in TERMINAL | {"WAITING_FOR_INPUT"}
            ]

    @staticmethod
    def _existing(conn, scope, key, digest):
        if key is None:
            return None
        row = conn.execute(
            "SELECT body_sha, response FROM idempotency WHERE scope = ? AND key = ?",
            (scope, key),
        ).fetchone()
        if row is None:
            return None
        if row[0] != digest:
            raise RequestError(
                409,
                "IDEMPOTENCY_CONFLICT",
                "Idempotency-Key đã được dùng cho nội dung khác.",
            )
        return json.loads(row[1])

    @staticmethod
    def _remember(conn, scope, key, digest, response):
        if key is not None:
            conn.execute(
                "INSERT INTO idempotency VALUES (?, ?, ?, ?)",
                (scope, key, digest, _encode(response)),
            )

    def create(self, text, key):
        digest = hashlib.sha256(_encode(text).encode()).hexdigest()
        with self._write() as conn:
            if (old := self._existing(conn, "create", key, digest)) is not None:
                return old, False
            run_id = uuid.uuid4().hex
            run = {
                "run_id": run_id,
                "run_version": 1,
                "job": 1,
                "status": "RECEIVED",
                "stage": "RECEIVED",
                "text": text,
                "answers": [],
                "messages": [{"role": "user", "text": text}],
            }
            conn.execute("INSERT INTO runs VALUES (?, ?)", (run_id, _encode(run)))
            response = submission(run)
            self._remember(conn, "create", key, digest, response)
            return response, True

    def answer(self, run_id, body, key):
        scope = f"answer:{run_id}"
        digest = hashlib.sha256(_encode(body).encode()).hexdigest()
        with self._write() as conn:
            if (old := self._existing(conn, scope, key, digest)) is not None:
                return old, False, 0
            run = self._read(conn, run_id)
            if (
                run["status"] != "WAITING_FOR_INPUT"
                or run["run_version"] != body["expected_run_version"]
                or run["question_set"]["id"] != body["question_set_id"]
            ):
                raise RequestError(
                    409,
                    "STALE_QUESTIONS",
                    "Bộ câu hỏi đã đổi. Tải lại run trước khi gửi.",
                )
            allowed = {question["id"] for question in run["question_set"]["questions"]}
            if not {answer["question_id"] for answer in body["answers"]} <= allowed:
                raise RequestError(
                    400, "INVALID_ANSWER", "Câu trả lời phải thuộc bộ câu hỏi đang chờ."
                )
            if len(run["answers"]) + len(body["answers"]) > MAX_ANSWERS:
                raise RequestError(
                    409,
                    "ANSWER_LIMIT",
                    "Run đã đạt giới hạn số câu trả lời. Tạo run với yêu cầu đầy đủ hơn.",
                )
            reply = "\n".join(answer["value"] for answer in body["answers"])
            run["messages"] = [*conversation(run), {"role": "user", "text": reply}]
            run["answers"].extend(body["answers"])
            run["status"] = run["stage"] = "RECEIVED"
            run["run_version"] += 1
            run["job"] += 1
            del run["question_set"]
            self._save(conn, run)
            response = submission(run)
            self._remember(conn, scope, key, digest, response)
            return response, True, run["job"]

    def update(self, run_id, job, data):
        with self._write() as conn:
            run = self._read(conn, run_id)
            if run["job"] != job or run["status"] in TERMINAL | {"WAITING_FOR_INPUT"}:
                return False
            run.update(data)
            run["run_version"] += 1
            self._save(conn, run)
            return True

    def saved_chat(self, run_id: str, body: dict, key: str | None):
        digest = hashlib.sha256(_encode(body).encode()).hexdigest()
        with closing(self._connect()) as conn:
            return self._existing(conn, f"chat:{run_id}", key, digest)

    def append_chat(
        self, run_id: str, body: dict, key: str | None, turns: list[dict]
    ) -> dict:
        scope = f"chat:{run_id}"
        digest = hashlib.sha256(_encode(body).encode()).hexdigest()
        with self._write() as conn:
            run = self._read(conn, run_id)
            if self._existing(conn, scope, key, digest) is not None:
                return snapshot(run)
            if run["run_version"] != body["expected_run_version"]:
                raise RequestError(
                    409,
                    "STALE_CONVERSATION",
                    "The conversation changed. Reload and try again.",
                )
            run["messages"] = [*conversation(run), *turns]
            run["run_version"] += 1
            self._save(conn, run)
            self._remember(conn, scope, key, digest, submission(run))
            return snapshot(run)
