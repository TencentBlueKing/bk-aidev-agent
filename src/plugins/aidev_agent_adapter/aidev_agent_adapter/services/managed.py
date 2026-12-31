"""托管适配器生命周期和配置等价性探测。只读探测成功后才由注册回执切换凭据。"""

import asyncio
import logging
from abc import ABC, abstractmethod
from contextlib import AsyncExitStack
from typing import Self

from pydantic import SecretStr

from .config_sync import ConfigSynchronizer
from .session_manager import SessionManager
from .tool_runtime import BuiltinRoute, ToolRuntime
from ..api.bk_aidev import PlatformClient
from ..protocols.models import Settings

logger = logging.getLogger(__name__)


class ManagedAdapter(SessionManager, ABC):
    """托管代次的退出顺序由适配器统一维护，协议实现只负责自身资源。"""

    def can_reuse_configuration(self) -> bool:
        return not self.has_active_turn() and not self._tasks and not self._stop_requests and not self._closed

    @abstractmethod
    def has_active_turn(self) -> bool:
        """判断协议层是否仍有活动轮次。"""

    async def __aenter__(self) -> Self:
        return self

    async def __aexit__(self, *exc) -> None:
        await self.close()

    async def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        async with AsyncExitStack() as cleanup:
            cleanup.callback(self.journal.close)
            cleanup.push_async_callback(self._release_runtime)
            cleanup.push_async_callback(self._stop_turns)
            await self._before_stop()

    async def _before_stop(self) -> None:
        """停止接收轮次前撤销预热。"""

    @abstractmethod
    async def _release_runtime(self) -> None:
        """释放本代的连接或进程。"""


async def enter_generation(stack: AsyncExitStack, settings: Settings, snapshot, factory):
    """每代创建一次，重连沿用同一实例。后注册的代理先排空，再释放会话及连接。"""
    return await stack.enter_async_context(factory(settings, snapshot))


async def reuse_configuration(settings: Settings, change: dict, refresh) -> str:
    """在已排空的轮次之间重新鉴权。候选校验完成前不改动当前代次。"""
    if not change.get("allow_config_reuse") or not settings._effective_config or change.get("mcp"):
        return "unverified"
    version = change.get("credential_version")
    if refresh is None or version is None or not change.get("agent_version"):
        return "legacy"
    if version < settings._credential_version or (
        version == settings._credential_version
        and change["access_token"].strip() != settings.access_token.get_secret_value()
    ):
        return "credential_conflict"
    if settings._engine_has_token and change["access_token"].strip() != settings.access_token.get_secret_value():
        return "credential_changed"
    if any(
        key.startswith("AIDEV_MCP_")
        or key
        in {
            "OPENCLAW_MODEL_KEY",
            "OPENCLAW_APP_AUTH",
            "AIDEV_ACCESS_TOKEN",
            "ACCESS_TOKEN",
            "AIDEV_HERMES_MODEL_TOKEN",
            "AIDEV_HERMES_APP_AUTH",
        }
        for key in settings.engine_env
    ):
        return "embedded_credentials"
    candidate = registration_settings(settings, change).model_copy(deep=True)
    candidate._effective_config = None
    try:
        async with asyncio.timeout(0.8):
            client = PlatformClient(candidate)
            try:
                bundle = await client.fetch_agent_info()
                await ConfigSynchronizer.fingerprint_skills(client, bundle.skills)
                if bundle.runtime_generation and bundle.runtime_tools and candidate._effective_config:
                    if "tool_catalog" not in settings._effective_config:
                        return "dynamic_dependencies"
                    runtime = ToolRuntime(BuiltinRoute(candidate, bundle.runtime_generation), None)
                    candidate._effective_config["tool_catalog"] = await runtime.probe_catalog()
            finally:
                await client.close()
    except Exception as exc:
        logger.info("Configuration probe unavailable error=%s", type(exc).__name__)
        return "probe_failed"
    if not candidate._effective_config:
        return "dynamic_dependencies"
    if not settings._effective_config or candidate._effective_config.keys() != settings._effective_config.keys():
        return "dynamic_dependencies"
    for key, digest in settings._effective_config.items():
        if candidate._effective_config.get(key) != digest:
            return key
    return "equivalent"


def registration_settings(settings, change):
    if not change:
        return settings
    selected = settings.model_copy(
        update={
            "version": change["agent_version"],
            "generation": change["generation"],
            "source_revision": change["revision"],
            "access_token": SecretStr(change["access_token"]),
        }
    )
    # 仅候选注册帧使用新版本；收到 runner.ready 后再提交给当前代的凭据存储。
    if change.get("credential_version") is not None:
        selected._credential_version = change["credential_version"]
    return selected
