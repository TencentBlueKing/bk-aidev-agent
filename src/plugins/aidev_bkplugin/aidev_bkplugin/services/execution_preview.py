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
from aidev_agent.utils.local import request_local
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
COALESCABLE_EVENT_TYPES = frozenset({"TEXT_MESSAGE_CONTENT", "THINKING_TEXT_MESSAGE_CONTENT"})
START_EVENT = "__output_stream_start__"
END_EVENT = "__output_stream_end__"
OUTPUT_KEY = "output"
PROTOCOL = "agui-sse-v1"
FINISHED_DRAIN_SECONDS = 3
PREVIEW_QUEUE_SIZE = 1024
PREVIEW_BATCH_SIZE = 32
PREVIEW_BATCH_WAIT_SECONDS = 0.1
PREVIEW_POLL_SECONDS = 1
EXECUTION_STATE_POLL_SECONDS = 2
PREVIEW_PAGE_SIZE = 100
PREVIEW_DB_ERROR_RETRIES = 3
PREVIEW_RETENTION = timedelta(hours=1)
PREVIEW_CLEANUP_BATCH_SIZE = 1000
PREVIEW_ERROR_MESSAGES = {
    "not_found": "未找到插件执行记录",
    "unsupported": "本次插件执行不支持回答预览",
    "execution_mismatch": "节点执行标识与记录不匹配",
    "not_ready": "插件执行结束后可读取历史思考",
}


def preview_tenant(request) -> dict[str, str]:
    from aidev_bkplugin.views.base import resolve_tenant_id

    tenant = resolve_tenant_id(request)
    if tenant:
        return {"id": tenant, "source": "identity"}
    # Some app-only gateways forward the tenant only in the header. Keep
    # this scope distinct so it cannot replace an authenticated tenant.
    if getattr(getattr(request, "app", None), "verified", False):
        header = request.META.get("HTTP_X_BK_TENANT_ID", "")
        if header:
            return {"id": header, "source": "header"}
    return {}


def current_preview_tenant() -> dict[str, str]:
    return preview_tenant(getattr(request_local, "request", None))


def get_preview_execution_error(execution: Execution, request) -> str | None:
    storage = execution.storage
    if not storage.get("output_stream_enabled") or storage.get("agent_type") != AgentType.CHAT.value:
        return "unsupported"
    if storage.get("preview_tenant", {}) != preview_tenant(request):
        return "not_found"
    node_execution_id = request.GET.get("node_execution_id")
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


def _display_frame(frame: dict) -> dict:
    """Keep only scalar AG-UI display fields, including when replaying older rows."""
    event_type = frame["type"]
    result = {"type": event_type}
    if isinstance(frame.get("messageId"), str):
        result["messageId"] = frame["messageId"]
    if event_type in {"TEXT_MESSAGE_START", "TEXT_MESSAGE_CHUNK"} and isinstance(frame.get("role"), str):
        result["role"] = frame["role"]
    if (event_type in COALESCABLE_EVENT_TYPES or event_type == "TEXT_MESSAGE_CHUNK") and isinstance(
        frame.get("delta"), str
    ):
        result["delta"] = frame["delta"]
    return result


def parse_after_sequence(value: object) -> int:
    if value is None:
        return 0
    try:
        sequence = int(str(value).strip())
    except (TypeError, ValueError):
        return 0
    return sequence if 0 < sequence <= 2**32 - 1 else 0


def _can_coalesce_delta(previous: dict, current: dict) -> bool:
    event_type = current.get("type")
    if event_type not in COALESCABLE_EVENT_TYPES or previous.get("type") != event_type:
        return False
    if not isinstance(previous.get("delta"), str) or not isinstance(current.get("delta"), str):
        return False
    if previous.get("messageId") != current.get("messageId"):
        return False
    prev_meta = {k: v for k, v in previous.items() if k != "delta"}
    curr_meta = {k: v for k, v in current.items() if k != "delta"}
    return prev_meta == curr_meta


def _coalesce_frames(frames: list[dict]) -> list[dict]:
    if not frames:
        return []
    has_non_start = any(frame.get("type") != START_EVENT for frame in frames)
    merged: list[dict] = []
    for frame in frames:
        if has_non_start and frame.get("type") == START_EVENT:
            continue
        if merged and _can_coalesce_delta(merged[-1], frame):
            merged[-1] = {**merged[-1], "delta": merged[-1]["delta"] + frame["delta"]}
        else:
            merged.append(frame)
    return merged


def _close_idle_connections() -> None:
    for conn in connections.all(initialized_only=True):
        if not conn.in_atomic_block:
            conn.close_if_unusable_or_obsolete()


def _encode_event(encode: Callable[[str, dict], str], event: str, data: dict, event_id: int | None = None):
    encoded = encode(event, data)
    if event_id is not None and isinstance(encoded, str):
        return f"id: {event_id}\n{encoded}"
    return encoded


class OutputStreamObserver:
    """Mirror allowlisted frames without consuming or retaining the session queue."""

    def __init__(self, trace_id: str):
        self.trace_id = trace_id
        self.sequence = 0
        self.expires_at = None
        self.publisher: _PreviewPublisher | None = None
        self.disabled = False
        self.failed = False
        self._started = False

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
        frames = _coalesce_frames(frames)
        if not frames:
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
            self._started = True
            self._enqueue(_display_frame(frame))
        elif isinstance(event_type, str) and not self._started:
            # Record a lightweight start marker so long tool-call phases before the first
            # thinking/text chunk do not trigger the 30s not_ready timeout on readers.
            self._started = True
            self._enqueue({"type": START_EVENT})

    def on_complete(self, error: Exception | None) -> None:
        self._enqueue({"type": END_EVENT, "reason": "error" if error or self.failed else "completed"})


def iter_output_stream(
    trace_id: str,
    is_finished: Callable[[], bool],
    encode: Callable[[str, dict], str],
    clock: Callable[[], float] = time.monotonic,
    sleep: Callable[[float], None] = time.sleep,
    after_sequence: int = 0,
) -> Iterator[str]:
    started = last_ping = next_state_check = clock()
    sequence = max(0, after_sequence)
    expires_at = None
    resumed = False
    finish_deadline = None

    def read_with_retry(read):
        # Cursor, event page and execution status each have their own budget.
        for attempt in range(PREVIEW_DB_ERROR_RETRIES + 1):
            try:
                # A stream is one request. Checking max age on every poll would
                # reconnect for every query when CONN_MAX_AGE is zero.
                return read()
            except (OperationalError, InterfaceError):
                connections.close_all()
                if attempt == PREVIEW_DB_ERROR_RETRIES:
                    raise
                logger.warning("Retrying plugin preview read (trace_id=%s, retry=%s)", trace_id, attempt + 1)
                sleep(PREVIEW_POLL_SECONDS)

    def read_page():
        events = OutputStreamEvent.objects.filter(
            trace_id=trace_id, sequence__gt=sequence, expires_at__gt=timezone.now()
        )
        if expires_at is not None:
            events = events.filter(expires_at=expires_at)
        return list(events.order_by("sequence").values_list("sequence", "payload", "expires_at")[:PREVIEW_PAGE_SIZE])

    try:
        if sequence > 0:
            cursor_expires_at = read_with_retry(
                lambda: OutputStreamEvent.objects.filter(
                    trace_id=trace_id, sequence=sequence, expires_at__gt=timezone.now()
                )
                .values_list("expires_at", flat=True)
                .first()
            )
            if cursor_expires_at is not None:
                expires_at = cursor_expires_at
                resumed = True
            else:
                sequence = 0

        ready_payload: dict[str, object] = {"output_key": OUTPUT_KEY}
        if resumed:
            ready_payload["resumed"] = True
        yield encode("ready", ready_payload)

        while clock() - started < 30 * 60:
            now = timezone.now()
            if expires_at is not None and now >= expires_at:
                yield encode("end", {"reason": "timeout"})
                return
            page = read_with_retry(read_page)
            for sequence, frame, expires_at in page:
                frame_type = frame.get("type")
                if frame_type == START_EVENT:
                    continue
                if frame_type == END_EVENT:
                    yield encode("end", {"reason": frame["reason"]})
                    return
                if frame_type in EVENT_TYPES:
                    yield _encode_event(encode, "agui", _display_frame(frame), event_id=sequence)

            if not page:
                now_mono = clock()
                if finish_deadline is None and now_mono >= next_state_check:
                    next_state_check = now_mono + EXECUTION_STATE_POLL_SECONDS
                    if read_with_retry(is_finished):
                        finish_deadline = clock() + FINISHED_DRAIN_SECONDS
                if finish_deadline is not None and now_mono >= finish_deadline:
                    yield encode("end", {"reason": "finished"})
                    return
                if sequence == 0 and finish_deadline is None and now_mono - started >= 30:
                    yield encode("end", {"reason": "not_ready"})
                    return
                sleep(PREVIEW_POLL_SECONDS)
            if clock() - last_ping >= 15:
                last_ping = clock()
                yield ": ping\n\n"
        yield encode("end", {"reason": "timeout"})
    finally:
        _close_idle_connections()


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
