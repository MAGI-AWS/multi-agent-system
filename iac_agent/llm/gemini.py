"""Gemini Developer API adapter using native generateContent JSON mode."""

from ..tracing import observe, current_update

import json
import re
import urllib.request

from .contracts import AgentError, decode_object
from .http import post_json


class Gemini:
    def __init__(self, key: str, model_id: str, timeout: int = 45,
                 *, max_tokens: int | None = None):
        # A model is one path segment, never an arbitrary endpoint or query string.
        model_id = model_id.removeprefix("models/")
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]*", model_id):
            raise ValueError("IAC_MODEL_ID cần là Gemini model ID, không phải URL.")
        self.model_id = model_id
        self.name = f"gemini:{model_id}"
        self.endpoint = f"https://generativelanguage.googleapis.com/v1beta/models/{model_id}:generateContent"
        self.timeout = timeout
        self.max_tokens = max_tokens
        self.headers = {"Content-Type": "application/json", "x-goog-api-key": key}

    @observe('model.generate', 'generation')
    def generate(self, prompt: str, context: dict) -> dict:
        generation = {"responseMimeType": "application/json"}
        if self.max_tokens is not None:
            generation["maxOutputTokens"] = self.max_tokens
        payload = {
            "systemInstruction": {"parts": [{"text": prompt}]},
            "contents": [{"role": "user", "parts": [{"text": json.dumps(context, ensure_ascii=False)}]}],
            "generationConfig": generation,
        }
        request = urllib.request.Request(
            self.endpoint, data=json.dumps(payload).encode(), headers=self.headers, method="POST",
        )
        result = post_json(request, timeout=self.timeout)
        try:
            feedback = result.get("promptFeedback", {})
            if feedback.get("blockReason") not in (None, "BLOCK_REASON_UNSPECIFIED"):
                raise AgentError("INPUT_BLOCKED", "Yêu cầu bị chặn bởi Gemini.")
            candidate = result["candidates"][0]
            if candidate.get("finishReason") != "STOP":
                raise ValueError
            # Thought summaries, when present, are not the requested JSON answer.
            parts = candidate["content"]["parts"]
            content = "".join(part.get("text", "") for part in parts if not part.get("thought"))
            return decode_object(content)
        except (KeyError, IndexError, AttributeError, TypeError, ValueError):
            raise AgentError("MODEL_OUTPUT_INVALID", "Phản hồi Gemini thiếu nội dung hoặc chưa hoàn tất.") from None
