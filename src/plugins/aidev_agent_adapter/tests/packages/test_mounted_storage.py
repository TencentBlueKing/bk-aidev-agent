import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest
from aidev_agent_adapter.runtimes.openclaw import spec as openclaw_spec
from aidev_agent_adapter.runtimes.openclaw.runner import _configure_proxy_profile, configure_gateway
from aidev_agent_adapter.runtimes.openclaw.spec import OpenClawSpec
from aidev_agent_adapter.services import adapter as adapter_module
from aidev_agent_adapter.services import config_sync
from aidev_agent_adapter.services.config_sync import ConfigSynchronizer


@pytest.fixture
def sandbox_layout(settings, tmp_path, monkeypatch):
    settings.mounted_storage = True
    app = tmp_path / "app"
    root = app / ".agent-config"
    root.mkdir(parents=True)
    agent = app / "agent"
    agent.symlink_to(root / "current", target_is_directory=True)
    project = app / "workspace"
    project.mkdir()
    (project / "AGENTS.md").write_text("project instructions\n")
    monkeypatch.setattr(OpenClawSpec, "agent_dir", agent)
    monkeypatch.setattr(openclaw_spec, "PROJECT_WORKSPACE", project)
    agent_volume = app / ".storage" / "agent"
    skill_dir = agent_volume / "skills" / "sample"
    skill_dir.mkdir(parents=True)
    (skill_dir / "SKILL.md").write_text("---\nname: sample\ndescription: test\n---\nInstruction", encoding="utf-8")
    (agent_volume / ".skill-versions").mkdir()
    (agent_volume / ".skill-versions/sample").write_text("2.0")
    monkeypatch.setattr(config_sync, "AGENT_VOLUME", agent_volume)
    return app


async def test_config_switch_preserves_workspace_identity(settings, platform, sandbox_layout, monkeypatch):
    agent = sandbox_layout / "agent"
    agent.unlink()
    revisions = agent / ".revisions"
    revisions.mkdir(parents=True)
    for name in (*OpenClawSpec.mounted_resources, "openclaw.json", "mcp.json", "manifest.json", "AGENTS.md"):
        (agent / name).symlink_to(f".revisions/current/{name}")
    settings.ephemeral_state = True
    platform.preview_config = {
        "agent_code": settings.agent_app_code,
        "allowed_access": True,
        "prompt_setting": {"content": "first", "llm_code": "demo"},
    }
    configure_gateway(settings)
    synchronizer = ConfigSynchronizer(settings, platform)
    first = await synchronizer.sync()
    identity = agent.stat().st_ino, agent.resolve()
    (agent / "unmanaged").write_text("keep")
    platform.preview_config["prompt_setting"]["content"] = "second"
    rename = Path.rename

    def fail_install(path, target):
        if path.parent.name.startswith(".staging-") and path.name == "openclaw.json":
            raise OSError("install failed")
        return rename(path, target)

    with monkeypatch.context() as patch:
        patch.setattr(Path, "rename", fail_install)
        with pytest.raises(OSError, match="install failed"):
            await synchronizer.sync()
    assert (agent / "SOUL.md").read_text() == "first"
    assert json.loads((agent / "manifest.json").read_text())["revision"] == first.revision
    second = await synchronizer.sync()
    assert first.revision != second.revision
    assert (agent.stat().st_ino, agent.resolve()) == identity
    assert (agent / "SOUL.md").read_text() == "second"
    assert (agent / "unmanaged").read_text() == "keep"
    assert not (agent / ".revisions").exists()
    assert not os.path.lexists(agent / "AGENTS.md")
    assert (sandbox_layout / "workspace" / "AGENTS.md").read_text() == "project instructions\n"


@pytest.mark.parametrize("version", ["draft", "1.0.0"], ids=["draft", "published"])
async def test_openclaw_configuration_is_separate_from_project_and_user_state(
    settings, api_data, platform, sandbox_layout, version
):
    app = sandbox_layout
    agent = app / "agent"
    project = app / "workspace"
    user = app / ".storage" / "user"
    state = user / "state"
    state.mkdir(parents=True)
    (state / "memory.sqlite").write_bytes(b"previous state")
    (user / "openclaw.json").write_text("previous configuration")
    settings.version = version
    api_data["agent"]["mcps"][0].update(url=settings.endpoint + "/mcp/", credential_type="blueapps")
    expected_prompt = "Be helpful"
    expected_skill = "---\nname: sample\ndescription: test\n---\nInstruction"

    synchronizer = ConfigSynchronizer(settings, platform)
    snapshot = await synchronizer.sync()
    assert (await synchronizer.sync()).revision == snapshot.revision
    assert snapshot.environment["OPENCLAW_CONFIG_PATH"] == str(agent / "openclaw.json")
    native = json.loads((agent / "openclaw.json").read_text())
    assert native["agents"]["defaults"]["workspace"] == str(agent)
    assert native["agents"]["defaults"]["cwd"] == str(project)
    assert (agent / "SOUL.md").read_text() == expected_prompt
    assert not (agent / "AGENTS.md").exists()
    assert (agent / "skills" / "sample" / "SKILL.md").read_text() == expected_skill
    assert (project / "AGENTS.md").read_bytes() == b"project instructions\n"
    assert (state / "memory.sqlite").read_bytes() == b"previous state"
    assert (user / "openclaw.json").read_text() == "previous configuration"
    await platform.close()


async def test_mounted_blueapps_mcp_keeps_credentials_off_disk_and_engine_env(
    settings, api_data, platform, sandbox_layout
):
    server = api_data["agent"]["mcps"][0]
    server.update(url=settings.endpoint + "/mcp/", credential_type="blueapps")
    snapshot = await ConfigSynchronizer(settings, platform).sync()
    token = settings.access_token.get_secret_value()
    assert "AIDEV_ACCESS_TOKEN" not in settings.engine_env
    assert "docs" in snapshot.mcp_routes
    for filename in ("mcp.json", "openclaw.json"):
        text = (sandbox_layout / "agent" / filename).read_text()
        assert token not in text
        config = json.loads(text)
        servers = config["mcpServers"] if filename == "mcp.json" else config["mcp"]["servers"]
        assert "headers" not in servers["docs"]
    await platform.close()


@pytest.mark.parametrize("roster", ["entries", "list"])
async def test_native_agent_entry_cannot_override_mounted_directories(
    settings, platform, api_data, sandbox_layout, roster
):
    old_paths = {"cwd": "/old/project", "workspace": "/old/agent"}
    settings.native_config["agents"] = {
        roster: {"demo": old_paths, "other": {}}
        if roster == "entries"
        else [{"id": "demo", **old_paths}, {"id": "other"}]
    }
    snapshot = await ConfigSynchronizer(settings, platform).sync()
    agents = json.loads((snapshot.path / "openclaw.json").read_text())["agents"]
    entries = agents[roster].values() if roster == "entries" else agents[roster]
    for entry in entries:
        assert entry["workspace"] == str(sandbox_layout / "agent")
        assert entry["cwd"] == str(sandbox_layout / "workspace")
    await platform.close()


async def test_artifact_directories_separate_sessions(adapter, tmp_path, monkeypatch):
    adapter.settings.mounted_storage = True
    monkeypatch.setattr(adapter_module, "SESSION_VOLUME", tmp_path)
    first = adapter.session_directory("first")
    second = adapter.session_directory("second")
    (first / "output.txt").write_text("first only")
    assert not (second / "output.txt").exists()
    assert adapter.session_directory("first") == first
    for code in ("..", "/tmp/test", "one/two", ""):
        with pytest.raises(ValueError):
            adapter.session_directory(code)
    (tmp_path / "linked").symlink_to(first)
    with pytest.raises(ValueError):
        adapter.session_directory("linked")


@pytest.mark.skipif(shutil.which("openclaw") is None, reason="requires OpenClaw CLI from the sandbox image")
@pytest.mark.parametrize("channel_profile", [None, "channel", "proxy"], ids=["minimal", "channel", "proxy"])
async def test_generated_gateway_config_passes_openclaw_cli(
    settings, platform, api_data, sandbox_layout, channel_profile
):
    api_data["agent"]["mcps"][0].update(url=settings.endpoint + "/mcp/")
    if channel_profile:
        settings.native_config = {
            "logging": {"redactSensitive": "tools", "level": "info"},
            "plugins": {"allow": ["openai"]},
            "models": {
                "providers": {
                    "bkaidev": {
                        "api": "openai-completions",
                        "baseUrl": "https://models.example/v1",
                        "apiKey": "${OPENCLAW_MODEL_KEY}",
                        "headers": {"X-Bkapi-Authorization": "${OPENCLAW_APP_AUTH}", "X-Bk-Tenant-Id": "tenant"},
                    }
                }
            },
        }
        settings.openclaw_model_provider = "bkaidev"
        api_data["agent"]["model"]["llm_code"] = "aidev-chat-auto"
        if channel_profile == "proxy":
            _configure_proxy_profile(settings, "http://127.0.0.1:18791/v1")
    configure_gateway(settings)
    snapshot = await ConfigSynchronizer(settings, platform).sync()
    await platform.close()
    result = subprocess.run(
        ["openclaw", "config", "validate", "--json"],
        env={
            "PATH": os.environ["PATH"],
            "HOME": str(sandbox_layout.parent),
            "OPENCLAW_MODEL_KEY": "example",
            "OPENCLAW_APP_AUTH": "example",
            **settings.engine_env,
            **snapshot.environment,
        },
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert json.loads(result.stdout)["valid"] is True
