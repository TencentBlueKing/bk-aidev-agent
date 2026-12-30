"""EngineDriver 抽象、梯队声明、运行目录汇总与共享核心层去硬编码验证。"""

import ast
import inspect
import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
import yaml
from aidev_agent_adapter.enums import EngineType
from aidev_agent_adapter.protocols.models import Bundle, Settings
from aidev_agent_adapter.runtimes import registry
from aidev_agent_adapter.runtimes.driver import (
    COMMON_RUNTIME_SUBDIRS,
    EngineCapabilities,
    EngineDriver,
    EngineProvider,
    EngineTier,
    HermesDriver,
    OpenClawDriver,
    OpenCodeDriver,
    PiDriver,
    all_engine_drivers,
    all_runtime_subdirs,
    get_engine_driver,
    get_provider,
)
from aidev_agent_adapter.runtimes.hermes.spec import observer_revision
from aidev_agent_adapter.runtimes.specs import create_acp_runtime, get_runtime_spec
from aidev_agent_adapter.services import adapter as adapter_mod
from aidev_agent_adapter.services import config_sync as config_sync_mod
from aidev_agent_adapter.services.config_sync import ConfigSynchronizer


def test_engine_driver_registry_and_tier_declarations():
    drivers = {driver.engine: driver for driver in all_engine_drivers()}
    assert set(drivers) == {EngineType.OPENCLAW, EngineType.OPENCODE, EngineType.HERMES, EngineType.PI}
    assert isinstance(get_engine_driver(EngineType.OPENCLAW), OpenClawDriver)
    assert isinstance(get_engine_driver(EngineType.OPENCODE), OpenCodeDriver)
    assert isinstance(get_engine_driver(EngineType.HERMES), HermesDriver)
    assert isinstance(get_engine_driver(EngineType.PI), PiDriver)

    # Tier1 一等公民：OpenClaw、OpenCode；Tier2 二档：Hermes、Pi
    assert get_engine_driver(EngineType.OPENCLAW).tier is EngineTier.TIER1
    assert get_engine_driver(EngineType.OPENCODE).tier is EngineTier.TIER1
    assert get_engine_driver(EngineType.HERMES).tier is EngineTier.TIER2
    assert get_engine_driver(EngineType.PI).tier is EngineTier.TIER2

    for driver in drivers.values():
        assert isinstance(driver, EngineDriver)
        assert isinstance(driver.capabilities, EngineCapabilities)
        assert driver.supports_mcp_routes() is True

    with pytest.raises(ValueError, match="unsupported runtime engine"):
        get_engine_driver("unknown")


def test_engine_driver_capabilities_and_hooks(tmp_path):
    openclaw = get_engine_driver(EngineType.OPENCLAW)
    opencode = get_engine_driver(EngineType.OPENCODE)
    hermes = get_engine_driver(EngineType.HERMES)
    pi = get_engine_driver(EngineType.PI)

    assert openclaw.capabilities.protocol == "gateway_ws"
    assert opencode.capabilities.protocol == "acp"
    assert hermes.capabilities.protocol == "acp"
    assert pi.capabilities.protocol == "jsonl_rpc"

    # 快照直接读取钩子
    mounted = SimpleNamespace(mounted_storage=True, openclaw_model_provider="bkaidev")
    unmounted = SimpleNamespace(mounted_storage=False, openclaw_model_provider="")
    assert openclaw.reads_snapshot_directly(mounted) is True
    assert opencode.reads_snapshot_directly(mounted) is False
    assert hermes.reads_snapshot_directly(mounted) is False
    assert pi.reads_snapshot_directly(mounted) is False
    assert opencode.reads_snapshot_directly(unmounted) is True

    # 会话级模型覆盖钩子
    assert openclaw.supports_session_model_for(mounted) is True
    assert openclaw.supports_session_model_for(unmounted) is False
    assert opencode.supports_session_model_for(mounted) is False
    assert hermes.supports_session_model_for(mounted) is False
    assert pi.supports_session_model_for(mounted) is False

    # 配置同步指纹扩展钩子
    assert hermes.revision_identity_extras(mounted) == {
        "hermes_observer": observer_revision(),
        "hermes_mcp_schema": 2,
        "hermes_config_schema": 4,
    }
    assert openclaw.revision_identity_extras(mounted) == {"openclaw_models_schema": 1}
    assert opencode.revision_identity_extras(mounted) == {"opencode_config_schema": 4}
    assert pi.revision_identity_extras(mounted) == {"pi_mcp_schema": 2, "pi_settings_schema": 2, "pi_models_schema": 1}

    # 外部 MCP 回环代理判定钩子：仅 Pi 对无鉴权头的启用外部 MCP 也强制走本地回环代理
    plain_mcp = {"url": "https://mcp.example/v1", "headers": {}}
    auth_mcp = {"url": "https://mcp.example/v1", "headers": {"Authorization": "Bearer tok"}}
    selected_mcp = {"url": "https://mcp.example/v1", "headers": {}, "selected_tools": ["ping"]}
    disabled_mcp = {"url": "https://mcp.example/v1", "headers": {}, "selected_tools": []}
    for driver in (openclaw, opencode, hermes):
        assert driver.requires_mcp_proxy(plain_mcp) is False
        assert driver.requires_mcp_proxy(auth_mcp) is True
        assert driver.requires_mcp_proxy(selected_mcp) is True
        assert driver.requires_mcp_proxy(disabled_mcp) is True
    assert pi.requires_mcp_proxy(plain_mcp) is True
    assert pi.requires_mcp_proxy(auth_mcp) is True
    assert pi.requires_mcp_proxy(selected_mcp) is True
    assert pi.requires_mcp_proxy(disabled_mcp) is False

    # Handoff 接管钩子
    assert openclaw.should_enable_handoff({}, {"SANDBOX_ID": "sb-1"}) is True
    assert openclaw.should_enable_handoff({}, {}) is False
    assert hermes.should_enable_handoff({}, {"SANDBOX_ID": "sb-1", "AIDEV_HERMES_MANAGED_GATEWAY": "1"}) is True
    assert hermes.should_enable_handoff({}, {"SANDBOX_ID": "sb-1"}) is False
    assert opencode.should_enable_handoff({}, {"SANDBOX_ID": "sb-1"}) is False
    assert pi.should_enable_handoff({}, {"SANDBOX_ID": "sb-1"}) is False

    with pytest.raises(ValueError, match="resident handoff"):
        opencode.adopt_handoff_gateway({})
    with pytest.raises(ValueError, match="resident handoff"):
        pi.adopt_handoff_gateway({})

    pkg = tmp_path / "aidev_agent_adapter"
    (pkg / "packages").mkdir(parents=True)
    (pkg / "packages" / "handoff_v1.py").touch()
    assert openclaw.is_handoff_target_compatible(None, pkg) is True
    assert hermes.is_handoff_target_compatible(None, pkg) is False
    (pkg / "runtimes" / "hermes").mkdir(parents=True)
    (pkg / "runtimes" / "hermes" / "resident.py").touch()
    assert hermes.is_handoff_target_compatible(None, pkg) is True


def test_runtime_subdirs_aggregated_from_all_drivers():
    expected = COMMON_RUNTIME_SUBDIRS | {
        "openclaw-user",
        "openclaw-state",
        "openclaw-tmp",
        "openclaw-cache",
        "opencode-runtime",
        "opencode-data",
        "opencode-cache",
        "opencode-tmp",
        "hermes-runtime",
        "hermes-tmp",
        "hermes-cache",
        "pi-runtime",
        "pi-tmp",
        "pi-cache",
    }
    aggregated = all_runtime_subdirs()
    assert aggregated == expected
    assert aggregated == config_sync_mod._ENGINE_RUNTIME_SUBDIRS


@pytest.mark.parametrize("module", [adapter_mod, config_sync_mod, registry])
def test_core_modules_have_no_hardcoded_engine_name_branches(module):
    """共享核心层（adapter / config_sync / registry）不再包含引擎枚举硬编码条件分支。"""
    source = Path(inspect.getsourcefile(module)).read_text(encoding="utf-8")
    tree = ast.parse(source)
    for node in ast.walk(tree):
        if isinstance(node, ast.Compare):
            for child in ast.walk(node):
                if (
                    isinstance(child, ast.Attribute)
                    and isinstance(child.value, ast.Name)
                    and child.value.id == "EngineType"
                ):
                    pytest.fail(f"{module.__name__} still compares against EngineType.{child.attr}")


@pytest.mark.parametrize(
    ("engine", "legacy_extras", "config_file"),
    [
        (EngineType.HERMES, {"hermes_observer": observer_revision(), "hermes_mcp_schema": 2}, "config.yaml"),
        (EngineType.OPENCODE, {}, "opencode.json"),
        (EngineType.OPENCLAW, {}, "openclaw.json"),
        (EngineType.OPENCODE, {"opencode_config_schema": 2}, "opencode.json"),
        (EngineType.OPENCODE, {"opencode_config_schema": 3}, "opencode.json"),
        (
            EngineType.HERMES,
            {"hermes_observer": observer_revision(), "hermes_mcp_schema": 2, "hermes_config_schema": 3},
            "config.yaml",
        ),
        (EngineType.PI, {"pi_mcp_schema": 2}, "settings.json"),
        (EngineType.PI, {"pi_mcp_schema": 2, "pi_settings_schema": 2}, "models.json"),
    ],
)
async def test_offline_defaults_upgrade_legacy_snapshot_and_preserve_tamper_check(
    tmp_path, monkeypatch, engine, legacy_extras, config_file
):
    settings = Settings(
        endpoint="https://platform.example",
        agent_code="demo",
        agent_app_code="demo-app",
        tenant_id="default",
        version="1.0.0",
        engine=engine,
        access_token="tok-v1",
        root=tmp_path / "root",
        mounted_storage=False,
        native_config={},
    )
    bundle = Bundle(agent_code="demo", version="1.0.0", prompt="hello")
    client = SimpleNamespace(fetch=AsyncMock(return_value=bundle))
    syncer = ConfigSynchronizer(settings, client)

    with monkeypatch.context() as patch:
        patch.setattr(syncer.driver, "revision_identity_extras", lambda _s: legacy_extras)
        legacy_revision = syncer._compute_revision(bundle, [], None)
    legacy_dir = settings.root / legacy_revision
    legacy_dir.mkdir(parents=True)
    (legacy_dir / config_file).write_text("legacy-content\n", encoding="utf-8")
    (legacy_dir / "manifest.json").write_text(json.dumps({"revision": legacy_revision}), encoding="utf-8")
    (settings.root / "current").symlink_to(legacy_revision, target_is_directory=True)

    upgraded = await syncer.sync()
    assert upgraded.revision != legacy_revision
    if engine == EngineType.OPENCODE:
        assert json.loads((upgraded.path / config_file).read_text())["agents"]["title"] == {"disabled": True}
    if engine == EngineType.HERMES:
        assert yaml.safe_load((upgraded.path / config_file).read_text())["model_catalog"] == {"enabled": False}
    assert (settings.root / "current").resolve() == upgraded.path.resolve()

    repeated = await syncer.sync()
    assert repeated.revision == upgraded.revision

    (upgraded.path / config_file).write_text("tampered\n", encoding="utf-8")
    with pytest.raises(ValueError, match="managed snapshot was modified"):
        await syncer.sync()


@pytest.mark.parametrize("engine", [EngineType.OPENCLAW, EngineType.OPENCODE, EngineType.HERMES, EngineType.PI])
def test_provider_creates_independent_runtimes(engine):
    provider = get_provider(engine)
    assert provider.engine == provider.spec.engine == provider.driver.engine == engine
    assert get_runtime_spec(engine) is provider.spec
    assert get_engine_driver(engine) is provider.driver
    runtime = create_acp_runtime(engine)
    assert type(runtime) is provider.runtime
    assert runtime is not create_acp_runtime(engine)


@pytest.mark.parametrize(
    ("driver_engine", "spec_engine"), [(EngineType.HERMES, EngineType.PI), (EngineType.PI, EngineType.HERMES)]
)
def test_provider_rejects_inconsistent_engine(driver_engine, spec_engine):
    driver = get_provider(driver_engine).driver
    spec = get_provider(spec_engine).spec
    with pytest.raises(ValueError, match="mismatch"):
        EngineProvider(EngineType.PI, driver, spec, get_provider(EngineType.PI).runtime)
