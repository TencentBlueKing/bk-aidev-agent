"""Hermes MCP 回环代理薄导出，复用公共 services.proxies.mcp_proxy。"""

from contextlib import asynccontextmanager

from ...services.proxies.mcp_proxy import runtime_mcp_config as _runtime_mcp_config
from ...services.proxies.mcp_proxy import serve_mcp_routes


@asynccontextmanager
async def runtime_mcp_config(routes, access_token):
    async with _runtime_mcp_config(routes, access_token, serve_routes=serve_mcp_routes) as urls:
        yield urls


__all__ = ["runtime_mcp_config", "serve_mcp_routes"]
