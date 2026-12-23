from contextlib import contextmanager

from opentelemetry import trace

from .genai_contract import runtime_attributes
from .progress import failure_reason
from ..exceptions import BuiltinMCPDiscoveryError, PlatformAPIError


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
            if isinstance(exc, BuiltinMCPDiscoveryError):
                diag = exc.diagnostic
                span.set_attribute("url.path", diag.path)
                if diag.http_status is not None:
                    span.set_attribute("http.response.status_code", diag.http_status)
                if diag.error_code:
                    span.set_attribute("aidev.api.error_code", diag.error_code)
                if diag.request_id:
                    span.set_attribute("bk.apigw.request_id", diag.request_id)
            elif isinstance(exc, PlatformAPIError):
                if exc.error_code:
                    span.set_attribute("aidev.api.error_code", exc.error_code)
                if exc.request_id:
                    span.set_attribute("bk.apigw.request_id", exc.request_id)
            span.set_status(trace.StatusCode.ERROR, reason)
            raise
