"""按常驻进程的引擎选择启动器。"""

import json
import os

from .base import RuntimeLauncher
from .driver import get_provider
from ..enums import EngineType

# 常驻进程只运行启动配置指定的引擎。通用 CLI 仍允许按文件切换引擎。
_selected = None
if os.environ.get("CHANNEL_RUNNER_TICKET"):
    try:
        _profile = json.loads(os.environ.get("AIDEV_ADAPTER_CONFIG") or "{}")
        if isinstance(_profile, dict):
            _selected = _profile.get("engine")
        del _profile
    except ValueError:
        # 畸形配置由启动入口统一报错，不阻断 CLI 模块导入。
        pass
_LAUNCHERS: dict[str, RuntimeLauncher] = {}


def _register(launcher):
    engine = get_provider(launcher.engine).driver.engine
    if engine in _LAUNCHERS:
        raise ValueError("duplicate runtime launcher")
    _LAUNCHERS[engine] = launcher


if not _selected or _selected == EngineType.HERMES:
    from .hermes.runner import HermesLauncher

    _register(HermesLauncher())
if not _selected or _selected == EngineType.OPENCLAW:
    from .openclaw.runner import OpenClawLauncher

    _register(OpenClawLauncher())
if not _selected or _selected == EngineType.OPENCODE:
    from .opencode.runner import OpenCodeLauncher

    _register(OpenCodeLauncher())
if not _selected or _selected == EngineType.PI:
    from .pi.runner import PiLauncher

    _register(PiLauncher())
