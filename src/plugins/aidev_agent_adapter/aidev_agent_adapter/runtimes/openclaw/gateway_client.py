"""直连 OpenClaw Gateway WebSocket RPC 的纯 Python ACP 兼容客户端。

替代外部 `openclaw acp` Node.js 桥接子进程，消除冷启动时的二次 Node.js 启动开销（3.8~5.1s）
与首轮桥接建连耗时，同时在 `chat.send` 顶层信封原生透传 `traceparent`。
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import sys
from collections.abc import Awaitable, Callable
from contextlib import asynccontextmanager, suppress
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from uuid import uuid4

from acp.schema import (
    AgentMessageChunk,
    AgentThoughtChunk,
    ContentToolCallContent,
    NewSessionResponse,
    PromptResponse,
    TextContentBlock,
    ToolCallProgress,
    ToolCallStart,
)
from websockets.asyncio.client import connect as ws_connect
from websockets.exceptions import ConnectionClosed

from ..acp import EngineExecutionError

logger = logging.getLogger(__name__)

GATEWAY_PROTOCOL_VERSION = 4
DEFAULT_CONNECT_TIMEOUT = 15.0
DEFAULT_REQUEST_TIMEOUT = 30.0
MAX_PROMPT_BYTES = 2 * 1024 * 1024

_TOOL_KIND_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("read", re.compile(r"read", re.IGNORECASE)),
    ("edit", re.compile(r"write|edit", re.IGNORECASE)),
    ("delete", re.compile(r"delete|remove", re.IGNORECASE)),
    ("move", re.compile(r"move|rename", re.IGNORECASE)),
    ("search", re.compile(r"search|find", re.IGNORECASE)),
    ("execute", re.compile(r"exec|run|bash|shell|terminal", re.IGNORECASE)),
    ("fetch", re.compile(r"fetch|http|web", re.IGNORECASE)),
)
_INLINE_CTRL_RE = re.compile(r"[\r\n\t]+")


class OpenClawAttachmentsUnsupportedError(RuntimeError):
    """当前 OpenClaw Gateway 不支持 chat.send 图片 attachments，调用方可回落到视觉模型图转文。"""


class _TransportHandle:
    """兼容 Adapter._reset_dead_connection 对子进程 returncode 的检查接口。"""

    def __init__(self) -> None:
        self.returncode: int | None = None


@dataclass
class _GatewaySession:
    session_id: str
    session_key: str
    cwd: str


@dataclass
class _PendingTurn:
    session_id: str
    session_key: str
    idempotency_key: str
    future: asyncio.Future[PromptResponse]
    stream_message: dict[str, Any] | None = None
    sent_thought: str = ""
    sent_text: str = ""
    sent_preambles: dict[str, str] = field(default_factory=dict)
    preamble_needs_separator: bool = False
    tool_calls: set[str] = field(default_factory=set)
    abort_sent: bool = False


def _format_tool_title(name: str | None, args: Any) -> str:
    base = name or "tool"
    if not isinstance(args, dict) or not args:
        return base
    parts: list[str] = []
    for key, value in args.items():
        rendered = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)
        if len(rendered) > 100:
            rendered = f"{rendered[:100]}..."
        parts.append(f"{key}: {rendered}")
    return _INLINE_CTRL_RE.sub(" ", f"{base}: {', '.join(parts)}")


def _infer_tool_kind(name: str | None) -> str:
    text = name or ""
    for kind, pattern in _TOOL_KIND_PATTERNS:
        if pattern.search(text):
            return kind
    return "other"


def _extract_tool_call_content(result: Any) -> list[ContentToolCallContent] | None:
    texts: list[str] = []
    if isinstance(result, str) and result.strip():
        texts.append(result)
    elif isinstance(result, dict):
        blocks = result.get("content")
        if isinstance(blocks, list):
            for block in blocks:
                if isinstance(block, dict) and block.get("type") == "text":
                    text = block.get("text")
                    if isinstance(text, str) and text.strip():
                        texts.append(text)
        if not texts:
            for key in ("text", "message", "error"):
                value = result.get(key)
                if isinstance(value, str) and value.strip():
                    texts.append(value)
                    break
    if not texts:
        return None
    return [ContentToolCallContent(type="content", content=TextContentBlock(type="text", text=item)) for item in texts]


def _extract_prompt_text(prompt_blocks: list[Any]) -> str:
    parts: list[str] = []
    for block in prompt_blocks:
        if isinstance(block, dict):
            if block.get("type") == "text" and isinstance(block.get("text"), str):
                parts.append(block["text"])
        elif getattr(block, "type", None) in (None, "text"):
            text = getattr(block, "text", None)
            if isinstance(text, str):
                parts.append(text)
    return "\n".join(parts)


def _extract_prompt_attachments(prompt_blocks: list[Any]) -> list[dict[str, str]]:
    attachments: list[dict[str, str]] = []
    for block in prompt_blocks:
        if isinstance(block, dict):
            if block.get("type") != "image":
                continue
            data = block.get("data")
            mime = block.get("mimeType") or block.get("mime_type") or "image/png"
        else:
            if getattr(block, "type", None) != "image":
                continue
            data = getattr(block, "data", None)
            mime = getattr(block, "mime_type", None) or getattr(block, "mimeType", None) or "image/png"
        if isinstance(data, str) and data and isinstance(mime, str) and mime:
            attachments.append({"type": "image", "mimeType": mime, "content": data})
    return attachments


def _is_attachments_unsupported_error(exc: Exception) -> bool:
    msg = str(exc).lower()
    return any(
        token in msg
        for token in (
            "attachment",
            "additional properties",
            "unknown field",
            "unexpected property",
            "unsupported",
            "invalid params",
        )
    )


def _merge_chat_stream_message(existing: dict[str, Any] | None, payload: dict[str, Any]) -> dict[str, Any] | None:
    """对齐 OpenClaw chat-stream-message.ts 的增量/快照消息合并逻辑。"""
    if payload.get("message") is not None:
        msg = payload["message"]
        return msg if isinstance(msg, dict) else None
    delta_text = payload.get("deltaText")
    if not isinstance(delta_text, str):
        return existing
    replace_flag = payload.get("replace") is True
    if not delta_text and not replace_flag:
        return existing
    if not isinstance(existing, dict) and not replace_flag:
        return None
    base = dict(existing) if isinstance(existing, dict) else {"role": "assistant"}
    content = base.get("content")
    if isinstance(content, str):
        base["content"] = delta_text if replace_flag else f"{content}{delta_text}"
        return base
    items = list(content) if isinstance(content, list) else []
    if replace_flag:
        non_text = [item for item in items if not (isinstance(item, dict) and item.get("type") == "text")]
        base["content"] = [{"type": "text", "text": delta_text}, *non_text]
        return base
    last_text_idx = -1
    for idx in range(len(items) - 1, -1, -1):
        if isinstance(items[idx], dict) and items[idx].get("type") == "text":
            last_text_idx = idx
            break
    if last_text_idx >= 0:
        updated = dict(items[last_text_idx])
        prev = updated.get("text") if isinstance(updated.get("text"), str) else ""
        updated["text"] = f"{prev}{delta_text}"
        items[last_text_idx] = updated
    else:
        items.append({"type": "text", "text": delta_text})
    base["content"] = items
    return base


def _extract_content_field(message: dict[str, Any], block_type: str, field_name: str) -> str:
    content = message.get("content")
    if isinstance(content, str):
        return content.rstrip() if block_type == "text" else ""
    if not isinstance(content, list):
        return ""
    pieces = [
        str(block.get(field_name) or "")
        for block in content
        if isinstance(block, dict) and block.get("type") == block_type
    ]
    return "\n".join(pieces).rstrip()


class OpenClawGatewayClient:
    """实现 Adapter 所需 ACP Connection 协议的 OpenClaw Gateway 直连客户端。"""

    cancel_waits_for_terminal = True

    def __init__(
        self,
        *,
        url: str,
        token: str,
        on_update: Callable[[str, Any], Awaitable[None]],
        connect_timeout: float = DEFAULT_CONNECT_TIMEOUT,
        request_timeout: float = DEFAULT_REQUEST_TIMEOUT,
        skip_session_create: bool | None = None,
    ) -> None:
        self._url = url
        self._token = token
        self._on_update = on_update
        self._connect_timeout = connect_timeout
        self._request_timeout = request_timeout
        self._skip_session_create = (
            skip_session_create_enabled() if skip_session_create is None else skip_session_create
        )
        self._ws = None
        self._recv_task: asyncio.Task[None] | None = None
        self._bg_tasks: set[asyncio.Task[Any]] = set()
        self._pending_reqs: dict[str, asyncio.Future[dict[str, Any]]] = {}
        self._sessions: dict[str, _GatewaySession] = {}
        self._pending_turns: dict[str, _PendingTurn] = {}
        self._closed = False
        self.process_handle = _TransportHandle()

    async def connect(self) -> None:
        ws = await ws_connect(
            self._url,
            max_size=16 * 1024 * 1024,
            proxy=None,
            ping_interval=20,
            ping_timeout=20,
            open_timeout=self._connect_timeout,
        )
        self._ws = ws
        try:
            async with asyncio.timeout(self._connect_timeout):
                await self._perform_handshake(ws)
        except BaseException:
            self.process_handle.returncode = 1
            with suppress(Exception):
                await ws.close()
            self._ws = None
            raise
        self._recv_task = asyncio.create_task(self._recv_loop())

    async def _perform_handshake(self, ws) -> None:
        nonce = ""
        while True:
            raw = await ws.recv()
            frame = json.loads(raw)
            if not isinstance(frame, dict):
                continue
            if frame.get("type") == "event" and frame.get("event") == "connect.challenge":
                payload = frame.get("payload")
                nonce = str(payload.get("nonce") or "").strip() if isinstance(payload, dict) else ""
                if not nonce:
                    raise RuntimeError("OpenClaw Gateway connect.challenge missing nonce")
                break

        req_id = str(uuid4())
        connect_req = {
            "type": "req",
            "id": req_id,
            "method": "connect",
            "params": {
                "minProtocol": GATEWAY_PROTOCOL_VERSION,
                "maxProtocol": GATEWAY_PROTOCOL_VERSION,
                "client": {
                    "id": "cli",
                    "displayName": "AIDev Adapter",
                    "version": "acp",
                    "platform": sys.platform,
                    "mode": "cli",
                },
                "caps": ["exec-approvals", "tool-events", "no-question-input"],
                "auth": {"token": self._token},
                "role": "operator",
                "scopes": ["operator.admin"],
            },
        }
        await ws.send(json.dumps(connect_req, ensure_ascii=False))
        while True:
            raw = await ws.recv()
            frame = json.loads(raw)
            if not isinstance(frame, dict):
                continue
            if frame.get("type") == "res" and frame.get("id") == req_id:
                if frame.get("ok") is True:
                    return
                error = frame.get("error")
                message = error.get("message") if isinstance(error, dict) else str(error or "connect rejected")
                raise RuntimeError(f"OpenClaw Gateway connect rejected: {message}")

    async def close(self) -> None:
        self._closed = True
        self.process_handle.returncode = 0 if self.process_handle.returncode is None else self.process_handle.returncode
        tasks = [task for task in (self._recv_task, *self._bg_tasks) if task is not None and not task.done()]
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
        self._bg_tasks.clear()
        self._recv_task = None
        if self._ws is not None:
            with suppress(Exception):
                await self._ws.close()
            self._ws = None
        self._fail_all_pending(RuntimeError("OpenClaw Gateway client closed"))

    def _fail_all_pending(self, exc: Exception) -> None:
        for future in list(self._pending_reqs.values()):
            if not future.done():
                future.set_exception(exc)
        self._pending_reqs.clear()
        for turn in list(self._pending_turns.values()):
            if not turn.future.done():
                turn.future.set_exception(exc)
        self._pending_turns.clear()

    async def _request(
        self,
        method: str,
        params: dict[str, Any],
        *,
        traceparent: str | None = None,
        timeout: float | None = None,
    ) -> dict[str, Any]:
        if self._ws is None or self._closed or self.process_handle.returncode is not None:
            raise RuntimeError("OpenClaw Gateway connection is not active")
        req_id = str(uuid4())
        loop = asyncio.get_running_loop()
        future: asyncio.Future[dict[str, Any]] = loop.create_future()
        self._pending_reqs[req_id] = future
        envelope: dict[str, Any] = {
            "type": "req",
            "id": req_id,
            "method": method,
            "params": params,
        }
        if method == "chat.send" and traceparent:
            envelope["traceparent"] = traceparent
        try:
            await self._ws.send(json.dumps(envelope, ensure_ascii=False))
            effective_timeout = self._request_timeout if timeout is None else timeout
            if effective_timeout is None:
                return await future
            return await asyncio.wait_for(future, timeout=effective_timeout)
        finally:
            self._pending_reqs.pop(req_id, None)

    async def applied_config_hash(self) -> str | None:
        """只接受 Gateway 确认已应用的有效磁盘配置，不返回配置正文。"""
        result = await self._request("config.get", {})
        revision = result.get("configRevisionHash")
        if result.get("valid") is True and isinstance(revision, str) and revision == result.get("appliedConfigHash"):
            return revision
        return None

    async def refresh_skills(self, workspace: Path) -> None:
        """强制重扫并使已存在会话的 Skill 快照失效，不依赖目录变更通知。"""
        report = await self._request("skills.status", {"refresh": True})
        if report.get("workspaceDir") != str(workspace) or not isinstance(report.get("skills"), list):
            raise RuntimeError("Gateway did not confirm Skill refresh for the current workspace")

    async def new_session(
        self,
        *,
        cwd: str,
        mcp_servers: list[Any] | None = None,
        _meta: dict[str, Any] | None = None,
    ) -> NewSessionResponse:
        if mcp_servers:
            raise ValueError("OpenClaw direct gateway client does not support per-session MCP servers")
        session_id = str(uuid4())
        meta = _meta or {}
        session_key = str(meta.get("sessionKey") or f"acp-bridge:{session_id}")
        if not self._skip_session_create:
            created = await self._request("sessions.create", {"key": session_key, "cwd": cwd})
            created_key = created.get("key") if isinstance(created, dict) else None
            if isinstance(created_key, str) and created_key.strip():
                session_key = created_key.strip()
        self._sessions[session_id] = _GatewaySession(session_id=session_id, session_key=session_key, cwd=cwd)
        return NewSessionResponse(session_id=session_id)

    async def load_session(
        self,
        *,
        session_id: str,
        cwd: str,
        mcp_servers: list[Any] | None = None,
        _meta: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        if mcp_servers:
            raise ValueError("OpenClaw direct gateway client does not support per-session MCP servers")
        meta = _meta or {}
        session_key = str(meta.get("sessionKey") or f"acp-bridge:{session_id}")
        if meta.get("requireExisting"):
            resolved = await self._request("sessions.resolve", {"key": session_key})
            resolved_key = resolved.get("key") if isinstance(resolved, dict) else None
            if not resolved_key and not session_key.startswith("agent:"):
                resolved = await self._request("sessions.resolve", {"key": f"agent:main:{session_key}"})
                resolved_key = resolved.get("key") if isinstance(resolved, dict) else None
            if not resolved_key:
                raise RuntimeError(f"Session key not found: {session_key}")
            session_key = str(resolved_key)
        self._sessions[session_id] = _GatewaySession(session_id=session_id, session_key=session_key, cwd=cwd)
        return {}

    async def prompt(
        self,
        *,
        session_id: str,
        prompt: list[Any],
        traceparent: str | None = None,
        _meta: dict[str, Any] | None = None,
        **extra: Any,
    ) -> PromptResponse:
        session = self._sessions.get(session_id)
        if session is None:
            raise RuntimeError(f"Session {session_id} not found")
        raw_text = _extract_prompt_text(prompt)
        attachments = _extract_prompt_attachments(prompt)
        message = f"[Working directory: {session.cwd}]\n\n{raw_text}"
        if len(message.encode("utf-8")) > MAX_PROMPT_BYTES:
            raise ValueError("Prompt exceeds maximum allowed size")

        meta = _meta if isinstance(_meta, dict) else {}
        effective_traceparent = traceparent or meta.get("traceparent") or extra.get("traceparent")
        idempotency_key = str(uuid4())
        loop = asyncio.get_running_loop()
        turn = _PendingTurn(
            session_id=session_id,
            session_key=session.session_key,
            idempotency_key=idempotency_key,
            future=loop.create_future(),
        )
        self._pending_turns[session_id] = turn
        params: dict[str, Any] = {
            "sessionKey": session.session_key,
            "message": message,
            "idempotencyKey": idempotency_key,
        }
        if attachments:
            params["attachments"] = attachments
        try:
            try:
                sending = asyncio.create_task(
                    self._request(
                        "chat.send",
                        params,
                        traceparent=effective_traceparent if isinstance(effective_traceparent, str) else None,
                        timeout=None,
                    )
                )
                try:
                    # 快速 Stop 可能先收到终态，不能再依赖 chat.send 的 ACK 唤醒本轮。
                    await asyncio.wait({sending, turn.future}, return_when=asyncio.FIRST_COMPLETED)
                    if turn.future.done():
                        return turn.future.result()
                    ack = sending.result()
                finally:
                    sending.cancel()
                    await asyncio.gather(sending, return_exceptions=True)
            except RuntimeError as exc:
                if attachments and _is_attachments_unsupported_error(exc):
                    raise OpenClawAttachmentsUnsupportedError(str(exc)) from exc
                raise
            status = str(ack.get("status") or "").strip().lower() if isinstance(ack, dict) else ""
            if status == "ok":
                self._resolve_turn(turn, PromptResponse(stop_reason="end_turn"))
            elif status in {"error", "timeout"}:
                raise EngineExecutionError
            return await turn.future
        except (asyncio.CancelledError, TimeoutError):
            # 外部取消、chat.send 等待 ACK 超时或轮次超时：确保在清理 _pending_turns 前补发一次 chat.abort。
            await asyncio.shield(self._send_abort(turn, timeout=2.0))
            raise
        finally:
            if self._pending_turns.get(session_id) is turn:
                self._pending_turns.pop(session_id, None)
            # 断连可能同时结束 RPC 和 turn，此时调用方只等到了 RPC 的异常。
            if turn.future.done() and not turn.future.cancelled():
                turn.future.exception()

    async def _send_abort(self, turn: _PendingTurn, *, timeout: float = 5.0) -> bool:
        if turn.abort_sent or self._ws is None or self._closed or self.process_handle.returncode is not None:
            return False
        turn.abort_sent = True
        with suppress(Exception):
            result = await self._request(
                "chat.abort",
                {"sessionKey": turn.session_key, "runId": turn.idempotency_key},
                timeout=timeout,
            )
            run_ids = result.get("runIds")
            # Gateway 也会把子任务中止计入 aborted，必须核对当前轮。
            return result.get("aborted") is True and isinstance(run_ids, list) and turn.idempotency_key in run_ids
        return False

    async def cancel(self, *, session_id: str) -> bool:
        session = self._sessions.get(session_id)
        turn = self._pending_turns.get(session_id)
        if session is None or turn is None:
            return False
        # 未确认时保留原轮，让独立到达的 aborted 事件仍能按 runId 匹配。
        if turn.abort_sent:
            return False
        abort = asyncio.create_task(self._send_abort(turn, timeout=DEFAULT_REQUEST_TIMEOUT))
        try:
            async with asyncio.timeout(DEFAULT_REQUEST_TIMEOUT):
                await asyncio.wait({abort, turn.future}, return_when=asyncio.FIRST_COMPLETED)
                if not turn.future.done() and abort.result():
                    self._resolve_turn(turn, PromptResponse(stop_reason="cancelled"))
                response = await asyncio.shield(turn.future)
                return response.stop_reason == "cancelled"
        except TimeoutError:
            return False
        finally:
            abort.cancel()
            await asyncio.gather(abort, return_exceptions=True)

    def _resolve_turn(self, turn: _PendingTurn, response: PromptResponse) -> None:
        if self._pending_turns.get(turn.session_id) is turn:
            self._pending_turns.pop(turn.session_id, None)
        if not turn.future.done():
            turn.future.set_result(response)

    def _find_pending_turn(self, session_key: str, run_id: str | None) -> _PendingTurn | None:
        for turn in self._pending_turns.values():
            if turn.session_key != session_key:
                continue
            if run_id and turn.idempotency_key != run_id:
                continue
            return turn
        if run_id:
            for turn in self._pending_turns.values():
                if turn.idempotency_key != run_id:
                    continue
                if turn.session_key != session_key:
                    logger.debug("Reconciled OpenClaw sessionKey: %s -> %s", turn.session_key, session_key)
                    turn.session_key = session_key
                    session = self._sessions.get(turn.session_id)
                    if session is not None:
                        session.session_key = session_key
                return turn
        return None

    async def _recv_loop(self) -> None:
        assert self._ws is not None
        try:
            async for raw in self._ws:
                try:
                    frame = json.loads(raw)
                except (TypeError, json.JSONDecodeError):
                    continue
                if not isinstance(frame, dict):
                    continue
                frame_type = frame.get("type")
                if frame_type == "res":
                    req_id = frame.get("id")
                    future = self._pending_reqs.get(req_id) if isinstance(req_id, str) else None
                    if future is not None and not future.done():
                        if frame.get("ok") is True:
                            payload = frame.get("payload")
                            future.set_result(payload if isinstance(payload, dict) else {})
                        else:
                            error = frame.get("error")
                            msg = error.get("message") if isinstance(error, dict) else str(error or "gateway error")
                            future.set_exception(RuntimeError(msg))
                elif frame_type == "event":
                    await self._handle_event(frame)
        except asyncio.CancelledError:
            raise
        except ConnectionClosed as exc:
            if not self._closed:
                logger.warning("OpenClaw Gateway WS closed unexpectedly: code=%s", exc.code)
        except Exception as exc:
            if not self._closed:
                logger.warning("OpenClaw Gateway WS receive error: error=%s", type(exc).__name__)
        finally:
            # 对端以 1000/1001 关闭时 async for 正常结束，不会抛出 ConnectionClosed。
            if not self._closed:
                self.process_handle.returncode = 1
                self._fail_all_pending(ConnectionError("OpenClaw Gateway connection lost"))

    async def _handle_event(self, frame: dict[str, Any]) -> None:
        event_name = frame.get("event")
        payload = frame.get("payload")
        if not isinstance(payload, dict):
            return
        if event_name == "chat":
            await self._handle_chat_event(payload)
        elif event_name == "agent":
            await self._handle_agent_event(payload)
        elif event_name == "exec.approval.requested":
            self._schedule_deny_approval(payload)

    async def _handle_chat_event(self, payload: dict[str, Any]) -> None:
        session_key = payload.get("sessionKey")
        state = payload.get("state")
        run_id = payload.get("runId")
        if not isinstance(session_key, str) or not isinstance(state, str):
            return
        turn = self._find_pending_turn(session_key, run_id if isinstance(run_id, str) else None)
        if turn is None:
            return
        merged = (
            _merge_chat_stream_message(turn.stream_message, payload) if state == "delta" else payload.get("message")
        )
        if isinstance(merged, dict) and state in {"delta", "final"}:
            turn.stream_message = merged
            for block_type, field_name, attr_name, update_cls in (
                ("thinking", "thinking", "sent_thought", AgentThoughtChunk),
                ("text", "text", "sent_text", AgentMessageChunk),
            ):
                full_text = _extract_content_field(merged, block_type, field_name)
                sent = getattr(turn, attr_name)
                if not full_text or len(full_text) <= len(sent) or not full_text.startswith(sent):
                    continue
                delta = full_text[len(sent) :]
                setattr(turn, attr_name, full_text)
                if update_cls is AgentThoughtChunk:
                    update = AgentThoughtChunk(
                        session_update="agent_thought_chunk",
                        content=TextContentBlock(type="text", text=delta),
                    )
                else:
                    update = AgentMessageChunk(
                        session_update="agent_message_chunk",
                        content=TextContentBlock(type="text", text=delta),
                    )
                await self._on_update(turn.session_id, update)
                if self._pending_turns.get(turn.session_id) is not turn:
                    return
            if state == "delta":
                return

        stop_max = payload.get("stopReason") in {"length", "max_tokens"}
        if state == "final":
            self._resolve_turn(turn, PromptResponse(stop_reason="max_tokens" if stop_max else "end_turn"))
            return
        if state == "aborted" and run_id != turn.idempotency_key:
            return
        if state == "aborted" and not payload.get("errorMessage"):
            self._resolve_turn(turn, PromptResponse(stop_reason="cancelled"))
            return
        if state in {"error", "aborted", "timeout"} and not turn.future.done():
            # 带错误的中止与主动取消分开处理，原始错误不能进入消息流和回放。
            turn.future.set_exception(EngineExecutionError())

    async def _handle_agent_event(self, payload: dict[str, Any]) -> None:
        stream = payload.get("stream")
        data = payload.get("data")
        session_key = payload.get("sessionKey")
        run_id = payload.get("runId")
        if not isinstance(stream, str) or not isinstance(data, dict) or not isinstance(session_key, str):
            return
        if stream == "approval":
            self._schedule_deny_approval(data)
            return
        turn = self._find_pending_turn(session_key, run_id if isinstance(run_id, str) else None)
        if turn is None:
            return
        if stream == "item" and data.get("kind") == "preamble":
            progress_text = data.get("progressText")
            if not isinstance(progress_text, str) or not progress_text.rstrip():
                return
            cleaned = progress_text.rstrip()
            item_id = str(data.get("itemId") or "")
            prev = turn.sent_preambles.get(item_id, "")
            if prev and not cleaned.startswith(prev):
                return
            delta = cleaned[len(prev) :] if cleaned.startswith(prev) else cleaned
            turn.sent_preambles[item_id] = cleaned
            if not delta:
                return
            prefix = "\n" if not prev and turn.preamble_needs_separator and not delta.startswith("\n") else ""
            turn.preamble_needs_separator = True
            await self._on_update(
                turn.session_id,
                AgentMessageChunk(
                    session_update="agent_message_chunk",
                    content=TextContentBlock(type="text", text=f"{prefix}{delta}"),
                ),
            )
            return
        if stream != "tool":
            return
        phase = data.get("phase")
        tool_call_id = data.get("toolCallId")
        if not isinstance(tool_call_id, str) or not tool_call_id:
            return
        if phase == "start":
            if tool_call_id in turn.tool_calls:
                return
            turn.tool_calls.add(tool_call_id)
            turn.preamble_needs_separator = False
            name = data.get("name") if isinstance(data.get("name"), str) else None
            args = data.get("args")
            update = ToolCallStart(
                session_update="tool_call",
                tool_call_id=tool_call_id,
                title=_format_tool_title(name, args),
                status="in_progress",
                raw_input=args,
                kind=_infer_tool_kind(name),
                field_meta={"toolName": name} if name else None,
            )
            await self._on_update(turn.session_id, update)
        elif phase in {"update", "result"}:
            raw_output = data.get("partialResult") if phase == "update" else data.get("result")
            if phase == "result":
                turn.tool_calls.discard(tool_call_id)
            status = "in_progress" if phase == "update" else ("failed" if data.get("isError") else "completed")
            turn.preamble_needs_separator = False
            update = ToolCallProgress(
                session_update="tool_call_update",
                tool_call_id=tool_call_id,
                status=status,
                raw_output=raw_output,
                content=_extract_tool_call_content(raw_output),
                field_meta={"partial": True} if phase == "update" else None,
            )
            await self._on_update(turn.session_id, update)

    def _schedule_deny_approval(self, payload: dict[str, Any]) -> None:
        approval_id = payload.get("id") or payload.get("approvalId")
        if not isinstance(approval_id, str) or not approval_id:
            return
        task = asyncio.create_task(self._deny_approval(approval_id))
        self._bg_tasks.add(task)
        task.add_done_callback(self._bg_tasks.discard)

    async def _deny_approval(self, approval_id: str) -> None:
        with suppress(Exception):
            await self._request("exec.approval.resolve", {"id": approval_id, "decision": "deny"}, timeout=5.0)


@asynccontextmanager
async def open_gateway_connection(
    *,
    port: int,
    token: str,
    on_update: Callable[[str, Any], Awaitable[None]],
    connect_timeout: float = DEFAULT_CONNECT_TIMEOUT,
):
    client = OpenClawGatewayClient(
        url=f"ws://127.0.0.1:{port}",
        token=token,
        on_update=on_update,
        connect_timeout=connect_timeout,
    )
    await client.connect()
    try:
        yield client, client.process_handle
    finally:
        await client.close()


def skip_session_create_enabled() -> bool:
    """默认跳过前置 sessions.create RPC，由 chat.send 按需建会话，消除冷启首轮 2~3.9s 串行等待。"""
    return os.environ.get("AIDEV_OPENCLAW_SKIP_SESSION_CREATE", "1").strip().lower() not in {"0", "false", "no", "off"}


def direct_gateway_enabled(settings, env: dict[str, str]) -> bool:
    """默认直连本地 OpenClaw Gateway；允许通过环境变量回退或兼容自定义 fake ACP 命令单测。"""
    if os.environ.get("AIDEV_OPENCLAW_DIRECT_GATEWAY", "1").strip().lower() in {"0", "false", "no", "off"}:
        return False
    token = env.get("OPENCLAW_GATEWAY_TOKEN") or settings.engine_env.get("OPENCLAW_GATEWAY_TOKEN")
    if not token:
        return False
    command = settings.command
    if command is None:
        return True
    return len(command) >= 2 and command[-1] == "acp" and os.path.basename(command[0]) == "openclaw"
