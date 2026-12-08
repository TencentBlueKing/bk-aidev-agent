# -*- coding: utf-8 -*-
"""标准 Chat 插件的实时输出预览和执行后思考回看。"""

from __future__ import annotations

import json
import logging
import os
import time
from collections.abc import Callable, Iterator
from contextlib import suppress
from importlib.util import find_spec
from queue import Empty, Full, Queue
from threading import Lock, Thread
from typing import TYPE_CHECKING

from aidev_agent.enums import AgentType

if TYPE_CHECKING:
    from bk_plugin_framework.kit.execution import Execution

logger = logging.getLogger(__name__)

EVENT_TYPES = frozenset(
    {
        "TEXT_MESSAGE_START",
        "TEXT_MESSAGE_CONTENT",
        "TEXT_MESSAGE_CHUNK",
        "TEXT_MESSAGE_END",
        "THINKING_START",
        "THINKING_TEXT_MESSAGE_START",
        "THINKING_TEXT_MESSAGE_CONTENT",
        "THINKING_TEXT_MESSAGE_END",
        "THINKING_END",
    }
)
# Keep the end marker readable by workers running either version.
END_EVENT = "__answer_stream_end__"
OUTPUT_KEY = "output"
PROTOCOL = "agui-sse-v1"
FINISHED_DRAIN_SECONDS = 3
PREVIEW_QUEUE_SIZE = 256
PREVIEW_BATCH_SIZE = 32
PREVIEW_ERROR_MESSAGES = {
    "not_found": "未找到插件执行记录",
    "unsupported": "本次插件执行不支持回答预览",
    "execution_mismatch": "节点执行标识与记录不匹配",
    "not_ready": "插件执行结束后可读取历史思考",
}


def is_output_stream_enabled(storage: dict) -> bool:
    return bool(storage.get("output_stream_enabled", storage.get("answer_stream", False)))


def get_preview_execution_error(execution: Execution, node_execution_id: str | None) -> str | None:
    storage = execution.storage
    if not is_output_stream_enabled(storage) or storage.get("agent_type") != AgentType.CHAT.value:
        return "unsupported"
    if not node_execution_id or storage.get("node_execution_id") != node_execution_id:
        return "execution_mismatch"
    return None


class _PreviewPublisher:
    """Move Redis I/O off the agent worker thread with a bounded pending queue."""

    def __init__(self, max_pending: int = PREVIEW_QUEUE_SIZE):
        self.pending: Queue[tuple[OutputStreamObserver, dict]] = Queue(maxsize=max_pending)
        Thread(target=self._run, name="plugin-output-preview", daemon=True).start()

    def _run(self) -> None:
        while True:
            batch = [self.pending.get()]
            with suppress(Empty):
                for _ in range(PREVIEW_BATCH_SIZE - 1):
                    batch.append(self.pending.get_nowait())
            by_observer: dict[OutputStreamObserver, list[dict]] = {}
            for observer, frame in batch:
                by_observer.setdefault(observer, []).append(frame)
            try:
                for observer, frames in by_observer.items():
                    observer._publish(frames)
            finally:
                for _ in batch:
                    self.pending.task_done()


_publisher = None
_publisher_lock = Lock()


def _reset_publisher() -> None:
    global _publisher, _publisher_lock
    _publisher = None
    _publisher_lock = Lock()


if hasattr(os, "register_at_fork"):
    os.register_at_fork(after_in_child=_reset_publisher)


def _get_publisher() -> _PreviewPublisher:
    global _publisher
    with _publisher_lock:
        if _publisher is None:
            _publisher = _PreviewPublisher()
        return _publisher


def output_stream_capability() -> dict | None:
    from django.conf import settings

    if not getattr(
        settings, "ENABLE_PLUGIN_EXECUTION_PREVIEW", getattr(settings, "ENABLE_PLUGIN_ANSWER_STREAM", False)
    ):
        return None
    from aidev_agent.services.messages_handler.config import MessageHandlerConfig
    from aidev_agent.services.messages_handler.producer import ProducerOnlyRunner
    from aidev_agent.services.messages_handler.redis import RedisMessageHandler

    if not (
        MessageHandlerConfig.has_redis_config()
        and hasattr(ProducerOnlyRunner, "observer")
        and hasattr(RedisMessageHandler, "append_replay_batch")
    ):
        return None
    try:
        from bk_plugin_framework.kit import Plugin

        installed = find_spec("bk_plugin_framework.kit.execution") and find_spec("bk_plugin_framework.kit.sse")
    except ImportError:
        return None
    if not installed or not hasattr(Plugin, "stream_output"):
        return None
    return {"protocol": PROTOCOL, "output_key": OUTPUT_KEY}


def replay_key(trace_id: str) -> str:
    # Existing streams remain readable during rolling upgrades.
    return f"bkplugin-answer-{trace_id}"


def replay_handler():
    from aidev_agent.services.messages_handler.config import MessageHandlerConfig
    from aidev_agent.services.messages_handler.redis import RedisMessageHandler

    # Preview requires an incremental cursor. Keep the regular chat backend independent.
    return RedisMessageHandler() if MessageHandlerConfig.has_redis_config() else None


def parse_frame(chunk: object) -> dict | None:
    if not isinstance(chunk, str) or not chunk.startswith("data: "):
        return None
    try:
        frame = json.loads(chunk[6:])
    except ValueError:
        return None
    return frame if isinstance(frame, dict) else None


class OutputStreamObserver:
    """Mirror allowlisted frames without consuming or retaining the session queue."""

    def __init__(self, trace_id: str):
        self.key = replay_key(trace_id)
        self.handler = None
        self.publisher: _PreviewPublisher | None = None
        self.disabled = False
        self.failed = False

    def _enqueue(self, frame: dict) -> None:
        if self.disabled:
            return
        try:
            if self.publisher is None:
                self.publisher = _get_publisher()
            self.publisher.pending.put_nowait((self, frame))
        except Full:
            self.disabled = True
            logger.warning("Plugin output preview queue is full (key=%s)", self.key)
        except RuntimeError:
            self.disabled = True
            logger.exception("Unable to start plugin output preview publisher")

    def _publish(self, frames: list[dict]) -> None:
        if self.disabled:
            return
        try:
            if self.handler is None:
                self.handler = replay_handler()
                if self.handler is None or self.handler.has_replay_stream(self.key):
                    self.disabled = True
                    return
            self.handler.append_replay_batch(self.key, frames, completed=frames[-1]["type"] == END_EVENT)
        except Exception:
            self.disabled = True
            logger.exception("Unable to publish plugin output events")

    def on_chunk(self, chunk: object) -> None:
        frame = parse_frame(chunk)
        if frame is None:
            return
        event_type = frame.get("type")
        if event_type == "RUN_ERROR":
            self.failed = True
        elif isinstance(event_type, str) and event_type in EVENT_TYPES:
            self._enqueue(frame)

    def on_complete(self, error: Exception | None) -> None:
        self._enqueue({"type": END_EVENT, "reason": "error" if error or self.failed else "completed"})


def iter_output_stream(
    trace_id: str,
    handler,
    is_finished: Callable[[], bool],
    encode: Callable[[str, dict], str],
    clock: Callable[[], float] = time.monotonic,
    sleep: Callable[[float], None] = time.sleep,
) -> Iterator[str]:
    key = replay_key(trace_id)
    started = last_ping = clock()
    yield encode("ready", {"output_key": OUTPUT_KEY})
    offset = 0
    finish_deadline = None
    while clock() - started < 30 * 60:
        frames = []
        has_stream = handler.has_replay_stream(key)
        if has_stream:
            with suppress(TimeoutError):
                frames, offset = handler.get_messages_since(key, offset, timeout=2)
        for frame in frames:
            event_type = frame.get("type") if isinstance(frame, dict) else None
            if event_type == END_EVENT:
                yield encode("end", {"reason": frame["reason"]})
                return
            if isinstance(event_type, str) and event_type in EVENT_TYPES:
                yield encode("agui", frame)
        if not frames:
            if is_finished():
                if finish_deadline is None:
                    finish_deadline = clock() + FINISHED_DRAIN_SECONDS
                elif clock() >= finish_deadline:
                    yield encode("end", {"reason": "finished"})
                    return
            elif not has_stream and clock() - started >= 30:
                yield encode("end", {"reason": "not_ready"})
                return
            if not has_stream:
                sleep(1)
        if clock() - last_ping >= 15:
            last_ping = clock()
            yield ": ping\n\n"
    yield encode("end", {"reason": "timeout"})


def get_turn_reasoning_messages(contents: list[dict], turn_id: str) -> list[dict]:
    if not turn_id:
        return []
    messages = []
    for item in contents:
        if item.get("role") != "reasoning" or (item.get("property") or {}).get("turn_id") != turn_id:
            continue
        content = item.get("content")
        if isinstance(content, str):
            with suppress(ValueError):
                content = json.loads(content)
        if isinstance(content, str):
            content = [content]
        if not isinstance(content, list) or not any(isinstance(text, str) and text for text in content):
            continue
        messages.append(
            {
                "id": item.get("id"),
                "role": "reasoning",
                "content": [text for text in content if isinstance(text, str) and text],
                "duration": item.get("duration") or 0,
                "status": "complete",
            }
        )
    return messages
