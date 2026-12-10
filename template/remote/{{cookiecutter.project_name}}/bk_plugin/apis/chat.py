# -*- coding: utf-8 -*-
"""薄壳对话视图：将 chat_completion 请求直接转发至平台 Channel Gateway APIGW。"""

from __future__ import annotations

import json
import logging
import re
import uuid
from typing import Any

from aidev_agent.services.event_handlers.agui_writer import AGUISessionWriter
from aidev_bkplugin.openapi.views import OpenapiPluginViewSet
from aidev_bkplugin.packages.drf.renderers import get_response_trace_id
from aidev_bkplugin.private.views import PrivatePluginViewSet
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
_SAFE_IDENTIFIER_RE = re.compile(r"^[A-Za-z0-9_.:-]{1,128}$")
_encode_agui_sse = encode_agui_sse
_persist_agui_event = persist_agui_event
_persist_run_error = persist_run_error
_finish_writer = finish_writer


def _is_safe_identifier(value: str) -> bool:
    return bool(value) and ".." not in value and bool(_SAFE_IDENTIFIER_RE.fullmatch(value))


def _is_verified_jwt_user(request: Any, username: str) -> bool:
    if not username:
        return False
    jwt_obj = getattr(request, "jwt", None)
    payload = getattr(jwt_obj, "payload", None) if jwt_obj is not None else None
    user_info = payload.get("user") if isinstance(payload, dict) else None
    return (
        isinstance(user_info, dict)
        and user_info.get("verified") is True
        and str(user_info.get("username") or "").strip() == username
    )


def _client_error_message(exc: ChannelGatewayError) -> str:
    if 400 <= exc.status_code < 500:
        return str(exc)[:256] or "请求被上游拒绝"
    return "上游服务暂时不可用，请稍后重试"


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
        if not _is_verified_jwt_user(request, username):
            logger.warning("Refusing OpenAPI access_token delegation without verified APIGW JWT user")
            return ""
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
    if username and (not allow_header_token or _is_verified_jwt_user(request, username)):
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
        explicit_session_code = str(data.get("session_code") or execute_kwargs.get("session_code") or "").strip()
        raw_thread_id = str(data.get("thread_id") or "").strip()
        if explicit_session_code:
            if not _is_safe_identifier(explicit_session_code):
                return Response({"error": "invalid session_code"}, status=400)
            provided_session_code = explicit_session_code
        elif raw_thread_id:
            if not _is_safe_identifier(raw_thread_id):
                return Response({"error": "invalid thread_id"}, status=400)
            generator = getattr(SessionManager, "generate_session_code", None)
            provided_session_code = (
                generator(username, agent_code, raw_thread_id) if callable(generator) else raw_thread_id
            )
        else:
            provided_session_code = ""
        session_code = provided_session_code or f"session_{uuid.uuid4().hex}"
        run_id = str(execute_kwargs.get("turn_id") or data.get("run_id") or "").strip()
        if run_id and not _is_safe_identifier(run_id):
            return Response({"error": "invalid run_id"}, status=400)
        manager = SessionManager(username=username, agent_code=agent_code, resource_manager=rm)

        text = _extract_input_text(data)
        if not text and provided_session_code:
            text, session_turn_id = self._resolve_latest_session_user_turn(manager, provided_session_code)
            if not run_id and session_turn_id and _is_safe_identifier(session_turn_id):
                run_id = session_turn_id
        if not text:
            return Response({"error": "input is required"}, status=400)
        run_id = run_id or uuid.uuid4().hex

        version = str(execute_kwargs.get("version") or data.get("version") or "").strip()
        raw_stream = execute_kwargs.get("stream")
        if raw_stream is None:
            raw_stream = data.get("stream")
        stream = True if raw_stream is None else bool(raw_stream)
        tenant_id = resolve_tenant_id(request) or getattr(request, "TENANT_ID", "")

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
                logger.warning("Channel Gateway stream_serving failed: status=%s error=%s", exc.status_code, exc)
                safe_msg = _client_error_message(exc)
                _persist_run_error(writer, safe_msg)
                _finish_writer(writer)
                return Response({"error": safe_msg}, status=exc.status_code)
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
            logger.warning("Channel Gateway invoke_serving failed: status=%s error=%s", exc.status_code, exc)
            safe_msg = _client_error_message(exc)
            _persist_run_error(writer, safe_msg)
            _finish_writer(writer)
            return Response({"error": safe_msg}, status=exc.status_code)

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
    """应用态 OpenAPI 薄壳对话入口：经 APIGW 验签并要求已验证用户身份。"""

    allow_header_access_token = True


class PrivateCrawChatCompletionViewSet(PrivatePluginViewSet, CrawChatCompletionViewSet):
    """被调方 private 薄壳对话入口：经 APIGW + AgentCallPermission 校验并要求已验证用户身份。"""

    allow_header_access_token = True
