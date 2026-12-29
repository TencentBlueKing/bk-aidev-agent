"""每个 Adapter 独占一个运行时实例；ACP 握手、派发和会话状态由 Adapter 管理。"""

from __future__ import annotations

from collections.abc import Callable
from contextlib import AbstractAsyncContextManager, AbstractContextManager, nullcontext
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

from ..protocols.models import Settings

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
    isolate_replacement_prewarm = False

    def phase(self, name: str, prewarm: PrewarmTrace | None = None) -> AbstractContextManager:
        return nullcontext()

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
