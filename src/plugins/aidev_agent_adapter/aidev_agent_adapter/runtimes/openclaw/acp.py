"""OpenClaw ACP 进程环境与单轮 Trace 传播及工具执行观测。"""

import logging
from contextlib import contextmanager, suppress

from opentelemetry import context, trace
from opentelemetry.trace.propagation.tracecontext import TraceContextTextMapPropagator

from .gateway_client import direct_gateway_enabled, open_gateway_connection
from ..acp import ACPRuntime
from ...packages.turn_model import SESSION_MODEL
from ...telemetry.hermes_tools import ToolExecutionSpans

logger = logging.getLogger(__name__)
_DEFAULT_GATEWAY_PORT = 18789


class OpenClawACP(ACPRuntime):
    phase_engine = "openclaw"

    def __init__(self):
        self._turns: dict[str, ToolExecutionSpans] = {}
        self._discovery_tracker = None

    def set_discovery_tracker(self, tracker) -> None:
        self._discovery_tracker = tracker

    def unrecovered_discovery_failure(self):
        return self._discovery_tracker.unrecovered_failure() if self._discovery_tracker is not None else None

    def mark_discovery_ready(self) -> None:
        if self._discovery_tracker is not None:
            self._discovery_tracker.mark_ready()

    def connect(self, settings, snapshot, cwd, env, start_acp):
        adapter = getattr(start_acp, "__self__", None)
        on_update = getattr(adapter, "session_update", None) if adapter is not None else None
        if callable(on_update) and direct_gateway_enabled(settings, env):
            gateway_cfg = settings.native_config.get("gateway") if isinstance(settings.native_config, dict) else None
            port = (
                int(gateway_cfg.get("port"))
                if isinstance(gateway_cfg, dict) and gateway_cfg.get("port")
                else _DEFAULT_GATEWAY_PORT
            )
            token = env.get("OPENCLAW_GATEWAY_TOKEN") or settings.engine_env.get("OPENCLAW_GATEWAY_TOKEN", "")
            return open_gateway_connection(port=port, token=token, on_update=on_update)
        env.update(OPENCLAW_HIDE_BANNER="1", OPENCLAW_SUPPRESS_NOTES="1")
        return start_acp(env)

    @contextmanager
    def turn(self, session):
        tools = ToolExecutionSpans(context.get_current(), engine="openclaw")
        self._turns[session] = tools
        try:
            yield
        finally:
            with suppress(Exception):
                tools.close()
            if self._turns.get(session) is tools:
                self._turns.pop(session)

    def observe_update(self, session, update):
        if tools := self._turns.get(session):
            try:
                tools.observe(update)
            except Exception as exc:
                logger.warning("OpenClaw tool telemetry failed: error=%s", type(exc).__name__)

    def trace_parent(self, session: str = "") -> context.Context | None:
        if session:
            tools = self._turns.get(session)
            return tools._parent if tools else None
        return next(iter(self._turns.values()))._parent if len(self._turns) == 1 else None

    def model_parent(self, trace_id: int) -> context.Context | None:
        """空闲时拒绝请求。多轮并发时只允许选中本地唯一匹配的上下文。"""
        parents = [tools._parent for tools in self._turns.values()]
        valid = [parent for parent in parents if trace.get_current_span(parent).get_span_context().is_valid]
        if not valid:
            return None
        if len(parents) == 1:
            return valid[0]
        matches = [parent for parent in valid if trace.get_current_span(parent).get_span_context().trace_id == trace_id]
        if len(matches) == 1:
            return matches[0]
        # 无法区分并发轮次时，不能错发给默认模型或其他会话的模型。
        if any(context.get_value(SESSION_MODEL, parent) for parent in parents):
            return None
        return context.Context()

    def prompt_metadata(self) -> dict[str, str]:
        carrier = {}
        TraceContextTextMapPropagator().inject(carrier)
        return carrier

    def has_active_turn(self) -> bool:
        return bool(self._turns)
