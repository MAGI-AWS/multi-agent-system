"""Optional metadata-only Langfuse observations."""

import logging
import os


def operational_status(service):
    """Report configured capabilities, not exporter delivery or external service health."""
    return {
        'provider': service.workflow.provider,
        'validation': service.workflow.validation,
        'workflow': service.workflow.engine,
        'storage': 'sqlite',
        'jobs': 'thread-pool',
        'langfuse': {'configured': service.telemetry is not None, 'coverage': 'run-summary',
                     'delivery_verified': False},
        'metrics': {'configured': False},
    }


class LangfuseTelemetry:
    def __init__(self, client):
        self.client = client

    def record(self, metadata):
        try:
            span = self.client.start_observation(name="iac-run", as_type="span", metadata=metadata)
            span.end()
        except Exception as error:
            logging.warning("Langfuse export failed: %s", type(error).__name__)

    def close(self):
        try:
            self.client.flush()
        except Exception as error:
            logging.warning("Langfuse flush failed: %s", type(error).__name__)


def configured_telemetry():
    if os.getenv("IAC_LANGFUSE") != "1":
        return None
    if not os.getenv("LANGFUSE_PUBLIC_KEY") or not os.getenv("LANGFUSE_SECRET_KEY"):
        raise ValueError("IAC_LANGFUSE=1 cần LANGFUSE_PUBLIC_KEY và LANGFUSE_SECRET_KEY.")
    try:
        from langfuse import get_client
    except ImportError:
        raise ValueError("Cần cài requirements-langfuse.txt để bật Langfuse.") from None
    return LangfuseTelemetry(get_client())
