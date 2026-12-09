# -*- coding: utf-8 -*-
"""薄壳 SaaS 直连平台 Channel Gateway APIGW 的正式会话客户端。"""

from __future__ import annotations

import json
import os
from collections.abc import Generator, Iterator
from concurrent.futures import ThreadPoolExecutor, wait
from contextvars import copy_context
from typing import Any

import requests
from django.conf import settings
from opentelemetry.trace.propagation.tracecontext import TraceContextTextMapPropagator

_PROPAGATOR = TraceContextTextMapPropagator()
_SERVING_PATH = "/api/aidev/channel-gateway/runtime/serving/"


FIRST_CHUNK_HEARTBEAT_SECONDS = 5


def with_first_chunk_heartbeat(events: Generator[dict[str, Any], None, None]) -> Iterator[dict[str, Any]]:
    """等待网关首个事件时发送 AG-UI 心跳；后续事件由请求线程直接读取。"""
    with_context = copy_context()
    executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="craw-first-chunk")
    first = executor.submit(with_context.run, next, events, None)
    executor.shutdown(wait=False)
    try:
        while not wait([first], timeout=FIRST_CHUNK_HEARTBEAT_SECONDS).done:
            yield {"type": "RAW", "event": {"type": "heartbeat"}}
        event = first.result()
        if event is not None:
            yield event
            yield from events
    finally:
        # 客户端可能在首包前断开；等正在执行的 next 返回后再关闭上游。
        first.add_done_callback(lambda _: events.close())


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
        return f"{base}/{self.stage}{_SERVING_PATH}"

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

        headers = self.build_headers(access_token=access_token, tenant_id=tenant_id, username=username)
        try:
            response = requests.post(
                self.serving_url(),
                json=payload,
                headers=headers,
                stream=True,
                allow_redirects=False,
                timeout=(10, self.timeout),
            )
        except requests.RequestException as exc:
            raise ChannelGatewayError(f"调用 Channel Gateway 失败: {exc}", status_code=502) from exc

        if not 200 <= response.status_code < 300:
            try:
                detail = ""
                try:
                    err = response.json()
                    if isinstance(err, dict):
                        detail = str(err.get("error") or err.get("message") or "")
                except ValueError:
                    detail = (response.text or "")[:256]
                raise ChannelGatewayError(
                    detail or f"Channel Gateway 返回异常 HTTP {response.status_code}",
                    status_code=response.status_code,
                )
            finally:
                response.close()

        return self._iter_serving_events(response, session_code=session_code, run_id=run_id)

    def _iter_serving_events(
        self, response: Any, *, session_code: str = "", run_id: str = ""
    ) -> Generator[dict[str, Any], None, None]:
        try:
            for raw_line in response.iter_lines(decode_unicode=True):
                if not raw_line or not raw_line.strip():
                    # 忽略冷启动保活空行
                    continue
                try:
                    frame = json.loads(raw_line)
                except ValueError:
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
        except requests.RequestException as exc:
            raise ChannelGatewayError(f"Channel Gateway 流式连接中断: {exc}", status_code=502) from exc
        finally:
            response.close()

    def invoke_serving(self, **kwargs: Any) -> dict[str, Any]:
        """同步消费 NDJSON 事件流并聚合文本输出。"""
        chunks: list[str] = []
        events: list[dict[str, Any]] = []
        for event in self.stream_serving(**kwargs):
            events.append(event)
            event_type = event.get("type")
            if event_type == "TEXT_MESSAGE_CONTENT" and isinstance(event.get("delta"), str):
                chunks.append(event["delta"])
            elif event_type == "RUN_ERROR":
                raise ChannelGatewayError(str(event.get("message") or "沙箱执行失败"), status_code=500)
        return {"output": "".join(chunks), "events": events}
