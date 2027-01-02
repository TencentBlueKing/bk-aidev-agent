import errno
import json
import os
import sqlite3
import stat
import subprocess
from contextlib import closing
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import httpx
import pytest
import yaml
from aidev_agent_adapter.api.bk_aidev import PlatformAPI, PlatformClient
from aidev_agent_adapter.protocols import models
from aidev_agent_adapter.protocols.models import Bundle
from aidev_agent_adapter.runtimes import runner_base
from aidev_agent_adapter.runtimes.hermes import home as hermes_home
from aidev_agent_adapter.runtimes.hermes import install_home, runner
from aidev_agent_adapter.runtimes.hermes.home import prepare_runtime_home
from aidev_agent_adapter.runtimes.hermes.model_proxy import (
    SESSION_HEADER,
    HermesModelProxy,
    ModelRoute,
    model_proxy_port,
    proxy_application,
    upstream_chat_url,
)
from aidev_agent_adapter.runtimes.hermes.spec import HermesSpec
from aidev_agent_adapter.services.config_sync import ConfigSynchronizer, Snapshot
from aidev_agent_adapter.services.platform import _authorization_digest
from aiohttp.test_utils import TestClient, TestServer
from opentelemetry import trace
from pydantic import SecretStr


@pytest.mark.parametrize("vision", [True, False])
async def test_hermes_platform_profile_renders_bound_model_without_credentials(settings, vision):
    settings.engine = "hermes"
    settings.platform_model = True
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
                    "model": {"llm_code": "bound-code", "support_upload": {"vision": vision}},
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
    assert native["model"] == {"provider": "custom:bkaidev", "default": "bound-code", "supports_vision": vision}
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
    access = {
        "code": settings.agent_code,
        "app_code": settings.agent_app_code,
        "allowed_access": True,
        "config_generation": 1,
    }
    settings._authorization = _authorization_digest(access)
    check = AsyncMock(return_value=access)
    monkeypatch.setattr(PlatformAPI, "agent_info", check)
    prepare_calls, calls = [], []

    async def prepare(selected):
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
            return {
                "revision": "b" * 64,
                "generation": 2,
                "access_token": "next",
                "credential_version": 2,
                "proof": "proof",
            }
        return None

    monkeypatch.setattr(runner, "_prepare", prepare)
    monkeypatch.setattr(runner, "_generation", generation)
    await runner.supervise(settings, None, None)
    check.assert_awaited_once_with(settings.agent_app_code, settings.version)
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


def test_hermes_spec_renders_offline_defaults(settings, tmp_path):
    settings.engine = "hermes"
    stage = tmp_path / "default"
    stage.mkdir()
    bundle = Bundle(agent_code="app", version="draft", prompt="")
    HermesSpec().render_config(stage, stage, settings, bundle, {}, shared=None)
    rendered = yaml.safe_load((stage / "config.yaml").read_text(encoding="utf-8"))
    assert rendered["model_catalog"] == {"enabled": False}
    assert rendered["models_dev"] == {"url": "http://127.0.0.1:1/models.dev"}
    assert rendered["updates"] == {"check": False}
    assert rendered["telemetry"] == {"shared_metrics": {"enabled": False, "send": False}}
    assert rendered["auxiliary"] == {"title_generation": {"enabled": False, "model_upgrade_enabled": False}}
    assert rendered["auth"] == {"adopt_external_logins": False}
    assert settings.native_config == {}


def test_catalog_reload_preserves_overrides_and_cache(settings, tmp_path):
    settings.engine = "hermes"
    bundle = Bundle(agent_code="app", version="draft", prompt="")
    for index, enabled in enumerate((True, False, None)):
        stage = tmp_path / str(index)
        stage.mkdir()
        section = {"sibling": "keep"}
        if enabled is not None:
            section["enabled"] = enabled
        settings.native_config = {"model_catalog": dict(section)}
        HermesSpec().render_config(stage, stage, settings, bundle, {}, shared=None)
        home = prepare_runtime_home(tmp_path, stage)
        config = yaml.safe_load((home / "config.yaml").read_text())
        assert config["model_catalog"] == {"sibling": "keep", "enabled": bool(enabled)}
        assert settings.native_config["model_catalog"] == section
        cache = home / "models_dev_cache.json"
        if index:
            assert cache.read_text() == '{"cached":true}'
        else:
            cache.write_text('{"cached":true}')


def test_hermes_spec_preserves_explicit_offline_overrides(settings, tmp_path):
    settings.engine = "hermes"
    settings.native_config = {
        "models_dev": {"url": "https://mirror.example/models.json"},
        "updates": {"check": True},
        "telemetry": {"shared_metrics": {"enabled": True}},
        "auxiliary": {"title_generation": {"model_upgrade_enabled": True}},
        "auth": {"adopt_external_logins": True},
    }
    stage = tmp_path / "override"
    stage.mkdir()
    bundle = Bundle(agent_code="app", version="draft", prompt="")
    HermesSpec().render_config(stage, stage, settings, bundle, {}, shared=None)
    rendered = yaml.safe_load((stage / "config.yaml").read_text(encoding="utf-8"))
    assert rendered["models_dev"] == {"url": "https://mirror.example/models.json"}
    assert rendered["updates"] == {"check": True}
    assert rendered["telemetry"] == {"shared_metrics": {"enabled": True, "send": False}}
    assert rendered["auxiliary"] == {"title_generation": {"enabled": False, "model_upgrade_enabled": True}}
    assert rendered["auth"] == {"adopt_external_logins": True}


@pytest.mark.parametrize(
    "malformed",
    [
        {"model_catalog": None},
        {"model_catalog": ["invalid"]},
        {"models_dev": "invalid"},
        {"updates": None},
        {"telemetry": "invalid"},
        {"telemetry": {"shared_metrics": 123}},
        {"auxiliary": ["bad"]},
        {"auxiliary": {"title_generation": None}},
        {"auth": False},
    ],
)
def test_hermes_spec_ignores_non_dict_offline_sections(settings, tmp_path, malformed):
    settings.engine = "hermes"
    settings.native_config = malformed
    stage = tmp_path / "stage"
    stage.mkdir()
    bundle = Bundle(agent_code="app", version="draft", prompt="")
    HermesSpec().render_config(stage, stage, settings, bundle, {}, shared=None)
    rendered = yaml.safe_load((stage / "config.yaml").read_text(encoding="utf-8"))
    for key, value in malformed.items():
        assert rendered[key] == value


def test_prepare_runtime_home_seeds_and_protects_models_dev_cache(tmp_path):
    assert "models_dev_cache.json" not in HermesSpec().managed_files()
    snapshot = tmp_path / "snapshot"
    snapshot.mkdir()
    (snapshot / "config.yaml").write_text("generation: 1\n", encoding="utf-8")

    home = prepare_runtime_home(tmp_path, snapshot)
    cache = home / "models_dev_cache.json"
    assert stat.S_IMODE(cache.stat().st_mode) == 0o600
    assert cache.read_text(encoding="utf-8") == '{"bkaidev": {"name": "bkaidev", "models": {}}}\n'
    assert json.loads(cache.read_text(encoding="utf-8")) == {"bkaidev": {"name": "bkaidev", "models": {}}}

    custom_cache = '{"custom": {"name": "custom", "models": {"m1": {}}}}\n'
    cache.write_text(custom_cache, encoding="utf-8")
    prepare_runtime_home(tmp_path, snapshot)
    assert cache.read_text(encoding="utf-8") == custom_cache

    cache.write_text("", encoding="utf-8")
    prepare_runtime_home(tmp_path, snapshot)
    assert cache.read_text(encoding="utf-8") == '{"bkaidev": {"name": "bkaidev", "models": {}}}\n'


@pytest.mark.parametrize("kind", ["symlink", "dangling_symlink", "directory"])
def test_prepare_runtime_home_rejects_unsafe_models_dev_cache(tmp_path, kind):
    snapshot = tmp_path / "snapshot"
    snapshot.mkdir()
    (snapshot / "config.yaml").write_text("new-config\n", encoding="utf-8")
    home = tmp_path / "hermes-runtime"
    home.mkdir()
    (home / "config.yaml").write_text("old-config\n", encoding="utf-8")
    outside = tmp_path / "outside.json"
    cache = home / "models_dev_cache.json"
    if kind == "symlink":
        outside.write_text("keep", encoding="utf-8")
        cache.symlink_to(outside)
    elif kind == "dangling_symlink":
        cache.symlink_to(outside)
    else:
        cache.mkdir()

    with pytest.raises(ValueError, match="models_dev cache"):
        prepare_runtime_home(tmp_path, snapshot)
    assert (home / "config.yaml").read_text(encoding="utf-8") == "old-config\n"
    if kind == "symlink":
        assert outside.read_text(encoding="utf-8") == "keep"


def test_prepare_runtime_home_isolated_seeds_and_checks_models_dev_cache(tmp_path, monkeypatch):
    snapshot = tmp_path / "snapshot"
    snapshot.mkdir()
    (snapshot / "config.yaml").write_text("generation: 1\n", encoding="utf-8")
    monkeypatch.setattr(hermes_home, "engine_identity", lambda: (1001, 1001))
    monkeypatch.setattr(hermes_home, "wrap_engine_command", lambda args: ["drop", *args])
    original = hermes_home.subprocess.run
    monkeypatch.setattr(hermes_home.subprocess, "run", lambda args, **kwargs: original(args[1:], **kwargs))

    home = prepare_runtime_home(tmp_path, snapshot)
    cache = home / "models_dev_cache.json"
    assert cache.read_text(encoding="utf-8") == '{"bkaidev": {"name": "bkaidev", "models": {}}}\n'

    cache.write_text('{"preserved": true}\n', encoding="utf-8")
    prepare_runtime_home(tmp_path, snapshot)
    assert cache.read_text(encoding="utf-8") == '{"preserved": true}\n'

    outside = tmp_path / "outside.json"
    outside.write_text("protected", encoding="utf-8")
    cache.unlink()
    cache.symlink_to(outside)
    with pytest.raises(subprocess.CalledProcessError):
        prepare_runtime_home(tmp_path, snapshot)
    assert outside.read_text(encoding="utf-8") == "protected"


class _FailingCacheWriter:
    def __init__(self, wrapped):
        self._wrapped = wrapped

    def write(self, data: str) -> int:
        self._wrapped.write(data[:5])
        self._wrapped.flush()
        raise OSError("disk full")

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self._wrapped.close()


def _setup_hermes_upgrade_fixture(tmp_path: Path) -> tuple[Path, Path]:
    old_snap = tmp_path / "old-snap"
    (old_snap / "skills" / "old_skill").mkdir(parents=True)
    (old_snap / "config.yaml").write_text("old-config\n", encoding="utf-8")
    (old_snap / "skills" / "old_skill" / "SKILL.md").write_text("old", encoding="utf-8")
    home = prepare_runtime_home(tmp_path, old_snap)
    (home / "models_dev_cache.json").write_text("", encoding="utf-8")

    new_snap = tmp_path / "new-snap"
    (new_snap / "skills" / "new_skill").mkdir(parents=True)
    (new_snap / "config.yaml").write_text("new-config\n", encoding="utf-8")
    (new_snap / "skills" / "new_skill" / "SKILL.md").write_text("new", encoding="utf-8")
    return home, new_snap


def test_prepare_runtime_home_replaces_readonly_empty_models_dev_cache(tmp_path):
    home, new_snap = _setup_hermes_upgrade_fixture(tmp_path)
    cache = home / "models_dev_cache.json"
    cache.chmod(0o400)
    try:
        prepare_runtime_home(tmp_path, new_snap)
    finally:
        if cache.exists():
            cache.chmod(0o600)
    assert (home / "config.yaml").read_text(encoding="utf-8") == "new-config\n"
    assert cache.read_text(encoding="utf-8") == '{"bkaidev": {"name": "bkaidev", "models": {}}}\n'


@pytest.mark.parametrize("failure_mode", ["open", "fdopen", "write", "rename"])
def test_prepare_runtime_home_rolls_back_and_closes_fd_on_cache_failure(tmp_path, monkeypatch, failure_mode):
    home, new_snap = _setup_hermes_upgrade_fixture(tmp_path)
    opened_fds: list[int] = []
    real_open = install_home.os.open
    real_fdopen = install_home.os.fdopen
    real_rename = Path.rename

    def tracked_open(path, flags, *args, **kwargs):
        if Path(path).name == "models_dev_cache.json":
            if failure_mode == "open":
                raise PermissionError("open denied")
            fd = real_open(path, flags, *args, **kwargs)
            opened_fds.append(fd)
            return fd
        return real_open(path, flags, *args, **kwargs)

    def failing_fdopen(fd, *args, **kwargs):
        if fd in opened_fds:
            if failure_mode == "fdopen":
                raise OSError("fdopen failed")
            if failure_mode == "write":
                return _FailingCacheWriter(real_fdopen(fd, *args, **kwargs))
        return real_fdopen(fd, *args, **kwargs)

    def failing_rename(self: Path, target: Path):
        if (
            failure_mode == "rename"
            and self.parent.name == "next"
            and self.name == "models_dev_cache.json"
            and Path(target) == home / self.name
        ):
            raise OSError("rename failed")
        return real_rename(self, target)

    with monkeypatch.context() as patch:
        patch.setattr(install_home.os, "open", tracked_open)
        patch.setattr(install_home.os, "fdopen", failing_fdopen)
        patch.setattr(Path, "rename", failing_rename)
        with pytest.raises(OSError):
            prepare_runtime_home(tmp_path, new_snap)

    for fd in opened_fds:
        with pytest.raises(OSError) as exc_info:
            os.fstat(fd)
        assert exc_info.value.errno == errno.EBADF
    assert (home / "config.yaml").read_text(encoding="utf-8") == "old-config\n"
    assert (home / "skills" / "old_skill" / "SKILL.md").read_text(encoding="utf-8") == "old"
    assert not (home / "skills" / "new_skill").exists()
    assert json.loads((home / ".aidev-managed-skills.json").read_text(encoding="utf-8")) == ["old_skill"]
    assert (home / "models_dev_cache.json").read_text(encoding="utf-8") == ""

    prepare_runtime_home(tmp_path, new_snap)
    assert (home / "config.yaml").read_text(encoding="utf-8") == "new-config\n"
    assert (home / "skills" / "new_skill" / "SKILL.md").read_text(encoding="utf-8") == "new"
    assert not (home / "skills" / "old_skill").exists()
    assert json.loads((home / ".aidev-managed-skills.json").read_text(encoding="utf-8")) == ["new_skill"]
    assert (home / "models_dev_cache.json").read_text(encoding="utf-8") == (
        '{"bkaidev": {"name": "bkaidev", "models": {}}}\n'
    )
