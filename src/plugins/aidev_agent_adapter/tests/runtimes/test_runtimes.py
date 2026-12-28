"""测试多 Runtime 目录抽象、注册表分发、配置规范及兼容导出层。"""

import json
import os
from pathlib import Path
from types import SimpleNamespace

import pytest
from aidev_agent_adapter import cli
from aidev_agent_adapter.enums import EngineType
from aidev_agent_adapter.packages.isolation import load_runner_ticket
from aidev_agent_adapter.runtimes import registry
from aidev_agent_adapter.runtimes.hermes.runner import HermesLauncher
from aidev_agent_adapter.runtimes.hermes.spec import HermesSpec
from aidev_agent_adapter.runtimes.openclaw.runner import OpenClawLauncher
from aidev_agent_adapter.runtimes.openclaw.spec import OpenClawSpec
from aidev_agent_adapter.runtimes.openclaw.trace_bridge import install as runtime_trace_bridge_install
from aidev_agent_adapter.runtimes.opencode.runner import OpenCodeLauncher
from aidev_agent_adapter.runtimes.opencode.spec import OpenCodeSpec
from aidev_agent_adapter.runtimes.pi.runner import PiLauncher
from aidev_agent_adapter.runtimes.pi.spec import PiSpec
from aidev_agent_adapter.runtimes.runner_base import BaseRuntimeRunner
from aidev_agent_adapter.runtimes.specs import get_runtime_spec
from aidev_agent_adapter.services import openclaw as compat_openclaw
from aidev_agent_adapter.telemetry import trace_bridge as compat_trace_bridge


def test_runtime_spec_and_launcher_registry():
    assert isinstance(get_runtime_spec(EngineType.OPENCLAW), OpenClawSpec)
    assert isinstance(get_runtime_spec(EngineType.HERMES), HermesSpec)
    assert isinstance(get_runtime_spec(EngineType.OPENCODE), OpenCodeSpec)
    assert isinstance(get_runtime_spec(EngineType.PI), PiSpec)
    assert isinstance(registry.get_runtime_launcher(EngineType.OPENCLAW), OpenClawLauncher)
    assert isinstance(registry.get_runtime_launcher(EngineType.HERMES), HermesLauncher)
    assert isinstance(registry.get_runtime_launcher(EngineType.OPENCODE), OpenCodeLauncher)
    assert isinstance(registry.get_runtime_launcher(EngineType.PI), PiLauncher)
    assert OpenClawLauncher.ready_timeout == compat_openclaw.GATEWAY_READY_TIMEOUT == 120
    assert HermesLauncher.ready_timeout == 60.0
    assert HermesLauncher.prewarm_sessions is True
    assert OpenCodeLauncher.prewarm_sessions is True
    for engine_type, expected_binary, expected_args in (
        (EngineType.OPENCLAW, "openclaw", ("acp",)),
        (EngineType.HERMES, "hermes", ("acp",)),
        (EngineType.OPENCODE, "opencode", ("acp",)),
        (EngineType.PI, "pi", ("--mode", "rpc")),
    ):
        launcher = registry.get_runtime_launcher(engine_type)
        assert isinstance(launcher, BaseRuntimeRunner)
        assert launcher.binary_name == expected_binary
        assert launcher.default_command_args == expected_args

    with pytest.raises(ValueError, match="unsupported runtime engine"):
        get_runtime_spec("unknown")
    with pytest.raises(ValueError, match="unsupported runtime engine"):
        registry.get_runtime_launcher("unknown")


def test_runtime_specs_define_distinct_layouts(tmp_path):
    openclaw_spec = get_runtime_spec(EngineType.OPENCLAW)
    hermes_spec = get_runtime_spec(EngineType.HERMES)
    opencode_spec = get_runtime_spec(EngineType.OPENCODE)
    pi_spec = get_runtime_spec(EngineType.PI)

    assert openclaw_spec.managed_files() == ["openclaw.json", "workspace/SOUL.md", "workspace/skills"]
    assert openclaw_spec.prompt_path(tmp_path) == tmp_path / "workspace" / "SOUL.md"
    assert openclaw_spec.skills_dir(tmp_path) == tmp_path / "workspace" / "skills"
    assert openclaw_spec.snapshot_environment(tmp_path) == {"OPENCLAW_CONFIG_PATH": str(tmp_path / "openclaw.json")}

    assert hermes_spec.managed_files() == ["config.yaml", "SOUL.md", "skills", "plugins"]
    assert hermes_spec.prompt_path(tmp_path) == tmp_path / "SOUL.md"
    assert hermes_spec.skills_dir(tmp_path) == tmp_path / "skills"
    assert hermes_spec.snapshot_environment(tmp_path) == {"HERMES_HOME": str(tmp_path)}

    assert opencode_spec.managed_files() == ["opencode.json", "AGENTS.md", "skills"]
    assert opencode_spec.prompt_path(tmp_path) == tmp_path / "AGENTS.md"
    assert opencode_spec.skills_dir(tmp_path) == tmp_path / "skills"
    assert opencode_spec.snapshot_environment(tmp_path) == {
        "OPENCODE_CONFIG": str(tmp_path / "opencode.json"),
        "OPENCODE_CONFIG_DIR": str(tmp_path),
    }

    assert pi_spec.managed_files() == ["models.json", "settings.json", "mcp.json", "AGENTS.md", "skills"]
    assert pi_spec.prompt_path(tmp_path) == tmp_path / "AGENTS.md"
    assert pi_spec.skills_dir(tmp_path) == tmp_path / "skills"
    assert pi_spec.snapshot_environment(tmp_path) == {"PI_CODING_AGENT_DIR": str(tmp_path)}


async def test_run_runtime_routes_by_engine(tmp_path, monkeypatch):
    profile = tmp_path / "hermes.json"
    profile.write_text(
        json.dumps(
            {
                "endpoint": "https://platform.example",
                "agent_code": "demo",
                "agent_app_code": "demo-app",
                "tenant_id": "default",
                "version": "1.0.0",
                "engine": "hermes",
                "root": str(tmp_path / "root"),
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setenv("AIDEV_ACCESS_TOKEN", "test-token")

    called: list[tuple[Path, str | None]] = []

    class _FakeLauncher:
        async def run(self, config: Path, prompt: str | None) -> None:
            called.append((config, prompt))

    monkeypatch.setitem(registry._LAUNCHERS, EngineType.HERMES, _FakeLauncher())
    await registry.run_runtime(profile, "hello")
    assert called == [(profile, "hello")]


async def test_run_from_env_writes_private_bootstrap_files_and_routes(tmp_path, monkeypatch):
    monkeypatch.setenv("AIDEV_ADAPTER_CONFIG", json.dumps({"engine": "openclaw", "root": str(tmp_path)}))
    monkeypatch.setenv("CHANNEL_RUNNER_TICKET", "signed-ticket")

    observed: list[tuple[str, str, str | None]] = []

    class _FakeLauncher:
        async def run(self, config: Path, prompt: str | None) -> None:
            assert "CHANNEL_RUNNER_TICKET_FILE" not in os.environ
            ticket = load_runner_ticket()
            assert ticket is not None
            observed.append((config.read_text(encoding="utf-8"), ticket.get_secret_value(), prompt))

    monkeypatch.setitem(registry._LAUNCHERS, EngineType.OPENCLAW, _FakeLauncher())
    await registry.run_from_env()
    assert load_runner_ticket() is None
    assert len(observed) == 1
    assert json.loads(observed[0][0])["engine"] == "openclaw"
    assert observed[0][1] == "signed-ticket"
    assert observed[0][2] is None
    assert "AIDEV_ADAPTER_CONFIG" not in os.environ
    assert "CHANNEL_RUNNER_TICKET" not in os.environ


async def test_cli_serve_dispatches_to_runtime_registry(monkeypatch, tmp_path):
    called: list[tuple[str, object]] = []

    async def fake_run_from_env() -> None:
        called.append(("env", None))

    async def fake_run_runtime(config: Path, prompt: str | None) -> None:
        called.append(("config", (config, prompt)))

    monkeypatch.setattr(cli, "run_from_env", fake_run_from_env)
    monkeypatch.setattr(cli, "run_runtime", fake_run_runtime)

    await cli.run(SimpleNamespace(action="serve", config=None, runner=True))
    cfg = tmp_path / "profile.json"
    await cli.run(SimpleNamespace(action="serve", config=cfg, runner=True))
    assert called == [("env", None), ("config", (cfg, None))]


def test_backward_compatible_shims_expose_runtime_symbols():
    assert compat_openclaw.OpenClawLauncher is OpenClawLauncher
    assert compat_trace_bridge.install is runtime_trace_bridge_install
