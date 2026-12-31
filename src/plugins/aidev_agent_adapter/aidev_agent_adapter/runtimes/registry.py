"""Runtime 启动器注册表与统一分发入口。"""

import json
import os
import tempfile
from pathlib import Path

from .base import RuntimeLauncher
from .driver import EngineDriver, get_engine_driver
from .launchers import _LAUNCHERS
from ..packages import handoff_v1
from ..packages.isolation import clear_runner_ticket, harden_process, store_runner_ticket
from ..packages.storage import write_private
from ..protocols.models import load_settings
from ..services import lifecycle, upgrade
from ..telemetry import progress


def get_runtime_launcher(engine: str) -> RuntimeLauncher:
    try:
        return _LAUNCHERS[engine]
    except KeyError:
        raise ValueError(f"unsupported runtime engine: {engine}") from None


async def run_runtime(config: Path, prompt: str | None) -> None:
    """根据配置文件中的 engine 字段自动路由到对应 Runtime 启动器。"""
    settings = load_settings(config)
    launcher = get_runtime_launcher(settings.engine)
    await launcher.run(config, prompt)


async def run_from_env() -> None:
    """从 PaaS 沙箱环境变量读取引导配置与 Runner 票据，按引擎类型路由启动常驻 Runner。"""
    harden_process()
    profile = json.loads(os.environ.get("AIDEV_ADAPTER_CONFIG", "{}"))
    engine = profile.get("engine")
    driver = get_engine_driver(engine) if isinstance(engine, str) and engine in _LAUNCHERS else None
    if driver is not None and driver.should_enable_handoff(profile, os.environ):
        async with handoff_v1.lifetime() as (state, incoming):
            if incoming:
                state.gateway = driver.adopt_handoff_gateway(incoming)
                state.stack.push_async_callback(state.gateway.close)
            await _run_from_env(driver=driver)
    else:
        await _run_from_env(driver=driver)


async def _run_from_env(*, driver: EngineDriver | None = None) -> None:
    environment = os.environ.copy()
    if "AIDEV_ACCESS_TOKEN" in environment:
        environment.setdefault("ACCESS_TOKEN", environment.pop("AIDEV_ACCESS_TOKEN"))
    target = os.environ.pop("AIDEV_TARGET_ADAPTER_VERSION", "")
    try:
        async with progress.reporting():
            if upgrade.should_upgrade(target):
                with progress.phase("adapter.upgrade"):
                    directory = await upgrade.prepare_upgrade(target)
            else:
                await _launch_from_env()
                return
    except upgrade.RestartAdapter as change:
        # 复用原始配置，避免把引擎进程的本地代理地址当成新的上游。
        profile = json.loads(environment["AIDEV_ADAPTER_CONFIG"])
        settings = change.settings
        for name in ("AIDEV_ACCESS_TOKEN", "ACCESS_TOKEN"):
            profile.get("engine_env", {}).pop(name, None)
        if settings.source_revision:
            profile.update(
                version=settings.version, source_revision=settings.source_revision, generation=settings.generation
            )
        environment["AIDEV_UPGRADE_PREPARED_NS"] = str(change.prepared_at)
        environment.pop("AIDEV_RELOAD_PROOF", None)
        if change.reload:
            environment["AIDEV_RELOAD_PROOF"] = change.reload["proof"]
            if settings.config_source != "agent_info":
                environment["AIDEV_PREVIEW_CONFIG"] = json.dumps({"mcp_server_config": change.reload["mcp"]})
            profile["engine_env"] = {
                k: v
                for k, v in profile.get("engine_env", {}).items()
                if not k.startswith("AIDEV_MCP_") and k not in {"ACCESS_TOKEN", "AIDEV_ACCESS_TOKEN"}
            }
        for field in ("traceparent", "tracestate"):
            name = "AIDEV_STARTUP_" + field.upper()
            environment.pop(name, None)
            if field in change.carrier:
                environment[name] = change.carrier[field]
        environment["AIDEV_ADAPTER_CONFIG"] = json.dumps(profile)
        environment.pop("AIDEV_ACCESS_TOKEN", None)
        environment["ACCESS_TOKEN"] = settings.access_token.get_secret_value()
        environment.pop("AIDEV_STARTUP_PROGRESS_URL", None)
        directory = change.directory
        state = handoff_v1.current()
        if state and state.gateway:
            package = directory / "aidev_agent_adapter"
            compatible = (
                driver.is_handoff_target_compatible(state.gateway, package)
                if driver is not None
                else (package / "packages/handoff_v1.py").is_file()
            )
            if state.gateway.live and compatible and not settings._engine_has_token:
                with state.transfer(environment) as inherited:
                    upgrade.restart(directory, inherited)
                    return
            # 降级到不支持交接的旧包时，先释放原进程和锁。
            await state.gateway.close()
    upgrade.restart(directory, environment)


async def _launch_from_env() -> None:
    raw_profile = os.environ.pop("AIDEV_ADAPTER_CONFIG")
    if os.environ.get("AIDEV_ADAPTER_SUPERVISED") == "1":
        raw_profile = json.dumps(lifecycle.restore_profile(json.loads(raw_profile)))
    raw_ticket = os.environ.pop("CHANNEL_RUNNER_TICKET")
    store_runner_ticket(raw_ticket)
    os.environ.pop("CHANNEL_RUNNER_TICKET_FILE", None)
    with tempfile.TemporaryDirectory(prefix="aidev-bootstrap-") as directory:
        profile = Path(directory) / "profile.json"
        write_private(profile, raw_profile)
        os.environ["AIDEV_UNLINK_PROFILE"] = "1"
        engine = json.loads(raw_profile).get("engine")
        launcher = get_runtime_launcher(engine)
        try:
            await launcher.run(profile, None)
        finally:
            os.environ.pop("AIDEV_UNLINK_PROFILE", None)
            clear_runner_ticket()
