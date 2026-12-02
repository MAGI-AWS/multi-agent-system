"""Validate run commands and schedule bounded generation jobs.

Persistence lives in repository; shared API contracts live in contracts.
Imports below preserve the existing RunStore/RequestError entry points.
"""

from concurrent.futures import ThreadPoolExecutor
from contextvars import copy_context
import logging
from time import monotonic
import uuid
from .conversation import assistant_turn, conversation
from .providers import AgentError
from .workflow import check_input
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
        self.executor = ThreadPoolExecutor(
            max_workers=workers, thread_name_prefix="iac-run"
        )
        for run in store.unfinished():
            self._submit(run["run_id"], run["job"])

    def close(self):
        self.executor.shutdown(wait=True)
        if self.telemetry:
            self.telemetry.close()

    def _submit(self, run_id, job):
        link = trace_headers()
        if link:
            self.store.trace_link(run_id, job, link)
        self.executor.submit(copy_context().run, self._traced_process, run_id, job, bool(link))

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
        run = self.store.get(run_id)
        if run["job"] != job or run["status"] in TERMINAL | {"WAITING_FOR_INPUT"}:
            return
        started = monotonic()
        stages = []

        def progress(stage, details=None):
            if self.telemetry:
                stages.append(
                    {
                        "stage": stage,
                        "elapsed_ms": round((monotonic() - started) * 1000),
                    }
                )
            self.store.update(
                run_id, job, {"status": stage, "stage": stage} | (details or {})
            )

        try:
            result = self.workflow.run(
                run["text"], run["answers"], progress, frozen=run.get("requirements")
            )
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
        self.store.update(run_id, job, result)
        current_update(output={'run_id': run_id, 'status': result['status'], 'report': result.get('report'),
                               'error': result.get('error')}, metadata={'run_id': run_id, 'job': job},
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
