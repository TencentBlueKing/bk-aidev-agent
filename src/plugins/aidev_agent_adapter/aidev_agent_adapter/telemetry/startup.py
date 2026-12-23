from contextlib import contextmanager

from opentelemetry import trace

from .genai_contract import runtime_attributes
from .progress import failure_reason
from ..exceptions import PlatformAPIError


@contextmanager
def startup_span(tracer, name, *, include_runtime_identity=True, **kwargs):
    if include_runtime_identity:
        kwargs["attributes"] = {**runtime_attributes(), **(kwargs.get("attributes") or {})}
    with tracer.start_as_current_span(name, record_exception=False, set_status_on_exception=False, **kwargs) as span:
        try:
            yield span
        except Exception as exc:
            reason = failure_reason(exc)
            span.set_attribute("aidev.reason", reason)
            if isinstance(exc, PlatformAPIError) and exc.api_code:
                span.set_attribute("aidev.api.error_code", exc.api_code)
            span.set_status(trace.StatusCode.ERROR, reason)
            raise
