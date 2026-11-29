"""Provider adapters transport JSON. The workflow owns output validation."""

import json
import os
import urllib.error
import urllib.request
from typing import Protocol
from urllib.parse import urlsplit


class AgentError(Exception):
    def __init__(self, code: str, message: str, *, retryable: bool = False):
        super().__init__(message)
        self.code = code
        self.retryable = retryable


class Model(Protocol):
    name: str

    def generate(self, prompt: str, context: dict) -> dict: ...


def _decode(text: str) -> dict:
    try:
        result = json.loads(text)
    except (TypeError, ValueError):
        raise AgentError("MODEL_OUTPUT_INVALID", "Model chưa trả được JSON hợp lệ.") from None
    if not isinstance(result, dict):
        raise AgentError("MODEL_OUTPUT_INVALID", "Model phải trả về một JSON object.")
    return result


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
        try:
            with urllib.request.urlopen(request, timeout=self.timeout) as response:
                result = json.load(response)
        except urllib.error.HTTPError as error:
            retryable = error.code in (408, 429) or error.code >= 500
            raise AgentError("MODEL_UNAVAILABLE", f"Model endpoint trả HTTP {error.code}.", retryable=retryable) from None
        except (OSError, ValueError):
            raise AgentError("MODEL_UNAVAILABLE", "Không nhận được phản hồi từ model endpoint.", retryable=True) from None
        try:
            choice = result["choices"][0]
            if choice.get("finish_reason") != "stop":
                raise ValueError
            return _decode(choice["message"]["content"])
        except (KeyError, IndexError, AttributeError, TypeError, ValueError):
            raise AgentError("MODEL_OUTPUT_INVALID", "Phản hồi model thiếu nội dung hoặc chưa hoàn tất.") from None


class DeepSeek(OpenAICompatible):
    def __init__(self, key: str, model_id: str, timeout: int = 45):
        super().__init__("https://api.deepseek.com", model_id, key=key, timeout=timeout,
                         provider="deepseek", max_tokens=1800)


def bedrock_client(region: str | None, timeout: int):
    try:
        import boto3
        from botocore.config import Config
    except ImportError:
        raise ValueError("Cần cài boto3 (requirements-bedrock.txt) để dùng AWS Bedrock.") from None
    config = Config(connect_timeout=5, read_timeout=timeout, retries={"total_max_attempts": 1})
    return boto3.client("bedrock-runtime", region_name=region, config=config)


def _bedrock_error(error: Exception, code: str) -> AgentError:
    response = getattr(error, "response", {})
    metadata = response.get("ResponseMetadata", {})
    status = metadata.get("HTTPStatusCode")
    retryable = status in (408, 429) or isinstance(status, int) and status >= 500
    retryable = retryable or type(error).__name__ in {
        "ConnectTimeoutError", "ReadTimeoutError", "EndpointConnectionError", "ConnectionClosedError",
    }
    return AgentError(code, "Lời gọi AWS Bedrock không thành công. Kiểm tra region, model và quyền IAM.",
                      retryable=retryable)


class Bedrock:
    def __init__(self, client, model_id: str):
        self.client, self.model_id = client, model_id
        self.name = f"bedrock:{model_id}"

    def generate(self, prompt: str, context: dict) -> dict:
        try:
            result = self.client.converse(
                modelId=self.model_id,
                system=[{"text": prompt}],
                messages=[{"role": "user", "content": [{"text": json.dumps(context, ensure_ascii=False)}]}],
                inferenceConfig={"maxTokens": 1800},
            )
        except Exception as error:
            raise _bedrock_error(error, "MODEL_UNAVAILABLE") from None
        if result.get("stopReason") != "end_turn":
            raise AgentError("MODEL_OUTPUT_INVALID", "Phản hồi Bedrock chưa hoàn tất hoặc bị chặn.")
        try:
            content = result["output"]["message"]["content"]
            return _decode("".join(block.get("text", "") for block in content))
        except (KeyError, TypeError, AttributeError):
            raise AgentError("MODEL_OUTPUT_INVALID", "Phản hồi Bedrock thiếu nội dung văn bản.") from None


class BedrockGuardrail:
    def __init__(self, client, identifier: str, version: str):
        self.client, self.identifier, self.version = client, identifier, version

    def check(self, text: str) -> None:
        try:
            result = self.client.apply_guardrail(
                guardrailIdentifier=self.identifier,
                guardrailVersion=self.version,
                source="INPUT",
                content=[{"text": {"text": text}}],
            )
        except Exception as error:
            raise _bedrock_error(error, "GUARDRAIL_UNAVAILABLE") from None
        if result.get("action") == "GUARDRAIL_INTERVENED":
            raise AgentError("INPUT_BLOCKED", "Yêu cầu bị chặn bởi Bedrock Guardrails.")
        if result.get("action") != "NONE":
            raise AgentError("GUARDRAIL_UNAVAILABLE", "Bedrock Guardrails chưa trả quyết định hợp lệ.")


def configured_providers() -> tuple[Model | None, BedrockGuardrail | None]:
    provider = os.getenv("IAC_LLM_PROVIDER", "fixture").lower()
    if provider not in {"fixture", "openai-compatible", "deepseek", "bedrock"}:
        raise ValueError("IAC_LLM_PROVIDER phải là fixture, openai-compatible, deepseek hoặc bedrock.")
    timeout = int(os.getenv("IAC_MODEL_TIMEOUT", "45"))
    if not 1 <= timeout <= 180:
        raise ValueError("IAC_MODEL_TIMEOUT phải nằm trong khoảng 1–180 giây.")
    guard_id = os.getenv("IAC_BEDROCK_GUARDRAIL_ID")
    guard_version = os.getenv("IAC_BEDROCK_GUARDRAIL_VERSION")
    if bool(guard_id) != bool(guard_version):
        raise ValueError("Guardrail cần cả IAC_BEDROCK_GUARDRAIL_ID và IAC_BEDROCK_GUARDRAIL_VERSION.")
    client = None
    model = None
    if provider == "bedrock" or guard_id:
        client = bedrock_client(os.getenv("AWS_REGION") or os.getenv("AWS_DEFAULT_REGION"), timeout)
    if provider == "bedrock":
        model_id = os.getenv("IAC_MODEL_ID")
        if not model_id:
            raise ValueError("IAC_MODEL_ID cần là model ID hoặc inference profile của Bedrock.")
        model = Bedrock(client, model_id)
    if provider == "deepseek":
        key = os.getenv("DEEPSEEK_API_KEY")
        if not key:
            raise ValueError("DEEPSEEK_API_KEY chưa được cấu hình.")
        model = DeepSeek(key, os.getenv("IAC_MODEL_ID", "deepseek-flash"), timeout)
    if provider == "openai-compatible":
        base_url = os.getenv("IAC_LLM_BASE_URL")
        model_id = os.getenv("IAC_MODEL_ID")
        json_mode = os.getenv("IAC_LLM_JSON_MODE", "1")
        if not base_url or not model_id:
            raise ValueError("openai-compatible cần IAC_LLM_BASE_URL và IAC_MODEL_ID.")
        if json_mode not in {"0", "1"}:
            raise ValueError("IAC_LLM_JSON_MODE phải là 0 hoặc 1.")
        model = OpenAICompatible(base_url, model_id, key=os.getenv("IAC_LLM_API_KEY"), timeout=timeout,
                                 json_mode=json_mode == "1")
    guardrail = BedrockGuardrail(client, guard_id, guard_version) if guard_id else None
    return model, guardrail
