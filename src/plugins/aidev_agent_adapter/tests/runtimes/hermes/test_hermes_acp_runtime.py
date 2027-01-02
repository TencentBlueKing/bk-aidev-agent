import time
from contextlib import asynccontextmanager
from types import SimpleNamespace

import pytest
from aidev_agent_adapter.runtimes.hermes import acp, otel_plugin
from aidev_agent_adapter.services.config_sync import Snapshot
from opentelemetry import context


async def test_failed_handshake_releases_gateway_and_observer_before_retry(settings, tmp_path, monkeypatch):
    runtime = acp.HermesACP()
    settings.hermes_gateway_command = ["hermes", "gateway"]
    events = []
    sockets = []

    @asynccontextmanager
    async def gateway(*args, **kwargs):
        events.append("gateway up")
        try:
            yield SimpleNamespace(returncode=None)
        finally:
            events.append("gateway down")

    @asynccontextmanager
    async def handshake(env):
        assert runtime.receiver is not None
        assert env["TMPDIR"] == str(settings.root / "hermes-tmp")
        assert env["XDG_CACHE_HOME"] == str(settings.root / "hermes-cache")
        sockets.append(runtime.receiver.pathname)
        assert sockets[-1].is_socket()
        raise RuntimeError("ACP handshake failed")
        yield

    monkeypatch.setattr(acp, "managed_gateway", gateway)
    snapshot = Snapshot(tmp_path, "revision", "hermes")
    for _ in range(2):
        with pytest.raises(RuntimeError, match="ACP handshake failed"):
            async with runtime.connect(settings, snapshot, tmp_path, {}, handshake):
                pytest.fail("failed handshake became ready")
        assert runtime.receiver is None
        assert not sockets[-1].exists()
    assert events == ["gateway up", "gateway down"] * 2
    assert sockets[0] != sockets[1]


def test_shared_affinity_never_links_two_active_turns():
    runtime = acp.HermesACP()
    affinity = "gwk_" + "a" * 24
    parent = context.get_current()
    with runtime.turn("a"):
        runtime._associate_affinity("a", affinity, time.time_ns())
        with runtime.turn("b"):
            runtime._associate_affinity("b", affinity, time.time_ns())
            assert runtime.trace_parent(affinity) is None
        assert runtime.trace_parent(affinity) is parent
    assert runtime.trace_parent(affinity) is None


@pytest.mark.parametrize("affinity", ["gwk_" + "b" * 24, None])
async def test_observer_only_sends_turn_binding_and_start_time(monkeypatch, affinity):
    hooks = {}
    received = []
    with acp.hermes_model_receiver(lambda *args: received.append(args)) as receiver:
        monkeypatch.setenv(otel_plugin.SOCKET_ENV, str(receiver.pathname))
        monkeypatch.setattr(otel_plugin, "get_affinity_scope", (lambda: affinity) if affinity else None)
        otel_plugin.register(SimpleNamespace(register_hook=hooks.__setitem__))
        assert set(hooks) == {"pre_api_request"}
        hooks["pre_api_request"](task_id="session", started_at=1.5, request={"content": "private"})
        hooks["pre_api_request"](task_id="", started_at=1.5)
        receiver.drain()
    assert received == [("session", affinity, 1500000000)]
