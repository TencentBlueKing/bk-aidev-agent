"""验证三种标准沙箱从 agent.info 渲染、复制资源、再次启动与失败回滚。"""

import json
from unittest.mock import AsyncMock, call

import pytest
from aidev_agent_adapter.api.bk_aidev import PlatformAPI
from aidev_agent_adapter.packages import isolation
from aidev_agent_adapter.packages.storage import engine_writable_directory
from aidev_agent_adapter.runtimes.hermes.home import prepare_runtime_home
from aidev_agent_adapter.runtimes.hermes.runner import HermesLauncher
from aidev_agent_adapter.runtimes.openclaw.spec import OpenClawSpec
from aidev_agent_adapter.runtimes.opencode.acp import _materialize_runtime_config
from aidev_agent_adapter.runtimes.opencode.runner import OpenCodeLauncher
from aidev_agent_adapter.runtimes.pi.adapter import materialize_pi_home
from aidev_agent_adapter.runtimes.pi.runner import PiLauncher
from aidev_agent_adapter.services.config_sync import ConfigSynchronizer

LAUNCHERS = [HermesLauncher, OpenCodeLauncher, PiLauncher]


def materialize(settings, source):
    if settings.engine == "hermes":
        return prepare_runtime_home(settings.root, source)
    if settings.engine == "pi":
        return materialize_pi_home(settings.root, source)
    home = engine_writable_directory(settings.root / "opencode-runtime", boundary=settings.root)
    return _materialize_runtime_config(home, source, {}).parent


@pytest.mark.parametrize("launcher_type", LAUNCHERS)
@pytest.mark.parametrize("draft", [True, False])
async def test_reenter_sandbox_after_upgrade(settings, platform, api_data, monkeypatch, launcher_type, draft):
    launcher = launcher_type()
    settings.engine = launcher.engine
    settings.mounted_storage = True
    settings.ephemeral_state = draft
    settings.version = "draft" if draft else "1.0.0"
    settings.root.mkdir()
    # 旧包创建的软链接仍在；新包既不能依赖旧指针，也不能递归回收引擎状态。
    legacy = settings.root / ("a" * 64)
    legacy.mkdir()
    (settings.root / "current").symlink_to(legacy.name)
    (settings.root / "engine-home").mkdir()
    (settings.root / "engine-home/cache").symlink_to(legacy)
    monkeypatch.setattr(isolation, "engine_identity", lambda: (99999, 99999))
    first = await ConfigSynchronizer(settings, platform).sync()
    assert first.path == settings.root / "runtime"
    assert not any(p.is_symlink() for p in first.path.rglob("*"))
    assert not (first.path / "workspace").exists()
    with monkeypatch.context() as patch:
        patch.setattr(isolation, "engine_identity", lambda: None)
        home = materialize(settings, first.path)
    prompt = "SOUL.md" if settings.engine == "hermes" else "AGENTS.md"
    assert (home / prompt).read_text() == "Be helpful"
    assert not (home / prompt).samefile(first.path / prompt)
    assert (home / "skills/sample/SKILL.md").is_file()
    if settings.engine == "opencode":
        cfg = json.loads((home / "opencode.json").read_text())
        assert cfg["instructions"] == [str(home / prompt)]
        assert cfg["skills"]["paths"] == [str(home / "skills")]
    if settings.engine == "hermes":
        assert (home / "plugins/aidev-observe/__init__.py").is_file()
    (home / "sessions").mkdir()
    (home / "sessions/keep").write_text("history")
    api_data["agent"].update(prompt={"content": ""}, skills=[], mcps=[])
    second = await ConfigSynchronizer(settings, platform).sync()
    assert second.revision != first.revision
    assert second.path == first.path
    assert not (second.path / prompt).exists()
    monkeypatch.setattr(isolation, "engine_identity", lambda: None)
    assert materialize(settings, second.path) == home
    assert not (home / prompt).exists()
    assert not (home / "skills/sample").exists()
    assert (home / "sessions/keep").read_text() == "history"
    assert (settings.root / "current").is_symlink()
    assert not (settings.root / ".next").exists()
    await platform.close()


@pytest.mark.parametrize("launcher_type", LAUNCHERS)
async def test_failed_generation_restores_runtime_without_refetch(settings, monkeypatch, launcher_type):
    launcher = launcher_type()
    settings.engine = launcher.engine
    settings.mounted_storage = True
    settings.source_revision = "a" * 64
    settings.generation = 1
    settings.version = "draft"

    def draft(generation, text):
        return {
            "code": settings.agent_code,
            "app_code": settings.agent_app_code,
            "allowed_access": True,
            "config_generation": generation,
            "prompt": {"content": text, "type": "inline"},
            "model": {"llm_code": f"model-{generation}"},
            "resources": [{"type": "tool", "id": i} for i in range(1, generation + 1)],
            "skills": [],
            "mcps": [],
        }

    current = draft(2, "new")
    check = AsyncMock(side_effect=[draft(1, "old"), current, current, draft(3, "retry")])
    monkeypatch.setattr(PlatformAPI, "agent_info", check)
    seen = []

    async def serve(selected, prepared, proxy, carrier, receipt, prompt):
        home = materialize(selected, prepared.snapshot.path)
        filename = "SOUL.md" if selected.engine == "hermes" else "AGENTS.md"
        seen.append((selected.generation, (home / filename).read_text()))
        if selected.generation == 2:
            raise RuntimeError("engine readiness failed")
        if selected.generation == 3:
            return None
        if receipt:
            assert receipt == {"reload_proof": "proof", "reload_failed": True}
            assert selected.access_token.get_secret_value() == "fresh"
        return {"revision": "b" * 64, "generation": 3 if receipt else 2, "access_token": "fresh", "proof": "proof"}

    await launcher.supervise_standard(settings, None, None, None, generation_fn=serve)
    assert check.await_args_list == [call(settings.agent_app_code, "draft")] * 4
    assert seen == [(1, "old"), (2, "new"), (1, "old"), (3, "retry")]
    assert not (settings.root / "current").is_symlink()


@pytest.mark.parametrize("launcher_type", LAUNCHERS)
async def test_nested_resource_symlink_fails_closed(settings, platform, tmp_path, launcher_type):
    settings.engine = launcher_type.engine
    settings.mounted_storage = True
    snapshot = await ConfigSynchronizer(settings, platform).sync()
    outside = tmp_path / "outside"
    outside.write_text("protected")
    (snapshot.path / "skills/sample/linked").symlink_to(outside)
    with pytest.raises(ValueError, match="symlink"):
        materialize(settings, snapshot.path)
    assert outside.read_text() == "protected"
    await platform.close()


async def test_render_root_does_not_follow_links(settings, platform, tmp_path):
    settings.engine = "pi"
    settings.mounted_storage = True
    outside = tmp_path / "user-data"
    outside.mkdir()
    settings.root.mkdir()
    (settings.root / "runtime").symlink_to(outside)
    with pytest.raises(ValueError, match="symlink"):
        ConfigSynchronizer(settings, platform)
    assert not list(outside.iterdir())
    await platform.close()


@pytest.mark.parametrize("unexpected_link", [False, True])
async def test_openclaw_dual_uid_legacy_links(settings, platform, monkeypatch, tmp_path, unexpected_link):
    agent = tmp_path / "agent"
    monkeypatch.setattr(OpenClawSpec, "agent_dir", agent)
    monkeypatch.setattr(isolation, "engine_identity", lambda: (99999, 99999))
    settings.mounted_storage = True
    settings.ephemeral_state = True
    (agent / ".revisions").mkdir(parents=True)
    (agent / ".revisions/current").symlink_to("a" * 64)
    (agent / "skills").symlink_to(".revisions/current/skills")
    if unexpected_link:
        (agent / "SOUL.md").symlink_to(tmp_path / "outside")
        with pytest.raises(ValueError, match="symlink"):
            ConfigSynchronizer(settings, platform)
    else:
        await ConfigSynchronizer(settings, platform).sync()
        assert not (agent / ".revisions").exists()
        assert not (agent / "skills").is_symlink()
        assert (agent / "skills/sample/SKILL.md").is_file()
    await platform.close()
