"""Validate run commands and schedule bounded generation jobs.

Persistence lives in repository; shared API contracts live in contracts.
Imports below preserve the existing RunStore/RequestError entry points.
"""

from concurrent.futures import ThreadPoolExecutor
from contextvars import copy_context
import logging
import os
from threading import Event, Lock, Thread
from time import monotonic
import uuid
from .conversation import assistant_turn, conversation
from .providers import AgentError
from .workflow import check_input
from .budget import Budget, Limits
from .contracts import (
    MAX_ANSWERS,
    MAX_REQUEST_LENGTH,
    TERMINAL,
    RequestError,
    snapshot,
    submission,
)
from .repository import RunStore
from .tracing import observe, current_update, headers as trace_headers, incoming, span

__all__ = [
    "RunService",
    "RunStore",
    "RequestError",
    "snapshot",
    "submission",
    "MAX_ANSWERS",
    "MAX_REQUEST_LENGTH",
    "TERMINAL",
    "normalize_input",
]


def normalize_input(text, maximum):
    if type(text) is not str or not 1 <= len(text.strip()) <= maximum or "\0" in text:
        raise RequestError(
            400, "INVALID_INPUT", f"Nội dung phải có từ 1 đến {maximum} ký tự."
        )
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
        self.budget_limits = Limits.configured()
        self.lease_seconds = int(os.getenv('IAC_JOB_LEASE_SECONDS', '30'))
        if not 3 <= self.lease_seconds <= 600:
            raise ValueError('IAC_JOB_LEASE_SECONDS must be between 3 and 600.')
        self._workers = workers
        self._scheduled = set()
        self._schedule_lock = Lock()
        self._stopping = Event()
        self.executor = ThreadPoolExecutor(
            max_workers=workers, thread_name_prefix="iac-run"
        )
        for run in store.unfinished():
            self._submit(run["run_id"], run["job"])
        self._dispatcher = Thread(target=self._dispatch_loop, name='iac-job-dispatch', daemon=True)
        self._dispatcher.start()

    def _dispatch_loop(self):
        while not self._stopping.wait(1):
            try:
                for run in self.store.unfinished():
                    self._submit(run['run_id'], run['job'])
            except Exception as error:
                logging.warning('Job dispatch unavailable: %s', type(error).__name__)

    def close(self):
        self._stopping.set()
        self._dispatcher.join(timeout=5)
        self.executor.shutdown(wait=True)
        if self.telemetry:
            self.telemetry.close()

    def _submit(self, run_id, job):
        with self._schedule_lock:
            if self._stopping.is_set() or (run_id, job) in self._scheduled or len(self._scheduled) >= self._workers:
                return
            self._scheduled.add((run_id, job))
        link = trace_headers()
        if link:
            self.store.trace_link(run_id, job, link)
        future = self.executor.submit(copy_context().run, self._traced_process, run_id, job, bool(link))
        def done(_future):
            with self._schedule_lock:
                self._scheduled.discard((run_id, job))
        future.add_done_callback(done)

    def _traced_process(self, run_id, job, inherited):
        link = self.store.trace_link(run_id, job) if not inherited else {}
        if link:
            parent, session_id = incoming(link)
            with span('engine.resume', 'agent', parent=parent, session_id=session_id,
                      metadata={'run_id': run_id, 'job': job}):
                self._process(run_id, job)
        else:
            self._process(run_id, job)

    def create(self, body, key):
        if set(body) != {"text"}:
            raise RequestError(400, "INVALID_INPUT", "Body phải chứa đúng trường text.")
        accepted, created = self.store.create(
            normalize_input(body["text"], MAX_REQUEST_LENGTH), key
        )
        if created:
            self._submit(accepted["run_id"], 1)
        return accepted

    def answer(self, run_id, body, key):
        if set(body) != {"question_set_id", "expected_run_version", "answers"}:
            raise RequestError(
                400,
                "INVALID_ANSWER",
                "Thiếu phiên bản run, bộ câu hỏi hoặc câu trả lời.",
            )
        if (
            type(body["question_set_id"]) is not str
            or not 1 <= len(body["question_set_id"]) <= 64
            or type(body["expected_run_version"]) is not int
            or body["expected_run_version"] < 1
            or type(body["answers"]) is not list
            or not 1 <= len(body["answers"]) <= 3
        ):
            raise RequestError(
                400,
                "INVALID_ANSWER",
                "Kiểm tra định dạng phiên bản và gửi từ một đến ba câu trả lời.",
            )
        normalized = []
        ids = set()
        for answer in body["answers"]:
            if type(answer) is not dict or set(answer) != {"question_id", "value"}:
                raise RequestError(
                    400,
                    "INVALID_ANSWER",
                    "Mỗi câu trả lời phải có question_id và value.",
                )
            question_id = answer["question_id"]
            if (
                type(question_id) is not str
                or not 1 <= len(question_id) <= 64
                or question_id in ids
            ):
                raise RequestError(
                    400,
                    "INVALID_ANSWER",
                    "Mỗi câu hỏi chỉ nhận một câu trả lời trong cùng request.",
                )
            ids.add(question_id)
            normalized.append(
                {
                    "question_id": question_id,
                    "value": normalize_input(answer["value"], 1000),
                }
            )
        accepted, created, job = self.store.answer(
            run_id, dict(body, answers=normalized), key
        )
        if created:
            self._submit(run_id, job)
        return accepted

    @observe('engine.run', 'agent')
    def _process(self, run_id, job):
        owner = uuid.uuid4().hex
        execution = self.store.claim_job(run_id, job, owner, self.lease_seconds,
                                         Budget(self.budget_limits).snapshot())
        if execution is None:
            return
        budget = Budget(self.budget_limits, execution.get('budget'),
                        lambda value: self.store.save_execution(run_id, job, owner, budget=value))
        stopped = Event()
        def heartbeat():
            while not stopped.wait(self.lease_seconds / 3):
                try:
                    if not self.store.renew_job(run_id, job, owner, self.lease_seconds):
                        return
                except Exception:
                    return
        keeper = Thread(target=heartbeat, name='iac-job-lease', daemon=True)
        keeper.start()
        try:
            with budget.activate():
                self._run_claimed(run_id, job, owner, execution, budget)
        finally:
            stopped.set()
            keeper.join(timeout=5)
            self.store.release_job(run_id, job, owner)

    def _run_claimed(self, run_id, job, owner, execution, budget):
        run = self.store.get(run_id)
        if run["job"] != job or run["status"] in TERMINAL | {"WAITING_FOR_INPUT"}:
            return
        started = monotonic()
        stages = []

        def progress(stage, details=None):
            budget.check()
            if self.telemetry:
                stages.append(
                    {
                        "stage": stage,
                        "elapsed_ms": round((monotonic() - started) * 1000),
                    }
                )
            if not self.store.update(run_id, job, {"status": stage, "stage": stage} | (details or {}), owner=owner):
                raise AgentError('JOB_LEASE_LOST', 'Job ownership changed; no further work was authorized.')

        try:
            budget.check()
            options = {'frozen': run.get('requirements')}
            if getattr(self.workflow, 'supports_checkpoints', False):
                options.update(checkpoint=execution.get('checkpoint'),
                    checkpoint_callback=lambda value: self.store.save_execution(
                        run_id, job, owner, checkpoint=value, budget=budget.snapshot()))
            result = self.workflow.run(run['text'], run['answers'], progress, **options)
            budget.check()
            if result["status"] == "WAITING_FOR_INPUT":
                result["question_set"] = {
                    "id": uuid.uuid4().hex,
                    "questions": result.pop("questions"),
                }
        except AgentError as error:
            result = {
                "status": "FAILED",
                "error": {
                    "code": error.code,
                    "message": str(error),
                    "retryable": error.retryable,
                },
            }
        except Exception as error:
            logging.error("Run %s failed with %s", run_id, type(error).__name__)
            result = {
                "status": "FAILED",
                "error": {
                    "code": "PIPELINE_ERROR",
                    "message": "Pipeline gặp lỗi nội bộ.",
                },
            }
        reply = assistant_turn(result)
        if reply is not None:
            result["messages"] = [*conversation(run), reply]
        try:
            self.store.save_execution(run_id, job, owner, budget=budget.snapshot())
        except AgentError:
            return  # A newer worker owns the job; this worker cannot publish.
        if not self.store.update(run_id, job, result, owner=owner):
            return
        current_update(output={'run_id': run_id, 'status': result['status'], 'report': result.get('report'),
                       'error': result.get('error')}, metadata={'run_id': run_id, 'job': job, 'execution_budget': budget.snapshot()},
                       **({'level': 'ERROR', 'status_message': result['error']['code']} if result.get('error') else {}))
        if self.telemetry:
            report = result.get("report", {})
            self.telemetry.record(
                {
                    "run_id": run_id,
                    "provider": self.workflow.provider,
                    "status": result["status"],
                    "elapsed_ms": round((monotonic() - started) * 1000),
                    "stages": stages,
                    "attempts": report.get("attempts", 0),
                    "error_code": result.get("error", {}).get("code"),
                }
            )
