"""OpenCode Runtime 启动器：同步配置快照、托管公共代理并通过 ACP 桥接运行常驻 Runner。"""

from pathlib import Path

from ..runner_base import BaseRuntimeRunner, Prepared
from ...enums import EngineType
from ...protocols.models import Settings
from ...services.proxies import CredentialStore, PlatformModelProxy


def _configure_proxy_profile(settings: Settings, address: str) -> None:
    """将 OpenCode 平台模型入口指向本地回环 model_proxy，彻底移除引擎子进程凭据。"""
    settings.native_config.pop("model", None)
    settings.native_config["providers"] = {
        "bkaidev": {
            "name": "AIDev Platform",
            "package": "@ai-sdk/openai-compatible",
            "settings": {
                "baseURL": address,
                "apiKey": "local-proxy",
            },
            "models": {},
        }
    }
    settings.engine_env.pop("OPENAI_API_KEY", None)


class OpenCodeLauncher(BaseRuntimeRunner):
    engine = EngineType.OPENCODE
    binary_name = "opencode"
    display_name = "OpenCode"
    model_span_name = "opencode.model.call"
    prewarm_sessions = True

    def configure_proxy_profile(self, settings: Settings, address: str) -> None:
        _configure_proxy_profile(settings, address)


_LAUNCHER = OpenCodeLauncher()


async def supervise(
    settings: Settings,
    preview: dict | None,
    proxy: PlatformModelProxy | None,
    prompt: str | None,
    *,
    credential_store: CredentialStore | None = None,
) -> None:
    await _LAUNCHER.supervise_standard(settings, preview, proxy, prompt, credential_store=credential_store)


async def run(config: Path, prompt: str | None) -> None:
    await _LAUNCHER.run(config, prompt)


__all__ = ["OpenCodeLauncher", "Prepared", "_configure_proxy_profile", "run", "supervise"]
