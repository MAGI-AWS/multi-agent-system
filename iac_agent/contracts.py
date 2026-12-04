"""Shared run limits, response shapes and domain errors."""

from .conversation import conversation

TERMINAL = {"SUCCEEDED", "FAILED"}
MAX_REQUEST_LENGTH = 8000
MAX_ANSWERS = 20


class RequestError(Exception):
    def __init__(self, status, code, message):
        super().__init__(message)
        self.status, self.code = status, code


def submission(run):
    return {key: run[key] for key in ("run_id", "status", "run_version")}


def snapshot(run):
    keys = (
        "run_id",
        "run_version",
        "status",
        "stage",
        "requirements",
        "question_set",
        "assumptions",
        "report",
        "error",
        "execution",
    )
    result = {key: run[key] for key in keys if key in run}
    result["messages"] = conversation(run)
    if run["status"] == "SUCCEEDED":
        base = f"/api/v1/runs/{run['run_id']}/artifacts/"
        result["artifacts"] = {name: base + name for name in run["files"]}
        result["artifacts"]["terraform.zip"] = base + "terraform.zip"
    return result
