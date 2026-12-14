"""引擎无关的本地回环模型代理：持有蓝鲸平台凭据、透传 W3C Trace，不将密钥暴露给引擎子进程。"""

from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from urllib.parse import urlsplit

import httpx
from aiohttp import web
from opentelemetry import trace
from opentelemetry.context import Context, get_value
from opentelemetry.trace.propagation.tracecontext import TraceContextTextMapPropagator

from ...api.base import _is_blocked_local_host
from ...packages import handoff_v1
from ...packages.turn_model import SESSION_MODEL
from ...protocols.models import Settings, gateway_headers

DEFAULT_SESSION_HEADER = "X-AIDev-Runtime-Session"
_PROPAGATOR = TraceContextTextMapPropagator()
_REQUEST_MAX_BYTES = 16 * 1024 * 1024
_TRACER = trace.get_tracer(__name__)


@dataclass(frozen=True)
class ModelRoute:
    settings: Settings
    model: str
    trace_parent: Callable[[str], Context | None] | None = None
    token_provider: Callable[[], str] | None = None
    extra_headers: dict[str, str] = field(default_factory=dict)
    span_name: str | None = None
    model_parent: Callable[[int], Context | None] | None = None
    expected_prompt: str | None = field(default=None, repr=False)


def _system_prompt_matches(messages: object, expected: str) -> bool:
    """只在系统指令中匹配本代 Prompt，历史回复和用户输入不能作为生效证据。"""
    if not isinstance(messages, list):
        return False
    for message in messages:
        if not isinstance(message, dict) or message.get("role") not in ("system", "developer"):
            continue
        content = message.get("content")
        if isinstance(content, list):
            content = "".join(
                part["text"]
                for part in content
                if isinstance(part, dict) and part.get("type") == "text" and isinstance(part.get("text"), str)
            )
        if isinstance(content, str) and expected in content:
            return True
    return False


def upstream_chat_url(settings: Settings) -> str:
    value: object = None
    if settings.openclaw_model_provider:
        models_cfg = settings.native_config.get("models")
        providers = models_cfg.get("providers") if isinstance(models_cfg, dict) else None
        provider = providers.get(settings.openclaw_model_provider) if isinstance(providers, dict) else None
        if isinstance(provider, dict):
            value = provider.get("baseUrl")
    if value is None:
        model = settings.native_config.get("model")
        value = model.get("base_url") if isinstance(model, dict) else None
    parsed = urlsplit(value) if isinstance(value, str) else None
    try:
        port = parsed.port if parsed is not None else None
    except ValueError:
        parsed = None
        port = None
    if (
        parsed is None
        or parsed.scheme != "https"
        or not parsed.hostname
        or "@" in parsed.netloc
        or parsed.username
        or parsed.password
        or parsed.query
        or parsed.fragment
        or (port is not None and not 1 <= port <= 65535)
        or _is_blocked_local_host(parsed.hostname)
    ):
        raise ValueError("Platform model proxy requires a trusted HTTPS model gateway")
    return value.rstrip("/") + "/chat/completions"


class PlatformModelProxy:
    def __init__(
        self,
        client: httpx.AsyncClient,
        endpoint: str,
        *,
        session_header: str | None = DEFAULT_SESSION_HEADER,
    ):
        self.client = client
        self.endpoint = endpoint
        self.session_header = session_header
        self.route: ModelRoute | None = None

    async def models(self, _request):
        return web.json_response(
            {"object": "list", "data": ([{"id": self.route.model, "object": "model"}] if self.route else [])}
        )

    async def chat(self, request: web.Request) -> web.StreamResponse:
        route = self.route
        if route is None:
            raise web.HTTPServiceUnavailable()
        try:
            body = await request.json()
        except (ValueError, RecursionError):
            raise web.HTTPBadRequest() from None
        if not isinstance(body, dict):
            raise web.HTTPForbidden()
        settings = route.settings
        allowed_models = {route.model}
        if settings.openclaw_model_provider:
            allowed_models.add(f"{settings.openclaw_model_provider}/{route.model}")
        if settings.platform_model or settings.hermes_platform_model:
            allowed_models.add(f"bkaidev/{route.model}")
        requested_model = body.get("model")
        if requested_model not in allowed_models:
            raise web.HTTPForbidden()

        if self.session_header:
            if route.trace_parent is None:
                raise web.HTTPForbidden()
            parent = route.trace_parent(request.headers.get(self.session_header, ""))
            if parent is None or not trace.get_current_span(parent).get_span_context().is_valid:
                raise web.HTTPForbidden()
        elif route.model_parent is not None:
            # 引擎传入的 traceparent 仅作关联提示，禁止直接采用外部 span ID。
            hint = _PROPAGATOR.extract({"traceparent": request.headers.get("traceparent", "")}, context=Context())
            parent = route.model_parent(trace.get_current_span(hint).get_span_context().trace_id)
            if parent is None:
                # OpenClaw 会把 403 记为供应商鉴权失败，连带冷却下一轮。
                # 本地缺少可绑定的轮次时仍拒绝请求，不读取凭据或访问上游。
                raise web.HTTPBadRequest(text="No matching active turn")
        elif route.trace_parent is not None:
            # 绑定活跃 turn 上下文：空闲期拒绝沙箱内旁路模型调用，且不盲信子进程伪造 traceparent。
            parent = route.trace_parent("")
            if parent is None or not trace.get_current_span(parent).get_span_context().is_valid:
                raise web.HTTPForbidden()
        else:
            incoming = {key: request.headers[key] for key in ("traceparent", "tracestate") if key in request.headers}
            parent = _PROPAGATOR.extract(incoming) if incoming else None

        if route.expected_prompt and parent is not None:
            span = trace.get_current_span(parent)
            if span.is_recording():
                # 仅记录本轮最近一次请求的布尔结果。不改写、不记录消息或提示词。
                span.set_attribute(
                    "aidev.config.prompt_matched", _system_prompt_matches(body.get("messages"), route.expected_prompt)
                )
        token = route.token_provider() if route.token_provider is not None else settings.access_token.get_secret_value()
        headers = gateway_headers(settings.agent_app_code, settings.tenant_id, token)
        headers["Authorization"] = "Bearer " + token
        headers["Accept-Encoding"] = "identity"
        for key, value in route.extra_headers.items():
            headers[key] = value

        # 引擎只可请求已配置的入口；只从本地活跃轮次取覆盖值，不信任引擎的请求头或模型名。
        selected = get_value(SESSION_MODEL, parent) if route.model_parent and parent is not None else None
        model = selected or route.model
        if selected:
            headers["X-Model-Name"] = selected
        if model != requested_model:
            body = {**body, "model": model}

        async def _forward(active_span: trace.Span | None) -> web.StreamResponse:
            if active_span is not None:
                _PROPAGATOR.inject(headers)
            elif parent is not None and trace.get_current_span(parent).get_span_context().is_valid:
                _PROPAGATOR.inject(headers, context=parent)

            response = None
            try:
                async with self.client.stream("POST", self.endpoint, json=body, headers=headers) as upstream:
                    if active_span is not None:
                        active_span.set_attribute("http.response.status_code", upstream.status_code)
                        if upstream.status_code >= 400:
                            active_span.set_status(trace.Status(trace.StatusCode.ERROR, f"HTTP {upstream.status_code}"))
                    if upstream.is_redirect:
                        raise web.HTTPBadGateway()
                    resp_headers = {"Cache-Control": "no-store"}
                    for name in ("Content-Type", "Retry-After"):
                        if value := upstream.headers.get(name):
                            resp_headers[name] = value
                    response = web.StreamResponse(status=upstream.status_code, headers=resp_headers)
                    await response.prepare(request)
                    async for chunk in upstream.aiter_bytes():
                        await response.write(chunk)
                    await response.write_eof()
                    return response
            except (httpx.HTTPError, ConnectionError):
                if active_span is not None:
                    active_span.set_status(trace.Status(trace.StatusCode.ERROR, "upstream_error"))
                if response is not None and response.prepared:
                    # A partial SSE stream must close, not be replaced by a misleading success/error envelope.
                    if request.transport is not None:
                        request.transport.close()
                    return response
                raise web.HTTPBadGateway() from None

        if route.span_name:
            with _TRACER.start_as_current_span(
                route.span_name,
                context=parent,
                attributes={"aidev.engine": settings.engine.value, "gen_ai.request.model": model},
            ) as span:
                return await _forward(span)
        return await _forward(None)


def proxy_application(proxy: PlatformModelProxy) -> web.Application:
    app = web.Application(client_max_size=_REQUEST_MAX_BYTES)
    app.router.add_get("/v1/models", proxy.models)
    app.router.add_post("/v1/chat/completions", proxy.chat)
    return app


@asynccontextmanager
async def serve_model_proxy(
    endpoint: str,
    port: int = 0,
    *,
    session_header: str | None = DEFAULT_SESSION_HEADER,
) -> AsyncIterator[tuple[PlatformModelProxy, str]]:
    timeout = httpx.Timeout(300, connect=5)
    async with httpx.AsyncClient(follow_redirects=False, trust_env=False, timeout=timeout) as client:
        proxy = PlatformModelProxy(client, endpoint, session_header=session_header)
        runner = web.AppRunner(proxy_application(proxy), access_log=None, shutdown_timeout=2)
        try:
            await runner.setup()
            await handoff_v1.listen(runner, "model", port)
            host, bound_port = runner.addresses[0]
            yield proxy, f"http://{host}:{bound_port}/v1"
        finally:
            await runner.cleanup()
