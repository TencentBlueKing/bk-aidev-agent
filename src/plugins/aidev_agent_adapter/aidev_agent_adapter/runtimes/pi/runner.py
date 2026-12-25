"""Pi Coding Agent Runtime 启动器：同步配置快照、托管公共代理并通过 RPC 桥接运行常驻 Runner。"""

from pathlib import Path

from .adapter import PiAdapter
from ..runner_base import BaseRuntimeRunner, Prepared
from ...enums import EngineType
from ...protocols.models import Settings
from ...services.config_sync import Snapshot
from ...services.proxies import CredentialStore, PlatformModelProxy

_SANDBOX_DEFAULT_ENV = {
    "PI_OFFLINE": "1",
    "PI_SKIP_VERSION_CHECK": "1",
    "PI_TELEMETRY": "0",
    "DO_NOT_TRACK": "1",
}


def _configure_proxy_profile(settings: Settings, address: str) -> None:
    """将 Pi 平台模型入口指向本地回环 model_proxy，彻底移除引擎子进程凭据。"""
    settings.native_config["models"] = {
        "$schema": "https://pi.dev/schemas/models.schema.json",
        "providers": {
            "bkaidev": {
                "baseUrl": address,
                "api": "openai-completions",
                "apiKey": "local-proxy",
                "models": [],
            }
        },
    }
    settings.native_config.setdefault("settings", {})
    settings.engine_env.pop("OPENAI_API_KEY", None)


class PiLauncher(BaseRuntimeRunner):
    engine = EngineType.PI
    binary_name = "pi"
    display_name = "Pi"
    default_command_args = ("--mode", "rpc")

    def configure_settings(self, settings: Settings) -> None:
        for key, value in _SANDBOX_DEFAULT_ENV.items():
            settings.engine_env.setdefault(key, value)

    def configure_proxy_profile(self, settings: Settings, address: str) -> None:
        _configure_proxy_profile(settings, address)

    def create_adapter(self, settings: Settings, snapshot: Snapshot):
        return PiAdapter(settings, snapshot)


_LAUNCHER = PiLauncher()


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


__all__ = ["PiLauncher", "Prepared", "_configure_proxy_profile", "run", "supervise"]
