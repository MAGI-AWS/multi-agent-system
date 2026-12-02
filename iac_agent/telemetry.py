"""Langfuse configuration and engine capability reporting."""

import logging
import os
from .tracing import client, current_update


def operational_status(service):
    """Report configured capabilities, not exporter delivery or external service health."""
    return {
        'provider': service.workflow.provider,
        'validation': service.workflow.validation,
        'workflow': service.workflow.engine,
        'storage': 'sqlite',
        'jobs': 'thread-pool',
        'langfuse': {'configured': service.telemetry is not None, 'coverage': 'agents-models-tools',
                     'delivery_verified': False},
        'metrics': {'configured': False},
    }


class LangfuseTelemetry:
    def __init__(self, client):
        self.client = client

    def record(self, metadata):
        try:
            current_update(metadata=metadata)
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
    return LangfuseTelemetry(client())
