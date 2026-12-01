import json
import os
from contextlib import contextmanager

from opentelemetry import trace


def runtime_attributes():
    try:
        identity = json.loads(os.environ.get("AIDEV_TRACE_IDENTITY", "{}"))
    except ValueError:
        return {}
    if not isinstance(identity, dict):
        return {}
    keys = ("aidev.agent.code", "aidev.username", "aidev.engine.code", "aidev.engine.version", "aidev.sandbox.id")
    return {key: identity[key] for key in keys if type(identity.get(key)) in (str, int)}


@contextmanager
def startup_span(tracer, name, *, include_runtime_identity=True, **kwargs):
    if include_runtime_identity:
        kwargs["attributes"] = {**runtime_attributes(), **(kwargs.get("attributes") or {})}
    with tracer.start_as_current_span(name, record_exception=False, set_status_on_exception=False, **kwargs) as span:
        try:
            yield span
        except Exception as exc:
            span.set_status(trace.StatusCode.ERROR, type(exc).__name__)
            raise
