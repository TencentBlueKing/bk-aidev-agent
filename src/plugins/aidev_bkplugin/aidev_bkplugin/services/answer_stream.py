"""Execution-scoped answer replay for opted-in standard Chat plugin invocations."""

import json
import logging
import time
from collections.abc import Callable, Iterator
from contextlib import suppress
from importlib.util import find_spec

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
END_EVENT = "__answer_stream_end__"
OUTPUT_KEY = "output"
PROTOCOL = "agui-sse-v1"


def answer_stream_capability() -> dict | None:
    from django.conf import settings

    if not getattr(settings, "ENABLE_PLUGIN_ANSWER_STREAM", False):
        return None
    from aidev_agent.services.messages_handler.config import MessageHandlerConfig
    from aidev_agent.services.messages_handler.producer import ProducerOnlyRunner

    if not MessageHandlerConfig.has_redis_config() or not hasattr(ProducerOnlyRunner, "observer"):
        return None
    try:
        installed = find_spec("bk_plugin_framework.kit.execution") and find_spec("bk_plugin_framework.kit.sse")
    except ModuleNotFoundError:
        installed = None
    if not installed:
        return None
    return {"protocol": PROTOCOL, "output_key": OUTPUT_KEY}


def replay_key(trace_id: str) -> str:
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


class AnswerStreamObserver:
    """Mirror allowlisted frames without consuming or retaining the session queue."""

    def __init__(self, trace_id: str):
        self.key = replay_key(trace_id)
        self.handler = None
        self.disabled = False
        self.failed = False

    def _write(self, frame: dict, *, flush: bool = False) -> None:
        if self.disabled:
            return
        try:
            if self.handler is None:
                self.handler = replay_handler()
                if self.handler is None or self.handler.has_replay_stream(self.key):
                    self.disabled = True
                    return
            self.handler.put(self.key, frame)
            if flush:
                self.handler.flush(self.key)
        except Exception:
            self.disabled = True
            logger.exception("Unable to publish plugin answer events")

    def on_chunk(self, chunk: object) -> None:
        frame = parse_frame(chunk)
        if frame is None:
            return
        event_type = frame.get("type")
        if event_type == "RUN_ERROR":
            self.failed = True
        elif isinstance(event_type, str) and event_type in EVENT_TYPES:
            self._write(frame)

    def on_complete(self, error: Exception | None) -> None:
        self._write({"type": END_EVENT, "reason": "error" if error or self.failed else "completed"}, flush=True)
        if self.handler is not None and not self.disabled:
            try:
                self.handler.arm_completed_replay_expiry(self.key)
            except Exception:
                logger.exception("Unable to shorten plugin answer replay retention")


def stream_answer(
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
    while clock() - started < 30 * 60:
        if not handler.has_replay_stream(key):
            if is_finished():
                yield encode("end", {"reason": "finished"})
                return
            if clock() - started >= 30:
                yield encode("end", {"reason": "not_ready"})
                return
            sleep(1)
        else:
            try:
                frames, offset = handler.get_messages_since(key, offset, timeout=2)
            except TimeoutError:
                if is_finished():
                    yield encode("end", {"reason": "finished"})
                    return
            else:
                for frame in frames:
                    event_type = frame.get("type") if isinstance(frame, dict) else None
                    if event_type == END_EVENT:
                        yield encode("end", {"reason": frame["reason"]})
                        return
                    if isinstance(event_type, str) and event_type in EVENT_TYPES:
                        yield encode("agui", frame)
        if clock() - last_ping >= 15:
            last_ping = clock()
            yield ": ping\n\n"
    yield encode("end", {"reason": "timeout"})


def reasoning_messages(contents: list[dict], turn_id: str) -> list[dict]:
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
