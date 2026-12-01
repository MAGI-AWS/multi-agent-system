"""Environment composition root; selecting a provider never sends a model request."""

import os

from .bedrock import Bedrock, BedrockGuardrail, bedrock_client
from .contracts import Model
from .gemini import Gemini
from .openai_compatible import DeepSeek, OpenAICompatible


def configured_providers() -> tuple[Model | None, BedrockGuardrail | None]:
    provider = os.getenv("IAC_LLM_PROVIDER", "fixture").strip().lower()
    if provider not in {"fixture", "openai-compatible", "deepseek", "gemini", "bedrock"}:
        raise ValueError("IAC_LLM_PROVIDER phải là fixture, openai-compatible, deepseek, gemini hoặc bedrock.")
    timeout = int(os.getenv("IAC_MODEL_TIMEOUT", "45"))
    if not 1 <= timeout <= 180:
        raise ValueError("IAC_MODEL_TIMEOUT phải nằm trong khoảng 1–180 giây.")
    max_tokens = None
    if os.getenv("IAC_MODEL_MAX_TOKENS"):
        try:
            max_tokens = int(os.environ["IAC_MODEL_MAX_TOKENS"])
        except ValueError:
            raise ValueError("IAC_MODEL_MAX_TOKENS phải là số nguyên dương.") from None
        if max_tokens < 1:
            raise ValueError("IAC_MODEL_MAX_TOKENS phải là số nguyên dương.")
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
        model = Bedrock(client, model_id, max_tokens=max_tokens or 1800)
    if provider == "deepseek":
        key = os.getenv("DEEPSEEK_API_KEY")
        if not key:
            raise ValueError("DEEPSEEK_API_KEY chưa được cấu hình.")
        model = DeepSeek(key, os.getenv("IAC_MODEL_ID", "deepseek-flash"), timeout,
                         max_tokens=max_tokens or 1800)
    if provider == "gemini":
        key = os.getenv("GEMINI_API_KEY")
        model_id = os.getenv("IAC_MODEL_ID")
        if not key or not key.strip():
            raise ValueError("GEMINI_API_KEY chưa được cấu hình.")
        if not model_id:
            raise ValueError("IAC_MODEL_ID cần là Gemini model ID hỗ trợ JSON output.")
        model = Gemini(key, model_id, timeout, max_tokens=max_tokens)
    if provider == "openai-compatible":
        base_url = os.getenv("IAC_LLM_BASE_URL")
        model_id = os.getenv("IAC_MODEL_ID")
        json_mode = os.getenv("IAC_LLM_JSON_MODE", "1")
        if not base_url or not model_id:
            raise ValueError("openai-compatible cần IAC_LLM_BASE_URL và IAC_MODEL_ID.")
        if json_mode not in {"0", "1"}:
            raise ValueError("IAC_LLM_JSON_MODE phải là 0 hoặc 1.")
        model = OpenAICompatible(base_url, model_id, key=os.getenv("IAC_LLM_API_KEY"), timeout=timeout,
                                 json_mode=json_mode == "1", max_tokens=max_tokens)
    guardrail = BedrockGuardrail(client, guard_id, guard_version) if guard_id else None
    return model, guardrail
