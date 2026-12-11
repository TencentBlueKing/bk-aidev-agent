# -*- coding: utf-8 -*-
"""标准 Chat 插件的实时输出预览和执行后思考回看。"""

from __future__ import annotations

import json
import logging
import os
import time
from collections.abc import Callable, Iterator
from contextlib import suppress
from datetime import timedelta
from importlib.util import find_spec
from queue import Empty, Full, Queue
from threading import Lock, Thread
from typing import TYPE_CHECKING

from aidev_agent.enums import AgentType
from django.db import DatabaseError, InterfaceError, OperationalError, connections
from django.utils import timezone

from aidev_bkplugin.models import OutputStreamEvent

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
END_EVENT = "__output_stream_end__"
OUTPUT_KEY = "output"
PROTOCOL = "agui-sse-v1"
FINISHED_DRAIN_SECONDS = 3
PREVIEW_QUEUE_SIZE = 256
PREVIEW_BATCH_SIZE = 32
PREVIEW_BATCH_WAIT_SECONDS = 0.1
PREVIEW_POLL_SECONDS = 1
EXECUTION_STATE_POLL_SECONDS = 2
PREVIEW_PAGE_SIZE = 100
PREVIEW_RETENTION = timedelta(hours=1)
PREVIEW_CLEANUP_BATCH_SIZE = 1000
PREVIEW_ERROR_MESSAGES = {
    "not_found": "未找到插件执行记录",
    "unsupported": "本次插件执行不支持回答预览",
    "execution_mismatch": "节点执行标识与记录不匹配",
    "not_ready": "插件执行结束后可读取历史思考",
}


def get_preview_execution_error(execution: Execution, node_execution_id: str | None) -> str | None:
    storage = execution.storage
    if not storage.get("output_stream_enabled") or storage.get("agent_type") != AgentType.CHAT.value:
        return "unsupported"
    if not node_execution_id or storage.get("node_execution_id") != node_execution_id:
        return "execution_mismatch"
    return None


class _PreviewPublisher:
    """Batch database writes off the agent worker thread with a bounded queue."""

    def __init__(self, max_pending: int = PREVIEW_QUEUE_SIZE):
        self.pending: Queue[tuple[OutputStreamObserver, dict]] = Queue(maxsize=max_pending)
        Thread(target=self._run, name="plugin-output-preview", daemon=True).start()

    def _run(self) -> None:
        next_cleanup = 0.0
        while True:
            try:
                first = self.pending.get(timeout=5)
            except Empty:
                connections.close_all()
            else:
                self._publish_batch(first)

            if time.monotonic() >= next_cleanup:
                next_cleanup = time.monotonic() + 60
                try:
                    if _delete_expired_events() == PREVIEW_CLEANUP_BATCH_SIZE:
                        next_cleanup = time.monotonic() + 5
                except DatabaseError:
                    connections.close_all()
                    logger.exception("Unable to delete expired plugin output events")

    def _publish_batch(self, first: tuple[OutputStreamObserver, dict]) -> None:
        batch = [first]
        deadline = time.monotonic() + PREVIEW_BATCH_WAIT_SECONDS
        with suppress(Empty):
            for _ in range(PREVIEW_BATCH_SIZE - 1):
                batch.append(self.pending.get(timeout=max(0, deadline - time.monotonic())))
        by_observer: dict[OutputStreamObserver, list[dict]] = {}
        for observer, frame in batch:
            by_observer.setdefault(observer, []).append(frame)
        try:
            for observer, frames in by_observer.items():
                observer._publish(frames)
        finally:
            for _ in batch:
                self.pending.task_done()


def _delete_expired_events() -> int:
    expired = OutputStreamEvent.objects.filter(expires_at__lte=timezone.now())
    ids = list(expired.order_by("expires_at", "pk").values_list("pk", flat=True)[:PREVIEW_CLEANUP_BATCH_SIZE])
    if not ids:
        return 0
    deleted, _ = expired.filter(pk__in=ids).delete()
    return deleted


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
    from aidev_agent.services.messages_handler.producer import ProducerOnlyRunner

    if not hasattr(ProducerOnlyRunner, "observer"):
        return None
    try:
        from bk_plugin_framework.kit import Plugin

        installed = find_spec("bk_plugin_framework.kit.execution") and find_spec("bk_plugin_framework.kit.sse")
    except ImportError:
        return None
    if not installed or not hasattr(Plugin, "stream_output"):
        return None
    return {"protocol": PROTOCOL, "output_key": OUTPUT_KEY}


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
        self.trace_id = trace_id
        self.sequence = 0
        self.expires_at = None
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
            logger.warning("Plugin output preview queue is full (trace_id=%s)", self.trace_id)
        except RuntimeError:
            self.disabled = True
            logger.exception("Unable to start plugin output preview publisher")

    def _publish(self, frames: list[dict]) -> None:
        if self.disabled:
            return
        try:
            now = timezone.now()
            if self.expires_at is None:
                # A redelivered task must not append to an earlier attempt's preview.
                # The unique first sequence also protects concurrent first batches.
                if OutputStreamEvent.objects.filter(trace_id=self.trace_id).exists():
                    self.disabled = True
                    return
                self.expires_at = now + PREVIEW_RETENTION
            elif now >= self.expires_at:
                self.disabled = True
                return
            OutputStreamEvent.objects.bulk_create(
                [
                    OutputStreamEvent(
                        trace_id=self.trace_id, sequence=sequence, payload=frame, expires_at=self.expires_at
                    )
                    for sequence, frame in enumerate(frames, start=self.sequence + 1)
                ]
            )
            self.sequence += len(frames)
        except Exception as error:
            self.disabled = True
            if isinstance(error, (InterfaceError, OperationalError)):
                connections.close_all()
            logger.exception("Unable to publish plugin output events (trace_id=%s)", self.trace_id)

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
    is_finished: Callable[[], bool],
    encode: Callable[[str, dict], str],
    clock: Callable[[], float] = time.monotonic,
    sleep: Callable[[float], None] = time.sleep,
) -> Iterator[str]:
    started = last_ping = next_state_check = clock()
    yield encode("ready", {"output_key": OUTPUT_KEY})
    sequence = 0
    expires_at = None
    finish_deadline = None
    while clock() - started < 30 * 60:
        now = timezone.now()
        if expires_at is not None and now >= expires_at:
            yield encode("end", {"reason": "timeout"})
            return
        events = OutputStreamEvent.objects.filter(trace_id=trace_id, sequence__gt=sequence, expires_at__gt=now)
        if expires_at is not None:
            events = events.filter(expires_at=expires_at)
        page = list(events.order_by("sequence").values_list("sequence", "payload", "expires_at")[:PREVIEW_PAGE_SIZE])
        for sequence, frame, expires_at in page:
            if frame["type"] == END_EVENT:
                yield encode("end", {"reason": frame["reason"]})
                return
            yield encode("agui", frame)
        if not page:
            now = clock()
            if finish_deadline is None and now >= next_state_check:
                next_state_check = now + EXECUTION_STATE_POLL_SECONDS
                if is_finished():
                    finish_deadline = now + FINISHED_DRAIN_SECONDS
            if finish_deadline is not None and now >= finish_deadline:
                yield encode("end", {"reason": "finished"})
                return
            if sequence == 0 and finish_deadline is None and now - started >= 30:
                yield encode("end", {"reason": "not_ready"})
                return
            sleep(PREVIEW_POLL_SECONDS)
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
