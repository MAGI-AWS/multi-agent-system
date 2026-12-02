"""Chat Completions transport for DeepSeek and compatible model endpoints."""

from ..tracing import observe, current_update

import json
import urllib.request
from urllib.parse import urlsplit

from .contracts import AgentError, decode_object
from .http import post_json


class OpenAICompatible:
    def __init__(self, base_url: str, model_id: str, *, key: str | None = None, timeout: int = 45,
                 json_mode: bool = True, provider: str = "openai-compatible", max_tokens: int | None = None):
        url = urlsplit(base_url)
        if url.scheme not in {"http", "https"} or not url.hostname or url.query or url.fragment or url.username:
            raise ValueError("IAC_LLM_BASE_URL phải là URL gốc HTTP(S), ví dụ https://llm.example.com/v1.")
        self.endpoint = base_url.rstrip("/") + "/chat/completions"
        self.model_id = model_id
        self.timeout = timeout
        self.json_mode = json_mode
        self.max_tokens = max_tokens
        self.headers = {"Content-Type": "application/json"}
        if key:
            self.headers["Authorization"] = f"Bearer {key}"
        self.name = f"{provider}:{model_id}"

    @observe('model.generate', 'generation')
    def generate(self, prompt: str, context: dict) -> dict:
        data = {
            "model": self.model_id,
            "messages": [
                {"role": "system", "content": prompt},
                {"role": "user", "content": json.dumps(context, ensure_ascii=False)},
            ],
        }
        if self.json_mode:
            data["response_format"] = {"type": "json_object"}
        if self.max_tokens is not None:
            data["max_tokens"] = self.max_tokens
        request = urllib.request.Request(
            self.endpoint,
            data=json.dumps(data).encode(),
            headers=self.headers,
            method="POST",
        )
        result = post_json(request, timeout=self.timeout)
        usage = result.get("usage", {})
        current_update(usage_details={key: value for key, value in {"input": usage.get("prompt_tokens"), "output": usage.get("completion_tokens")}.items() if type(value) is int})
        try:
            choice = result["choices"][0]
            if choice.get("finish_reason") != "stop":
                raise ValueError
            return decode_object(choice["message"]["content"])
        except (KeyError, IndexError, AttributeError, TypeError, ValueError):
            raise AgentError("MODEL_OUTPUT_INVALID", "Phản hồi model thiếu nội dung hoặc chưa hoàn tất.") from None


class DeepSeek(OpenAICompatible):
    def __init__(self, key: str, model_id: str, timeout: int = 45, *, max_tokens: int = 1800):
        super().__init__("https://api.deepseek.com", model_id, key=key, timeout=timeout,
                         provider="deepseek", max_tokens=max_tokens)


