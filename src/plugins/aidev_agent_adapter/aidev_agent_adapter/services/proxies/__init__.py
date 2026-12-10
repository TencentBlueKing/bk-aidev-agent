"""引擎无关的本地回环代理（Model Proxy / MCP Header Proxy），统一隔离平台凭据与透传 W3C Trace。"""

from .credentials import CredentialStore
from .mcp_proxy import runtime_mcp_config, serve_mcp_routes
from .model_proxy import (
    DEFAULT_SESSION_HEADER,
    ModelRoute,
    PlatformModelProxy,
    proxy_application,
    serve_model_proxy,
    upstream_chat_url,
)

__all__ = [
    "CredentialStore",
    "DEFAULT_SESSION_HEADER",
    "ModelRoute",
    "PlatformModelProxy",
    "proxy_application",
    "runtime_mcp_config",
    "serve_mcp_routes",
    "serve_model_proxy",
    "upstream_chat_url",
]
