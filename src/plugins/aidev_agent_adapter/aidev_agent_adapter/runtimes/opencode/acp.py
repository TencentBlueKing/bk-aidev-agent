"""管理一次 OpenCode ACP 连接依赖的本地回环 MCP 代理与隔离运行目录。"""

import json
import logging
from contextlib import AsyncExitStack, asynccontextmanager, contextmanager, suppress
from pathlib import Path

from opentelemetry import context

from ..acp import ACPRuntime
from ...packages.isolation import grant_engine_access
from ...packages.storage import atomic_write_private, private_directory
from ...services.proxies import runtime_mcp_config
from ...telemetry.hermes_tools import ToolExecutionSpans

logger = logging.getLogger(__name__)


def _materialize_runtime_config(runtime_dir: Path, snapshot_path: Path, mcp_urls: dict[str, str]) -> Path:
    """在可写运行目录生成当前代次的 opencode.json，并将鉴权 MCP 地址改写为本地回环代理。"""
    source = snapshot_path / "opencode.json"
    config = json.loads(source.read_text(encoding="utf-8"))
    if mcp_urls:
        servers = config.get("mcp", {}).get("servers")
        if isinstance(servers, dict):
            for name, proxy_url in mcp_urls.items():
                entry = servers.get(name)
                if isinstance(entry, dict):
                    entry["url"] = proxy_url
                    entry.pop("headers", None)
    target = private_directory(runtime_dir) / "opencode.json"
    atomic_write_private(target, json.dumps(config, ensure_ascii=False, indent=2))
    return target


class OpenCodeACP(ACPRuntime):
    def __init__(self) -> None:
        self._turns: dict[str, ToolExecutionSpans] = {}

    @asynccontextmanager
    async def connect(self, settings, snapshot, cwd, env, start_acp):
        del cwd
        async with AsyncExitStack() as stack:
            mcp_routes = getattr(snapshot, "mcp_routes", None)
            urls = await stack.enter_async_context(
                runtime_mcp_config(mcp_routes, lambda: settings.access_token.get_secret_value())
            )
            runtime_root = private_directory(settings.state_root / "opencode-runtime")
            config_file = _materialize_runtime_config(runtime_root, snapshot.path, urls)
            data_dir = (
                private_directory(settings.state_root / "data")
                if settings.persistent_sessions
                else private_directory(settings.root / "opencode-data")
            )
            cache_dir = private_directory(settings.root / "opencode-cache")
            grant_engine_access(runtime_root, boundary=settings.state_root)
            grant_engine_access(
                data_dir, boundary=settings.state_root if settings.persistent_sessions else settings.root
            )
            grant_engine_access(cache_dir, boundary=settings.root)
            env["OPENCODE_CONFIG"] = str(config_file)
            env["OPENCODE_CONFIG_DIR"] = str(snapshot.path)
            env["XDG_CONFIG_HOME"] = str(runtime_root)
            env["XDG_DATA_HOME"] = str(data_dir)
            env["XDG_CACHE_HOME"] = str(cache_dir)
            connection, process = await stack.enter_async_context(start_acp(env))
            yield connection, process

    @contextmanager
    def turn(self, session):
        active = ToolExecutionSpans(context.get_current(), engine="opencode")
        self._turns[session] = active
        try:
            yield
        finally:
            with suppress(Exception):
                active.close()
            if self._turns.get(session) is active:
                self._turns.pop(session)

    def trace_parent(self, session: str = "") -> context.Context | None:
        if session and (active := self._turns.get(session)):
            return active._parent
        if len(self._turns) == 1:
            return next(iter(self._turns.values()))._parent
        return None

    def observe_update(self, session, update):
        if active := self._turns.get(session):
            try:
                active.observe(update)
            except Exception as exc:
                logger.warning("OpenCode tool telemetry failed: error=%s", type(exc).__name__)
