"""管理一次 OpenCode ACP 连接依赖的本地回环 MCP 代理与隔离运行目录。"""

import json
import logging
from contextlib import AsyncExitStack, asynccontextmanager, contextmanager, suppress
from pathlib import Path

from opentelemetry import context, trace

from .spec import OpenCodeSpec
from ..acp import ACPRuntime
from ..assets import runtime_files
from ...packages.storage import engine_writable_directory
from ...services.proxies import runtime_mcp_config
from ...services.tool_runtime import DiscoveryTracker
from ...telemetry.hermes_tools import ToolExecutionSpans

logger = logging.getLogger(__name__)


def _materialize_runtime_config(runtime_dir: Path, snapshot_path: Path, mcp_urls: dict[str, str]) -> Path:
    """在可写运行目录生成当前代次的 opencode.json，并将鉴权 MCP 地址改写为本地回环代理。"""
    with runtime_files(runtime_dir, snapshot_path, OpenCodeSpec().managed_files()) as stage:
        source = stage / "opencode.json"
        config = json.loads(source.read_text(encoding="utf-8"))
        servers = config.get("mcp", {}).get("servers", {})
        for name, proxy_url in mcp_urls.items():
            entry = servers.get(name)
            if isinstance(entry, dict):
                entry["url"] = proxy_url
                entry.pop("headers", None)
        # 只改写 Adapter 生成的资源路径，保留其他自定义指令。
        for paths, name in (
            (config.get("instructions", []), "AGENTS.md"),
            (config.get("skills", {}).get("paths", []), "skills"),
        ):
            for index, path in enumerate(paths):
                if path == str(snapshot_path / name):
                    paths[index] = str(runtime_dir / name)
        source.write_text(json.dumps(config, ensure_ascii=False, indent=2), encoding="utf-8")
    return runtime_dir / "opencode.json"


class OpenCodeACP(ACPRuntime):
    def __init__(self) -> None:
        self._turns: dict[str, ToolExecutionSpans] = {}
        self._discovery_tracker: DiscoveryTracker | None = None

    def unrecovered_discovery_failure(self):
        return self._discovery_tracker.unrecovered_failure() if self._discovery_tracker is not None else None

    def mark_discovery_ready(self) -> None:
        if self._discovery_tracker is not None:
            self._discovery_tracker.mark_ready()

    @asynccontextmanager
    async def connect(self, settings, snapshot, cwd, env, start_acp):
        del cwd
        async with AsyncExitStack() as stack:
            mcp_routes = getattr(snapshot, "mcp_routes", None)
            tracker = DiscoveryTracker(is_active=self.has_active_turn)
            self._discovery_tracker = tracker
            stack.callback(setattr, self, "_discovery_tracker", None)
            urls = await stack.enter_async_context(
                runtime_mcp_config(
                    mcp_routes,
                    lambda: settings.access_token.get_secret_value(),
                    is_active=self.has_active_turn,
                    discovery_tracker=tracker,
                )
            )
            runtime_root = engine_writable_directory(
                settings.root / "opencode-runtime", boundary=settings.root, recursive=False
            )
            config_file = _materialize_runtime_config(runtime_root, snapshot.path, urls)
            data_boundary = settings.state_root if settings.persistent_sessions else settings.root
            data_dir = engine_writable_directory(
                settings.state_root / "data" if settings.persistent_sessions else settings.root / "opencode-data",
                boundary=data_boundary,
                recursive=False,
            )
            cache_dir = engine_writable_directory(
                settings.root / "opencode-cache", boundary=settings.root, recursive=False
            )
            tmp_dir = engine_writable_directory(settings.root / "opencode-tmp", boundary=settings.root, recursive=False)
            env["OPENCODE_CONFIG"] = str(config_file)
            env["OPENCODE_CONFIG_DIR"] = str(runtime_root)
            env["XDG_CONFIG_HOME"] = str(runtime_root)
            env["XDG_DATA_HOME"] = str(data_dir)
            env["XDG_CACHE_HOME"] = str(cache_dir)
            env["TMPDIR"] = str(tmp_dir)
            try:
                connection, process = await stack.enter_async_context(start_acp(env))
            except Exception:
                discovery_error = tracker.unrecovered_failure()
                if discovery_error is not None:
                    raise discovery_error from None
                raise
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
        if session:
            active = self._turns.get(session)
            return active._parent if active else None
        if len(self._turns) == 1:
            return next(iter(self._turns.values()))._parent
        return None

    def model_parent(self, trace_id: int) -> context.Context | None:
        """并发会话下按可验证的 trace_id 精确归属，归属不明时返回隔离上下文禁止跨会话补字段。"""
        parents = [active._parent for active in self._turns.values()]
        valid = [parent for parent in parents if trace.get_current_span(parent).get_span_context().is_valid]
        if not valid:
            return None
        if not trace_id and len(parents) == 1:
            return valid[0]
        if trace_id:
            matches = [
                parent for parent in valid if trace.get_current_span(parent).get_span_context().trace_id == trace_id
            ]
            if len(matches) == 1:
                return matches[0]
        return context.Context()

    def observe_update(self, session, update):
        if active := self._turns.get(session):
            try:
                active.observe(update)
            except Exception as exc:
                logger.warning("OpenCode tool telemetry failed: error=%s", type(exc).__name__)

    def has_active_turn(self) -> bool:
        return bool(self._turns)
