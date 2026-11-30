from contextlib import nullcontext
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from aidev_agent_adapter.protocols.models import ReloadConfiguration
from aidev_agent_adapter.runtimes.openclaw import runner
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from opentelemetry.trace import StatusCode
from pydantic import ValidationError


@pytest.mark.parametrize("revision", ["../outside", "", "a" * 63, "F" * 64])
def test_reload_validates_revision_before_stopping_gateway(revision):
    with pytest.raises(ValidationError):
        ReloadConfiguration(revision=revision, generation=2, mcp={}, access_token="test", proof="receipt")


async def test_failed_candidate_restarts_previous_revision_and_reports_rollback(settings, monkeypatch):
    first = "a" * 64
    second = "b" * 64
    settings.source_revision, settings.generation = first, 1
    settings.engine_env["AIDEV_MCP_OLD"] = "old-private-value"
    change = {
        "revision": second,
        "generation": 2,
        "mcp": {},
        "proof": "change-receipt",
        "access_token": "test-new-grant",
    }
    attempts = []
    parents = []
    monkeypatch.setenv("AIDEV_STARTUP_TRACEPARENT", "00-" + "1" * 32 + "-" + "2" * 16 + "-01")
    change["traceparent"] = "00-" + "3" * 32 + "-" + "4" * 16 + "-01"

    async def run(profile, preview, binary, prompt, receipt, carrier):
        attempts.append((profile.source_revision, dict(receipt), dict(profile.engine_env)))
        parents.append(carrier["traceparent"])
        if len(attempts) == 1:
            return change
        if len(attempts) == 2:
            raise RuntimeError("Gateway readiness failed")

    monkeypatch.setattr(runner, "run_generation", AsyncMock(side_effect=run))
    await runner.supervise(settings, {}, "openclaw", None)
    assert [revision for revision, _, _ in attempts] == [first, second, first]
    assert "AIDEV_MCP_OLD" not in attempts[1][2]
    assert attempts[2][1] == {"reload_proof": "change-receipt", "reload_failed": True}
    assert attempts[2][2]["AIDEV_MCP_OLD"] == "old-private-value"
    assert parents == ["00-" + "1" * 32 + "-" + "2" * 16 + "-01", change["traceparent"], change["traceparent"]]


@pytest.mark.parametrize("ready", [True, False])
async def test_generation_spans_end_at_readiness_and_propagate_to_registration(settings, monkeypatch, ready):
    provider = TracerProvider()
    exporter = InMemorySpanExporter()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    monkeypatch.setattr(runner, "tracer", provider.get_tracer("test"))
    monkeypatch.setattr(runner, "PlatformClient", MagicMock(return_value=SimpleNamespace(close=AsyncMock())))
    sync = AsyncMock(return_value=SimpleNamespace(environment={}))
    monkeypatch.setattr(runner, "ConfigSynchronizer", lambda *args: SimpleNamespace(sync=sync))
    monkeypatch.setattr(runner, "Adapter", lambda *args: nullcontext(None))
    monkeypatch.setattr(runner, "_managed_gateway", lambda *args: nullcontext(None))
    monkeypatch.setattr(
        runner, "wait_for_gateway", AsyncMock(side_effect=None if ready else RuntimeError("private text"))
    )
    for key in ("CHANNEL_RUNNER_URL", "CHANNEL_RUNNER_TICKET_FILE", "SANDBOX_ID"):
        monkeypatch.setenv(key, "test")
    register = AsyncMock()
    monkeypatch.setattr(runner, "serve_runner", register)

    async def registered(gateway, handshake):
        assert len(exporter.get_finished_spans()) == 4
        await handshake

    monkeypatch.setattr(runner, "run_runner_with_gateway", registered)
    carrier = {"traceparent": "00-" + "1" * 32 + "-" + "2" * 16 + "-01"}
    with nullcontext() if ready else pytest.raises(RuntimeError, match="private text"):
        await runner.run_generation(settings, {}, "openclaw", None, {}, carrier)
    spans = {span.name: span for span in exporter.get_finished_spans()}
    prepare = spans.pop("adapter.prepare")
    assert prepare.context.trace_id == int("1" * 32, 16)
    assert prepare.parent.span_id == int("2" * 16, 16)
    assert set(spans) == {"adapter.config.sync", "openclaw.gateway.start", "openclaw.gateway.wait_ready"}
    assert all(span.parent.span_id == prepare.context.span_id for span in spans.values())
    if ready:
        assert (
            register.call_args.kwargs["startup_trace"]["traceparent"].split("-")[2] == f"{prepare.context.span_id:016x}"
        )
    else:
        register.assert_not_called()
        assert spans["openclaw.gateway.wait_ready"].status.status_code == StatusCode.ERROR
        assert prepare.status.description == "RuntimeError"
        assert not prepare.events
