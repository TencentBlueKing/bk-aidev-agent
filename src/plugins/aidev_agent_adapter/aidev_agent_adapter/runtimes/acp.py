"""每个 Adapter 独占一个运行时实例；ACP 握手、派发和会话状态由 Adapter 管理。"""

from __future__ import annotations

from collections.abc import Callable
from contextlib import AbstractAsyncContextManager, AbstractContextManager, nullcontext
from pathlib import Path
from typing import TYPE_CHECKING

from ..protocols.models import Settings

if TYPE_CHECKING:
    from ..services.config_sync import Snapshot

StartACP = Callable[[dict[str, str]], AbstractAsyncContextManager]


class ACPRuntime:
    def connect(self, settings: Settings, snapshot: Snapshot, cwd: Path, env: dict[str, str], start_acp: StartACP):
        return start_acp(env)

    def turn(self, session: str) -> AbstractContextManager:
        return nullcontext()

    def observe_update(self, session: str, update) -> None:
        pass

    def prompt_metadata(self) -> dict[str, str]:
        return {}
