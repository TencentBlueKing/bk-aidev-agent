"""Runtime 抽象契约与公共 MCP 校验工具。"""

import re
from abc import ABC, abstractmethod
from pathlib import Path
from typing import Any

from ..api.base import origin
from ..enums import EngineType
from ..protocols.models import Bundle, Settings

NAME = re.compile(r"^[a-zA-Z0-9][a-zA-Z0-9_-]{0,127}$")


def validate_mcp_server(name: str, server: dict[str, Any]) -> tuple[str, str, dict[str, str], list[str] | None]:
    """校验平台下发的远程 MCP 定义并返回规范化字段。"""
    if not NAME.fullmatch(name):
        raise ValueError("invalid MCP name")
    if server.get("command"):
        raise ValueError("platform-provided stdio MCP requires a separately approved launcher")
    url = server.get("url")
    if not isinstance(url, str) or not url.startswith(("https://", "http://")):
        raise ValueError("remote MCP must use HTTP or HTTPS")
    origin(url, allow_http=True, allow_local=False)
    transport = server.get("transport", "streamable_http").replace("_", "-")
    if transport not in {"sse", "streamable-http", "http"}:
        raise ValueError("unsupported MCP transport")
    headers = server.get("headers") or {}
    if any(not isinstance(k, str) or not isinstance(v, str) for k, v in headers.items()):
        raise ValueError("invalid MCP headers")
    selected = server.get("selected_tools")
    if selected is not None and (
        not isinstance(selected, list)
        or any(not isinstance(tool, str) or not tool or any(c in tool for c in "*?[") for tool in selected)
    ):
        raise ValueError("MCP selected_tools must contain literal tool names")
    return url, transport, headers, selected


class RuntimeSpec(ABC):
    """引擎配置布局与快照渲染规范（不依赖运行期服务层）。"""

    engine: EngineType
    agent_dir: Path | None = None
    mounted_config_name: str | None = None
    mounted_resources: tuple[str, ...] = ()

    @abstractmethod
    def managed_files(self) -> list[str]:
        """返回快照目录内受管文件/目录的相对路径列表。"""

    @abstractmethod
    def prompt_path(self, stage: Path) -> Path:
        """返回快照暂存目录内的 Prompt 写入路径。"""

    @abstractmethod
    def skills_dir(self, stage: Path) -> Path:
        """返回快照暂存目录内的 Skills 解压根目录。"""

    @abstractmethod
    def snapshot_environment(self, path: Path, engine_config: Path | None = None) -> dict[str, str]:
        """返回绑定到指定快照目录的子进程环境变量。"""

    @abstractmethod
    def render_mcp(self, servers: dict[str, dict[str, Any]]) -> dict[str, dict[str, Any]]:
        """将平台 MCP 定义渲染为目标引擎原生结构。"""

    @abstractmethod
    def render_config(
        self,
        stage: Path,
        final: Path,
        settings: Settings,
        bundle: Bundle,
        mcp_servers: dict[str, dict[str, Any]],
        shared: Path | None,
    ) -> None:
        """在快照暂存目录内生成目标引擎原生配置文件。"""


class RuntimeLauncher(ABC):
    """引擎沙箱启动与生命周期运行器契约。"""

    engine: EngineType

    @abstractmethod
    async def run(self, config: Path | dict, prompt: str | None) -> None:
        """基于配置文件启动常驻 Runner（prompt 为 None）或执行单轮推理。"""
