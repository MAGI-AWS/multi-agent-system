"""Shared JSON HTTP boundary with errors that exclude credentials and response bodies."""

import json
import urllib.error
import urllib.request

from .contracts import AgentError
from ..budget import timeout as budget_timeout


def post_json(request: urllib.request.Request, *, timeout: int) -> dict:
    """Send once; workflow owns bounded retries across all provider transports."""
    try:
        with urllib.request.urlopen(request, timeout=budget_timeout(timeout)) as response:
            result = json.load(response)
    except urllib.error.HTTPError as error:
        retryable = error.code in (408, 429) or error.code >= 500
        raise AgentError("MODEL_UNAVAILABLE", f"Model endpoint trả HTTP {error.code}.",
                         retryable=retryable) from None
    except OSError:
        raise AgentError("MODEL_UNAVAILABLE", "Không nhận được phản hồi từ model endpoint.",
                         retryable=True) from None
    except ValueError:
        raise AgentError("MODEL_OUTPUT_INVALID", "Model endpoint chưa trả JSON hợp lệ.") from None
    if not isinstance(result, dict):
        raise AgentError("MODEL_OUTPUT_INVALID", "Model endpoint phải trả một JSON object.")
    return result
