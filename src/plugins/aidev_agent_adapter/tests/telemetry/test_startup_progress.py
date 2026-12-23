import json as json_module
import os

import httpx
import pytest
from aidev_agent_adapter.exceptions import PlatformError
from aidev_agent_adapter.telemetry import otel, progress
from aidev_agent_adapter.telemetry.startup import startup_span
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.trace.propagation.tracecontext import TraceContextTextMapPropagator


@pytest.mark.parametrize("online", [True, False])
async def test_bootstrap_failure_report_is_redacted_and_preserves_exception(monkeypatch, online):
    events = []

    async def post(client, url, *, json, headers):
        assert json_module.loads(client.headers["X-Bkapi-Authorization"]) == {
            "bk_app_code": "test-app",
            "bk_app_secret": "fixture",
            "access_token": "test-auth",
        }
        assert client.headers["X-Bk-Tenant-Id"] == "test-tenant"
        assert headers == {"X-Startup-Ticket": "grant"}
        events.append(json)
        if not online:
            raise httpx.ConnectError("connection refused")
        return httpx.Response(204)

    monkeypatch.setenv("AIDEV_APP_SECRET", "fixture")
    monkeypatch.setenv("CHANNEL_RUNNER_URL", "wss://channel.example/runner/")
    monkeypatch.setenv("AIDEV_ACCESS_TOKEN", "test-auth")
    monkeypatch.setenv("AIDEV_STARTUP_PROGRESS_APP_CODE", "test-app")
    monkeypatch.setenv("AIDEV_STARTUP_PROGRESS_TENANT_ID", "test-tenant")
    monkeypatch.setenv("AIDEV_STARTUP_PROGRESS_URL", "https://channel.example/progress/")
    monkeypatch.setenv("AIDEV_STARTUP_PROGRESS_TICKET", "grant")
    monkeypatch.setattr(httpx.AsyncClient, "post", post)
    with pytest.raises(ValueError, match="private upstream message"):
        async with progress.reporting():
            with progress.phase("adapter.config.sync"):
                raise ValueError("private upstream message")
    failures = [event for event in events if event["outcome"] == "failed"]
    assert len(failures) == (1 if online else 2)
    assert all(e["stage"] == "adapter.config.sync" and e["detail"] == "ValueError" for e in failures)
    assert "private" not in str(events)


async def test_registration_finishes_bootstrap_before_reconnect_errors(monkeypatch):
    events = []

    async def send(self, event):
        events.append(event)

    monkeypatch.setattr(progress.StartupReporter, "send", send)
    monkeypatch.setenv("AIDEV_STARTUP_PROGRESS_URL", "https://channel.example/progress/")
    monkeypatch.setenv("AIDEV_STARTUP_PROGRESS_TICKET", "grant")
    with pytest.raises(OSError):
        async with progress.reporting():
            with progress.phase("runner.connect"):
                progress.registered()
                raise OSError("lost connection")
    assert [e["outcome"] for e in events if e["stage"] == "runner.connect"] == ["started", "ok"]
    assert not any(e["outcome"] == "failed" for e in events)


@pytest.mark.parametrize(
    ("message", "reason"),
    [
        ("AIDev request failed: HTTP 404", "api_http_404"),
        ("AIDev request failed", "api_unavailable"),
        ("agent identity mismatch", "identity_mismatch"),
        ("agent access is not authorized", "access_denied"),
        ("duplicate MCP configuration", "invalid_mcp"),
        ("MCP credential destination is not explicitly allowed", "mcp_auth_origin"),
        ("agent volume missing Skill abc_skill version 0.0.3", "skill_missing"),
        ("invalid Skill version for abc_skill", "invalid_skill"),
        ("Skill version must be explicit", "invalid_skill"),
        ("OpenClaw platform model selection requires a bound model", "model_missing"),
        ("prompt must contain system/developer instructions only", "invalid_prompt"),
        ("something private", "PlatformError"),
    ],
)
def test_failure_reason_uses_short_codes(message, reason):
    detail = progress.failure_reason(PlatformError(message))
    assert detail == reason and len(detail) <= 48


async def test_relayed_stage_spans_follow_progress_events(monkeypatch):
    events, batches = [], []

    async def send(self, event):
        events.append(event)

    async def send_spans(self, spans):
        batches.append(spans)

    relay = otel.RelaySpanProcessor()
    provider = TracerProvider()
    provider.add_span_processor(relay)
    tracer = provider.get_tracer(__name__)
    monkeypatch.setattr(otel, "_relay", relay)
    monkeypatch.setattr(progress.StartupReporter, "send", send)
    monkeypatch.setattr(progress.StartupReporter, "send_spans", send_spans)
    monkeypatch.setenv("AIDEV_STARTUP_PROGRESS_URL", "https://channel.example/progress/")
    monkeypatch.setenv("AIDEV_STARTUP_PROGRESS_TICKET", "grant")
    parent = TraceContextTextMapPropagator().extract({"traceparent": "00-" + "5" * 32 + "-" + "6" * 16 + "-01"})
    with pytest.raises(PlatformError):
        async with progress.reporting():
            with startup_span(tracer, "adapter.prepare", context=parent):
                with progress.phase("adapter.config.sync"), startup_span(tracer, "adapter.config.sync"):
                    with startup_span(tracer, "agent.info"):
                        raise PlatformError("AIDev request failed: HTTP 404")
    failed = next(e for e in events if e["outcome"] == "failed")
    assert failed == {**failed, "stage": "adapter.config.sync", "detail": "api_http_404", "relay": True}
    spans = {span["name"]: span for batch in batches for span in batch}
    # 外层 adapter.prepare 在失败事件之后结束，仍须在关闭客户端前补发。
    assert set(spans) == {"adapter.prepare", "adapter.config.sync", "agent.info"}
    assert spans["adapter.prepare"]["parent_span_id"] == "6" * 16
    assert spans["agent.info"]["parent_span_id"] == spans["adapter.config.sync"]["span_id"]
    assert all(s["attributes"]["aidev.reason"] == s["status_message"] == "api_http_404" for s in spans.values())
    assert not relay.drain(16)


async def test_reporting_reuses_runner_ticket_and_adapter_config_without_popping(monkeypatch):
    captured = []

    async def post(client, url, *, json, headers):
        captured.append(
            {
                "url": url,
                "ticket": headers["X-Startup-Ticket"],
                "auth": json_module.loads(client.headers["X-Bkapi-Authorization"]),
                "tenant": client.headers["X-Bk-Tenant-Id"],
                "event": json,
            }
        )
        return httpx.Response(204)

    profile = json_module.dumps({"agent_app_code": "agent-app", "tenant_id": "tenant-a"})
    monkeypatch.delenv("AIDEV_STARTUP_PROGRESS_TICKET", raising=False)
    monkeypatch.delenv("AIDEV_STARTUP_PROGRESS_APP_CODE", raising=False)
    monkeypatch.delenv("AIDEV_STARTUP_PROGRESS_TENANT_ID", raising=False)
    monkeypatch.setenv("CHANNEL_RUNNER_URL", "wss://channel.example/runner/")
    monkeypatch.setenv("CHANNEL_RUNNER_TICKET", "runner-ticket")
    monkeypatch.setenv("AIDEV_ADAPTER_CONFIG", profile)
    monkeypatch.setenv("AIDEV_ACCESS_TOKEN", "tok-1")
    monkeypatch.setenv("AIDEV_STARTUP_PROGRESS_URL", "https://channel.example/progress/")
    monkeypatch.setattr(httpx.AsyncClient, "post", post)

    async with progress.reporting():
        assert os.environ["CHANNEL_RUNNER_TICKET"] == "runner-ticket"
        assert os.environ["AIDEV_ADAPTER_CONFIG"] == profile
        with progress.phase("adapter.config.sync"):
            pass

    assert captured
    assert all(item["ticket"] == "runner-ticket" for item in captured)
    assert all(item["auth"] == {"bk_app_code": "agent-app", "access_token": "tok-1"} for item in captured)
    assert all(item["tenant"] == "tenant-a" for item in captured)


@pytest.mark.parametrize(
    ("left", "right", "schemes", "expected"),
    [
        ("wss://channel.example/runner", "https://channel.example/progress", {"ws", "wss"}, True),
        ("wss://channel.example:443/runner", "https://channel.example/progress", {"ws", "wss"}, True),
        ("wss://channel.example:8443/runner", "https://channel.example:8443/progress", {"ws", "wss"}, True),
        ("wss://[2001:db8::1]/runner", "https://[2001:db8::1]:443/progress", {"ws", "wss"}, True),
        ("ws://channel.example/runner", "http://channel.example/progress", {"ws", "wss"}, True),
        ("ws://channel.example:80/runner", "http://channel.example/progress", {"ws", "wss"}, True),
        ("ws://channel.example:8080/runner", "http://channel.example:8080/progress", {"ws", "wss"}, True),
        ("ws://[2001:db8::1]/runner", "http://[2001:db8::1]:80/progress", {"ws", "wss"}, True),
        ("https://platform.example/stag", "https://platform.example/progress", {"https"}, True),
        ("ws://channel.example/runner", "https://channel.example/progress", {"ws", "wss"}, False),
        ("ws://channel.example:443/runner", "https://channel.example/progress", {"ws", "wss"}, False),
        ("ws://channel.example:8080/runner", "https://channel.example:8080/progress", {"ws", "wss"}, False),
        ("wss://channel.example/runner", "http://channel.example/progress", {"ws", "wss"}, False),
        ("ws://channel.example:8080/runner", "http://channel.example/progress", {"ws", "wss"}, False),
        ("http://platform.example/stag", "https://platform.example/progress", {"https"}, False),
        ("wss://user:pass@channel.example/runner", "https://channel.example/progress", {"ws", "wss"}, False),
        ("ws://channel.example:99999/runner", "http://channel.example/progress", {"ws", "wss"}, False),
        ("wss://channel.example:0/runner", "https://channel.example:0/progress", {"ws", "wss"}, False),
        ("ws://channel.example:/runner", "http://channel.example/progress", {"ws", "wss"}, False),
        ("ws://channel.example/runner#frag", "http://channel.example/progress", {"ws", "wss"}, False),
        ("wss://channel.example/runner#", "https://channel.example/progress", {"ws", "wss"}, False),
        ("ws://channel.example/runner#", "http://channel.example/progress", {"ws", "wss"}, False),
        ("wss://channel.example/runner\\path", "https://channel.example/progress", {"ws", "wss"}, False),
        ("ws://channel.example/runner\\path", "http://channel.example/progress", {"ws", "wss"}, False),
    ],
)
def test_same_origin_enforces_scheme_pairing_and_default_ports(left, right, schemes, expected):
    assert progress._same_origin(left, right, expected_schemes=schemes) is expected


@pytest.mark.parametrize(
    ("url", "schemes"),
    [
        ("wss://channel.example:0/runner", {"ws", "wss"}),
        ("ws://channel.example:0/runner", {"ws", "wss"}),
        ("https://channel.example:0/progress", {"https"}),
        ("wss://channel.example/runner#", {"ws", "wss"}),
        ("wss://channel.example/runner\\path", {"ws", "wss"}),
    ],
)
def test_parsed_origin_rejects_zero_port_empty_fragment_and_backslash(url, schemes):
    assert progress._parsed_origin(url, allowed_schemes=schemes) is None
