"""Hermes 本地回环模型代理薄封装，复用公共 services.proxies.model_proxy。"""

import re
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path

import httpx
import yaml

from .install_home import local_config_port
from ...packages.isolation import engine_identity
from ...packages.storage import engine_writable_directory
from ...protocols.models import Settings
from ...services.proxies.model_proxy import (
    ModelRoute,
    PlatformModelProxy,
    proxy_application,
    upstream_chat_url,
)
from ...services.proxies.model_proxy import (
    serve_model_proxy as _serve_common_model_proxy,
)

SESSION_HEADER = "X-AIDev-Hermes-Session"
_MAX_HERMES_CONFIG_BYTES = 1024 * 1024


class HermesModelProxy(PlatformModelProxy):
    def __init__(self, client: httpx.AsyncClient, endpoint: str):
        super().__init__(client, endpoint, session_header=SESSION_HEADER)


def model_proxy_port(settings: Settings) -> int:
    if not settings.persistent_sessions:
        return 0
    if engine_identity() is not None:
        return 18791
    # Hermes saves the resolved provider URL with the session, including its loopback port.
    config = (
        engine_writable_directory(settings.state_root / "hermes-runtime", boundary=settings.state_root) / "config.yaml"
    )
    if config.is_symlink():
        # Read only the link text. Even a fresh sandbox with no local files
        # must bind the original session port before rendering the next config.
        return local_config_port(config.readlink(), settings.root.absolute() / "hermes-assets/current")
    return configured_port(config)


def configured_port(config: Path) -> int:
    if config.exists():
        if config.stat().st_size > _MAX_HERMES_CONFIG_BYTES:
            return 18791
        try:
            previous = yaml.safe_load(config.read_text(encoding="utf-8"))
        except (OSError, UnicodeError, yaml.YAMLError):
            return 18791
        if isinstance(previous, dict):
            providers = previous.get("providers")
            bkaidev = providers.get("bkaidev") if isinstance(providers, dict) else None
            url = bkaidev.get("api", "") if isinstance(bkaidev, dict) else ""
            match = re.fullmatch(r"http://127\.0\.0\.1:(\d{1,5})/v1", str(url))
            if match and 1024 <= int(match[1]) <= 65535:
                return int(match[1])
    return 18791


@asynccontextmanager
async def serve_model_proxy(endpoint: str, port: int = 0) -> AsyncIterator[tuple[PlatformModelProxy, str]]:
    async with _serve_common_model_proxy(endpoint, port=port, session_header=SESSION_HEADER) as (proxy, base_url):
        yield proxy, base_url


__all__ = [
    "HermesModelProxy",
    "ModelRoute",
    "SESSION_HEADER",
    "model_proxy_port",
    "proxy_application",
    "serve_model_proxy",
    "upstream_chat_url",
]
