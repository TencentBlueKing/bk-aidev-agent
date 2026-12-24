# -*- coding: utf-8 -*-
"""薄壳对话 AG-UI 事件落库与 SSE 编码辅助模块。"""

from __future__ import annotations

import json
import logging
import uuid
from collections.abc import Generator, Iterator
from contextlib import suppress
from contextvars import copy_context
from typing import Any

from ag_ui.core import Event, RunErrorEvent
from aidev_agent.core.ag_ui.events import ExtendToolCallResultEvent
from aidev_agent.core.ag_ui.utils import TOOL_CALLING_PLACEHOLDER
from pydantic import TypeAdapter, ValidationError

from bk_plugin.services.channel_gateway import ChannelGatewayError, iter_in_context

logger = logging.getLogger(__name__)
_EVENT_DECODER = TypeAdapter(Event)
_MAX_PENDING_TOOLS = 256
_MAX_TOOL_ARGS_CHARS = 256 * 1024
_MAX_FALLBACK_REPLY_CHARS = 2 * 1024 * 1024


def _writer_headers(writer: Any) -> dict[str, str]:
    username = getattr(writer, "username", "")
    return {"X-BKAIDEV-USER": username} if username else {}


def flush_streaming_messages(writer: Any, *, exclude_id: str | None = None) -> None:
    """将尚未落库的流式文本按序写入，确保工具调用前后的文本顺序与实时流一致。"""
    streaming = getattr(writer, "_streaming_messages", None)
    written = getattr(writer, "_written_message_ids", None)
    if not isinstance(streaming, dict) or not isinstance(written, set):
        return
    for message_id in list(streaming.keys()):
        if message_id == exclude_id or message_id in written:
            continue
        data = streaming.pop(message_id, {})
        content = data.get("content", "")
        if content:
            writer._write_assistant_message(message_id=message_id, content=content, tool_calls=[])
            written.add(message_id)


def finalize_tool_call(writer: Any, pending_tools: dict[str, dict[str, Any]], tool_call_id: str) -> None:
    entry = pending_tools.pop(tool_call_id, None)
    if entry is None:
        return
    raw_args = "".join(entry["args"]).strip()
    tool_call = {
        "id": entry["id"],
        "type": "function",
        "function": {
            "name": entry["name"],
            "arguments": raw_args or "{}",
        },
    }
    msg_id = entry["parent_message_id"]
    written = getattr(writer, "_written_message_ids", None)
    streaming = getattr(writer, "_streaming_messages", None)
    existing_props = getattr(writer, "_assistant_builtin_properties", None)
    content_ids = getattr(writer, "_content_ids_by_message_id", None)
    if (
        isinstance(written, set)
        and msg_id in written
        and isinstance(existing_props, dict)
        and msg_id in existing_props
        and isinstance(content_ids, dict)
        and content_ids.get(msg_id) is not None
    ):
        updated_prop = dict(existing_props[msg_id])
        updated_calls = list(updated_prop.get("tool_calls") or [])
        updated_calls.append(tool_call)
        updated_prop["tool_calls"] = updated_calls
        existing_props[msg_id] = updated_prop
        writer._do_update_content(
            content_ids[msg_id],
            {"property": {"builtin_property": updated_prop}},
            _writer_headers(writer),
        )
        return
    text = ""
    if isinstance(streaming, dict) and msg_id in streaming:
        text = streaming.pop(msg_id, {}).get("content", "")
    writer._write_assistant_message(
        message_id=msg_id,
        content=text or TOOL_CALLING_PLACEHOLDER,
        tool_calls=[tool_call],
    )
    if isinstance(written, set):
        written.add(msg_id)


def decode_agui_event(raw: dict[str, Any]) -> Any:
    event_type = raw.get("type")
    if event_type == "TOOL_CALL_RESULT":
        normalized = dict(raw)
        tool_call_id = normalized.get("toolCallId") or normalized.get("tool_call_id") or ""
        if not normalized.get("messageId") and not normalized.get("message_id"):
            normalized["messageId"] = tool_call_id or f"tool_{uuid.uuid4().hex[:12]}"
        return ExtendToolCallResultEvent.model_validate(normalized)
    if event_type == "RUN_ERROR":
        return RunErrorEvent(
            message=str(raw.get("message") or "").strip() or "执行失败",
            code=raw.get("code"),
        )
    return _EVENT_DECODER.validate_python(raw)


def persist_agui_event(writer: Any, raw: dict[str, Any], pending_tools: dict[str, dict[str, Any]]) -> None:
    if writer is None or not isinstance(raw, dict):
        return
    event_type = raw.get("type")
    if event_type == "RAW" and isinstance(raw.get("event"), dict) and raw["event"].get("type") == "heartbeat":
        return
    if event_type == "CUSTOM" and raw.get("name") == "run.initialization":
        return
    if event_type == "TOOL_CALL_START":
        tool_call_id = str(raw.get("toolCallId") or raw.get("tool_call_id") or "").strip()
        if not tool_call_id or (tool_call_id not in pending_tools and len(pending_tools) >= _MAX_PENDING_TOOLS):
            return
        parent_id = str(
            raw.get("parentMessageId") or raw.get("parent_message_id") or f"tool_msg_{tool_call_id}"
        ).strip()
        flush_streaming_messages(writer, exclude_id=parent_id)
        pending_tools[tool_call_id] = {
            "id": tool_call_id,
            "name": str(raw.get("toolCallName") or raw.get("tool_call_name") or "tool").strip() or "tool",
            "parent_message_id": parent_id,
            "args": [],
            "args_len": 0,
        }
        return
    if event_type == "TOOL_CALL_ARGS":
        tool_call_id = str(raw.get("toolCallId") or raw.get("tool_call_id") or "").strip()
        entry = pending_tools.get(tool_call_id)
        if entry is not None:
            delta = str(raw.get("delta") or "")
            remaining = _MAX_TOOL_ARGS_CHARS - entry.get("args_len", 0)
            if remaining > 0 and delta:
                clipped = delta[:remaining]
                entry["args"].append(clipped)
                entry["args_len"] = entry.get("args_len", 0) + len(clipped)
        return
    if event_type == "TOOL_CALL_END":
        tool_call_id = str(raw.get("toolCallId") or raw.get("tool_call_id") or "").strip()
        if tool_call_id:
            finalize_tool_call(writer, pending_tools, tool_call_id)
        return
    if event_type == "TOOL_CALL_RESULT":
        tool_call_id = str(raw.get("toolCallId") or raw.get("tool_call_id") or "").strip()
        if tool_call_id and tool_call_id in pending_tools:
            finalize_tool_call(writer, pending_tools, tool_call_id)
    try:
        event = decode_agui_event(raw)
    except ValidationError:
        logger.debug("Skipping AG-UI persistence for unvalidated event type=%s", event_type)
        return
    writer(event)


def persist_run_error(writer: Any, message: str, *, code: str | None = None) -> None:
    if writer is None:
        return
    try:
        writer(RunErrorEvent(message=message or "执行失败", code=code))
    except Exception:
        logger.warning("Failed to persist RUN_ERROR for craw session", exc_info=True)


def finish_writer(writer: Any) -> None:
    if writer is None:
        return
    try:
        writer.set_streaming_finished()
    except Exception:
        logger.warning("Failed to update craw session finished status", exc_info=True)


def encode_agui_sse(
    events: Iterator[dict[str, Any]],
    *,
    run_id: str = "",
    session_code: str = "",
    writer: Any = None,
    on_complete=None,
) -> Iterator[bytes]:
    # 在同步调用阶段立即捕获调用方上下文，确保流式消费与 finally 收口均继承原请求 Trace。
    captured_context = copy_context()
    return iter_in_context(
        _encode_agui_sse_events(
            events,
            run_id=run_id,
            session_code=session_code,
            writer=writer,
            on_complete=on_complete,
        ),
        captured_context,
    )


def _encode_agui_sse_events(
    events: Iterator[dict[str, Any]],
    *,
    run_id: str = "",
    session_code: str = "",
    writer: Any = None,
    on_complete=None,
) -> Generator[bytes, None, None]:
    chunks: list[str] = []
    chunks_len = 0
    collect_fallback_chunks = writer is None and on_complete is not None
    pending_tools: dict[str, dict[str, Any]] = {}
    saw_run_error = False
    saw_terminal = False
    try:
        for event in events:
            event_type = event.get("type")
            if (
                collect_fallback_chunks
                and event_type == "TEXT_MESSAGE_CONTENT"
                and isinstance(event.get("delta"), str)
                and chunks_len < _MAX_FALLBACK_REPLY_CHARS
            ):
                clipped = event["delta"][: _MAX_FALLBACK_REPLY_CHARS - chunks_len]
                chunks.append(clipped)
                chunks_len += len(clipped)
            elif event_type == "RUN_ERROR":
                saw_run_error = True
                saw_terminal = True
            elif event_type == "RUN_FINISHED":
                saw_terminal = True
            if writer is not None:
                try:
                    persist_agui_event(writer, event, pending_tools)
                except Exception:
                    logger.warning("Failed to persist AG-UI event type=%s for craw session", event_type, exc_info=True)
            yield f"data: {json.dumps(event, ensure_ascii=False)}\n\n".encode("utf-8")
        if not saw_terminal:
            error_message = "对话流意外中断，请重试"
            error_event = {
                "type": "RUN_ERROR",
                "threadId": session_code,
                "runId": run_id,
                "message": error_message,
            }
            persist_run_error(writer, error_message)
            yield f"data: {json.dumps(error_event, ensure_ascii=False)}\n\n".encode("utf-8")
            return
        if writer is None and on_complete and chunks and not saw_run_error:
            try:
                on_complete("".join(chunks))
            except Exception:
                logger.warning("Failed to persist assistant response for craw session", exc_info=True)
    except ChannelGatewayError as exc:
        error_event = {
            "type": "RUN_ERROR",
            "threadId": session_code,
            "runId": run_id,
            "message": str(exc),
        }
        persist_run_error(writer, str(exc))
        yield f"data: {json.dumps(error_event, ensure_ascii=False)}\n\n".encode("utf-8")
    except Exception:
        logger.exception("Unexpected error while streaming AG-UI events for craw session")
        error_message = "智能体响应异常，请重试"
        error_event = {
            "type": "RUN_ERROR",
            "threadId": session_code,
            "runId": run_id,
            "message": error_message,
        }
        persist_run_error(writer, error_message)
        yield f"data: {json.dumps(error_event, ensure_ascii=False)}\n\n".encode("utf-8")
    finally:
        close_events = getattr(events, "close", None)
        if callable(close_events):
            with suppress(Exception):
                close_events()
        finish_writer(writer)
