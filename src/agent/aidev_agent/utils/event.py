# -*- coding: utf-8 -*-
"""
AG-UI 事件工具模块
提供统一的事件发送方法和常量定义
"""

import contextlib
import time
from collections.abc import Mapping
from typing import Any, Callable, Literal

from ag_ui.core import BaseEvent, EventType, RunErrorEvent, RunFinishedEvent, RunStartedEvent
from ag_ui.encoder import EventEncoder

from aidev_agent.core.ag_ui.types import RunFinishedSuccessOutcome, serialize_run_finished_outcome
from aidev_agent.utils.tracing import extract_trace_id, get_current_trace_id

_RUN_LIFECYCLE_EVENTS = (RunStartedEvent, RunErrorEvent, RunFinishedEvent)


# Run ID 常量定义
RunIdType = Literal["cancelled", "stopped"]


class RunId:
    """Run ID 常量定义

    在不同场景下使用标准化的 run_id 标识符，
    便于前端识别和统一处理。

    Attributes:
        CANCELLED: 用户主动取消场景
        STOPPED: 会话停止/超时场景
        CANCELLED_MESSAGE: 用户取消提示文本
    """

    CANCELLED: RunIdType = "cancelled"
    STOPPED: RunIdType = "stopped"
    CANCELLED_MESSAGE: str = "用户已取消"


def wall_clock_ms() -> int:
    """当前墙钟，毫秒。"""
    return int(time.time() * 1000)


def stamp_round_end_event(event: RunFinishedEvent | RunErrorEvent) -> None:
    """为本轮对话收尾事件写入墙钟毫秒。

    续流回放（resume_replay=True）不打戳。终态 checkpoint 重放不要调用本函数。
    """
    if getattr(event, "resume_replay", False):
        return
    if event.timestamp is None:
        event.timestamp = wall_clock_ms()


def resolve_run_trace_id(
    *,
    trace_id: str | None = None,
    event_handler: Any = None,
    trace_context: Mapping[str, str] | None = None,
    allow_current_span: bool = True,
) -> str:
    """按统一优先级解析本轮执行的权威链路 ID。

    解析顺序：显式 trace_id → event_handler.trace_id → W3C trace_context → 当前 OTel Span。
    消费侧（如 attach 重连）应传入 allow_current_span=False，避免误采纳 Web 读流 HTTP Span。
    """
    if isinstance(trace_id, str) and trace_id.strip():
        return trace_id.strip()

    handler_trace_id = getattr(event_handler, "trace_id", None)
    if isinstance(handler_trace_id, str) and handler_trace_id.strip():
        return handler_trace_id.strip()

    carrier_trace_id = extract_trace_id(trace_context)
    if carrier_trace_id:
        return carrier_trace_id

    if allow_current_span:
        current_trace_id = get_current_trace_id()
        if isinstance(current_trace_id, str) and current_trace_id.strip():
            return current_trace_id.strip()

    return ""


def stamp_run_trace_id(
    event: BaseEvent,
    *,
    trace_id: str | None = None,
    event_handler: Any = None,
    trace_context: Mapping[str, str] | None = None,
    allow_current_span: bool = True,
) -> str:
    """为 AG-UI 轮次生命周期事件（RUN_STARTED / RUN_ERROR / RUN_FINISHED）注入 traceId。

    不变量：
    - 仅作用于三类标准生命周期事件，其他事件静默忽略；
    - 续流回放（resume_replay=True）不打戳；
    - 已有非空 traceId 时保持幂等不覆写。
    """
    if not isinstance(event, _RUN_LIFECYCLE_EVENTS):
        return ""
    if getattr(event, "resume_replay", False):
        return ""

    existing = getattr(event, "traceId", None)
    if isinstance(existing, str) and existing.strip():
        return existing.strip()

    resolved = resolve_run_trace_id(
        trace_id=trace_id,
        event_handler=event_handler,
        trace_context=trace_context,
        allow_current_span=allow_current_span,
    )
    if resolved:
        event.traceId = resolved
    return resolved


def emit_run_finished_event(
    thread_id: str,
    run_id: str,
    event_handler: Callable[[RunFinishedEvent], None] | None = None,
    *,
    trace_id: str | None = None,
    trace_context: Mapping[str, str] | None = None,
) -> str:
    """
    发送 RUN_FINISHED 事件
    统一的 RUN_FINISHED 事件发送方法，确保前端收到标准的结束事件。

    Args:
        thread_id: 会话线程 ID
        run_id: 运行标识，可使用 RunId.CANCELLED 或 RunId.STOPPED 等常量
        event_handler: 可选的事件处理器回调，用于分发事件
        trace_id: 可选的显式链路 ID
        trace_context: 可选的 W3C 链路上下文载体

    Returns:
        SSE 编码的事件字符串

    Example:
        ```python
        # 取消场景
        yield emit_run_finished_event(thread_id="session-xxx", run_id=RunId.CANCELLED)

        # 停止场景
        yield emit_run_finished_event(thread_id="session-xxx", run_id=RunId.STOPPED)

        # 正常完成
        yield emit_run_finished_event(thread_id="session-xxx", run_id="run-123")

        # 带事件处理器
        yield emit_run_finished_event(
            thread_id="session-xxx",
            run_id=RunId.CANCELLED,
            event_handler=self._dispatch_event
        )
        ```
    """
    encoder = EventEncoder()
    finished_event = RunFinishedEvent(
        type=EventType.RUN_FINISHED,
        thread_id=thread_id,
        run_id=run_id,
        outcome=serialize_run_finished_outcome(RunFinishedSuccessOutcome()),
    )
    stamp_round_end_event(finished_event)
    # 仅消费显式传入的 producer 链路来源，避免消费侧（attach/stopped）误采纳当前 Web HTTP Span
    stamp_run_trace_id(
        finished_event,
        trace_id=trace_id,
        event_handler=event_handler,
        trace_context=trace_context,
        allow_current_span=False,
    )

    # 如果提供了事件处理器，调用它分发事件；处理器异常不应影响流式响应
    if event_handler:
        with contextlib.suppress(Exception):
            event_handler(finished_event)

    return encoder.encode(finished_event)
