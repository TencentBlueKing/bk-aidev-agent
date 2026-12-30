from contextlib import asynccontextmanager, nullcontext
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from aidev_agent_adapter.api.bk_aidev import PlatformAPI
from aidev_agent_adapter.protocols import models
from aidev_agent_adapter.protocols.models import ReloadConfiguration
from aidev_agent_adapter.runtimes.hermes import home
from aidev_agent_adapter.runtimes.openclaw import runner
from aidev_agent_adapter.runtimes.openclaw.spec import OpenClawSpec
from aidev_agent_adapter.services.proxies.credentials import CredentialStore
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

    async def run(profile, preview, binary, prompt, receipt, carrier, *, checkpoint, restore):
        attempts.append((profile.source_revision, dict(receipt), dict(profile.engine_env)))
        parents.append(carrier["traceparent"])
        if len(attempts) == 1:
            return change, SimpleNamespace(checkpoint=checkpoint)
        if len(attempts) == 2:
            raise RuntimeError("Gateway readiness failed")
        assert restore is not None
        return None, restore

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
    adapter = AsyncMock()
    monkeypatch.setattr(runner, "Adapter", lambda *args: nullcontext(adapter))
    monkeypatch.setattr(runner, "_managed_gateway", lambda *args: nullcontext(None))
    monkeypatch.setattr(
        runner, "wait_for_gateway", AsyncMock(side_effect=None if ready else RuntimeError("private text"))
    )
    for key in ("CHANNEL_RUNNER_URL", "CHANNEL_RUNNER_TICKET_FILE", "SANDBOX_ID"):
        monkeypatch.setenv(key, "test")
    register = AsyncMock()
    monkeypatch.setattr(runner, "serve_runner", register)

    async def registered(gateway, handshake):
        adapter.ready.assert_awaited_once()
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


@pytest.mark.parametrize("failed_stage", ["sync", "ready"])
async def test_rollback_reinstalls_applied_draft_without_fetch(settings, monkeypatch, tmp_path, failed_stage):
    agent_dir = tmp_path / "agent"
    agent_dir.mkdir()
    (agent_dir / "unmanaged").write_text("keep")
    monkeypatch.setattr(OpenClawSpec, "agent_dir", agent_dir)
    settings.config_source = "agent_info"
    settings.mounted_storage = True
    settings.ephemeral_state = True
    settings.source_revision, settings.generation = "a" * 64, 1
    settings.version = "draft"
    old = {
        "code": settings.agent_code,
        "app_code": settings.agent_app_code,
        "allowed_access": True,
        "config_generation": 1,
        "prompt": {"type": "inline", "content": "gen 1"},
        "skills": [],
        "mcps": [],
    }
    current = {
        **old,
        "config_generation": 2,
        "prompt": {"type": "inline", "content": "gen 2"},
        "skills": [{"skill_code": "absent", "id": 10, "version": "1.0.0"}] if failed_stage == "sync" else [],
    }
    check = AsyncMock(side_effect=[old, current, current])
    monkeypatch.setattr(PlatformAPI, "agent_info", check)
    monkeypatch.setattr(
        runner.PlatformClient, "download_bound_skill", AsyncMock(side_effect=RuntimeError("Skill unavailable"))
    )

    @asynccontextmanager
    async def gateway(*_):
        yield None

    async def wait_ready(_):
        if failed_stage == "ready" and (agent_dir / "SOUL.md").read_text() == "gen 2":
            raise RuntimeError("candidate failed readiness")
        assert (agent_dir / "SOUL.md").read_text() == "gen 1"

    async def register(*_, receipt, **__):
        if not receipt:
            return {"revision": "b" * 64, "generation": 2, "proof": "r", "access_token": "test"}
        assert receipt == {"reload_proof": "r", "reload_failed": True}
        assert (agent_dir / "SOUL.md").read_text() == "gen 1"
        assert (agent_dir / "unmanaged").read_text() == "keep"
        return None

    monkeypatch.setattr(runner, "Adapter", lambda *_: nullcontext(AsyncMock()))
    monkeypatch.setattr(runner, "_managed_gateway", gateway)
    monkeypatch.setattr(runner, "wait_for_gateway", wait_ready)
    monkeypatch.setattr(runner, "serve_runner", register)

    async def registered(_gateway, handshake):
        return await handshake

    monkeypatch.setattr(runner, "run_runner_with_gateway", registered)
    for key in ("CHANNEL_RUNNER_URL", "CHANNEL_RUNNER_TICKET_FILE", "SANDBOX_ID"):
        monkeypatch.setenv(key, "test")
    await runner.supervise(settings, None, "openclaw", None)
    assert check.await_count == 3


def test_reload_preserves_credential_version_and_rejects_delayed_token():
    store = CredentialStore("start", version=1)
    assert store.update("refresh", version=2)
    for version, token in [(3, "latest"), (2, "late"), (None, "legacy")]:
        frame = ReloadConfiguration(
            credential_version=version, access_token=token, revision="a" * 64, generation=7, proof="test"
        ).for_runner("draft")
        assert store.apply_reload_token(frame["access_token"], version=frame.get("credential_version")) == "latest"
    assert store.version == 3


async def test_dual_uid_openclaw_uses_only_engine_recovery(tmp_path, monkeypatch):
    monkeypatch.setattr(runner, "engine_identity", lambda: (123, 123))
    monkeypatch.setattr(runner, "fast_recover_stale_gateway_lock", MagicMock(side_effect=AssertionError))
    cli = AsyncMock(return_value="clean_start")
    monkeypatch.setattr(runner, "recover_stale_gateway_lock", cli)
    stack = MagicMock()
    stack.enter_async_context = AsyncMock()
    settings = SimpleNamespace(mounted_storage=True, ephemeral_state=False, root=tmp_path)
    env = {"OPENCLAW_STATE_DIR": str(tmp_path)}
    await runner._start_gateway(stack, settings, "openclaw", env)
    cli.assert_awaited_once_with("openclaw", env)


def test_hermes_install_runs_only_after_dropping_identity(tmp_path, monkeypatch):
    snapshot = tmp_path / "config"
    snapshot.mkdir()
    monkeypatch.setattr(home, "engine_identity", lambda: (1001, 1001))
    monkeypatch.setattr(home, "wrap_engine_command", lambda args: ["drop", *args])
    monkeypatch.setattr(home, "_install", MagicMock(side_effect=AssertionError))
    original = home.subprocess.run
    run = MagicMock(side_effect=lambda args, **kwargs: original(args[1:], **kwargs))
    monkeypatch.setattr(home.subprocess, "run", run)
    (snapshot / "SOUL.md").write_text("sample")
    assert (home.prepare_runtime_home(tmp_path, snapshot) / "SOUL.md").read_text() == "sample"
    assert run.call_args.args[0][0] == "drop"
    assert run.call_args.kwargs["env"] == {}
    tmp_path.chmod(0o777)
    with pytest.raises(ValueError, match="unsafe"):
        home.prepare_runtime_home(tmp_path, snapshot)


@pytest.mark.parametrize("permissions", [0o775, 0o777])
def test_persistent_hermes_stages_outside_user_volume(settings, tmp_path, monkeypatch, permissions):
    volume = tmp_path / "pv"
    volume.mkdir()
    volume.chmod(permissions)
    settings.root.mkdir(mode=0o700)
    monkeypatch.setattr(models, "USER_VOLUME", volume)
    settings.mounted_storage = True
    settings.config_source = "agent_info"
    assert settings.state_root == volume
    snapshot = tmp_path / "snapshot"
    snapshot.mkdir()
    (snapshot / "SOUL.md").write_text("v1")
    monkeypatch.setattr(home, "engine_identity", lambda: (1000, 1000))
    original = home.subprocess.run

    def run(args, **kwargs):
        assert args[0] == "drop"
        assert Path(args[6]).is_relative_to(settings.root)
        assert args[7:] == ["--local", str(settings.root / "hermes-assets"), "18791"]
        return original(args[1:], **kwargs)

    monkeypatch.setattr(home, "wrap_engine_command", lambda args: ["drop", *args])
    monkeypatch.setattr(home.subprocess, "run", run)
    target = home.prepare_runtime_home(settings.state_root, snapshot, staging_root=settings.root)
    assert target == volume / "hermes-runtime"
    assert (target / "SOUL.md").readlink() == settings.root / "hermes-assets/current/SOUL.md"
    (target / "state.db").write_bytes(b"keep")
    (snapshot / "SOUL.md").write_text("v2")
    home.prepare_runtime_home(settings.state_root, snapshot, staging_root=settings.root)
    assert (target / "SOUL.md").read_text() == "v2"
    assert (target / "state.db").read_bytes() == b"keep"
    assert not list(target.glob(".hermes-install-*"))
    assert not list(settings.root.glob(".hermes-home-*"))
