"""Cooperative call/time budgets. Persist reservations before billable operations.

The small module is mirrored in the app and standalone engine to keep installations
independent. A budget limits attempts, not provider billing or token usage.
"""
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import asdict, dataclass
from functools import wraps
import os
from threading import RLock
from time import monotonic

from .llm.contracts import AgentError

_active = ContextVar('execution_budget', default=None)


@dataclass(frozen=True)
class Limits:
    model_calls: int = 12
    tool_calls: int = 20
    seconds: int = 300

    @classmethod
    def configured(cls, prefix='RUN', defaults=None):
        defaults = defaults or cls()
        values = {}
        for field, suffix, maximum in [('model_calls', 'MODEL_CALLS', 1000),
                                       ('tool_calls', 'TOOL_CALLS', 10000), ('seconds', 'SECONDS', 86400)]:
            value = int(os.getenv(f'IAC_{prefix}_MAX_{suffix}', getattr(defaults, field)))
            if not 1 <= value <= maximum:
                raise ValueError(f'IAC_{prefix}_MAX_{suffix} must be between 1 and {maximum}.')
            values[field] = value
        return cls(**values)


class Budget:
    def __init__(self, limits=None, saved=None, persist=None):
        saved = saved or {}
        self.limits = Limits(**saved['limits']) if saved.get('limits') else limits or Limits()
        self.counts = {name: int(saved.get('used', {}).get(name, 0)) for name in ('model_calls', 'tool_calls')}
        self.elapsed = float(saved.get('used', {}).get('seconds', 0))
        self.started = monotonic()
        self.persist = persist
        self.lock = RLock()

    def snapshot(self):
        with self.lock:
            return {'schema': 'magi.execution-budget.v1', 'limits': asdict(self.limits),
                    'used': {**self.counts, 'seconds': round(self.elapsed + monotonic() - self.started, 6)}}

    def check(self):
        if self.snapshot()['used']['seconds'] >= self.limits.seconds:
            raise AgentError('BUDGET_EXHAUSTED', 'Execution time budget exhausted; completed evidence is retained.')

    def reserve(self, kind):
        with self.lock:
            self.check()
            field = {'model': 'model_calls', 'tool': 'tool_calls'}[kind]
            if self.counts[field] >= getattr(self.limits, field):
                raise AgentError('BUDGET_EXHAUSTED', f'Execution {kind} call budget exhausted; no further call was sent.')
            self.counts[field] += 1
            # A lost response or crash must not refund a possibly completed call.
            if self.persist:
                self.persist(self.snapshot())
            self.check()

    @contextmanager
    def activate(self):
        token = _active.set(self)
        try:
            yield self
        finally:
            _active.reset(token)


def current():
    return _active.get()


def reserve(kind):
    if budget := current():
        budget.reserve(kind)


def timeout(configured):
    if budget := current():
        budget.check()
        return min(configured, max(.01, budget.limits.seconds - budget.snapshot()['used']['seconds']))
    return configured


def run_model(model, prompt, context):
    reserve('model')
    result = model.generate(prompt, context)
    if budget := current():
        budget.check()
    return result


def limited(kind):
    def decorate(operation):
        @wraps(operation)
        def invoke(*args, **kwargs):
            reserve(kind)
            result = operation(*args, **kwargs)
            return result
        return invoke
    return decorate
