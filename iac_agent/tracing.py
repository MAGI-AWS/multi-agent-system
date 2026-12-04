"""Optional LangSmith/Langfuse spans. Transport context contains IDs only.

The engine carries the same small adapter so both services can be installed alone.
"""

from contextlib import contextmanager, nullcontext
from contextvars import ContextVar
from dataclasses import asdict, is_dataclass
from functools import lru_cache, wraps
import logging
import inspect
import os
import re
from urllib.parse import urlsplit

_session = ContextVar('trace_session', default=None)
_observation = ContextVar('trace_observation', default=None)
_PRIVATE = re.compile(r'authorization|cookie|password|secret|api.?key|access.?token|refresh.?token|session.?token|private.?key|credential|(?:^|[_-])token$|reasoning|chain.?of.?thought|thinking', re.I)


def sanitize(value, depth=0):
    """Bound content and remove secrets/hidden reasoning before SDK serialization."""
    if depth > 8:
        return '[depth limit]'
    if is_dataclass(value) and not isinstance(value, type):
        value = asdict(value)
    if isinstance(value, dict):
        if any(_PRIVATE.search(str(value.get(selector, ''))) for selector in ('name', 'field')):
            value = {**value, **({'value': '[REDACTED]'} if 'value' in value else {})}
        return {str(k): '[REDACTED]' if _PRIVATE.search(str(k)) else sanitize(v, depth+1)
                for k, v in list(value.items())[:60]}
    if isinstance(value, (list, tuple)):
        return [sanitize(v, depth+1) for v in value[:40]]
    if isinstance(value, str):
        for name, secret in os.environ.items():
            if _PRIVATE.search(name) and len(secret) >= 8:
                value = value.replace(secret, '[REDACTED]')
        value = re.sub(r'-----BEGIN [^-]*PRIVATE KEY-----.*?-----END [^-]*PRIVATE KEY-----', '[REDACTED]', value, flags=re.S)
        value = re.sub(r'\b(?:AKIA|ASIA)[A-Z0-9]{16}\b|\beyJ[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+', '[REDACTED]', value)
        value = re.sub(r'''(?ix)((?:authorization|password|secret|api[_-]?key|access[_-]?token|refresh[_-]?token|session[_-]?token)["']?\s*[=:]\s*)(?:"(?:\\.|[^"\\])*"|'(?:\\.|[^'\\])*'|(?:Bearer\s+)?[^\s,;]+)''', r'\1[REDACTED]', value)
        return value[:24000] + ('…[truncated]' if len(value) > 24000 else '')
    if value is None or isinstance(value, (bool, int, float)):
        return value
    return {'type': type(value).__name__}


@lru_cache(maxsize=2)
def _client(url, public, secret):
    from langfuse import Langfuse
    return Langfuse(base_url=url, public_key=public, secret_key=secret,
                    environment=os.getenv('LANGFUSE_TRACING_ENVIRONMENT', 'local'),
                    mask=lambda **kwargs: sanitize(kwargs['data']),
                    timeout=3, flush_interval=1)


def provider():
    value = os.getenv('IAC_TRACE_PROVIDER', 'langfuse' if os.getenv('IAC_LANGFUSE') == '1' else 'disabled').strip().lower()
    if value not in {'disabled', 'langfuse', 'langsmith'}:
        raise ValueError('IAC_TRACE_PROVIDER must be disabled, langfuse or langsmith.')
    return value


def enabled():
    selected = provider()
    explicit = os.getenv('IAC_TRACING')
    return selected != 'disabled' and (explicit == '1' if explicit is not None else
        os.getenv('IAC_LANGFUSE') == '1' if selected == 'langfuse' else
        os.getenv('LANGSMITH_TRACING', '').lower() in {'true', '1'})


@lru_cache(maxsize=4)
def _langsmith_client(endpoint, key, project, workspace, agent, environment):
    from .langsmith_otel import LangSmithOtel
    return LangSmithOtel(endpoint, key, project, workspace=workspace, agent=agent or None,
                         environment=environment or None, sanitize=sanitize)


def client():
    if not enabled():
        return None
    if provider() == 'langsmith':
        from .langsmith_otel import settings
        try:
            return _langsmith_client(*settings())
        except ImportError:
            raise ValueError('Install the observability dependency to enable LangSmith OTLP tracing.') from None
    url, public, secret = (os.getenv(k, '') for k in ('LANGFUSE_BASE_URL', 'LANGFUSE_PUBLIC_KEY', 'LANGFUSE_SECRET_KEY'))
    parsed = urlsplit(url)
    if (parsed.scheme not in {'http', 'https'} or not parsed.hostname or parsed.username
            or parsed.password or parsed.query or parsed.fragment or not public or not secret):
        raise ValueError('Langfuse requires an explicit BASE_URL, PUBLIC_KEY and SECRET_KEY without URL credentials.')
    try:
        return _client(url, public, secret)
    except ImportError:
        raise ValueError('Install the optional Langfuse dependency to enable tracing.') from None


class Observation:
    def __init__(self, span=None):
        self.span = span

    def update(self, **values):
        if self.span is not None:
            try:
                self.span.update(**{k: sanitize(v) for k, v in values.items()})
            except Exception:
                logging.warning('Trace update failed; request continues.')


@contextmanager
def span(name, kind='span', *, input=None, metadata=None, session_id=None, parent=None, model=None, root=False):
    sdk = client()
    if sdk is None:
        yield Observation()
        return
    if provider() == 'langfuse':
        from langfuse import propagate_attributes
    else:
        propagate_attributes = None
    from opentelemetry.context import Context, attach, detach
    session_id = session_id or _session.get()
    active = _observation.get()
    if active is None and parent is None:
        root = True
    if parent is None and active and active.span is not None and not root:
        parent = {'trace_id': active.span.trace_id, 'parent_span_id': active.span.id}
    # A chat turn owns its root. Unexported framework spans must not become its parent.
    root_token = attach(Context()) if root else None
    try:
        manager = sdk.start_as_current_observation(name=name, as_type=kind,
            input=sanitize(input), metadata=sanitize(metadata or {}), trace_context=parent, model=model)
        raw = manager.__enter__()
    except Exception:
        logging.warning('Trace start failed; request continues.')
        if root_token is not None:
            detach(root_token)
        yield Observation()
        return
    observation = Observation(raw)
    session_token = _session.set(session_id)
    observation_token = _observation.set(observation)
    try:
        if session_id and provider() == 'langsmith':
            observation.update(metadata={'thread_id': session_id, 'conversation_id': session_id})
        with propagate_attributes(session_id=session_id) if session_id and propagate_attributes else nullcontext():
            try:
                yield observation
            except BaseException as error:
                observation.update(level='ERROR', status_message=type(error).__name__,
                    metadata={'error_code': getattr(error, 'code', type(error).__name__)})
                raise
    finally:
        _observation.reset(observation_token)
        _session.reset(session_token)
        try:
            # Do not hand raw exception strings/stack locals to telemetry.
            manager.__exit__(None, None, None)
        except Exception:
            logging.warning('Trace end failed; request continues.')
        finally:
            if root_token is not None:
                detach(root_token)


def current_update(**values):
    observation = _observation.get()
    if observation:
        observation.update(**values)


def observe(name, kind='span', *, session_arg=None):
    def decorate(function):
        parameters = list(inspect.signature(function).parameters)
        skip_self = bool(parameters and parameters[0] in {'self', 'cls'})
        @wraps(function)
        def wrapped(*args, **kwargs):
            if not enabled():
                return function(*args, **kwargs)
            session_id = (args[session_arg] if len(args) > session_arg else kwargs.get(parameters[session_arg])) if session_arg is not None else None
            model = getattr(args[0], 'model_id', getattr(args[0], 'name', None)) if kind == 'generation' and args else None
            metadata = {'component': getattr(args[0], 'name', type(args[0]).__name__)} if skip_self and args else {}
            with span(name, kind, input={'args': args[1:] if skip_self else args, 'kwargs': kwargs}, metadata=metadata, session_id=session_id, model=model, root=session_arg is not None) as item:
                result = function(*args, **kwargs)
                if result is not None:
                    item.update(output=result)
                return result
        return wrapped
    return decorate


def headers():
    if _observation.get() is None:
        return {}
    sdk = client()
    if sdk is None:
        return {}
    active = _observation.get()
    trace_id, parent_id = active.span.trace_id, active.span.id
    if not trace_id or not parent_id:
        return {}
    return {'traceparent': f'00-{trace_id}-{parent_id}-01',
            **({'X-Magi-Session-ID': _session.get()} if _session.get() else {})}


def trace_id():
    if _observation.get() is None:
        return None
    sdk = client()
    return sdk.get_current_trace_id() if sdk else None


def incoming(values):
    value = values.get('traceparent', '')
    match = re.fullmatch(r'00-([a-f0-9]{32})-([a-f0-9]{16})-0[01]', value)
    parent = ({'trace_id': match[1], 'parent_span_id': match[2]}
              if match and int(match[1], 16) and int(match[2], 16) else None)
    session = values.get('X-Magi-Session-ID', '')
    return parent, session if re.fullmatch('[a-f0-9]{32}', session) else None


def flush():
    sdk = client()
    if sdk:
        try:
            sdk.flush()
        except Exception:
            logging.warning('Trace flush failed.')
