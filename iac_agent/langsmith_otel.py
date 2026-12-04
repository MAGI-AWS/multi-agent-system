"""LangSmith OTLP backend for the application's existing explicit span boundary.

No framework auto-instrumentation and no global tracer-provider replacement.
Only sanitized application observations are exported.
"""
from contextlib import contextmanager
import json
import os
from urllib.parse import urlsplit


class OtelObservation:
    def __init__(self, span, sanitize):
        self.span, self.sanitize = span, sanitize
        context = span.get_span_context()
        self.trace_id, self.id = f'{context.trace_id:032x}', f'{context.span_id:016x}'

    def update(self, **values):
        from opentelemetry.trace import Status, StatusCode
        values = self.sanitize(values)
        for name, attribute in [('input', 'input.value'), ('output', 'output.value')]:
            if name in values:
                self.span.set_attribute(attribute, json.dumps(values[name], ensure_ascii=False))
        for key, value in values.get('metadata', {}).items():
            self.span.set_attribute('langsmith.metadata.' + key,
                value if isinstance(value, (str, int, float, bool)) else json.dumps(value, ensure_ascii=False))
        for key, attribute in [('input', 'gen_ai.usage.input_tokens'), ('output', 'gen_ai.usage.output_tokens')]:
            count = values.get('usage_details', {}).get(key)
            if type(count) is int and count >= 0:
                self.span.set_attribute(attribute, count)
        if values.get('level') == 'ERROR':
            code = str(values.get('status_message', 'Operation failed'))[:200]
            self.span.set_attribute('error.type', code)
            self.span.set_status(Status(StatusCode.ERROR, code))


class LangSmithOtel:
    def __init__(self, endpoint, key, project, *, workspace=None, agent=None, environment=None,
                 tracer_provider=None, exporter=None, sanitize=lambda value: value):
        from opentelemetry.sdk.resources import Resource
        from opentelemetry.sdk.trace import TracerProvider
        from opentelemetry.sdk.trace.export import BatchSpanProcessor
        self.sanitize = sanitize
        self.provider = tracer_provider or TracerProvider(resource=Resource.create({
            'service.name': os.getenv('IAC_SERVICE_NAME', 'magi'),
            'deployment.environment': environment or 'local'}))
        if exporter is None:
            from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
            import requests
            class NoRedirectSession(requests.Session):
                def request(self, *args, **kwargs):
                    kwargs['allow_redirects'] = False
                    return super().request(*args, **kwargs)
            headers = {'x-api-key': key}
            if agent:
                headers.update({'Langsmith-Agent-Id': agent, 'Langsmith-Agent-Environment': environment})
            else:
                headers['Langsmith-Project'] = project
            if workspace:
                headers['X-Tenant-Id'] = workspace
            exporter = OTLPSpanExporter(endpoint=endpoint.rstrip('/') + '/otel/v1/traces',
                                         headers=headers, timeout=3, session=NoRedirectSession())
        self.provider.add_span_processor(BatchSpanProcessor(exporter, schedule_delay_millis=1000,
                                                           max_queue_size=1024, max_export_batch_size=128))
        self.tracer = self.provider.get_tracer('magi.explicit-tracing')

    @contextmanager
    def start_as_current_observation(self, *, name, as_type='span', input=None, metadata=None,
                                     trace_context=None, model=None):
        from opentelemetry import trace
        from opentelemetry.context import Context
        context = None
        if trace_context:
            parent = trace.NonRecordingSpan(trace.SpanContext(
                trace_id=int(trace_context['trace_id'], 16), span_id=int(trace_context['parent_span_id'], 16),
                is_remote=True, trace_flags=trace.TraceFlags(trace.TraceFlags.SAMPLED)))
            context = trace.set_span_in_context(parent, Context())
        with self.tracer.start_as_current_span(name, context=context, record_exception=False,
                                              set_status_on_exception=False) as span:
            span.set_attribute('langsmith.span.kind', {'generation': 'llm', 'tool': 'tool'}.get(as_type, 'chain'))
            if model:
                span.set_attribute('gen_ai.request.model', str(model))
                span.set_attribute('gen_ai.response.model', str(model))
            item = OtelObservation(span, self.sanitize)
            item.update(input=input, metadata=metadata or {})
            yield item

    def get_current_trace_id(self):
        from opentelemetry import trace
        context = trace.get_current_span().get_span_context()
        return f'{context.trace_id:032x}' if context.is_valid else None

    def flush(self):
        self.provider.force_flush(timeout_millis=5000)

    def shutdown(self):
        self.provider.shutdown()


def settings():
    import re
    endpoint = os.getenv('LANGSMITH_ENDPOINT', 'https://api.smith.langchain.com').strip().rstrip('/')
    parsed = urlsplit(endpoint)
    if (parsed.scheme not in {'http', 'https'} or not parsed.hostname or parsed.username or parsed.password
            or parsed.query or parsed.fragment or parsed.path not in {'', '/api/v1'}):
        raise ValueError('LANGSMITH_ENDPOINT must be an API origin (self-hosted may end in /api/v1).')
    if parsed.scheme != 'https' and parsed.hostname not in {'localhost', '127.0.0.1', '::1'}:
        raise ValueError('Remote LangSmith endpoints require HTTPS.')
    key = os.getenv('LANGSMITH_API_KEY', '').strip()
    project = os.getenv('LANGSMITH_PROJECT', '').strip()
    agent = os.getenv('LANGSMITH_AGENT_ID', '').strip()
    environment = os.getenv('LANGSMITH_AGENT_ENVIRONMENT', '').strip()
    workspace = os.getenv('LANGSMITH_WORKSPACE_ID', '').strip()
    if not key or any(c in key for c in '\r\n'):
        raise ValueError('LANGSMITH_API_KEY is required for LangSmith tracing.')
    if agent or environment:
        if (not re.fullmatch('[a-z](?:[a-z0-9-]{0,61}[a-z0-9])?', agent)
                or environment not in {'local', 'development', 'staging', 'production'} or project):
            raise ValueError('Use a registered LANGSMITH_AGENT_ID and environment, or LANGSMITH_PROJECT, not both.')
    elif not project:
        raise ValueError('LANGSMITH_PROJECT is required (or configure a registered agent/environment).')
    if any(c in project + workspace for c in '\r\n'):
        raise ValueError('LangSmith project/workspace settings cannot contain header newlines.')
    return endpoint, key, project, workspace, agent, environment
