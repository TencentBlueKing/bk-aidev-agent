import json
import sqlite3
from contextlib import closing
from unittest.mock import AsyncMock, MagicMock

import httpx
import pytest
import yaml
from aidev_agent_adapter.api.bk_aidev import PlatformClient
from aidev_agent_adapter.protocols import models
from aidev_agent_adapter.runtimes import runner_base
from aidev_agent_adapter.runtimes.hermes import runner
from aidev_agent_adapter.runtimes.hermes.home import prepare_runtime_home
from aidev_agent_adapter.runtimes.hermes.model_proxy import (
    SESSION_HEADER,
    HermesModelProxy,
    ModelRoute,
    model_proxy_port,
    proxy_application,
    upstream_chat_url,
)
from aidev_agent_adapter.services.config_sync import ConfigSynchronizer, Snapshot
from aiohttp.test_utils import TestClient, TestServer
from opentelemetry import trace
from pydantic import SecretStr


async def test_hermes_platform_profile_renders_bound_model_without_credentials(settings):
    settings.engine = "hermes"
    settings.hermes_platform_model = True
    settings.config_source = "agent_info"
    settings.native_config["model"] = {
        "provider": "custom",
        "base_url": "https://gateway.example/v1",
        "default_headers": {"X-Bkapi-Authorization": "${AIDEV_HERMES_APP_AUTH}"},
    }
    settings.engine_env["AIDEV_HERMES_MODEL_TOKEN"] = "old-app-key"
    assert upstream_chat_url(settings) == "https://gateway.example/v1/chat/completions"
    runner._configure_proxy_profile(settings, "http://127.0.0.1:9876/v1")

    def agent_info(request):
        assert request.url.path.endswith("/agents/v1/agents/app/")
        return httpx.Response(
            200,
            json={
                "result": True,
                "data": {
                    "allowed_access": True,
                    "app_code": "app",
                    "code": "agent",
                    "model": {"llm_code": "bound-code"},
                    "prompt": {"type": "inline", "content": ""},
                },
            },
        )

    platform = PlatformClient(settings, httpx.MockTransport(agent_info))
    try:
        snapshot = await ConfigSynchronizer(settings, platform).sync()
    finally:
        await platform.close()
    raw = (snapshot.path / "config.yaml").read_text()
    native = yaml.safe_load(raw)
    assert snapshot.model_code == "bound-code"
    assert native["model"] == {"provider": "custom:bkaidev", "default": "bound-code"}
    assert native["providers"]["bkaidev"]["default_model"] == "bound-code"
    assert native["providers"]["bkaidev"]["session_affinity_header"] == SESSION_HEADER
    assert native["providers"]["bkaidev"]["api"] == "http://127.0.0.1:9876/v1"
    assert "test-only-token" not in raw
    assert "default_headers" not in native["model"]
    assert "AIDEV_HERMES_MODEL_TOKEN" not in settings.engine_env


@pytest.mark.parametrize("redirect", [False, True])
@pytest.mark.parametrize("sampled", [False, True])
async def test_model_proxy_limits_route_streams_content_and_propagates_only_known_turn(settings, redirect, sampled):
    asserted_context = trace.SpanContext(
        trace_id=345, span_id=678, is_remote=False, trace_flags=trace.TraceFlags(int(sampled))
    )
    parent = trace.set_span_in_context(trace.NonRecordingSpan(asserted_context))

    requests = []

    async def gateway(request):
        requests.append(request)
        assert str(request.url) == "https://gateway.example/v1/chat/completions"
        assert request.headers["Authorization"] == "Bearer test-only-token"
        assert json.loads(request.headers["X-Bkapi-Authorization"]) == {
            "bk_app_code": "app",
            "access_token": "test-only-token",
        }
        assert request.headers["X-Bk-Tenant-Id"] == "tenant"
        assert SESSION_HEADER not in request.headers
        _, trace_id, span_id, flags = request.headers["traceparent"].split("-")
        assert int(flags, 16) == int(sampled)
        assert int(trace_id, 16) == asserted_context.trace_id
        assert int(span_id, 16) == asserted_context.span_id
        assert json.loads(await request.aread())["model"] == "bound-code"
        if redirect:
            return httpx.Response(307, headers={"Location": "https://other.invalid/secret"})
        return httpx.Response(200, headers={"Content-Type": "text/event-stream"}, content=b"data: [DONE]\n\n")

    async with httpx.AsyncClient(transport=httpx.MockTransport(gateway), follow_redirects=False) as http:
        proxy = HermesModelProxy(http, "https://gateway.example/v1/chat/completions")
        proxy.route = ModelRoute(
            settings, "bound-code", lambda session: parent if session == "actual-session" else None
        )
        async with TestClient(TestServer(proxy_application(proxy))) as client:
            assert (await client.get("/v1/chat/completions")).status == 405
            assert (await client.post("/v1/embeddings", json={"model": "bound-code"})).status == 404
            rejected = await client.post("/v1/chat/completions", json={"model": "wrong"})
            assert rejected.status == 403
            for session in ("actual-session", "foreign"):
                response = await client.post(
                    "/v1/chat/completions",
                    headers={SESSION_HEADER: session, "traceparent": "untrusted", "X-Bkapi-Authorization": "untrusted"},
                    json={"model": "bound-code", "stream": True},
                )
                assert response.status == (403 if session == "foreign" else 502 if redirect else 200)
                if not redirect and session == "actual-session":
                    assert await response.text() == "data: [DONE]\n\n"
    assert len(requests) == 1


async def test_hermes_reload_restores_the_prepared_snapshot_without_refetch(settings, monkeypatch):
    settings.engine = "hermes"
    settings.source_revision = "a" * 64
    settings.generation = 1
    old = settings.root / "old"
    old.mkdir(parents=True)
    previous = runner.Prepared(Snapshot(old, "old", "hermes", model_code="model-a"), None)
    prepare_calls, calls = [], []

    async def prepare(selected, preview):
        prepare_calls.append(selected.generation)
        if selected.generation == 2:
            raise ValueError("missing new configuration")
        return previous

    async def generation(selected, prepared, proxy, carrier, receipt, prompt):
        if receipt.get("reload_failed"):
            assert selected.access_token.get_secret_value() == "next"
            assert (
                selected.gateway_headers()
                == settings.model_copy(update={"access_token": SecretStr("next")}).gateway_headers()
            )
        calls.append((selected.generation, prepared.snapshot.path, dict(receipt)))
        if len(calls) == 1:
            return {"revision": "b" * 64, "generation": 2, "access_token": "next", "proof": "proof"}
        return None

    monkeypatch.setattr(runner, "_prepare", prepare)
    monkeypatch.setattr(runner, "_generation", generation)
    await runner.supervise(settings, None, None, None)
    assert (settings.root / "current").resolve() == old
    assert prepare_calls == [1, 2]
    assert calls == [(1, old, {}), (1, old, {"reload_proof": "proof", "reload_failed": True})]


def test_runtime_home_updates_managed_config_but_keeps_session_files(tmp_path):
    snapshot = tmp_path / "snapshot"
    snapshot.mkdir()
    native = snapshot / "config.yaml"
    native.write_text("configured")
    home = prepare_runtime_home(tmp_path, snapshot)
    (home / "SOUL.md").write_text("Hermes-generated default")
    (home / "skills" / "bundled").mkdir()
    (home / "state.db").write_text("session data")
    (home / "config.yaml").write_text("engine local update")
    assert native.read_text() == "configured"
    assert not (snapshot / "SOUL.md").exists()
    assert prepare_runtime_home(tmp_path, snapshot) == home
    assert not (home / "SOUL.md").exists()
    assert (home / "skills" / "bundled").is_dir()
    managed = snapshot / "skills" / "platform"
    managed.mkdir(parents=True)
    (managed / "SKILL.md").write_text("version one")
    prepare_runtime_home(tmp_path, snapshot)
    assert (home / "skills/platform/SKILL.md").read_text() == "version one"
    (managed / "SKILL.md").unlink()
    managed.rmdir()
    prepare_runtime_home(tmp_path, snapshot)
    assert not (home / "skills/platform").exists()
    assert (home / "skills/bundled").is_dir()
    assert (home / "config.yaml").read_text() == "configured"
    assert (home / "state.db").read_text() == "session data"


async def test_resident_runner_checks_readiness_before_registering(settings, monkeypatch):
    adapter = AsyncMock()
    context = MagicMock()
    context.__aenter__ = AsyncMock(return_value=adapter)
    monkeypatch.setattr(runner, "Adapter", lambda *_: context)
    monkeypatch.setenv("CHANNEL_RUNNER_URL", "wss://channel.example/runner/")
    monkeypatch.setenv("CHANNEL_RUNNER_TICKET_FILE", "/tmp/test-runner-ticket")
    monkeypatch.setenv("SANDBOX_ID", "42")

    async def register(value, url, ticket, sandbox_id, **kwargs):
        assert value is adapter and sandbox_id == "42"
        adapter.ready.assert_awaited_once()
        return {"registered": True}

    monkeypatch.setattr(runner_base, "serve_runner", register)
    prepared = runner.Prepared(MagicMock(spec=Snapshot), None)
    assert await runner._generation(settings, prepared, None, {}, {}, None) == {"registered": True}


def test_hermes_database_survives_new_container_root(settings, tmp_path, monkeypatch):
    volume = tmp_path / "shared-user"
    volume.mkdir()
    monkeypatch.setattr(models, "USER_VOLUME", volume)
    settings.mounted_storage = True
    settings.config_source = "agent_info"
    settings.version = "1.0.0"
    for index in (1, 2):
        settings.root = tmp_path / f"container-{index}"
        snapshot = settings.root / "snapshot"
        snapshot.mkdir(parents=True)
        (snapshot / "config.yaml").write_text(f"generation: {index}")
        home = prepare_runtime_home(settings.state_root, snapshot)
        with closing(sqlite3.connect(home / "state.db")) as db:
            if index == 1:
                db.execute("CREATE TABLE history (message TEXT)")
                db.execute("INSERT INTO history VALUES ('first turn')")
                db.commit()
            else:
                assert db.execute("SELECT message FROM history").fetchone() == ("first turn",)
                assert (home / "config.yaml").read_text() == "generation: 2"
    settings.ephemeral_state = True
    assert settings.state_root == settings.root


def test_published_hermes_reuses_original_loopback_port(settings, monkeypatch, tmp_path):
    settings.mounted_storage = True
    settings.config_source = "agent_info"
    settings.ephemeral_state = False
    monkeypatch.setattr(models, "USER_VOLUME", tmp_path)
    assert model_proxy_port(settings) == 18791
    file = tmp_path / "hermes-runtime" / "config.yaml"
    file.write_text(yaml.safe_dump({"providers": {"bkaidev": {"api": "http://127.0.0.1:48371/v1"}}}))
    assert model_proxy_port(settings) == 48371
    settings.ephemeral_state = True
    assert model_proxy_port(settings) == 0


def test_runtime_home_retains_untracked_legacy_tree_outside_skill_discovery(tmp_path):
    home = tmp_path / "hermes-runtime"
    old_skill = home / "skills" / "obsolete"
    old_skill.mkdir(parents=True)
    (old_skill / "SKILL.md").write_text("legacy")
    snapshot = tmp_path / "snapshot"
    snapshot.mkdir()
    prepare_runtime_home(tmp_path, snapshot)
    assert not old_skill.exists()
    assert (home / ".aidev-pre-manifest-skills/obsolete/SKILL.md").read_text() == "legacy"
    prepare_runtime_home(tmp_path, snapshot)
    assert not old_skill.exists()
