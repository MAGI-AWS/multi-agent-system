"""Optional AWS Converse model and independent Bedrock Guardrails adapters."""

from ..tracing import observe, current_update

import json

from .contracts import AgentError, decode_object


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
    def __init__(self, client, model_id: str, *, max_tokens: int = 1800):
        self.client, self.model_id = client, model_id
        self.max_tokens = max_tokens
        self.name = f"bedrock:{model_id}"

    @observe('model.generate', 'generation')
    def generate(self, prompt: str, context: dict) -> dict:
        try:
            result = self.client.converse(
                modelId=self.model_id,
                system=[{"text": prompt}],
                messages=[{"role": "user", "content": [{"text": json.dumps(context, ensure_ascii=False)}]}],
                inferenceConfig={"maxTokens": self.max_tokens},
            )
        except Exception as error:
            raise _bedrock_error(error, "MODEL_UNAVAILABLE") from None
        if result.get("stopReason") != "end_turn":
            raise AgentError("MODEL_OUTPUT_INVALID", "Phản hồi Bedrock chưa hoàn tất hoặc bị chặn.")
        try:
            content = result["output"]["message"]["content"]
            return decode_object("".join(block.get("text", "") for block in content))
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


