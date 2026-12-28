# -*- coding: utf-8 -*-
"""薄壳 SaaS 直连平台 Channel Gateway APIGW 的正式会话客户端。"""

from __future__ import annotations

import json
import logging
import os
import socket as socket_mod
from collections.abc import Callable, Generator, Iterator
from concurrent.futures import ThreadPoolExecutor, wait
from contextlib import closing, suppress
from contextvars import Context, copy_context
from threading import Event as ThreadEvent
from threading import Lock
from typing import Any, TypeVar
from urllib.parse import urlsplit

import requests
from django.conf import settings
from opentelemetry import trace
from opentelemetry.instrumentation.utils import suppress_http_instrumentation
from opentelemetry.trace.propagation.tracecontext import TraceContextTextMapPropagator
from urllib3.exceptions import HTTPError

logger = logging.getLogger(__name__)
_PROPAGATOR = TraceContextTextMapPropagator()
_SERVING_PATH = "/api/aidev/channel-gateway/runtime/serving/"
_MAX_NDJSON_LINE_BYTES = 1024 * 1024
_MAX_SYNC_EVENTS = 10000
_MAX_SYNC_OUTPUT_BYTES = 4 * 1024 * 1024
_MAX_OTEL_TARGETS = 8
_MAX_OTEL_FIELD_LENGTH = 512
_OTEL_PROTOCOLS = frozenset({"grpc", "http"})
_GRPC_OTEL_SCHEMES = frozenset({"", "http", "https", "grpc", "grpcs"})
_HTTP_OTEL_SCHEMES = frozenset({"http", "https"})
_T = TypeVar("_T")


def iter_in_context(
    generator: Generator[_T, None, None],
    ctx: Context,
) -> Generator[_T, None, None]:
    """逐步在指定 Context 中推进生成器，每次 yield 或关闭后严格恢复调用方线程上下文。"""
    try:
        while True:
            try:
                item = ctx.run(next, generator)
            except StopIteration:
                return
            yield item
    finally:
        ctx.run(generator.close)


def _iter_ndjson(response: requests.Response):
    """read1 不等待凑满缓冲区。只扫描新到的字节，换行前也限制帧长。"""
    read1 = getattr(response.raw, "read1", None)
    if read1 is not None:
        chunks = iter(lambda: read1(8192, decode_content=True) or b"", b"")
    else:
        # 兼容旧版 urllib3，非 chunked 响应避免等待填满 8 KiB。
        chunks = response.iter_content(chunk_size=8192 if response.raw is None or response.raw.chunked else 1)
    pending = bytearray()
    try:
        for chunk in chunks:
            start = 0
            while start < len(chunk):
                newline = chunk.find(b"\n", start)
                end = len(chunk) if newline < 0 else newline
                if len(pending) + end - start > _MAX_NDJSON_LINE_BYTES:
                    raise ValueError("NDJSON frame too large")
                pending.extend(chunk[start:end])
                if newline < 0:
                    break
                yield bytes(pending).removesuffix(b"\r")
                pending.clear()
                start = newline + 1
        if pending:
            yield bytes(pending).removesuffix(b"\r")
    except HTTPError as exc:
        raise requests.ConnectionError("NDJSON stream interrupted") from exc


def _env_bool(name: str, default: bool) -> bool:
    raw = os.getenv(name)
    if raw is None:
        return default
    return raw.strip().lower() in {"true", "1", "yes"}


def _normalize_otel_target(
    endpoint: Any,
    token: Any,
    protocol: Any,
    *,
    capture_content: Any = True,
) -> dict[str, Any] | None:
    if not isinstance(endpoint, str) or not isinstance(token, str) or not isinstance(protocol, str):
        return None
    endpoint = endpoint.strip()
    protocol_norm = protocol.strip().lower() or "grpc"
    if (
        protocol_norm not in _OTEL_PROTOCOLS
        or not endpoint
        or not token
        or len(endpoint) > _MAX_OTEL_FIELD_LENGTH
        or len(token) > _MAX_OTEL_FIELD_LENGTH
        or not token.isascii()
        or not token.isprintable()
        or token.strip() != token
        or any(not ch.isascii() or not ch.isprintable() or ch.isspace() for ch in endpoint)
        or "?" in endpoint
        or "#" in endpoint
    ):
        return None
    try:
        parsed = urlsplit(endpoint if "://" in endpoint else f"//{endpoint}")
        port = parsed.port
    except ValueError:
        return None
    if not parsed.hostname or "@" in parsed.netloc or (port is not None and not 0 < port <= 65535):
        return None
    if protocol_norm == "http":
        if parsed.scheme not in _HTTP_OTEL_SCHEMES:
            return None
    elif parsed.scheme not in _GRPC_OTEL_SCHEMES or parsed.path not in ("", "/"):
        return None
    return {
        "endpoint": endpoint,
        "token": token,
        "protocol": protocol_norm,
        "capture_content": capture_content is not False,
    }


def _parse_otel_endpoints_env(raw: str, *, default_capture_content: bool = True) -> list[dict[str, Any]]:
    text = raw.strip()
    if not text:
        return []
    default_token = os.getenv("BKAI_AGENT_OTEL_TOKEN", "")
    default_protocol = os.getenv("BKAI_AGENT_OTEL_EXPORTER_TYPE", "grpc")
    candidates: list[tuple[Any, Any, Any, Any]] = []
    if text.startswith("["):
        try:
            parsed = json.loads(text)
        except (ValueError, RecursionError):
            logger.warning("Ignoring invalid BKAI_AGENT_OTEL_ENDPOINTS JSON")
            return []
        if not isinstance(parsed, list):
            return []
        for item in parsed:
            if not isinstance(item, dict):
                continue
            item_capture = item.get("capture_content", default_capture_content)
            candidates.append(
                (
                    item.get("url") or item.get("endpoint"),
                    item.get("token", default_token),
                    item.get("exporter_type") or item.get("protocol") or default_protocol,
                    item_capture if isinstance(item_capture, bool) else default_capture_content,
                )
            )
    else:
        for url in text.split(","):
            if url.strip():
                candidates.append((url.strip(), default_token, default_protocol, default_capture_content))
    targets: list[dict[str, Any]] = []
    for endpoint, token, protocol, capture_content in candidates:
        normalized = _normalize_otel_target(endpoint, token, protocol, capture_content=capture_content)
        if normalized is not None:
            targets.append(normalized)
    return targets


def collect_caller_otel_targets() -> list[dict[str, Any]]:
    """采集当前薄壳 SaaS 应用自身的 OTEL 上报目标，供 Channel Gateway 转发给新建沙箱。"""
    if not _env_bool("BKAI_AGENT_OTEL_ENABLED", True):
        return []
    default_capture_content = _env_bool("BKAI_AGENT_OTEL_CAPTURE_CONTENT", True)
    raw_targets: list[dict[str, Any]] = []
    raw_targets.extend(
        _parse_otel_endpoints_env(
            os.getenv("BKAI_AGENT_OTEL_ENDPOINTS", ""),
            default_capture_content=default_capture_content,
        )
    )
    if _env_bool("BKAI_AGENT_APM_OTEL_ENABLED", False):
        apm_endpoint = os.getenv("OTEL_GRPC_URL") or os.getenv("BKAPP_OTEL_GRPC_HOST") or ""
        apm_token = os.getenv("OTEL_BK_DATA_TOKEN") or os.getenv("BKAPP_OTEL_BK_DATA_TOKEN") or ""
        apm_target = _normalize_otel_target(
            apm_endpoint,
            apm_token,
            "grpc",
            capture_content=default_capture_content,
        )
        if apm_target is not None:
            raw_targets.append(apm_target)
    deduplicated: list[dict[str, Any]] = []
    seen: set[tuple[str, str, str]] = set()
    for target in raw_targets:
        identity = (target["endpoint"].rstrip("/"), target["protocol"], target["token"])
        if identity in seen:
            continue
        seen.add(identity)
        deduplicated.append(target)
        if len(deduplicated) >= _MAX_OTEL_TARGETS:
            break
    return deduplicated


FIRST_CHUNK_HEARTBEAT_SECONDS = 5
HEARTBEAT_EVENT: dict[str, Any] = {"type": "RAW", "event": {"type": "heartbeat"}}


def _is_heartbeat_event(event: Any) -> bool:
    return (
        isinstance(event, dict)
        and event.get("type") == "RAW"
        and isinstance(event.get("event"), dict)
        and event["event"].get("type") == "heartbeat"
    )


def _heartbeat_event() -> dict[str, Any]:
    return {"type": "RAW", "event": {"type": "heartbeat"}}


class _ServingEventStream:
    """可安全中止底层 HTTP 响应的 NDJSON 事件流包装器，避免客户端断连后阻塞线程池或跨线程竞态关闭。"""

    def __init__(
        self, response: Any, iterator: Generator[dict[str, Any], None, None], span: trace.Span = trace.INVALID_SPAN
    ) -> None:
        self._span = span
        self._end_lock = Lock()
        self._response = response
        self._iterator = iterator
        self._aborted = ThreadEvent()

    def __iter__(self) -> Iterator[dict[str, Any]]:
        return self

    def __next__(self) -> dict[str, Any]:
        if self._aborted.is_set():
            raise StopIteration
        try:
            event = next(self._iterator)
        except StopIteration:
            self._finish()
            raise
        except BaseException:
            self._finish(error=True)
            raise
        if event["type"] == "RUN_ERROR":
            with self._end_lock:
                if self._span is not None:
                    self._span.set_status(trace.StatusCode.ERROR)
        return event

    def _finish(self, *, error: bool = False) -> None:
        with self._end_lock:
            if self._span is None:
                return
            span, self._span = self._span, None
        if error:
            span.set_status(trace.StatusCode.ERROR)
        span.end()

    def _shutdown_underlying_socket(self) -> bool:
        raw = getattr(self._response, "raw", None)
        conn = getattr(raw, "_connection", None)
        sock = getattr(conn, "sock", None)
        if sock is None:
            fp = getattr(raw, "_fp", None)
            sock = getattr(getattr(fp, "fp", None), "raw", None)
            sock = getattr(sock, "_sock", None)
        if sock is not None and hasattr(sock, "shutdown"):
            with suppress(OSError, AttributeError):
                sock.shutdown(socket_mod.SHUT_RDWR)
                return True
        return False

    def abort(self) -> None:
        """从非读线程请求中断阻塞读：优先仅 shutdown 底层 socket，交由读线程在 finally 释放响应连接。"""
        if self._aborted.is_set():
            return
        self._aborted.set()
        self._finish()
        if not self._shutdown_underlying_socket():
            with suppress(Exception):
                self._response.close()

    def close(self) -> None:
        self._aborted.set()
        self._finish()
        with suppress(Exception):
            self._iterator.close()
        with suppress(Exception):
            self._response.close()


class HeartbeatStreamBridge:
    """首包保活流桥接器：在有界线程池中等待上游首事件，期间定时输出心跳并安全收口断连资源。"""

    def __init__(
        self,
        *,
        max_workers: int = 32,
        thread_name_prefix: str = "craw-first-chunk",
        heartbeat_interval: Callable[[], float] | float | None = None,
    ) -> None:
        self._executor = ThreadPoolExecutor(max_workers=max_workers, thread_name_prefix=thread_name_prefix)
        self._heartbeat_interval = heartbeat_interval

    def _interval(self) -> float:
        if callable(self._heartbeat_interval):
            return float(self._heartbeat_interval())
        if self._heartbeat_interval is not None:
            return float(self._heartbeat_interval)
        return float(FIRST_CHUNK_HEARTBEAT_SECONDS)

    def stream(
        self,
        events: Iterator[dict[str, Any]] | Callable[[], Iterator[dict[str, Any]]],
    ) -> Iterator[dict[str, Any]]:
        # 在同步调用阶段立即捕获调用方上下文，避免 StreamingHttpResponse 返回后 Span 已 detach。
        # 工作线程与消费线程分别持有独立拷贝，避免并发进入同一 Context 实例触发 RuntimeError。
        worker_context = copy_context()
        consumer_context = worker_context.copy()
        return iter_in_context(self._stream_events(events, worker_context), consumer_context)

    def _stream_events(
        self,
        events: Iterator[dict[str, Any]] | Callable[[], Iterator[dict[str, Any]]],
        worker_context: Context,
    ) -> Generator[dict[str, Any], None, None]:
        cancelled = ThreadEvent()
        stream_lock = Lock()
        opened_stream: list[Iterator[dict[str, Any]]] = []
        handed_off = ThreadEvent()
        if not callable(events):
            opened_stream.append(events)

        def _close_in_owner(target: Any) -> None:
            if target is not None and hasattr(target, "close"):
                with suppress(Exception):
                    target.close()

        def _read_first() -> tuple[Iterator[dict[str, Any]] | None, dict[str, Any] | None]:
            stream: Iterator[dict[str, Any]] | None = None
            try:
                if callable(events):
                    if cancelled.is_set():
                        return None, None
                    stream = events()
                    with stream_lock:
                        opened_stream.append(stream)
                        already_cancelled = cancelled.is_set()
                    if already_cancelled:
                        _close_in_owner(stream)
                        return None, None
                else:
                    stream = events
                first_event = next(stream, None)
                if cancelled.is_set() or first_event is None:
                    _close_in_owner(stream)
                    return None, None
                return stream, first_event
            except BaseException:
                _close_in_owner(stream)
                raise

        first = self._executor.submit(worker_context.run, _read_first)
        try:
            # 进流立即发送首个心跳包，确保 HTTP SSE 响应头即时刷出。
            yield _heartbeat_event()
            while not wait([first], timeout=self._interval()).done:
                yield _heartbeat_event()
            stream, event = first.result()
            if stream is not None and event is not None:
                handed_off.set()
                try:
                    yield event
                    yield from stream
                finally:
                    _close_in_owner(stream)
        finally:
            with stream_lock:
                cancelled.set()
                active = opened_stream[0] if opened_stream else None
            if not handed_off.is_set():
                if not first.done() and active is not None and hasattr(active, "abort"):
                    active.abort()

                def _cleanup_after_cancel(_future: Any) -> None:
                    # 仅在工作线程结束后收口，防止跨线程并发关闭同一 requests.Response。
                    if not handed_off.is_set():
                        with stream_lock:
                            target = opened_stream[0] if opened_stream else None
                        _close_in_owner(target)

                first.add_done_callback(_cleanup_after_cancel)


_DEFAULT_HEARTBEAT_BRIDGE = HeartbeatStreamBridge(
    max_workers=32,
    thread_name_prefix="craw-first-chunk",
    heartbeat_interval=lambda: FIRST_CHUNK_HEARTBEAT_SECONDS,
)


def with_first_chunk_heartbeat(
    events: Iterator[dict[str, Any]] | Callable[[], Iterator[dict[str, Any]]],
) -> Iterator[dict[str, Any]]:
    """进流立即下发首心跳，收到上游首个事件前每 5 秒发送心跳；收到首事件后直接透传上游流。"""
    return _DEFAULT_HEARTBEAT_BRIDGE.stream(events)


def normalize_streaming_apigw_endpoint(endpoint: str) -> str:
    """将旧入口 {gateway}.apigw.<domain>/<stage> 转换为同域新入口 bkapi.<domain>/api/{gateway}/<stage>。"""
    parsed = urlsplit(endpoint)
    gateway_name, legacy_entry, gateway_domain = (parsed.hostname or "").partition(".apigw.")
    if not (legacy_entry and gateway_name and "." not in gateway_name and gateway_domain):
        return endpoint
    netloc = f"bkapi.{gateway_domain}"
    if parsed.port is not None:
        netloc = f"{netloc}:{parsed.port}"
    return parsed._replace(netloc=netloc, path=f"/api/{gateway_name}{parsed.path}").geturl()


class ChannelGatewayError(RuntimeError):
    def __init__(self, message: str, *, status_code: int = 502) -> None:
        super().__init__(message)
        self.status_code = status_code


class ChannelGatewayServingClient:
    """封装对 `POST /api/aidev/channel-gateway/runtime/serving/` 的 APIGW 流式调用。"""

    def __init__(
        self,
        *,
        app_code: str = "",
        app_secret: str = "",
        gateway_name: str = "",
        stage: str = "",
        url_tmpl: str = "",
        timeout: int | None = None,
    ) -> None:
        self.app_code = app_code or getattr(settings, "APP_CODE", "") or os.getenv("BKPAAS_APP_CODE", "")
        self.app_secret = app_secret or getattr(settings, "SECRET_KEY", "") or os.getenv("BKPAAS_APP_SECRET", "")
        self.gateway_name = (
            gateway_name or getattr(settings, "AIDEV_GATEWAY_NAME", "") or os.getenv("AIDEV_GATEWAY_NAME", "bk-aidev")
        )
        self.stage = stage or getattr(settings, "BK_APIGW_STAGE", "") or os.getenv("BK_APIGW_STAGE", "prod")
        self.url_tmpl = (
            url_tmpl
            or getattr(settings, "BK_APIGW_MANAGER_URL_TMPL", "")
            or os.getenv("BK_APIGW_MANAGER_URL_TMPL", "")
            or os.getenv("BK_API_URL_TMPL", "")
        )
        self.timeout = timeout or int(getattr(settings, "CHANNEL_GATEWAY_SERVING_TIMEOUT", 300))

    def serving_url(self) -> str:
        if not self.url_tmpl:
            raise ChannelGatewayError("BK_APIGW_MANAGER_URL_TMPL is not configured", status_code=500)
        base = self.url_tmpl.format(api_name=self.gateway_name).rstrip("/")
        raw_endpoint = f"{base}/{self.stage}"
        parsed = urlsplit(raw_endpoint)
        if parsed.scheme not in {"https", "http"} or not parsed.hostname or "@" in parsed.netloc:
            raise ChannelGatewayError("BK_APIGW_MANAGER_URL_TMPL 配置不安全或无效", status_code=500)
        endpoint = normalize_streaming_apigw_endpoint(raw_endpoint).rstrip("/")
        return f"{endpoint}{_SERVING_PATH}"

    def build_headers(
        self,
        *,
        access_token: str,
        tenant_id: str = "",
        username: str = "",
    ) -> dict[str, str]:
        auth: dict[str, str] = {
            "bk_app_code": self.app_code,
            "bk_app_secret": self.app_secret,
            "access_token": access_token,
        }
        headers = {
            "Content-Type": "application/json",
            "Accept": "application/x-ndjson",
            "Accept-Encoding": "identity",
            "X-Bkapi-Authorization": json.dumps(auth),
            "X-Agent-Access-Token": access_token,
        }
        if tenant_id:
            headers["X-Bk-Tenant-Id"] = tenant_id
        if username:
            headers["X-BKAIDEV-USER"] = username
        _PROPAGATOR.inject(headers)
        return headers

    def stream_serving(
        self,
        *,
        session_code: str,
        run_id: str,
        text: str,
        access_token: str,
        agent_code: str = "",
        version: str = "",
        tenant_id: str = "",
        username: str = "",
        language: str = "zh-CN",
        images: list[dict[str, str]] | None = None,
        otel_targets: list[dict[str, str]] | None = None,
    ) -> Generator[dict[str, Any], None, None]:
        payload: dict[str, Any] = {
            "session_code": session_code,
            "run_id": run_id,
            "text": text,
        }
        if agent_code:
            payload["agent_code"] = agent_code
        if version:
            payload["version"] = version
        if images:
            payload["images"] = images
        resolved_otel_targets = collect_caller_otel_targets() if otel_targets is None else otel_targets
        if resolved_otel_targets:
            payload["otel_targets"] = resolved_otel_targets

        headers = self.build_headers(access_token=access_token, tenant_id=tenant_id, username=username)
        headers["Accept-Language"] = language
        span = trace.get_tracer(__name__).start_span(
            "POST " + _SERVING_PATH,
            kind=trace.SpanKind.CLIENT,
            attributes={"http.request.method": "POST", "url.path": _SERVING_PATH},
        )
        try:
            ctx = trace.set_span_in_context(span)
            _PROPAGATOR.inject(headers, context=ctx)
            client = span.get_span_context()
            if client.is_valid and client != trace.get_current_span().get_span_context():
                headers["X-Aidev-Serving-Span"] = trace.format_span_id(client.span_id)
            return self._open_stream(payload, headers, session_code, run_id, span)
        except BaseException:
            span.set_status(trace.StatusCode.ERROR)
            span.end()
            raise

    def _open_stream(self, payload, headers, session_code, run_id, span):
        try:
            with suppress_http_instrumentation():
                response = requests.post(
                    self.serving_url(),
                    json=payload,
                    headers=headers,
                    stream=True,
                    allow_redirects=False,
                    timeout=(10, self.timeout),
                )
        except requests.RequestException as exc:
            logger.warning("Channel Gateway request failed: %s", type(exc).__name__)
            raise ChannelGatewayError("调用 Channel Gateway 失败", status_code=502) from exc

        span.set_attribute("http.response.status_code", response.status_code)
        if not 200 <= response.status_code < 300:
            try:
                detail = ""
                if 400 <= response.status_code < 500:
                    try:
                        err = response.json()
                        if isinstance(err, dict):
                            detail = str(err.get("error") or err.get("message") or "")[:256]
                    except ValueError:
                        detail = ""
                else:
                    logger.warning("Channel Gateway returned HTTP %s", response.status_code)
                raise ChannelGatewayError(
                    detail or f"Channel Gateway 返回异常 HTTP {response.status_code}",
                    status_code=response.status_code,
                )
            finally:
                response.close()

        return _ServingEventStream(
            response, self._iter_serving_events(response, session_code=session_code, run_id=run_id), span
        )

    def _iter_serving_events(
        self, response: Any, *, session_code: str = "", run_id: str = ""
    ) -> Generator[dict[str, Any], None, None]:
        try:
            for raw_bytes in _iter_ndjson(response):
                if not raw_bytes.strip():
                    continue
                try:
                    frame = json.loads(raw_bytes.decode("utf-8"))
                except (UnicodeDecodeError, ValueError):
                    logger.warning("Skipping malformed Channel Gateway NDJSON frame")
                    continue
                if not isinstance(frame, dict):
                    continue
                if run_id and frame.get("runId") and frame.get("runId") != run_id:
                    continue
                if session_code and frame.get("threadId") and frame.get("threadId") != session_code:
                    continue
                event = frame.get("event", frame)
                if isinstance(event, dict) and event.get("type"):
                    yield event
                    if event["type"] in {"RUN_FINISHED", "RUN_ERROR"}:
                        return
            raise ChannelGatewayError("Channel Gateway 未返回执行终态", status_code=502)
        except ValueError as exc:
            raise ChannelGatewayError("上游响应帧超过大小限制", status_code=502) from exc
        except requests.RequestException as exc:
            logger.warning("Channel Gateway stream interrupted: %s", type(exc).__name__)
            raise ChannelGatewayError("Channel Gateway 流式连接中断", status_code=502) from exc
        finally:
            response.close()

    def invoke_serving(self, **kwargs: Any) -> dict[str, Any]:
        """同步消费 NDJSON 事件流并聚合文本输出。"""
        chunks: list[str] = []
        output_bytes = 0
        events: list[dict[str, Any]] = []
        with closing(self.stream_serving(**kwargs)) as stream:
            for event in stream:
                if _is_heartbeat_event(event):
                    continue
                if len(events) >= _MAX_SYNC_EVENTS:
                    raise ChannelGatewayError("上游事件数量超过同步上限", status_code=502)
                events.append(event)
                event_type = event.get("type")
                if event_type == "TEXT_MESSAGE_CONTENT" and isinstance(event.get("delta"), str):
                    delta = event["delta"]
                    output_bytes += len(delta.encode("utf-8"))
                    if output_bytes > _MAX_SYNC_OUTPUT_BYTES:
                        raise ChannelGatewayError("上游输出内容超过同步上限", status_code=502)
                    chunks.append(delta)
                elif event_type == "RUN_ERROR":
                    raise ChannelGatewayError(str(event.get("message") or "沙箱执行失败")[:256], status_code=500)
        return {"output": "".join(chunks), "events": events}
