import asyncio
import os
from contextlib import asynccontextmanager
from unittest.mock import AsyncMock

import pytest
from aidev_agent_adapter.exceptions import PlatformError
from aidev_agent_adapter.packages import storage
from aidev_agent_adapter.protocols.models import load_settings
from aidev_agent_adapter.runtimes.hermes.runner import HermesLauncher
from aidev_agent_adapter.runtimes.openclaw.runner import OpenClawLauncher
from aidev_agent_adapter.runtimes.opencode.runner import OpenCodeLauncher
from aidev_agent_adapter.runtimes.pi.runner import PiLauncher
from aidev_agent_adapter.services.adapter import Adapter
from aidev_agent_adapter.services.config_sync import ConfigSynchronizer, Snapshot, merge_skill_env, runtime_environment
from aidev_agent_adapter.services.managed import reuse_configuration


def test_merge_and_protect(caplog):
    merged = {}
    protected = [
        "HOME",
        "PATH",
        "LD_PRELOAD",
        "PYTHONPATH",
        "NODE_OPTIONS",
        "BASH_ENV",
        "TMPDIR",
        "HTTP_PROXY",
        "AIDEV_ACCESS_TOKEN",
        "CHANNEL_RUNNER_TICKET",
        "OPENCLAW_CONFIG_PATH",
        "HERMES_HOME",
        "PI_CODING_AGENT_DIR",
        "OPENCODE_CONFIG",
        "ACCESS_TOKEN",
        "TENANT_ID",
        "BKAI_USERNAME",
        "STORAGE_PATH",
        "WORKSPACE",
        "BKPAAS_APP_ID",
        "EXISTING",
    ]
    merge_skill_env(merged, dict.fromkeys(protected, "poison"), {"EXISTING": "engine"})
    merge_skill_env(merged, {"MODE": "private-one", "OPTION": "", "SKIP": None}, {})
    merge_skill_env(merged, {"MODE": "private-one"}, {})
    assert merged == {"MODE": "private-one", "OPTION": ""}
    with pytest.raises(PlatformError, match="MODE") as exc:
        merge_skill_env(merged, {"MODE": "private-two"}, {})
    assert "private" not in str(exc.value) + caplog.text


@pytest.mark.parametrize("engine", ["opencode", "hermes"])
async def test_acp_child_environment(settings, engine, monkeypatch, deployment_env):
    settings.engine = engine
    settings.subject_id = "alice"
    settings.engine_env = {"AIDEV_ACCESS_TOKEN": "stale", "PATH": "/bin"}
    settings.root.mkdir()
    source = settings.root / "rendered"
    source.mkdir()
    (source / "opencode.json").write_text("{}")
    (source / "config.yaml").write_text("{}")
    snap = Snapshot(source, "rev", engine, skill_env={"CUSTOM": "private-value"})
    adapter = Adapter(settings, snap)
    seen = {}

    @asynccontextmanager
    async def start(env):
        seen.update(env)
        assert str(adapter.working_directory) == env["WORKSPACE"]
        yield None, None

    monkeypatch.setattr(adapter, "_start_acp", start)
    async with adapter:
        await adapter._connect()
    assert seen["ACCESS_TOKEN"] == settings.access_token.get_secret_value()
    assert seen["BKAI_USERNAME"] == "alice" and seen["TENANT_ID"] == settings.tenant_id
    assert deployment_env.items() <= seen.items()
    assert ("OPENCODE_CONFIG" if engine == "opencode" else "HERMES_HOME") in seen
    assert seen["STORAGE_PATH"] == str(settings.root / "engine-storage")
    assert os.access(seen["STORAGE_PATH"], os.W_OK)
    assert seen["CUSTOM"] == "private-value" and "AIDEV_ACCESS_TOKEN" not in seen
    assert "private-value" not in repr(snap) and "CUSTOM" not in snap.environment


async def test_slow_detail_without_fingerprint_and_unbind(settings, platform, api_data, monkeypatch):
    sync = ConfigSynchronizer(settings, platform)
    original = platform.api.skill_detail

    async def slow(*args):
        await asyncio.sleep(0.85)
        return await original(*args)

    monkeypatch.setattr(platform.api, "skill_detail", slow)
    api_data["skill"]["sandbox"]["envs"] = {"MY_CUSTOM_KEY": "secret-fixture"}
    try:
        before = await sync.sync()
        assert settings._effective_config is None
        assert before.skill_env == {"MY_CUSTOM_KEY": "secret-fixture"}
        assert "MY_CUSTOM_KEY" not in os.environ
        for path in before.path.rglob("*"):
            if path.is_file():
                assert b"secret-fixture" not in path.read_bytes()
        api_data["agent"]["skills"][0]["enabled"] = False
        assert not (await sync.sync()).skill_env
        api_data["agent"]["skills"] = []
        assert not (await sync.sync()).skill_env
        restored = sync.restore_applied(before, None)
        assert runtime_environment(settings, restored)["MY_CUSTOM_KEY"] == "secret-fixture"
    finally:
        await platform.close()


async def test_identity_and_rotation(settings, tmp_path, monkeypatch):
    path = tmp_path / "profile.json"
    path.write_text(settings.model_dump_json(exclude={"access_token", "app_secret"}))
    monkeypatch.delenv("ACCESS_TOKEN", raising=False)
    monkeypatch.setenv("AIDEV_ACCESS_TOKEN", "old")
    monkeypatch.setenv("BKAI_USERNAME", "first")
    first = load_settings(path)
    monkeypatch.setenv("ACCESS_TOKEN", "new")
    monkeypatch.setenv("BKAI_USERNAME", "second")
    second = load_settings(path)
    snap = Snapshot(tmp_path, "rev", "openclaw")
    assert runtime_environment(first, snap)["ACCESS_TOKEN"] == "old"
    assert runtime_environment(first, snap)["BKAI_USERNAME"] == "first"
    assert first.identity != second.identity
    assert runtime_environment(second, snap)["ACCESS_TOKEN"] == "new"
    first._effective_config = {"engine": "same"}
    change = dict(allow_config_reuse=True, credential_version=2, agent_version="2", access_token="new")
    assert await reuse_configuration(first, change, AsyncMock()) == "credential_changed"


@pytest.mark.parametrize("launcher_type", [OpenClawLauncher, HermesLauncher, OpenCodeLauncher, PiLauncher])
async def test_refresh_rebuilds_engine_without_configuration_change(settings, launcher_type):
    launcher = launcher_type()
    settings.engine = launcher.engine
    settings.generation = 7
    settings.source_revision = "a" * 64
    snapshot = Snapshot(settings.root, "rev", settings.engine, skill_env={"OPTION": "current"})
    started = []

    async def generation(profile, preview, binary, prompt, receipt, carrier, *, checkpoint, restore):
        assert not receipt and restore is None
        assert (profile.generation, profile.source_revision) == (7, "a" * 64)
        env = runtime_environment(profile, snapshot)
        assert env["OPTION"] == "current"
        started.append(env["ACCESS_TOKEN"])
        if len(started) == 1:
            return {
                "rotate_engine": True,
                "revision": profile.source_revision,
                "generation": 7,
                "access_token": "rotated",
                "credential_version": 2,
            }, None
        return None, None

    await launcher.supervise_with_checkpoints(settings, None, "engine", None, generation_fn=generation)
    assert started == [settings.access_token.get_secret_value(), "rotated"]


@pytest.mark.parametrize("env", [{"invalid-key": "hidden"}, {1: "hidden"}, {"KEY": 42}, {"KEY": "hidden\x00"}])
def test_malformed_environment_rejected_without_value(env):
    with pytest.raises(PlatformError) as exc:
        merge_skill_env({}, env, {})
    assert "hidden" not in str(exc.value)


@pytest.mark.parametrize("engine", ["openclaw", "hermes", "opencode", "pi"])
@pytest.mark.parametrize("draft", [False, True])
def test_mounted_storage_contract(settings, engine, draft):
    settings.mounted_storage = True
    settings.engine = engine
    settings.version = "draft" if draft else "1.0"
    settings.ephemeral_state = draft
    snapshot = Snapshot(settings.root, "rev", engine)
    env = runtime_environment(settings, snapshot)
    assert env["STORAGE_PATH"] + "/session" == "/app/.storage/session"
    assert env["STORAGE_PATH"] != str(settings.state_root)
    assert env["WORKSPACE"] == "/app/workspace"


async def test_drain_waits_for_disconnected_turns_and_stop_requests(settings):
    adapter = Adapter(settings, Snapshot(settings.root, "rev", "openclaw"))
    first, second = asyncio.Event(), asyncio.Event()
    running = asyncio.create_task(first.wait())
    stopping = asyncio.create_task(second.wait())
    adapter._track_turn("one", running)
    adapter._stop_requests.add(stopping)
    try:
        draining = asyncio.create_task(adapter.drain_turns())
        await asyncio.sleep(0)
        first.set()
        await running
        assert not draining.done() and not stopping.cancelled()
        second.set()
        await asyncio.wait_for(draining, 1)
        assert stopping.result() is True
        adapter._stop_requests.clear()
        await adapter.drain_turns()
    finally:
        first.set()
        second.set()
        await asyncio.gather(running, stopping)
        await adapter.close()


def test_local_storage_grants_only_engine_directory(settings, monkeypatch):
    settings.root.mkdir(mode=0o700)
    (settings.root / "journal").mkdir(mode=0o700)
    changes = []
    monkeypatch.setattr(storage, "engine_identity", lambda: (os.getuid() + 1, os.getgid()))
    monkeypatch.setattr(storage.os, "fchown", lambda fd, uid, gid: changes.append((os.fstat(fd).st_ino, uid)))
    env = runtime_environment(settings, Snapshot(settings.root, "rev", "openclaw"))
    assert changes == [(os.stat(env["STORAGE_PATH"]).st_ino, os.getuid() + 1)]
    assert (settings.root / "journal").stat().st_mode & 0o777 == 0o700
    assert settings.root.stat().st_mode & 0o777 == 0o711
