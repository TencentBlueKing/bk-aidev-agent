# -*- coding: utf-8 -*-
"""薄壳对话视图：将 chat_completion 请求直接转发至平台 Channel Gateway APIGW。"""

from __future__ import annotations

import json
import logging
import uuid
from typing import Any

from aidev_agent.services.event_handlers.agui_writer import AGUISessionWriter
from aidev_bkplugin.openapi.views import OpenapiPluginViewSet
from aidev_bkplugin.packages.drf.renderers import get_response_trace_id
from aidev_bkplugin.services.agent_session import SessionManager
from aidev_bkplugin.views.base import IgnoreClientContentNegotiation, PluginViewSet, resolve_tenant_id
from bkoauth.client import oauth_client
from django.conf import settings
from django.http import StreamingHttpResponse
from rest_framework.response import Response

from bk_plugin.services.agui_persistence import (
    encode_agui_sse,
    finish_writer,
    persist_agui_event,
    persist_run_error,
)
from bk_plugin.services.channel_gateway import (
    ChannelGatewayError,
    ChannelGatewayServingClient,
    with_first_chunk_heartbeat,
)

logger = logging.getLogger(__name__)
_encode_agui_sse = encode_agui_sse
_persist_agui_event = persist_agui_event
_persist_run_error = persist_run_error
_finish_writer = finish_writer


def _extract_input_text(data: dict[str, Any]) -> str:
    raw = data.get("input")
    if isinstance(raw, str) and raw.strip():
        return raw.strip()
    history = data.get("chat_history")
    if isinstance(history, list):
        for item in reversed(history):
            if isinstance(item, dict) and item.get("role") == "user":
                content = item.get("content")
                if isinstance(content, str) and content.strip():
                    return content.strip()
    return ""


def _resolve_user_access_token(request: Any, username: str, *, allow_header_token: bool = False) -> str:
    if allow_header_token:
        raw_auth = (request.headers.get("X-Bkapi-Authorization") or "").strip() if hasattr(request, "headers") else ""
        if raw_auth:
            try:
                parsed = json.loads(raw_auth)
                if (
                    isinstance(parsed, dict)
                    and isinstance(parsed.get("access_token"), str)
                    and parsed["access_token"].strip()
                ):
                    return parsed["access_token"].strip()
            except ValueError:
                pass
    try:
        token_obj = oauth_client.get_access_token(request)
        if token_obj and getattr(token_obj, "access_token", ""):
            return token_obj.access_token
    except Exception:
        logger.debug("oauth_client.get_access_token failed, falling back to username lookup", exc_info=True)
    if username:
        try:
            token_obj = oauth_client.get_access_token_by_user(username)
            if token_obj and getattr(token_obj, "access_token", ""):
                return token_obj.access_token
        except Exception:
            logger.warning("oauth_client.get_access_token_by_user failed for user=%s", username, exc_info=True)
    return ""


class CrawChatCompletionViewSet(PluginViewSet):
    """第三方框架智能体薄壳对话入口：直接对接 Channel Gateway 正式沙箱接口。"""

    content_negotiation_class = IgnoreClientContentNegotiation
    client_cls = ChannelGatewayServingClient
    writer_cls = AGUISessionWriter
    allow_header_access_token = False

    def _build_session_writer(self, rm: Any, session_code: str, username: str, run_id: str) -> Any:
        if not session_code or rm is None:
            return None
        try:
            client = rm.get_client()
        except Exception:
            logger.warning("Failed to initialize platform client for craw session writer", exc_info=True)
            return None
        if client is None:
            return None
        return self.writer_cls(
            session_code=session_code,
            client=client,
            username=username,
            turn_id=run_id,
        )

    def _resolve_latest_session_user_turn(self, manager: SessionManager, session_code: str) -> tuple[str, str]:
        try:
            contents = manager.list_session_contents(session_code)
        except Exception:
            logger.warning("Failed to load session contents for session_code=%s", session_code, exc_info=True)
            return "", ""
        for item in reversed(contents):
            if isinstance(item, dict) and item.get("role") == "user":
                content = item.get("content")
                if isinstance(content, str) and content.strip():
                    prop = item.get("property") if isinstance(item.get("property"), dict) else {}
                    return content.strip(), str(prop.get("turn_id") or "").strip()
        return "", ""

    def create(self, request):
        data = request.data if isinstance(request.data, dict) else {}
        execute_kwargs = data.get("execute_kwargs") if isinstance(data.get("execute_kwargs"), dict) else {}
        username = self.get_username()
        rm = self.get_resource_manager()
        agent_code = (rm.get_agent_code() if rm else "") or getattr(settings, "APP_CODE", "")
        provided_session_code = str(
            data.get("session_code") or execute_kwargs.get("session_code") or data.get("thread_id") or ""
        ).strip()
        session_code = provided_session_code or f"session_{uuid.uuid4().hex}"
        run_id = str(execute_kwargs.get("turn_id") or data.get("run_id") or "").strip()
        manager = SessionManager(username=username, agent_code=agent_code, resource_manager=rm)

        text = _extract_input_text(data)
        if not text and provided_session_code:
            text, session_turn_id = self._resolve_latest_session_user_turn(manager, provided_session_code)
            if not run_id and session_turn_id:
                run_id = session_turn_id
        if not text:
            return Response({"error": "input is required"}, status=400)
        run_id = run_id or uuid.uuid4().hex

        version = str(execute_kwargs.get("version") or data.get("version") or "").strip()
        raw_stream = execute_kwargs.get("stream")
        if raw_stream is None:
            raw_stream = data.get("stream")
        stream = True if raw_stream is None else bool(raw_stream)
        tenant_id = (
            resolve_tenant_id(request)
            or getattr(request, "TENANT_ID", "")
            or (request.headers.get("X-Bk-Tenant-Id", "") if hasattr(request, "headers") else "")
        )

        access_token = _resolve_user_access_token(request, username, allow_header_token=self.allow_header_access_token)
        if not access_token:
            return Response({"error": "用户凭据不可用，请重新登录"}, status=403)

        writer = self._build_session_writer(rm, provided_session_code, username, run_id)

        def _persist_reply(reply_text: str) -> None:
            manager.save_content(session_code=session_code, role="assistant", content=reply_text, turn_id=run_id)

        client = self.client_cls()
        if stream:
            if writer is not None:
                try:
                    writer.set_streaming_started()
                except Exception:
                    logger.warning("Failed to mark craw session running", exc_info=True)
            try:
                event_iter = client.stream_serving(
                    session_code=session_code,
                    run_id=run_id,
                    text=text,
                    access_token=access_token,
                    agent_code=agent_code,
                    version=version,
                    tenant_id=tenant_id,
                    username=username,
                )
            except ChannelGatewayError as exc:
                _persist_run_error(writer, str(exc))
                _finish_writer(writer)
                return Response({"error": str(exc)}, status=exc.status_code)
            response = StreamingHttpResponse(
                _encode_agui_sse(
                    with_first_chunk_heartbeat(event_iter),
                    run_id=run_id,
                    session_code=session_code,
                    writer=writer,
                    on_complete=_persist_reply,
                ),
                content_type="text/event-stream",
            )
            response["Cache-Control"] = "no-cache"
            response["X-Accel-Buffering"] = "no"
            response["Otel-Trace-Id"] = get_response_trace_id(request._request) or ""
            return response

        if writer is not None:
            try:
                writer.set_streaming_started()
            except Exception:
                logger.warning("Failed to mark craw session running", exc_info=True)
        try:
            result = client.invoke_serving(
                session_code=session_code,
                run_id=run_id,
                text=text,
                access_token=access_token,
                agent_code=agent_code,
                version=version,
                tenant_id=tenant_id,
                username=username,
            )
        except ChannelGatewayError as exc:
            _persist_run_error(writer, str(exc))
            _finish_writer(writer)
            return Response({"error": str(exc)}, status=exc.status_code)

        if writer is not None:
            pending_tools: dict[str, dict[str, Any]] = {}
            for event in result.get("events") or []:
                try:
                    _persist_agui_event(writer, event, pending_tools)
                except Exception:
                    logger.warning("Failed to persist non-stream AG-UI event for craw session", exc_info=True)
            _finish_writer(writer)
        elif result["output"]:
            try:
                _persist_reply(result["output"])
            except Exception:
                logger.warning("Failed to persist assistant response for craw session", exc_info=True)

        return Response(
            {
                "choices": [{"delta": {"role": "assistant", "content": result["output"]}}],
                "session_code": session_code,
                "run_id": run_id,
            }
        )


class OpenapiCrawChatCompletionViewSet(OpenapiPluginViewSet, CrawChatCompletionViewSet):
    """应用态 OpenAPI 薄壳对话入口：经 APIGW 验签并从 X-BKAIDEV-USER 构造用户身份。"""

    allow_header_access_token = True
