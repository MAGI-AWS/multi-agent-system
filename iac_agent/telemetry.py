"""Tracing configuration and engine capability reporting."""

import logging
import os
from .tracing import client, current_update, enabled, provider


def operational_status(service):
    """Report configured capabilities, not exporter delivery or external service health."""
    return {
        'provider': service.workflow.provider,
        'validation': service.workflow.validation,
        'workflow': service.workflow.engine,
        'storage': 'sqlite',
        'jobs': 'sqlite-leased-thread-pool',
        'langfuse': {'configured': service.telemetry is not None and provider() == 'langfuse', 'coverage': 'agents-models-tools',
                     'delivery_verified': False},
        'tracing': {'provider': provider(), 'configured': service.telemetry is not None,
                    'coverage': 'agents-models-tools', 'delivery_verified': False},
        'metrics': {'configured': False},
    }


class TraceTelemetry:
    def __init__(self, client):
        self.client = client

    def record(self, metadata):
        try:
            current_update(metadata=metadata)
        except Exception as error:
            logging.warning("Trace export failed: %s", type(error).__name__)

    def close(self):
        try:
            self.client.flush()
        except Exception as error:
            logging.warning("Trace flush failed: %s", type(error).__name__)


def configured_telemetry():
    if not enabled():
        return None
    if provider() == 'langfuse' and (not os.getenv("LANGFUSE_PUBLIC_KEY") or not os.getenv("LANGFUSE_SECRET_KEY")):
        raise ValueError("IAC_LANGFUSE=1 cần LANGFUSE_PUBLIC_KEY và LANGFUSE_SECRET_KEY.")
    return TraceTelemetry(client())
