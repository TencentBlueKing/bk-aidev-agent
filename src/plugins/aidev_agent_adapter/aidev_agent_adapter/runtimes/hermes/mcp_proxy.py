"""Hermes MCP 回环代理薄导出，复用公共 services.proxies.mcp_proxy。"""

from contextlib import asynccontextmanager

from ...services.proxies.mcp_proxy import runtime_mcp_config as _runtime_mcp_config
from ...services.proxies.mcp_proxy import serve_mcp_routes as _default_serve_mcp_routes

serve_mcp_routes = _default_serve_mcp_routes


@asynccontextmanager
async def runtime_mcp_config(routes, access_token, *, is_active=None, discovery_tracker=None):
    override = None if serve_mcp_routes is _default_serve_mcp_routes else serve_mcp_routes
    async with _runtime_mcp_config(
        routes,
        access_token,
        serve_routes=override,
        is_active=is_active,
        discovery_tracker=discovery_tracker,
    ) as urls:
        yield urls


__all__ = ["runtime_mcp_config", "serve_mcp_routes"]
