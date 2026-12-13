"""Runtime 启动器注册表与统一分发入口。"""

import json
import os
import tempfile
from pathlib import Path

from .base import RuntimeLauncher
from .hermes.runner import HermesLauncher
from .openclaw.runner import OpenClawLauncher
from .opencode.runner import OpenCodeLauncher
from .pi.runner import PiLauncher
from ..enums import EngineType
from ..packages.isolation import clear_runner_ticket, harden_process, store_runner_ticket
from ..packages.storage import write_private
from ..protocols.models import load_settings
from ..services import upgrade
from ..telemetry import progress

_LAUNCHERS: dict[str, RuntimeLauncher] = {
    EngineType.OPENCLAW: OpenClawLauncher(),
    EngineType.HERMES: HermesLauncher(),
    EngineType.OPENCODE: OpenCodeLauncher(),
    EngineType.PI: PiLauncher(),
}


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
    environment = os.environ.copy()
    target = os.environ.pop("AIDEV_TARGET_ADAPTER_VERSION", "")
    try:
        async with progress.reporting():
            if target and target != upgrade.CURRENT_VERSION:
                with progress.phase("adapter.upgrade"):
                    directory = await upgrade.prepare_upgrade(target)
            else:
                await _launch_from_env()
                return
    except upgrade.RestartAdapter as change:
        # 复用原始配置，避免把引擎进程的本地代理地址当成新的上游。
        profile = json.loads(environment["AIDEV_ADAPTER_CONFIG"])
        settings = change.settings
        if settings.source_revision:
            profile.update(
                version=settings.version, source_revision=settings.source_revision, generation=settings.generation
            )
        environment["AIDEV_ADAPTER_CONFIG"] = json.dumps(profile)
        environment["AIDEV_ACCESS_TOKEN"] = settings.access_token.get_secret_value()
        environment.pop("AIDEV_STARTUP_PROGRESS_URL", None)
        directory = change.directory
    upgrade.restart(directory, environment)


async def _launch_from_env() -> None:
    raw_profile = os.environ.pop("AIDEV_ADAPTER_CONFIG")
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
