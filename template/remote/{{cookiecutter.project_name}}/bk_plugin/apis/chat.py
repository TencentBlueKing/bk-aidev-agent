# -*- coding: utf-8 -*-
"""薄壳对话视图：将 chat_completion 请求直接转发至平台 Channel Gateway APIGW。"""

from __future__ import annotations

import logging
import posixpath
import uuid
from contextvars import copy_context
from pathlib import PurePosixPath
from typing import Any

from aidev_agent.services.event_handlers.agui_writer import AGUISessionWriter
from aidev_agent.services.sandbox_pv_files import (
    MAX_SESSION_UPLOAD_FILES,
    SESSION_UPLOAD_IMAGE_MIME_TYPES,
    TEMP_UPLOAD_VOLUME_MOUNT_PATH,
    SandboxFileInvalidArgumentError,
    normalize_session_pv_path,
)
from aidev_bkplugin.openapi.views import OpenapiPluginViewSet
from aidev_bkplugin.packages.apigw.permissions import ApigwPermission
from aidev_bkplugin.packages.drf.exception import (
    record_client_error_on_span,
    record_exception_on_span,
    sanitize_error_message,
)
from aidev_bkplugin.packages.drf.renderers import get_response_trace_id
from aidev_bkplugin.private.views import PrivatePingViewSet, PrivatePluginViewSet
from aidev_bkplugin.services.agent_session import SessionManager
from aidev_bkplugin.views.base import IgnoreClientContentNegotiation, PluginViewSet, resolve_tenant_id
from bkoauth.client import oauth_client
from django.conf import settings
from django.http import StreamingHttpResponse
from opentelemetry import trace
from rest_framework.response import Response

from bk_plugin.services.agui_persistence import (
    encode_agui_sse,
    finish_writer,
    persist_agui_event,
    persist_run_error,
)
from bk_plugin.services.auth import resolve_user_access_token as _resolve_user_access_token
from bk_plugin.services.channel_gateway import (
    ChannelGatewayError,
    ChannelGatewayServingClient,
    iter_in_context,
    with_first_chunk_heartbeat,
)
from bk_plugin.services.session_validator import SAFE_RUN_ID_RE, SAFE_SESSION_CODE_RE, SessionCodeValidator

logger = logging.getLogger(__name__)
_SAFE_SESSION_CODE_RE = SAFE_SESSION_CODE_RE
_SAFE_RUN_ID_RE = SAFE_RUN_ID_RE
_encode_agui_sse = encode_agui_sse
_persist_agui_event = persist_agui_event
_persist_run_error = persist_run_error
_finish_writer = finish_writer


def _is_safe_session_code(value: str) -> bool:
    return SessionCodeValidator.is_safe_session_code(value)


def _is_safe_run_id(value: str) -> bool:
    return SessionCodeValidator.is_safe_run_id(value)


def _client_error_message(exc: ChannelGatewayError) -> str:
    if 400 <= exc.status_code < 500:
        return sanitize_error_message(str(exc), max_length=256) or "请求被上游拒绝"
    return "上游服务暂时不可用，请稍后重试"


def _error_response(message: str, *, status_code: int, error_type: str = "ClientError") -> Response:
    record_client_error_on_span(
        status_code=status_code,
        message=message,
        error_type=error_type,
        result_code=status_code,
    )
    return Response({"code": str(status_code), "message": message, "data": None}, status=status_code)


_SESSION_STORAGE_PREFIXES = (
    f"{TEMP_UPLOAD_VOLUME_MOUNT_PATH}/",
    "$STORAGE_PATH/session/",
    "${STORAGE_PATH}/session/",
)


def _normalize_attachment_relpath(raw_path: str) -> str:
    """校验并归一化会话附件相对路径，拒绝绝对路径、路径穿越、控制字符与外部 URI。"""
    candidate = (raw_path or "").strip()
    if not candidate:
        return ""
    if "://" in candidate or candidate.lower().startswith("data:") or "\\" in candidate:
        raise ValueError("非法的会话附件路径")
    for prefix in _SESSION_STORAGE_PREFIXES:
        if candidate.startswith(prefix):
            candidate = candidate[len(prefix) :]
            if candidate.startswith(("/", "$")):
                raise ValueError("非法的会话附件路径: 不允许绝对路径")
            break
    try:
        rel = normalize_session_pv_path(candidate, required=True)
    except SandboxFileInvalidArgumentError as exc:
        raise ValueError(f"非法的会话附件路径: {exc}") from exc
    if rel.startswith("/"):
        raise ValueError("非法的会话附件路径: 不允许绝对路径")
    return rel


def _resolve_attachment_image_mime(item: dict[str, Any], rel_path: str) -> str | None:
    mime = str(
        item.get("mime_type") or item.get("mimeType") or item.get("mime") or item.get("content_type") or ""
    ).strip()
    if mime:
        lower = mime.lower()
        return lower if lower.startswith("image/") else None
    inferred = SESSION_UPLOAD_IMAGE_MIME_TYPES.get(PurePosixPath(rel_path).suffix.lower())
    if inferred:
        return inferred
    if item.get("type") in {"image", "image_url"}:
        return "image/png"
    return None


def _item_raw_path(item: dict[str, Any]) -> str:
    raw = item.get("outputId") or item.get("path") or item.get("id")
    if not isinstance(raw, str):
        return ""
    stripped = raw.strip()
    if stripped.startswith(("http://", "https://", "data:")):
        return ""
    return stripped


def _extract_doc_schema_files(doc_schema: Any) -> list[dict[str, str]]:
    if not isinstance(doc_schema, list):
        return []
    items: list[dict[str, str]] = []
    for line in doc_schema:
        if not isinstance(line, list):
            continue
        for node in line:
            if not isinstance(node, dict) or node.get("type") != "tag":
                continue
            data = node.get("data")
            if not isinstance(data, dict) or data.get("type") not in {"file", "artifact"}:
                continue
            value = data.get("value")
            if isinstance(value, str) and value.strip():
                label = data.get("label")
                items.append(
                    {
                        "path": value.strip(),
                        "filename": label.strip() if isinstance(label, str) else "",
                    }
                )
    return items


def _build_turn_media(
    raw_content: Any,
    *,
    session_code: str,
    extra: Any = None,
    prop: Any = None,
    doc_schema: Any = None,
) -> tuple[str, list[dict[str, str]]]:
    """拆分用户多模态输入：纯文本保留，普通文件拼容器内精确路径提示，图片输出轻量元数据。"""
    text_parts: list[str] = []
    file_paths: list[str] = []
    seen_files: set[str] = set()
    images: list[dict[str, str]] = []
    seen_images: set[str] = set()

    def _record_attachment(item: dict[str, Any], raw_path: str, filename_hint: str = "") -> None:
        if not raw_path:
            return
        rel_path = _normalize_attachment_relpath(raw_path)
        if not rel_path:
            return
        filename = (
            filename_hint or str(item.get("filename") or item.get("name") or "").strip() or PurePosixPath(rel_path).name
        )
        mime = _resolve_attachment_image_mime(item, rel_path)
        if mime is not None:
            if rel_path not in seen_images:
                seen_images.add(rel_path)
                images.append({"path": rel_path, "filename": filename, "mime_type": mime})
        elif rel_path not in seen_files:
            seen_files.add(rel_path)
            file_paths.append(rel_path)

    if isinstance(raw_content, str):
        if raw_content.strip():
            text_parts.append(raw_content.strip())
    elif isinstance(raw_content, list):
        for item in raw_content:
            if not isinstance(item, dict):
                continue
            item_type = item.get("type")
            if item_type == "text":
                piece = item.get("text")
                if isinstance(piece, str) and piece.strip():
                    text_parts.append(piece.strip())
            elif item_type in {"binary", "image", "image_url"}:
                _record_attachment(item, _item_raw_path(item))

    resolved_doc_schema = doc_schema
    if resolved_doc_schema is None and isinstance(prop, dict):
        resolved_doc_schema = prop.get("docSchema")

    for tag_file in _extract_doc_schema_files(resolved_doc_schema):
        rel = _normalize_attachment_relpath(tag_file["path"])
        if rel in seen_images or rel in seen_files:
            continue
        _record_attachment({}, tag_file["path"], filename_hint=tag_file["filename"])

    extra_resources = extra.get("resources") if isinstance(extra, dict) else None
    if extra_resources is None and isinstance(prop, dict) and isinstance(prop.get("extra"), dict):
        extra_resources = prop["extra"].get("resources")
    if isinstance(extra_resources, list):
        for resource in extra_resources:
            if isinstance(resource, dict) and resource.get("type") == "file":
                raw_path = _item_raw_path(resource)
                if raw_path:
                    rel = _normalize_attachment_relpath(raw_path)
                    if rel not in seen_images and rel not in seen_files:
                        _record_attachment(resource, raw_path)

    if len(images) > MAX_SESSION_UPLOAD_FILES:
        raise ValueError(f"单轮最多支持 {MAX_SESSION_UPLOAD_FILES} 张图片")

    user_text = "\n".join(text_parts).strip()
    if not user_text and (file_paths or images):
        if file_paths and images:
            user_text = "请查看并处理我上传的文件和图片"
        elif images:
            user_text = "请查看并处理我上传的图片"
        else:
            user_text = "请查看并处理我上传的文件"

    if file_paths:
        container_session_root = posixpath.join(TEMP_UPLOAD_VOLUME_MOUNT_PATH, session_code)
        file_lines = "\n".join(f"- {posixpath.join(container_session_root, rel_path)}" for rel_path in file_paths)
        file_context = f"用户本轮引用了以下会话文件，请优先基于这些精确路径处理：\n{file_lines}"
        user_text = f"{user_text}\n\n{file_context}" if user_text else file_context

    return user_text, images


def _extract_explicit_input_turn(
    data: dict[str, Any], session_code: str = ""
) -> tuple[bool, str, list[dict[str, str]]]:
    """提取请求中显式传入的本轮用户输入，返回 ``(has_explicit_turn, text, images)``。

    仅当请求既无有效 ``input``，也未在 ``chat_history`` 中提供任何 ``role=user`` 消息时，
    ``has_explicit_turn`` 才为 ``False``，此时允许按 ``session_code`` 回查库中最新一轮。
    若请求已显式给出本轮 ``input`` 或 ``chat_history`` 最新 ``role=user`` 消息，
    即便其内容为空白或仅有无有效路径的图片，也返回 ``has_explicit_turn=True`` 拒绝该轮，
    禁止回落到数据库重放旧轮次文本和 turn_id。
    """
    raw = data.get("input")
    if raw is not None and raw != "":
        text, images = _build_turn_media(raw, session_code=session_code)
        return True, text, images
    history = data.get("chat_history")
    if isinstance(history, list):
        for item in reversed(history):
            if isinstance(item, dict) and item.get("role") == "user":
                text, images = _build_turn_media(
                    item.get("content"),
                    session_code=session_code,
                    extra=item.get("extra"),
                    prop=item.get("property"),
                    doc_schema=item.get("docSchema"),
                )
                return True, text, images
    return False, "", []


def _extract_input_turn(data: dict[str, Any], session_code: str = "") -> tuple[str, list[dict[str, str]]]:
    _, text, images = _extract_explicit_input_turn(data, session_code=session_code)
    return text, images


def _extract_input_text(data: dict[str, Any], session_code: str = "") -> str:
    text, _ = _extract_input_turn(data, session_code=session_code)
    return text


class CrawChatCompletionViewSet(PluginViewSet):
    """第三方框架智能体薄壳对话入口：直接对接 Channel Gateway 正式沙箱接口。"""

    content_negotiation_class = IgnoreClientContentNegotiation
    client_cls = ChannelGatewayServingClient
    writer_cls = AGUISessionWriter
    allow_header_access_token = False
    allow_verified_app_impersonation = False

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

    def _resolve_latest_session_user_turn(
        self, manager: SessionManager, session_code: str
    ) -> tuple[str, list[dict[str, str]], str]:
        """仅检查最新一条 role=user 消息，禁止跳过带附件消息误重放历史纯文本。"""
        try:
            contents = manager.list_session_contents(session_code)
        except Exception:
            logger.warning("Failed to load session contents for session_code=%s", session_code, exc_info=True)
            return "", [], ""
        for item in reversed(contents):
            if isinstance(item, dict) and item.get("role") == "user":
                prop = item.get("property") if isinstance(item.get("property"), dict) else {}
                text, images = _build_turn_media(
                    item.get("content"),
                    session_code=session_code,
                    extra=item.get("extra"),
                    prop=prop,
                    doc_schema=item.get("docSchema"),
                )
                return text, images, str(prop.get("turn_id") or "").strip()
        return "", [], ""

    def create(self, request):
        data = request.data if isinstance(request.data, dict) else {}
        execute_kwargs = data.get("execute_kwargs") if isinstance(data.get("execute_kwargs"), dict) else {}
        username = self.get_username()
        rm = self.get_resource_manager()
        agent_code = (rm.get_agent_code() if rm else "") or getattr(settings, "APP_CODE", "")
        explicit_session_code = str(data.get("session_code") or execute_kwargs.get("session_code") or "").strip()
        raw_thread_id = str(data.get("thread_id") or "").strip()
        if explicit_session_code:
            if not _is_safe_session_code(explicit_session_code):
                return _error_response("invalid session_code", status_code=400, error_type="ValidationError")
            provided_session_code = explicit_session_code
        elif raw_thread_id:
            if not _is_safe_session_code(raw_thread_id):
                return _error_response("invalid thread_id", status_code=400, error_type="ValidationError")
            generator = getattr(SessionManager, "generate_session_code", None)
            provided_session_code = (
                generator(username, agent_code, raw_thread_id) if callable(generator) else raw_thread_id
            )
        else:
            provided_session_code = ""
        session_code = provided_session_code or f"session_{uuid.uuid4().hex}"
        run_id = str(execute_kwargs.get("turn_id") or data.get("run_id") or "").strip()
        if run_id and not _is_safe_run_id(run_id):
            return _error_response("invalid run_id", status_code=400, error_type="ValidationError")
        manager = SessionManager(username=username, agent_code=agent_code, resource_manager=rm)

        try:
            has_explicit_turn, text, images = _extract_explicit_input_turn(data, session_code=session_code)
            if not has_explicit_turn and provided_session_code:
                text, images, session_turn_id = self._resolve_latest_session_user_turn(manager, provided_session_code)
                if not run_id and session_turn_id and _is_safe_run_id(session_turn_id):
                    run_id = session_turn_id
        except ValueError as exc:
            return _error_response(str(exc), status_code=400, error_type="ValidationError")
        if not text:
            return _error_response("input is required", status_code=400, error_type="ValidationError")
        run_id = run_id or uuid.uuid4().hex

        version = str(execute_kwargs.get("version") or data.get("version") or "").strip()
        raw_stream = execute_kwargs.get("stream")
        if raw_stream is None:
            raw_stream = data.get("stream")
        stream = True if raw_stream is None else bool(raw_stream)
        tenant_id = resolve_tenant_id(request) or getattr(request, "TENANT_ID", "")

        access_token = _resolve_user_access_token(
            request,
            username,
            oauth_client=oauth_client,
            allow_header_token=self.allow_header_access_token,
            allow_verified_app_impersonation=self.allow_verified_app_impersonation,
        )
        if not access_token:
            return _error_response("用户凭据不可用，请重新登录", status_code=403, error_type="PermissionDenied")

        writer = self._build_session_writer(rm, provided_session_code, username, run_id)

        def _persist_reply(reply_text: str) -> None:
            manager.save_content(session_code=session_code, role="assistant", content=reply_text, turn_id=run_id)

        cookie = request.COOKIES.get("blueking_language", "").lower()
        language = (
            cookie if cookie in {"en", "zh-cn", "zh-hans", "zh"} else request.headers.get("Accept-Language", "zh-CN")
        )
        client = self.client_cls()
        if stream:
            if writer is not None:
                try:
                    writer.set_streaming_started()
                except Exception:
                    logger.warning("Failed to mark craw session running", exc_info=True)

            def _open_serving_stream():
                kwargs: dict[str, Any] = {
                    "session_code": session_code,
                    "run_id": run_id,
                    "text": text,
                    "access_token": access_token,
                    "agent_code": agent_code,
                    "version": version,
                    "tenant_id": tenant_id,
                    "username": username,
                    "language": language,
                }
                if images:
                    kwargs["images"] = images
                return client.stream_serving(**kwargs)

            def _stream_response():
                # Django 在返回响应头时结束 SERVER。延迟到首轮消费再记录响应体，未消费时无需收尾。
                with trace.get_tracer(__name__).start_as_current_span(
                    "chat.response.stream", record_exception=False, set_status_on_exception=False
                ) as span:
                    try:
                        yield from _encode_agui_sse(
                            with_first_chunk_heartbeat(_open_serving_stream),
                            run_id=run_id,
                            session_code=session_code,
                            writer=writer,
                            on_complete=_persist_reply,
                        )
                    except Exception:
                        span.set_status(trace.StatusCode.ERROR)
                        raise

            response = StreamingHttpResponse(
                iter_in_context(_stream_response(), copy_context()),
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
            try:
                invoke_kwargs: dict[str, Any] = {
                    "session_code": session_code,
                    "run_id": run_id,
                    "text": text,
                    "access_token": access_token,
                    "agent_code": agent_code,
                    "version": version,
                    "tenant_id": tenant_id,
                    "username": username,
                    "language": language,
                }
                if images:
                    invoke_kwargs["images"] = images
                result = client.invoke_serving(**invoke_kwargs)
            except ChannelGatewayError as exc:
                logger.warning("Channel Gateway invoke_serving failed: status=%s error=%s", exc.status_code, exc)
                safe_msg = _client_error_message(exc)
                _persist_run_error(writer, safe_msg)
                response = Response(
                    {"code": str(exc.status_code), "message": safe_msg, "data": None},
                    status=exc.status_code,
                )
                record_exception_on_span(exc, response)
                return response

            if writer is not None:
                pending_tools: dict[str, dict[str, Any]] = {}
                for event in result.get("events") or []:
                    try:
                        _persist_agui_event(writer, event, pending_tools)
                    except Exception:
                        logger.warning("Failed to persist non-stream AG-UI event for craw session", exc_info=True)
            elif result["output"]:
                try:
                    _persist_reply(result["output"])
                except Exception:
                    logger.warning("Failed to persist assistant response for craw session", exc_info=True)
        finally:
            _finish_writer(writer)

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
    """被调方 private 薄壳对话入口：经 APIGW + AgentCallPermission 校验。"""

    allow_header_access_token = True
    allow_verified_app_impersonation = True


class PrivateCrawPingViewSet(PrivatePingViewSet):
    """被调方 private 探活入口：强制要求 APIGW 验签，供主调智能体校验调用权限。"""

    permission_classes = [ApigwPermission]
