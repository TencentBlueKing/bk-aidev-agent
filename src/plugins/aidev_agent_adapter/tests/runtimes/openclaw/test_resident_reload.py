import asyncio
import json
import logging
from contextlib import asynccontextmanager, nullcontext
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from aidev_agent_adapter.api.bk_aidev import PlatformAPI
from aidev_agent_adapter.exceptions import PlatformError
from aidev_agent_adapter.protocols.models import Bundle, published_revision
from aidev_agent_adapter.runtimes.openclaw import reload, runner
from aidev_agent_adapter.runtimes.openclaw.gateway_client import OpenClawGatewayClient
from aidev_agent_adapter.runtimes.openclaw.spec import OpenClawSpec
from aidev_agent_adapter.services import runner as runner_service
from aidev_agent_adapter.services.config_sync import Snapshot
from aidev_agent_adapter.services.platform import _draft_grants
from aidev_agent_adapter.services.proxies import CredentialStore
from aidev_agent_adapter.telemetry import otel
from opentelemetry import trace
from opentelemetry.sdk.trace import TracerProvider


def control_client(monkeypatch):
    client = OpenClawGatewayClient(url="ws://localhost", token="local", on_update=AsyncMock())
    monkeypatch.setattr(reload, "open_gateway_connection", lambda **kwargs: nullcontext((client, None)))
    return client


def applied(revision, *, valid=True):
    return {"valid": valid, "configRevisionHash": revision, "appliedConfigHash": revision}


async def test_wait_for_current_config_and_refresh_skill_versions(tmp_path, monkeypatch, caplog):
    caplog.set_level(logging.INFO, logger=reload.__name__)
    live = reload.ResidentGateway(tmp_path, 18789)
    profile = tmp_path / "openclaw.json"
    profile.write_text("old")
    env = {"OPENCLAW_GATEWAY_TOKEN": "local"}
    snapshot = Snapshot(tmp_path, "r1", "openclaw", profile)
    startup = env.copy()
    assert not await live.prepare(snapshot, startup, rollback=False)
    watched = Path(startup["OPENCLAW_CONFIG_PATH"])
    live.process = SimpleNamespace(returncode=None)
    client = control_client(monkeypatch)
    report = {"workspaceDir": str(tmp_path), "skills": []}
    client._request = AsyncMock(
        side_effect=[
            applied("old"),
            applied("old"),
            {**applied("new"), "appliedConfigHash": "old"},
            applied("new"),
            report,
            applied("new"),
            report,
            applied("new"),
            report,
        ]
    )
    profile.write_text("new")
    for version in ("1", "2", None):
        skills = (("docs", version, "digest"),) if version else ()
        snap = Snapshot(tmp_path, "r2", "openclaw", profile, skill_versions=skills)
        assert await live.prepare(snap, env.copy(), rollback=False)
        assert watched.read_text() == "new"
    assert [call.args for call in client._request.await_args_list].count(("skills.status", {"refresh": True})) == 3
    await live.close()
    assert not watched.exists()
    assert caplog.text.count("stage=wait_applied result=success") == 1
    assert caplog.text.count("stage=wait_applied result=skipped_unchanged") == 2
    assert caplog.text.count("stage=skills_status result=success") == 3


@pytest.mark.parametrize("reason", ["rollback", "exit", "env", "missing", "invalid", "timeout", "skills"])
async def test_unconfirmed_reload_releases_old_process_before_restart(tmp_path, monkeypatch, reason, caplog):
    caplog.set_level(logging.INFO, logger=reload.__name__)
    profile = tmp_path / "openclaw.json"
    profile.write_text("old")
    live = reload.ResidentGateway(tmp_path, 18789)
    snapshot = Snapshot(tmp_path, "r1", "openclaw", profile)
    env = {"OPENCLAW_GATEWAY_TOKEN": "local"}
    assert not await live.prepare(snapshot, env.copy(), rollback=False)
    stopped = Mock()
    live.stack.callback(stopped)
    live.process = SimpleNamespace(returncode=1 if reason == "exit" else None)
    if reason == "env":
        env["HOME"] = "different"
    client = control_client(monkeypatch)
    client._request = AsyncMock(return_value=applied("old"))
    if reason == "missing":
        client._request.return_value = {"valid": True}
    if reason == "invalid":
        client._request.return_value = applied("old", valid=False)
    if reason == "skills":
        client._request.side_effect = [applied("old"), {"workspaceDir": "/another", "skills": []}]
        snapshot = Snapshot(tmp_path, "r2", "openclaw", profile, skill_versions=(("docs", "1", "sha"),))
    if reason == "timeout":
        profile.write_text("changed")
        monkeypatch.setenv("AIDEV_OPENCLAW_RELOAD_TIMEOUT_SECONDS", "0.01")
    assert not await live.prepare(snapshot, env, rollback=reason == "rollback")
    stopped.assert_called_once()
    expected = {
        "rollback": "skipped reason=rollback",
        "exit": "skipped reason=process_exited",
        "env": "skipped reason=environment_changed",
        "missing": "stage=config_get result=error",
        "invalid": "stage=config_get result=error",
        "timeout": "stage=wait_applied result=timeout",
        "skills": "stage=skills_status result=error",
    }
    assert expected[reason] in caplog.text
    if reason in {"rollback", "exit", "env"}:
        client._request.assert_not_awaited()
    assert Path(env["OPENCLAW_CONFIG_PATH"]).read_text() == profile.read_text()
    assert live.process is None
    await live.close()


@pytest.mark.parametrize("published,missing", [(False, False), (True, False), (False, True)])
async def test_credential_rotation_restarts_gateway_and_rebinds_proxy(
    settings, tmp_path, monkeypatch, published, missing, deployment_env
):
    settings.version = "1.0.0" if published else "draft"
    settings.source_revision = "a" * 64
    settings.mounted_storage = True
    settings.generation = 1
    settings.root.mkdir()
    settings.engine_env["OPENCLAW_GATEWAY_TOKEN"] = "local"
    settings.openclaw_model_provider = "demo"
    settings.native_config["models"] = {"providers": {"demo": {"baseUrl": "http://localhost/v1"}}}
    runner.configure_gateway(settings)
    monkeypatch.setattr(OpenClawSpec, "agent_dir", tmp_path / "agent")
    monkeypatch.setenv("AIDEV_OPENCLAW_DIRECT_GATEWAY", "1")
    settings.subject_id = "alice"
    skill = {"id": 1, "skill_code": "sample", "version": "2.0"}
    bundle = Bundle(agent_code="app", version=settings.version, prompt="Old", model_code="one", skills=[skill])
    monkeypatch.setattr(
        PlatformAPI, "skill_detail", AsyncMock(return_value={**skill, "sandbox": {"envs": {"CUSTOM": "fixture"}}})
    )

    async def fetch(client, *args, **kwargs):
        assert client.settings.version == bundle.version
        return bundle

    monkeypatch.setattr(runner.PlatformClient, "fetch", fetch)
    if missing:
        access = {"code": settings.agent_code, "app_code": settings.agent_app_code, "allowed_access": True}
        settings._authorization = _draft_grants(access)
        monkeypatch.setattr(PlatformAPI, "agent_info", AsyncMock(return_value={**access, "config_generation": 2}))
        monkeypatch.setattr(
            runner.PlatformClient, "download_bound_skill", AsyncMock(side_effect=PlatformError("Skill unavailable"))
        )
    proxy = SimpleNamespace(route=None)
    store = CredentialStore("initial")
    callbacks = []
    processes = []
    registrations = []
    client = control_client(monkeypatch)
    client._request = AsyncMock(side_effect=[applied("one"), applied("two")])

    @asynccontextmanager
    async def process(binary, env, stream):
        assert env["ACCESS_TOKEN"] == ("fresh" if processes else settings.access_token.get_secret_value())
        assert env["TENANT_ID"] == settings.tenant_id
        assert env["BKAI_USERNAME"] == "alice" and env["CUSTOM"] == "fixture"
        assert env["WORKSPACE"] == "/app/workspace" and env["STORAGE_PATH"] == "/app/.storage"
        assert deployment_env.items() <= env.items()
        processes.append(Path(env["OPENCLAW_CONFIG_PATH"]))
        yield SimpleNamespace(returncode=None, wait=asyncio.Event().wait)
        callbacks.append("stop")

    async def register(adapter, **kwargs):
        registrations.append(kwargs["receipt"])
        profile = json.loads(processes[-1].read_text())
        assert profile["skills"]["load"]["watch"] is False
        assert profile["models"]["catalogRefresh"] == {"enabled": False}
        assert profile["gateway"]["reload"]["mode"] == "hybrid"
        assert callbacks == ["stop"] * (len(registrations) - 1)
        inputs = profile["models"]["providers"]["demo"]["models"][0]["input"]
        assert inputs == (["text"] if len(registrations) == 1 or missing else ["text", "image"])
        if len(registrations) == 1:
            assert proxy.route.model == "one"
            assert proxy.route.expected_prompt == "Old"
            if missing:
                bundle.skills = [{"skill_code": "missing", "version": "1.0.0", "id": 10}]
            bundle.prompt = "New"
            bundle.model_code = "two"
            bundle.support_vision = True
            bundle.mcp_servers = {
                "docs": {"url": "https://mcp.example.test", "headers": {"X-Test": "test-credential-content"}}
            }
            change = {"revision": "b" * 64, "generation": 2, "proof": "receipt", "access_token": "fresh"}
            if published:
                bundle.version = "1.1.0"
                change.update(agent_version=bundle.version, revision=published_revision(bundle.version, 2))
            return change
        if missing:
            assert (tmp_path / "agent" / "SOUL.md").read_text() == "Old"
            assert proxy.route.expected_prompt == "Old"
            assert proxy.route.model == "one"
            assert proxy.route.token_provider() == "fresh"
            return
        assert (tmp_path / "agent" / "SOUL.md").read_text() == "New"
        assert proxy.route.expected_prompt == "New"
        assert profile["agents"]["defaults"]["model"] == "demo/two"
        assert profile["mcp"]["servers"]["docs"]["url"].startswith("http://127.0.0.1:")
        assert "test-credential-content" not in str(profile)
        assert proxy.route.model == "two"
        assert proxy.route.token_provider() == "fresh"

    monkeypatch.setattr(runner, "_managed_gateway", process)
    monkeypatch.setattr(runner, "Adapter", lambda *args: nullcontext(AsyncMock()))
    monkeypatch.setattr(runner, "wait_for_gateway", AsyncMock())
    monkeypatch.setattr(runner, "recover_stale_gateway_lock", AsyncMock(return_value="clean_start"))
    monkeypatch.setattr(runner._LAUNCHER, "serve_resident", register)
    await runner.supervise(settings, None, "openclaw", None, model_proxy=proxy, credential_store=store)
    expected = {"reload_proof": "receipt"}
    if missing:
        expected["reload_failed"] = True
        runner.PlatformClient.download_bound_skill.assert_awaited_once()
    assert registrations == [{}, expected]
    assert len(processes) == 2
    assert callbacks == ["stop", "stop"]
    assert proxy.route is None
    assert runner.wait_for_gateway.await_count == 2
    assert runner.recover_stale_gateway_lock.await_count == 2


@pytest.mark.parametrize("raw", ["", "bad", "0", "-0.1", "NaN", "inf", "-inf", "1e999"])
def test_invalid_reload_timeout(monkeypatch, raw):
    monkeypatch.setenv("AIDEV_OPENCLAW_RELOAD_TIMEOUT_SECONDS", raw)
    assert reload._reload_timeout() == 60


@pytest.mark.parametrize("scenario", ["slow", "timeout", "error", "cancel", "process_exited"])
async def test_reload_budget_and_safe_diagnostics(tmp_path, monkeypatch, caplog, scenario):
    key = "AIDEV_OPENCLAW_RELOAD_TIMEOUT_SECONDS"
    monkeypatch.setenv(key, "5")
    assert reload._reload_timeout() == 5
    monkeypatch.delenv(key)
    assert reload._reload_timeout() == 60
    profile = tmp_path / "openclaw.json"
    profile.write_text("private-content")
    live = reload.ResidentGateway(tmp_path, 18789)
    snapshot = Snapshot(tmp_path, "r1", "openclaw", profile)
    env = {"OPENCLAW_GATEWAY_TOKEN": "private-token"}
    provider = TracerProvider()
    relay = otel.RelaySpanProcessor()
    provider.add_span_processor(relay)
    monkeypatch.setattr(otel, "_relay", relay)
    monkeypatch.setattr(reload, "tracer", provider.get_tracer(__name__))
    caplog.set_level(logging.INFO, logger=reload.__name__)
    assert not await live.prepare(snapshot, env.copy(), rollback=False)
    assert "skipped reason=no_process" in caplog.text
    live.process = SimpleNamespace(returncode=None)
    connected = asyncio.Event()
    client = Mock()

    async def query():
        if scenario == "timeout":
            await asyncio.sleep(0.15)
        return "private-hash"

    client.applied_config_hash = query

    @asynccontextmanager
    async def connection(**kwargs):
        trace.get_current_span().set_attribute("aidev.reload.config", "private-config")
        connected.set()
        if scenario == "slow":
            await asyncio.sleep(5.1)
        elif scenario == "timeout":
            await asyncio.sleep(0.15)
        elif scenario == "error":
            raise RuntimeError(f"private-error {profile}")
        elif scenario == "cancel":
            await asyncio.Event().wait()
        yield client, None
        if scenario == "process_exited":
            live.process.returncode = 1

    monkeypatch.setattr(reload, "open_gateway_connection", connection)
    if scenario == "timeout":
        monkeypatch.setenv(key, "0.25")
    try:
        task = asyncio.create_task(live.prepare(snapshot, env.copy(), rollback=False))
        if scenario == "cancel":
            await asyncio.wait_for(connected.wait(), 2)
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
            assert live.live
        else:
            assert await task is (scenario == "slow")
            assert live.live is (scenario == "slow")
        writer = AsyncMock()
        await runner_service._send_relay_spans_multiplex(writer, 1)
        writer.send_control.assert_awaited_once()
        assert writer.send_control.await_args.args == ("runner.spans",)
        records = writer.send_control.await_args.kwargs["spans"]
        skipped, attempt = records
        assert skipped["name"] == attempt["name"] == "openclaw.gateway.reload"
        assert skipped["span_id"] != attempt["span_id"]
        assert skipped["attributes"]["aidev.reload.result"] == "skipped"
        assert skipped["attributes"]["aidev.reload.skip_reason"] == "no_process"
        assert skipped["status"] == "UNSET"
        attrs = attempt["attributes"]
        assert "aidev.reload.skip_reason" not in attrs
        assert "aidev.reload.config" not in attrs
        assert attrs["aidev.reload.timeout_seconds"] == (0.25 if scenario == "timeout" else 60)
        assert attempt["status"] == ("UNSET" if scenario in {"slow", "cancel"} else "ERROR")
        if scenario == "slow":
            assert attrs["aidev.reload.result"] == "success"
            assert "aidev.reload.failed_stage" not in attrs
            for stage in ("connect", "config_get", "wait_applied", "skills_status", "disconnect"):
                assert attrs[f"aidev.reload.{stage}.duration_ms"] >= 0
                expected = "skipped_unchanged" if stage in {"wait_applied", "skills_status"} else "success"
                assert attrs[f"aidev.reload.{stage}.result"] == expected
            assert attrs["aidev.reload.connect.duration_ms"] >= 5000
            client.refresh_skills.assert_not_called()
        else:
            stage = {"timeout": "config_get", "process_exited": "process_check"}.get(scenario, "connect")
            assert attrs["aidev.reload.failed_stage"] == stage
            result = "cancelled" if scenario == "cancel" else scenario
            assert attrs[f"aidev.reload.{stage}.duration_ms"] >= 0
            assert attrs[f"aidev.reload.{stage}.result"] == result
            assert attrs["aidev.reload.result"] == result
            assert f"stage={stage} result={result} duration_ms=" in caplog.text
        diagnostics = caplog.text + json.dumps(records)
        assert "private-" not in diagnostics
        assert str(tmp_path) not in diagnostics
    finally:
        await live.close()
        provider.shutdown()
