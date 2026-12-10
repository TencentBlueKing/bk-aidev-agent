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
    async with progress.reporting():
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
