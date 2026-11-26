"""Observe request/response content and retry only pre-send connection failures."""

import time
from unittest.mock import MagicMock

import pytest
from requests import ConnectTimeout, HTTPError, ReadTimeout

from aidev_agent.config import settings
from aidev_agent.core.tools.ptc.protocol import PtcError
from aidev_agent.core.tools.ptc.session import PtcSessionManager
from aidev_agent.core.tools.runtime_tools.paas_backend import PaasSandboxBackend
from aidev_agent.core.tools.runtime_tools.provider import RuntimeBackendResolver
from aidev_agent.core.tools.runtime_tools.types import WriteResult
from aidev_agent.pydantic_models import PtcSettings
from aidev_agent.utils import tracing


@pytest.fixture
def observed_backend(monkeypatch):
    provider_type = pytest.importorskip("opentelemetry.sdk.trace").TracerProvider
    processor = pytest.importorskip("opentelemetry.sdk.trace.export").SimpleSpanProcessor
    exporter_type = pytest.importorskip("opentelemetry.sdk.trace.export.in_memory_span_exporter").InMemorySpanExporter
    exporter, provider = exporter_type(), provider_type()
    provider.add_span_processor(processor(exporter))
    monkeypatch.setattr(tracing, "_agent_tracer", provider.get_tracer(__name__))
    monkeypatch.setenv("BKAI_AGENT_OTEL_DEBUG", "true")
    for key, value in {"SBX_PAAS_NOT_READY_MAX_RETRIES": 2, "SBX_PAAS_NOT_READY_SLEEP_SECONDS": 0}.items():
        monkeypatch.setitem(settings._resolved, key, value)
    backend = PaasSandboxBackend(
        client=MagicMock(), snapshot="test", snapshot_entrypoint=[], env_vars={"ACCESS_TOKEN": "private-skill-token"}
    )
    backend.client.exec_command.request.return_value.json.return_value = {
        "stdout": "hello",
        "stderr": "",
        "exit_code": 0,
    }
    try:
        yield backend, exporter
    finally:
        provider.shutdown()


def test_connection_timeout_retries_are_visible(observed_backend):
    backend, exporter = observed_backend
    response = backend.client.exec_command.request.return_value
    backend.client.exec_command.request.side_effect = [ConnectTimeout(), ConnectTimeout(), response]
    result = backend.exec_command("fixed-id", "echo hello", timeout=30)
    assert result.stdout == "hello"
    assert backend.client.exec_command.request.call_count == 3
    span = exporter.get_finished_spans()[0]
    assert [event.attributes["retry.reason"] for event in span.events] == ["connect_timeout", "connect_timeout"]
    assert span.attributes["sandbox.id"] == "fixed-id"
    assert "sandbox.retry_count" not in span.attributes and "sandbox.timeout_seconds" not in span.attributes
    assert span.status.status_code.name != "ERROR"


def test_connection_timeout_budget_is_bounded(observed_backend):
    backend, exporter = observed_backend
    backend.client.exec_command.request.side_effect = ConnectTimeout("unavailable")
    with pytest.raises(ConnectTimeout):
        backend.exec_command("fixed-id", "echo hello")
    assert backend.client.exec_command.request.call_count == 3
    span = exporter.get_finished_spans()[0]
    assert span.attributes["sandbox.retry.exhausted"]
    assert span.status.status_code.name == "ERROR"


@pytest.mark.parametrize("error", [ReadTimeout("uncertain execution"), HTTPError("permanent failure")])
def test_ordinary_commands_do_not_repeat_uncertain_or_permanent_failures(observed_backend, error):
    backend, _ = observed_backend
    backend.client.exec_command.request.side_effect = error
    with pytest.raises(type(error)):
        backend.exec_command("fixed-id", "update business data")
    assert backend.client.exec_command.request.call_count == 1


def test_not_ready_and_connection_timeouts_share_budget(observed_backend, monkeypatch):
    backend, exporter = observed_backend
    monkeypatch.setitem(settings._resolved, "SBX_PAAS_NOT_READY_SLEEP_SECONDS", 0)
    not_ready = MagicMock()
    not_ready.json.return_value = {"message": "AGENT_SANDBOX_SERVICE_NOT_READY"}
    response = backend.client.exec_command.request.return_value
    backend.client.exec_command.request.side_effect = [HTTPError(response=not_ready), ConnectTimeout(), response]
    backend.exec_command("fixed-id", "echo hello")
    span = exporter.get_finished_spans()[0]
    assert [event.attributes["retry.reason"] for event in span.events] == ["not_ready", "connect_timeout"]
    assert backend.client.exec_command.request.call_count == 3


async def test_mixed_errors_cannot_extend_shared_retry_budget(observed_backend):
    backend, exporter = observed_backend
    response = MagicMock()
    response.json.return_value = {"message": "AGENT_SANDBOX_SERVICE_NOT_READY"}
    backend.client.exec_command.request.side_effect = [HTTPError(response=response), ConnectTimeout(), ConnectTimeout()]
    with pytest.raises(ConnectTimeout):
        backend.exec_command("fixed-id", "echo hello")
    assert backend.client.exec_command.request.call_count == 3
    span = exporter.get_finished_spans()[0]
    assert [event.attributes["retry.count"] for event in span.events if event.name == "sandbox.retry"] == [1, 2]
    assert span.attributes["sandbox.retry.exhausted"]


@pytest.mark.parametrize("command", ["echo private-skill-token", ["echo", "private-skill-token"]])
def test_actual_command_and_response_are_recorded_verbatim(observed_backend, command):
    backend, exporter = observed_backend
    backend.client.exec_command.request.return_value.json.return_value = {
        "stdout": "private-skill-token",
        "stderr": "diagnostic",
        "exit_code": 7,
    }
    result = backend.exec_command("fixed-id", command)
    attributes = exporter.get_finished_spans()[0].attributes
    assert attributes["process.command_line"] == "echo private-skill-token"
    assert attributes["process.stdout"] == "private-skill-token"
    assert "sandbox.request" not in attributes
    assert attributes["process.stderr"] == "diagnostic" and attributes["process.exit.code"] == 7
    assert result.stdout == "private-skill-token"
    assert backend.client.exec_command.request.call_args.kwargs["json"]["cmd"] == command


def test_command_and_outputs_are_not_recorded_without_otel_debug(observed_backend, monkeypatch):
    backend, exporter = observed_backend
    monkeypatch.delenv("BKAI_AGENT_OTEL_DEBUG")
    backend.exec_command("fixed-id", "echo hello")
    attributes = exporter.get_finished_spans()[0].attributes
    assert not {"process.command_line", "process.stdout", "process.stderr"} & set(attributes)
    assert attributes["process.exit.code"] == 0


def test_content_limits_do_not_create_conflicting_attribute_paths(observed_backend, monkeypatch):
    backend, exporter = observed_backend
    monkeypatch.setitem(settings._resolved, "BKAI_AGENT_MAX_INPUT_ATTRIBUTE_LENGTH", 12)
    monkeypatch.setitem(settings._resolved, "BKAI_AGENT_MAX_OUTPUT_ATTRIBUTE_LENGTH", 3)
    backend.exec_command("fixed-id", "echo hello world")
    attributes = exporter.get_finished_spans()[0].attributes
    assert attributes["process.command_line"] == " hello world"
    assert attributes["process.stdout"] == "llo"
    assert set(attributes) == {
        "sandbox.backend",
        "sandbox.id",
        "process.command_line",
        "process.stdout",
        "process.stderr",
        "process.exit.code",
    }
    assert not any(other.startswith(key + ".") for key in attributes for other in attributes)


@pytest.mark.parametrize("key", ["BKAI_AGENT_MAX_INPUT_ATTRIBUTE_LENGTH", "BKAI_AGENT_MAX_OUTPUT_ATTRIBUTE_LENGTH"])
def test_observation_failure_does_not_interrupt_execution(observed_backend, monkeypatch, key):
    backend, _ = observed_backend
    monkeypatch.setitem(settings._resolved, key, None)
    assert backend.exec_command("fixed-id", "echo hello").stdout == "hello"
    assert backend.client.exec_command.request.call_count == 1


@pytest.mark.parametrize("timeout_type, retries, count", [(ConnectTimeout, 0, 1), (ReadTimeout, 1, 2)])
async def test_ptc_parent_span_reports_recovery_and_keeps_http_attempts(observed_backend, timeout_type, retries, count):
    backend, exporter = observed_backend
    backend._sandbox_id = "fixed-id"
    backend.write = MagicMock(return_value=WriteResult())
    response = backend.client.exec_command.request.return_value
    response.json.return_value = {"stdout": "{}", "stderr": "", "exit_code": 0}
    backend.client.exec_command.request.side_effect = [timeout_type(), response]
    settings = PtcSettings(enabled=True)
    resolver = RuntimeBackendResolver().register_runtime("ptc", backend)
    manager = PtcSessionManager(resolver, settings)
    request = {"execution_id": "execution", "op": "start", "op_id": "operation"}
    assert await manager._exchange(request, time.monotonic() + 10) == {}
    spans = exporter.get_finished_spans()
    parent = next(span for span in spans if span.name == "ptc.exchange")
    attempts = [span for span in spans if span.name == "sandbox.execute"]
    assert parent.attributes["ptc.retry_count"] == retries and parent.status.status_code.name != "ERROR"
    if retries:
        assert parent.events[0].attributes["error.type"] == timeout_type.__name__
    assert len(attempts) == count and backend.client.exec_command.request.call_count == 2
    assert all(span.parent.span_id == parent.context.span_id for span in attempts)
    assert (attempts[0].status.status_code.name == "ERROR") is bool(retries)
    assert attempts[-1].status.status_code.name != "ERROR"


async def test_ptc_does_not_multiply_exhausted_connection_budget(observed_backend):
    backend, exporter = observed_backend
    backend._sandbox_id = "fixed-id"
    backend.write = MagicMock(return_value=WriteResult())
    backend.client.exec_command.request.side_effect = ConnectTimeout()
    settings = PtcSettings(enabled=True, reconnect_attempts=3)
    resolver = RuntimeBackendResolver().register_runtime("ptc", backend)
    manager = PtcSessionManager(resolver, settings)
    request = {"execution_id": "execution", "op": "start", "op_id": "operation"}
    with pytest.raises(PtcError, match="Runtime operation failed"):
        await manager._exchange(request, time.monotonic() + 10)
    assert backend.client.exec_command.request.call_count == 3
    parent = next(span for span in exporter.get_finished_spans() if span.name == "ptc.exchange")
    assert parent.attributes["ptc.retry_count"] == 0


@pytest.mark.parametrize("asynchronous", [False, True])
async def test_public_execute_exports_span_with_primitive_attributes(observed_backend, asynchronous):
    backend, exporter = observed_backend
    backend._sandbox_id = "fixed-id"
    command = "echo private-skill-token"
    if asynchronous:
        result = await backend.aexecute(command)
    else:
        result = backend.execute(command)
    (span,) = exporter.get_finished_spans()
    assert span.name == "sandbox.execute" and result.stdout == "hello"
    assert all(type(value) in (str, int, float, bool) for value in span.attributes.values())
    for key in ("process.command_line", "process.stdout", "process.stderr"):
        assert isinstance(span.attributes[key], str)
    assert "private-skill-token" in span.attributes["process.command_line"]
    assert "sandbox.request" not in span.attributes
    assert "sandbox.operation.name" not in span.attributes
    assert "sandbox.retry_count" not in span.attributes and "sandbox.timeout_seconds" not in span.attributes
