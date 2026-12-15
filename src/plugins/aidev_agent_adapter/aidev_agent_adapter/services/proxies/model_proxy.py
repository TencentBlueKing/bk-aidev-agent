"""引擎无关的本地回环模型代理：持有蓝鲸平台凭据、透传 W3C Trace，不将密钥暴露给引擎子进程。"""

from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager, nullcontext
from dataclasses import dataclass, field
from urllib.parse import urlsplit

import httpx
from aiohttp import web
from opentelemetry import trace
from opentelemetry.context import Context, get_value
from opentelemetry.trace.propagation.tracecontext import TraceContextTextMapPropagator

from .model_fallback import FALLBACK_CANDIDATE_STATUSES, failure_reason, resolve_fallback
from ...api.base import _is_blocked_local_host
from ...packages import handoff_v1
from ...packages.turn_model import SESSION_MODEL
from ...protocols.models import GenerationOptions, Settings, gateway_headers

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
    fallback_model: str | None = None
    generation_options: GenerationOptions = field(default_factory=GenerationOptions)

    def auth_headers(self) -> dict[str, str]:
        token = (
            self.token_provider() if self.token_provider is not None else self.settings.access_token.get_secret_value()
        )
        headers = gateway_headers(self.settings.agent_app_code, self.settings.tenant_id, token)
        headers["Authorization"] = "Bearer " + token
        return headers

    @property
    def refresh_draft(self) -> bool:
        settings = self.settings
        return (
            settings.version == "draft"
            and settings.generation > 0
            and bool(settings.openclaw_model_provider or settings.platform_model or settings.hermes_platform_model)
        )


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
        body.pop("fallback_model", None)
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
        # 引擎只可请求已配置的入口；只从本地活跃轮次取覆盖值，不信任引擎的请求头或模型名。
        selected = get_value(SESSION_MODEL, parent) if route.model_parent and parent is not None else None
        # 同一请求的主备尝试共享入口快照。避免同时发送两种互斥的长度字段。
        options = route.generation_options
        if options.temperature is not None:
            body["temperature"] = options.temperature
        if options.max_tokens is not None:
            body.pop("max_completion_tokens", None)
            body["max_tokens"] = options.max_tokens
        model = selected or route.model
        can_switch = not selected and bool(route.fallback_model or route.refresh_draft)
        engine_span = (
            _TRACER.start_as_current_span(
                route.span_name,
                context=parent,
                attributes={"aidev.engine": settings.engine.value, "gen_ai.request.model": model},
            )
            if route.span_name
            else nullcontext()
        )
        with engine_span as engine:
            context = None if route.span_name else parent
            for attempt in (0, 1):
                attempt_span = (
                    _TRACER.start_as_current_span(
                        "adapter.model.request",
                        context=context,
                        kind=trace.SpanKind.CLIENT,
                        attributes={"gen_ai.request.model": model},
                        record_exception=False,
                        set_status_on_exception=False,
                    )
                    if can_switch
                    else nullcontext()
                )
                with attempt_span as span:
                    outgoing = {
                        **route.extra_headers,
                        **route.auth_headers(),
                        "Accept-Encoding": "identity",
                        "X-Model-Name": model,
                    }
                    _PROPAGATOR.inject(outgoing, context=None if span or engine else parent)
                    result = await self._forward(
                        request,
                        route,
                        {**body, "model": model},
                        outgoing,
                        span or engine,
                        can_switch and attempt == 0,
                    )
                    if isinstance(result, web.StreamResponse):
                        if engine is not None and span is not None:
                            engine.set_attribute("http.response.status_code", result.status)
                            if result.status >= 400:
                                engine.set_status(trace.Status(trace.StatusCode.ERROR, "upstream_error"))
                        return result
                    model = result
        raise web.HTTPBadGateway()

    async def _forward(
        self,
        request: web.Request,
        route: ModelRoute,
        body: dict,
        headers: dict,
        span: trace.Span | None,
        can_switch: bool,
    ) -> web.StreamResponse | str:
        """返回已转发的响应，或在尚未提交任何响应时返回唯一授权的下一跳模型。"""

        async def fallback(reason: str) -> str | None:
            if request.transport is None or request.transport.is_closing():
                return None
            target = await resolve_fallback(
                self.client,
                self.endpoint,
                route,
                body,
                headers,
            )
            if target and request.transport is not None and not request.transport.is_closing() and self.route is route:
                with _TRACER.start_as_current_span(
                    "adapter.model.fallback", attributes={"aidev.reason": reason, "gen_ai.request.model": target}
                ):
                    return target
            return None

        response = None
        try:
            async with self.client.stream("POST", self.endpoint, json=body, headers=headers) as upstream:
                status = upstream.status_code
                if span is not None:
                    span.set_attribute("http.response.status_code", status)
                if span is not None and status >= 400:
                    span.set_status(trace.Status(trace.StatusCode.ERROR, f"HTTP {status}"))
                if upstream.is_redirect:
                    if span is not None:
                        span.set_status(trace.Status(trace.StatusCode.ERROR, "redirect"))
                    raise web.HTTPBadGateway()
                chunks = upstream.aiter_bytes()
                prefix = bytearray()
                if can_switch and status in FALLBACK_CANDIDATE_STATUSES:
                    # 只检查小型错误响应。大响应和不允许降级的错误原样转发。
                    can_switch = False
                    async for chunk in chunks:
                        prefix.extend(chunk)
                        if len(prefix) > 16384:
                            break
                    else:
                        reason = failure_reason(status, prefix)
                        if reason and (target := await fallback(reason)):
                            return target
                elif can_switch and upstream.is_success:
                    # 首块到达后才提交响应头，之后即使 SSE 断流也绝不重复请求。
                    prefix.extend(await anext(chunks, b""))
                resp_headers = {"Cache-Control": "no-store"}
                for name in ("Content-Type", "Retry-After"):
                    if value := upstream.headers.get(name):
                        resp_headers[name] = value
                response = web.StreamResponse(status=status, headers=resp_headers)
                await response.prepare(request)
                if prefix:
                    await response.write(prefix)
                async for chunk in chunks:
                    await response.write(chunk)
                await response.write_eof()
                return response
        except (httpx.HTTPError, ConnectionError) as exc:
            if span is not None:
                span.set_status(trace.Status(trace.StatusCode.ERROR, "upstream_error"))
            if response is not None and response.prepared:
                if request.transport is not None:
                    request.transport.close()
                return response
            if (
                not can_switch
                or response is not None
                or not isinstance(exc, (httpx.ConnectError, httpx.ConnectTimeout, httpx.ReadTimeout))
            ):
                raise web.HTTPBadGateway() from None
            if target := await fallback(
                "first_byte_timeout" if isinstance(exc, httpx.ReadTimeout) else "connect_error"
            ):
                return target
            raise web.HTTPBadGateway() from None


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
