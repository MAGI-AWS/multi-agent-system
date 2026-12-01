"""Shared model port and error contract; provider JSON does not imply domain validity."""

import json
from typing import Protocol


class AgentError(Exception):
    def __init__(self, code: str, message: str, *, retryable: bool = False):
        super().__init__(message)
        self.code = code
        self.retryable = retryable


class Model(Protocol):
    """One synchronous JSON call; schema validation and bounded retries belong to callers.

    Implementations raise AgentError. MODEL_OUTPUT_INVALID includes incomplete or
    malformed answers; MODEL_UNAVAILABLE.retryable marks transient transport errors.
    """

    name: str

    def generate(self, prompt: str, context: dict) -> dict: ...


def decode_object(text: str) -> dict:
    try:
        result = json.loads(text)
    except (TypeError, ValueError):
        raise AgentError("MODEL_OUTPUT_INVALID", "Model chưa trả được JSON hợp lệ.") from None
    if not isinstance(result, dict):
        raise AgentError("MODEL_OUTPUT_INVALID", "Model phải trả về một JSON object.")
    return result
