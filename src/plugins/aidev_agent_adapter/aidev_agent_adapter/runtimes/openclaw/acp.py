"""OpenClaw ACP 进程环境与单轮 Trace 传播及工具执行观测。"""

import logging
from contextlib import contextmanager, suppress

from opentelemetry import context
from opentelemetry.trace.propagation.tracecontext import TraceContextTextMapPropagator

from .gateway_client import direct_gateway_enabled, open_gateway_connection
from ..acp import ACPRuntime
from ...telemetry.hermes_tools import ToolExecutionSpans

logger = logging.getLogger(__name__)
_DEFAULT_GATEWAY_PORT = 18789


class OpenClawACP(ACPRuntime):
    def __init__(self):
        self._turns: dict[str, ToolExecutionSpans] = {}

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
        if session and (tools := self._turns.get(session)):
            return tools._parent
        if self._turns:
            return next(reversed(self._turns.values()))._parent
        return None

    def prompt_metadata(self) -> dict[str, str]:
        carrier = {}
        TraceContextTextMapPropagator().inject(carrier)
        return carrier
