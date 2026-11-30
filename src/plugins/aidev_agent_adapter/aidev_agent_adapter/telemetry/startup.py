from contextlib import contextmanager

from opentelemetry import trace


@contextmanager
def startup_span(tracer, name, **kwargs):
    with tracer.start_as_current_span(name, record_exception=False, set_status_on_exception=False, **kwargs) as span:
        try:
            yield
        except Exception as exc:
            span.set_status(trace.StatusCode.ERROR, type(exc).__name__)
            raise
