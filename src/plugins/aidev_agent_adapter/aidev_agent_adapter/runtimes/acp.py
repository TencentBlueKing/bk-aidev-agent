"""每个 Adapter 独占一个运行时实例；ACP 握手、派发和会话状态由 Adapter 管理。"""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from contextlib import AbstractAsyncContextManager, AbstractContextManager, contextmanager, nullcontext
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

from opentelemetry import trace

from ..protocols.models import Settings
from ..telemetry.startup import startup_span

if TYPE_CHECKING:
    from opentelemetry.trace import SpanContext

    from ..services.config_sync import Snapshot

StartACP = Callable[[dict[str, str]], AbstractAsyncContextManager]


class EngineExecutionError(Exception):
    """引擎明确报告本轮失败，连接和会话仍可复用。"""


@dataclass
class PrewarmTrace:
    context: SpanContext | None = None


class ACPRuntime:
    phase_engine = ""

    @contextmanager
    def phase(self, name: str, prewarm: PrewarmTrace | None = None):
        if not self.phase_engine or (name == "connect" and self.phase_engine == "hermes"):
            yield None
            return
        with startup_span(
            trace.get_tracer(__name__), f"{self.phase_engine}.acp.{name}", include_runtime_identity=False
        ) as span:
            if name == "new_session":
                span.set_attribute(f"aidev.{self.phase_engine}.prewarm.enabled", prewarm is not None)
                if prewarm is not None:
                    prewarm.context = span.get_span_context()
            try:
                yield span
            except asyncio.CancelledError:
                span.set_status(trace.StatusCode.ERROR, "cancelled")
                raise
            finally:
                # A producer may start only after we yield to it. Relay records
                # omit OTEL links, so also carry the two opaque span identifiers.
                if name == "prewarm.wait" and prewarm is not None:
                    source = prewarm.context
                    if source is not None and source.is_valid:
                        span.add_link(source)
                        span.set_attribute(
                            f"aidev.{self.phase_engine}.prewarm.trace_id", trace.format_trace_id(source.trace_id)
                        )
                        span.set_attribute(
                            f"aidev.{self.phase_engine}.prewarm.span_id", trace.format_span_id(source.span_id)
                        )

    def prompt_dispatched(self, session: str) -> None:
        pass

    def connect(self, settings: Settings, snapshot: Snapshot, cwd: Path, env: dict[str, str], start_acp: StartACP):
        return start_acp(env)

    async def after_session_load(
        self, connection, session_id: str, response, settings: Settings, snapshot: Snapshot
    ) -> None:
        """恢复持久会话后、派发首轮前，按引擎需要对齐会话级配置。"""

    def turn(self, session: str) -> AbstractContextManager:
        return nullcontext()

    def observe_update(self, session: str, update) -> None:
        pass

    def prompt_metadata(self) -> dict[str, str]:
        return {}

    def has_active_turn(self) -> bool:
        return False

    def unrecovered_discovery_failure(self):
        return None

    def mark_discovery_ready(self) -> None:
        pass
