"""Persist local runs and hand work to a bounded background executor."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import closing, contextmanager
import hashlib
import json
import logging
from pathlib import Path
import sqlite3
from time import monotonic
import uuid

from .conversation import assistant_turn, conversation
from .providers import AgentError
from .workflow import check_input

TERMINAL = {"SUCCEEDED", "FAILED"}
MAX_REQUEST_LENGTH = 8000
MAX_ANSWERS = 20


class RequestError(Exception):
    def __init__(self, status, code, message):
        super().__init__(message)
        self.status, self.code = status, code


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
            """)

    def _connect(self):
        return sqlite3.connect(self.path, timeout=15)

    @contextmanager
    def _write(self):
        with closing(self._connect()) as conn, conn:
            conn.execute("BEGIN IMMEDIATE")
            yield conn

    @staticmethod
    def _read(conn, run_id):
        row = conn.execute("SELECT payload FROM runs WHERE id = ?", (run_id,)).fetchone()
        if not row:
            raise RequestError(404, "RUN_NOT_FOUND", "Không tìm thấy run.")
        return json.loads(row[0])

    @staticmethod
    def _save(conn, run):
        conn.execute("UPDATE runs SET payload = ? WHERE id = ?", (_encode(run), run["run_id"]))

    def get(self, run_id):
        with closing(self._connect()) as conn:
            return self._read(conn, run_id)

    def unfinished(self):
        with closing(self._connect()) as conn:
            return [run for (payload,) in conn.execute("SELECT payload FROM runs")
                    if (run := json.loads(payload))["status"] not in TERMINAL | {"WAITING_FOR_INPUT"}]

    @staticmethod
    def _existing(conn, scope, key, digest):
        if key is None:
            return None
        row = conn.execute("SELECT body_sha, response FROM idempotency WHERE scope = ? AND key = ?",
                           (scope, key)).fetchone()
        if row is None:
            return None
        if row[0] != digest:
            raise RequestError(409, "IDEMPOTENCY_CONFLICT", "Idempotency-Key đã được dùng cho nội dung khác.")
        return json.loads(row[1])

    @staticmethod
    def _remember(conn, scope, key, digest, response):
        if key is not None:
            conn.execute("INSERT INTO idempotency VALUES (?, ?, ?, ?)", (scope, key, digest, _encode(response)))

    def create(self, text, key):
        digest = hashlib.sha256(_encode(text).encode()).hexdigest()
        with self._write() as conn:
            if (old := self._existing(conn, "create", key, digest)) is not None:
                return old, False
            run_id = uuid.uuid4().hex
            run = {"run_id": run_id, "run_version": 1, "job": 1, "status": "RECEIVED", "stage": "RECEIVED",
                   "text": text, "answers": [], "messages": [{"role": "user", "text": text}]}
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
            if (run["status"] != "WAITING_FOR_INPUT" or run["run_version"] != body["expected_run_version"]
                    or run["question_set"]["id"] != body["question_set_id"]):
                raise RequestError(409, "STALE_QUESTIONS", "Bộ câu hỏi đã đổi. Tải lại run trước khi gửi.")
            allowed = {question["id"] for question in run["question_set"]["questions"]}
            if not {answer["question_id"] for answer in body["answers"]} <= allowed:
                raise RequestError(400, "INVALID_ANSWER", "Câu trả lời phải thuộc bộ câu hỏi đang chờ.")
            if len(run["answers"]) + len(body["answers"]) > MAX_ANSWERS:
                raise RequestError(409, "ANSWER_LIMIT", "Run đã đạt giới hạn số câu trả lời. Tạo run với yêu cầu đầy đủ hơn.")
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

    def append_chat(self, run_id: str, body: dict, key: str | None, turns: list[dict]) -> dict:
        scope = f"chat:{run_id}"
        digest = hashlib.sha256(_encode(body).encode()).hexdigest()
        with self._write() as conn:
            run = self._read(conn, run_id)
            if self._existing(conn, scope, key, digest) is not None:
                return snapshot(run)
            if run["run_version"] != body["expected_run_version"]:
                raise RequestError(409, "STALE_CONVERSATION", "The conversation changed. Reload and try again.")
            run["messages"] = [*conversation(run), *turns]
            run["run_version"] += 1
            self._save(conn, run)
            self._remember(conn, scope, key, digest, submission(run))
            return snapshot(run)


def submission(run):
    return {key: run[key] for key in ("run_id", "status", "run_version")}


def snapshot(run):
    keys = ("run_id", "run_version", "status", "stage", "requirements", "question_set", "assumptions", "report", "error")
    result = {key: run[key] for key in keys if key in run}
    result["messages"] = conversation(run)
    if run["status"] == "SUCCEEDED":
        base = f"/api/v1/runs/{run['run_id']}/artifacts/"
        result["artifacts"] = {name: base + name for name in run["files"]}
        result["artifacts"]["terraform.zip"] = base + "terraform.zip"
    return result


def normalize_input(text, maximum):
    if type(text) is not str or not 1 <= len(text.strip()) <= maximum or "\0" in text:
        raise RequestError(400, "INVALID_INPUT", f"Nội dung phải có từ 1 đến {maximum} ký tự.")
    try:
        check_input(text)
    except AgentError as error:
        raise RequestError(400, error.code, str(error)) from None
    return text.strip()


class RunService:
    def __init__(self, store: RunStore, workflow, *, workers=2, telemetry=None):
        self.store = store
        self.workflow = workflow
        self.telemetry = telemetry
        self.executor = ThreadPoolExecutor(max_workers=workers, thread_name_prefix="iac-run")
        for run in store.unfinished():
            self._submit(run["run_id"], run["job"])

    def close(self):
        self.executor.shutdown(wait=True)
        if self.telemetry:
            self.telemetry.close()

    def _submit(self, run_id, job):
        self.executor.submit(self._process, run_id, job)

    def create(self, body, key):
        if set(body) != {"text"}:
            raise RequestError(400, "INVALID_INPUT", "Body phải chứa đúng trường text.")
        accepted, created = self.store.create(normalize_input(body["text"], MAX_REQUEST_LENGTH), key)
        if created:
            self._submit(accepted["run_id"], 1)
        return accepted

    def answer(self, run_id, body, key):
        if set(body) != {"question_set_id", "expected_run_version", "answers"}:
            raise RequestError(400, "INVALID_ANSWER", "Thiếu phiên bản run, bộ câu hỏi hoặc câu trả lời.")
        if (type(body["question_set_id"]) is not str or not 1 <= len(body["question_set_id"]) <= 64
                or type(body["expected_run_version"]) is not int or body["expected_run_version"] < 1
                or type(body["answers"]) is not list or not 1 <= len(body["answers"]) <= 3):
            raise RequestError(400, "INVALID_ANSWER", "Kiểm tra định dạng phiên bản và gửi từ một đến ba câu trả lời.")
        normalized = []
        ids = set()
        for answer in body["answers"]:
            if type(answer) is not dict or set(answer) != {"question_id", "value"}:
                raise RequestError(400, "INVALID_ANSWER", "Mỗi câu trả lời phải có question_id và value.")
            question_id = answer["question_id"]
            if type(question_id) is not str or not 1 <= len(question_id) <= 64 or question_id in ids:
                raise RequestError(400, "INVALID_ANSWER", "Mỗi câu hỏi chỉ nhận một câu trả lời trong cùng request.")
            ids.add(question_id)
            normalized.append({"question_id": question_id, "value": normalize_input(answer["value"], 1000)})
        accepted, created, job = self.store.answer(run_id, dict(body, answers=normalized), key)
        if created:
            self._submit(run_id, job)
        return accepted

    def _process(self, run_id, job):
        run = self.store.get(run_id)
        if run["job"] != job or run["status"] in TERMINAL | {"WAITING_FOR_INPUT"}:
            return
        started = monotonic()
        stages = []

        def progress(stage, details=None):
            if self.telemetry:
                stages.append({"stage": stage, "elapsed_ms": round((monotonic() - started) * 1000)})
            self.store.update(run_id, job, {"status": stage, "stage": stage} | (details or {}))

        try:
            result = self.workflow.run(run["text"], run["answers"], progress, frozen=run.get("requirements"))
            if result["status"] == "WAITING_FOR_INPUT":
                result["question_set"] = {"id": uuid.uuid4().hex, "questions": result.pop("questions")}
        except AgentError as error:
            result = {"status": "FAILED", "error": {"code": error.code, "message": str(error),
                                                   "retryable": error.retryable}}
        except Exception as error:
            logging.error("Run %s failed with %s", run_id, type(error).__name__)
            result = {"status": "FAILED", "error": {"code": "PIPELINE_ERROR", "message": "Pipeline gặp lỗi nội bộ."}}
        reply = assistant_turn(result)
        if reply is not None:
            result["messages"] = [*conversation(run), reply]
        self.store.update(run_id, job, result)
        if self.telemetry:
            report = result.get("report", {})
            self.telemetry.record({
                "run_id": run_id, "provider": self.workflow.provider, "status": result["status"],
                "elapsed_ms": round((monotonic() - started) * 1000), "stages": stages,
                "attempts": report.get("attempts", 0), "error_code": result.get("error", {}).get("code"),
            })
