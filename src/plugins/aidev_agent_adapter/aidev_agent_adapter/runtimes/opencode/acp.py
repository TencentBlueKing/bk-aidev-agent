"""管理一次 OpenCode ACP 连接依赖的本地回环 MCP 代理与隔离运行目录。"""

import json
import logging
from contextlib import AsyncExitStack, asynccontextmanager, contextmanager, suppress
from pathlib import Path

from opentelemetry import context, trace
from opentelemetry.trace import Status, StatusCode

from ..acp import ACPRuntime
from ...packages.storage import atomic_write_private, private_directory
from ...services.proxies import runtime_mcp_config

logger = logging.getLogger(__name__)
tracer = trace.get_tracer(__name__)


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


class _OpenCodeToolSpans:
    def __init__(self, parent: context.Context):
        self._parent = parent
        self._active: dict[str, trace.Span] = {}

    def observe(self, update) -> None:
        data = update.model_dump(mode="json", by_alias=True, exclude_none=True)
        kind = data.get("sessionUpdate")
        if kind not in {"tool_call", "tool_call_update"}:
            return
        tool_id = data.get("toolCallId")
        if not isinstance(tool_id, str) or not tool_id:
            return
        if tool_id not in self._active:
            span = tracer.start_span(
                "opencode.tool.execution",
                context=self._parent,
                attributes={
                    "aidev.engine": "opencode",
                    "gen_ai.tool.name": str(data.get("title") or "tool"),
                },
            )
            self._active[tool_id] = span
        status = data.get("status")
        if status in {"completed", "failed"}:
            span = self._active.pop(tool_id, None)
            if span is not None:
                if status == "failed":
                    span.set_status(Status(StatusCode.ERROR, "failed"))
                span.end()

    def close(self) -> None:
        for span in self._active.values():
            span.end()
        self._active.clear()


class OpenCodeACP(ACPRuntime):
    def __init__(self) -> None:
        self._turns: dict[str, _OpenCodeToolSpans] = {}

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
            env["OPENCODE_CONFIG"] = str(config_file)
            env["OPENCODE_CONFIG_DIR"] = str(snapshot.path)
            env["XDG_CONFIG_HOME"] = str(runtime_root)
            env["XDG_DATA_HOME"] = str(data_dir)
            env["XDG_CACHE_HOME"] = str(cache_dir)
            connection, process = await stack.enter_async_context(start_acp(env))
            yield connection, process

    @contextmanager
    def turn(self, session):
        active = _OpenCodeToolSpans(context.get_current())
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
