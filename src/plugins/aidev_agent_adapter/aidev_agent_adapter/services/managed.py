"""托管环境的代次准入和等价性探测。只读探测成功后才由注册回执切换凭据。"""

import asyncio
import logging
from dataclasses import dataclass
from typing import Any

from pydantic import SecretStr

from .config_sync import ConfigSynchronizer
from .tool_runtime import BuiltinRoute, ToolRuntime
from ..api.bk_aidev import PlatformClient
from ..protocols.models import Settings

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class ManagedEnvironment:
    settings: Settings
    snapshot: Any
    factory: Any

    def create(self):
        return self.factory(self.settings, self.snapshot)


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
    if any(
        key.startswith("AIDEV_MCP_")
        or key
        in {
            "OPENCLAW_MODEL_KEY",
            "OPENCLAW_APP_AUTH",
            "AIDEV_ACCESS_TOKEN",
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
    return settings.model_copy(
        update={
            "version": change["agent_version"],
            "generation": change["generation"],
            "source_revision": change["revision"],
            "access_token": SecretStr(change["access_token"]),
        }
    )
