"""Runtime 启动器注册表与统一分发入口。"""

import json
import os
from pathlib import Path

from . import resources
from .base import RuntimeLauncher
from .launchers import _LAUNCHERS
from ..packages.isolation import clear_runner_ticket, harden_process, store_runner_ticket
from ..protocols.models import load_settings
from ..services import lifecycle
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
    profile = json.loads(os.environ.pop("AIDEV_ADAPTER_CONFIG"))
    store_runner_ticket(os.environ.pop("CHANNEL_RUNNER_TICKET"))
    try:
        launcher = get_runtime_launcher(profile.get("engine"))
        async with resources.lifetime(), progress.reporting():
            await launcher.run(lifecycle.restore_profile(profile), None)
    finally:
        clear_runner_ticket()
