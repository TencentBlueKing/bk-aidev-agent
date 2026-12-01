import httpx
import pytest
from aidev_agent_adapter.telemetry import progress


@pytest.mark.parametrize("online", [True, False])
async def test_bootstrap_failure_report_is_redacted_and_preserves_exception(monkeypatch, online):
    events = []

    async def post(client, url, *, json, headers):
        assert headers == {"X-Startup-Ticket": "grant"}
        events.append(json)
        if not online:
            raise httpx.ConnectError("connection refused")
        return httpx.Response(204)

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
