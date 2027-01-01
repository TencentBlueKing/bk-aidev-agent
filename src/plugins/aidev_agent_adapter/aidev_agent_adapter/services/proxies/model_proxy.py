"""引擎无关的本地回环模型代理：持有蓝鲸平台凭据、透传 W3C Trace，不将密钥暴露给引擎子进程。"""

import asyncio
import time
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager, nullcontext
from dataclasses import dataclass, field
from urllib.parse import urlsplit

import httpx
from aiohttp import web
from opentelemetry import trace
from opentelemetry.context import Context, get_value
from opentelemetry.trace.propagation.tracecontext import TraceContextTextMapPropagator

from .chat_telemetry import ChatResponseObserver, extract_request_telemetry
from .model_fallback import FALLBACK_CANDIDATE_STATUSES, failure_reason, resolve_fallback
from ...api.base import _is_blocked_local_host
from ...enums import EngineType
from ...packages import handoff_v1
from ...packages.framework_prompt import apply_framework_prompt
from ...packages.turn_model import SESSION_MODEL
from ...protocols.models import GenerationOptions, Settings, gateway_headers
from ...telemetry import otel
from ...telemetry.genai_contract import (
    CHAT_SPAN_NAME,
    MODEL_PROXY_SCOPE_NAME,
    build_subject_attributes,
    safe_error_type,
)
from ...telemetry.turn_context import TurnTelemetryState, get_turn_telemetry

DEFAULT_SESSION_HEADER = "X-AIDev-Runtime-Session"
_PROPAGATOR = TraceContextTextMapPropagator()
_REQUEST_MAX_BYTES = 16 * 1024 * 1024
_TRACER = trace.get_tracer(MODEL_PROXY_SCOPE_NAME)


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
    agent_id: str | None = None
    agent_name: str | None = None

    pending: set[asyncio.Task] = field(default_factory=set, compare=False, repr=False)

    async def retire(self, proxy):
        if proxy.route is self:
            proxy.route = None
        if self.pending:
            _, remaining = await asyncio.wait(self.pending, timeout=2)
            for task in remaining:
                task.cancel()
            await asyncio.gather(*remaining, return_exceptions=True)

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


def _set_span_attributes(span: trace.Span | None, attributes: dict) -> None:
    if span is None or not span.is_recording():
        return
    for key, value in attributes.items():
        if value is not None:
            span.set_attribute(key, value)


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
        task = asyncio.current_task()
        route.pending.add(task)
        try:
            return await self._chat(request, route)
        finally:
            route.pending.discard(task)

    async def _chat(self, request: web.Request, route: ModelRoute) -> web.StreamResponse:
        received_ns = time.time_ns()
        try:
            body = await request.json()
        except (ValueError, RecursionError):
            raise web.HTTPBadRequest() from None
        if self.route is not route:
            raise web.HTTPServiceUnavailable()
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

        prompt_bound = True
        if self.session_header:
            if route.trace_parent is None:
                raise web.HTTPForbidden()
            parent = route.trace_parent(request.headers.get(self.session_header, ""))
            if parent is None or not trace.get_current_span(parent).get_span_context().is_valid:
                raise web.HTTPForbidden()
        elif route.model_parent is not None:
            # 优先使用可验证的显式 session header 精确归属；否则以 traceparent 作关联提示，禁止直接采用外部 span ID。
            parent = None
            session_hint = request.headers.get(DEFAULT_SESSION_HEADER, "")
            if settings.engine == EngineType.OPENCODE:
                # OpenCode 使用自己的 traceparent。只认活跃 ACP 会话，不用可能共享的缓存亲和键。
                hints = request.headers.getall("X-Opencode-Session-Id", []) + request.headers.getall(
                    DEFAULT_SESSION_HEADER, []
                )
                if hints and (not hints[0] or len(set(hints)) != 1):
                    raise web.HTTPBadRequest(text="Conflicting session hints")
                if hints:
                    session_hint = hints[0]
            if session_hint and route.trace_parent is not None:
                candidate = route.trace_parent(session_hint)
                if candidate is not None and trace.get_current_span(candidate).get_span_context().is_valid:
                    parent = candidate
            if session_hint and parent is None and settings.engine == EngineType.OPENCODE:
                # 迟到的显式会话不能借用仅剩的另一轮上下文。
                if DEFAULT_SESSION_HEADER in request.headers or route.model_parent(0) is None:
                    raise web.HTTPBadRequest(text="No matching active session")
                # 原生子会话也可能不在 ACP 注册表。保留已有活跃期转发行为，但隔离归属。
                parent = Context()
            if parent is None:
                hint = _PROPAGATOR.extract({"traceparent": request.headers.get("traceparent", "")}, context=Context())
                hint_id = trace.get_current_span(hint).get_span_context().trace_id
                parent = route.model_parent(hint_id)
                # 代理允许在单轮时归属遥测，但迟到或冲突的标识不能获取另一会话的目录。
                prompt_bound = not session_hint and (
                    "traceparent" not in request.headers
                    or (
                        parent is not None
                        and hint_id
                        and trace.get_current_span(parent).get_span_context().trace_id == hint_id
                    )
                )
            if settings.engine == EngineType.OPENCLAW and (
                not prompt_bound or parent is None or not trace.get_current_span(parent).get_span_context().is_valid
            ):
                raise web.HTTPBadRequest(text="No matching active turn")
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
        if parent is not None and prompt_bound:
            apply_framework_prompt(body.get("messages"), parent)
        # 引擎只可请求已配置的入口；只从本地活跃轮次取覆盖值，不信任引擎的请求头或模型名。
        selected = get_value(SESSION_MODEL, parent) if route.model_parent and parent is not None else None
        # 同一请求的主备尝试共享入口快照。避免同时发送两种互斥的长度字段。
        options = route.generation_options
        if options.temperature is not None:
            body["temperature"] = options.temperature
        if options.max_tokens is not None:
            body.pop("max_completion_tokens", None)
            body["max_tokens"] = options.max_tokens
        entry_model = selected or route.model
        model = entry_model
        can_switch = not selected and bool(route.fallback_model or route.refresh_draft)

        engine_code = settings.engine.value if hasattr(settings.engine, "value") else str(settings.engine)
        if route.span_name:
            logical_span_name = route.span_name
            use_standard_contract = False
        else:
            logical_span_name = CHAT_SPAN_NAME
            use_standard_contract = True

        turn_state = get_turn_telemetry(parent) if parent is not None else None
        if turn_state is not None and turn_state.engine == engine_code and prompt_bound:
            turn_state.observe_model_request(parent, received_ns)
        capture_content = otel.any_target_captures_content()
        req_telemetry = extract_request_telemetry(
            body,
            model=entry_model,
            capture_content=capture_content,
        )
        if turn_state is not None:
            if capture_content and req_telemetry.tool_descriptions:
                turn_state.register_tool_definitions(req_telemetry.tool_descriptions)
            turn_state.register_feedback_tool_ids(req_telemetry.feedback_tool_ids)

        if use_standard_contract:
            subject_attrs = (
                dict(turn_state.subject_attrs)
                if turn_state is not None and turn_state.subject_attrs
                else build_subject_attributes(
                    engine=engine_code,
                    agent_code=settings.agent_code,
                    agent_id=route.agent_id,
                    agent_name=route.agent_name,
                )
            )
            logical_attrs = {
                **subject_attrs,
                "aidev.engine_code": engine_code,
                "aidev.telemetry.source": "model_proxy",
                **req_telemetry.attributes,
            }
            if turn_state is not None and turn_state.conversation_root_span_id:
                logical_attrs["agent.conversation_root_span_id"] = turn_state.conversation_root_span_id
        else:
            logical_attrs = {"aidev.engine_code": engine_code, "gen_ai.request.model": entry_model}

        with _TRACER.start_as_current_span(
            logical_span_name,
            context=parent,
            kind=trace.SpanKind.CLIENT,
            attributes=logical_attrs,
            record_exception=False,
            set_status_on_exception=False,
        ) as logical_span:
            active_observer: ChatResponseObserver | None = None
            committed_stream = False
            try:
                for attempt in (0, 1):
                    attempt_span = (
                        _TRACER.start_as_current_span(
                            "adapter.model.request",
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
                        _PROPAGATOR.inject(outgoing)
                        raw_n = body.get("n")
                        observer = ChatResponseObserver(
                            stream_requested=req_telemetry.stream,
                            engine=engine_code,
                            turn_state=turn_state,
                            started_monotonic=time.monotonic(),
                            capture_content=capture_content,
                            tool_descriptions=req_telemetry.tool_descriptions if capture_content else None,
                            expected_choices=raw_n if type(raw_n) is int and raw_n > 0 else 1,
                        )
                        active_observer = observer
                        result, stream_error_type = await self._forward(
                            request,
                            route,
                            {**body, "model": model},
                            outgoing,
                            span or logical_span,
                            can_switch and attempt == 0,
                            observer=observer,
                            turn_state=turn_state,
                        )
                        if isinstance(result, web.StreamResponse):
                            logical_span.set_attribute("http.response.status_code", result.status)
                            observer.finish()
                            if stream_error_type == "cancelled":
                                logical_span.set_attribute("gen_ai.response.status", "cancelled")
                                return result
                            failed = (
                                result.status >= 400
                                or stream_error_type is not None
                                or observer.embedded_error_type is not None
                            )
                            # 已收到的上游失败比后续下游断开更能说明请求失败的原因。
                            err_type = observer.embedded_error_type or (
                                f"HTTP_{result.status}" if result.status >= 400 else stream_error_type
                            )
                            if use_standard_contract:
                                resp_attrs = observer.build_response_attributes(failed=failed, error_type=err_type)
                                _set_span_attributes(logical_span, resp_attrs)
                            if turn_state is not None:
                                if failed:
                                    turn_state.discard_stream(observer.stream_key)
                                else:
                                    refs = observer.build_model_tool_call_refs()
                                    turn_state.commit_stream(observer.stream_key, refs)
                                    committed_stream = True
                                    input_tokens, output_tokens, total_tokens = observer.token_usage()
                                    if input_tokens or output_tokens or total_tokens:
                                        turn_state.record_token_usage(
                                            input_tokens=input_tokens,
                                            output_tokens=output_tokens,
                                            total_tokens=total_tokens,
                                        )
                            if failed:
                                logical_span.set_status(
                                    trace.Status(
                                        trace.StatusCode.ERROR,
                                        safe_error_type(err_type, default="upstream_error"),
                                    )
                                )
                            elif use_standard_contract:
                                logical_span.set_status(trace.Status(trace.StatusCode.OK))
                            return result
                        if turn_state is not None:
                            turn_state.discard_stream(observer.stream_key)
                        model = result
            except asyncio.CancelledError as exc:
                if use_standard_contract:
                    _set_span_attributes(
                        logical_span,
                        {"gen_ai.response.status": "failed", "error.type": safe_error_type(exc, "CancelledError")},
                    )
                logical_span.set_status(trace.Status(trace.StatusCode.ERROR, "CancelledError"))
                raise
            except BaseException as exc:
                err_type = safe_error_type(exc, "UpstreamError")
                if use_standard_contract:
                    _set_span_attributes(
                        logical_span,
                        {"gen_ai.response.status": "failed", "error.type": err_type},
                    )
                logical_span.set_status(trace.Status(trace.StatusCode.ERROR, err_type))
                raise
            finally:
                if turn_state is not None and active_observer is not None and not committed_stream:
                    turn_state.discard_stream(active_observer.stream_key)
            if use_standard_contract:
                _set_span_attributes(
                    logical_span,
                    {"gen_ai.response.status": "failed", "error.type": "BadGateway"},
                )
            logical_span.set_status(trace.Status(trace.StatusCode.ERROR, "BadGateway"))
            raise web.HTTPBadGateway()

    async def _forward(
        self,
        request: web.Request,
        route: ModelRoute,
        body: dict,
        headers: dict,
        span: trace.Span | None,
        can_switch: bool,
        *,
        observer: ChatResponseObserver | None = None,
        turn_state: TurnTelemetryState | None = None,
    ) -> tuple[web.StreamResponse | str, str | None]:
        """返回 (已转发响应或唯一授权下一跳模型, 断流等响应期安全错误类型)。"""

        async def fallback(reason: str) -> str | None:
            if (
                (turn_state and turn_state.user_stop_requested)
                or request.transport is None
                or request.transport.is_closing()
            ):
                return None
            target = await resolve_fallback(
                self.client,
                self.endpoint,
                route,
                body,
                headers,
            )
            if (
                target
                and not (turn_state and turn_state.user_stop_requested)
                and request.transport is not None
                and not request.transport.is_closing()
                and self.route is route
            ):
                with _TRACER.start_as_current_span(
                    "adapter.model.fallback", attributes={"aidev.reason": reason, "gen_ai.request.model": target}
                ):
                    return target
            return None

        response = None
        try:
            async with self.client.stream("POST", self.endpoint, json=body, headers=headers) as upstream:
                status = upstream.status_code
                if observer is not None:
                    observer.on_headers(status, upstream.headers.get("Content-Type"))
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
                            return target, None
                elif can_switch and upstream.is_success:
                    # 首块到达后才提交响应头，之后即使 SSE 断流也绝不重复请求。
                    prefix.extend(await anext(chunks, b""))
                resp_headers = {"Cache-Control": "no-store"}
                for name in ("Content-Type", "Retry-After"):
                    if value := upstream.headers.get(name):
                        resp_headers[name] = value
                response = web.StreamResponse(status=status, headers=resp_headers)
                if prefix and observer is not None:
                    observer.feed(bytes(prefix))
                downstream_error: ConnectionError | None = None
                try:
                    await response.prepare(request)
                except ConnectionError as exc:
                    downstream_error = exc
                if prefix and downstream_error is None:
                    try:
                        await response.write(prefix)
                    except ConnectionError as exc:
                        downstream_error = exc
                if downstream_error is None:
                    async for chunk in chunks:
                        if observer is not None:
                            observer.feed(chunk)
                        try:
                            await response.write(chunk)
                        except ConnectionError as exc:
                            downstream_error = exc
                            break
                if downstream_error is None:
                    try:
                        await response.write_eof()
                    except ConnectionError as exc:
                        downstream_error = exc
                if downstream_error is not None:
                    if observer is not None:
                        observer.finish()
                        if observer.completed_normally:
                            return response, None
                    if request.transport is not None:
                        request.transport.close()
                    # 只归类本轮主动停止后的下游写断开，保留上游 HTTP、SSE 和读取错误。
                    if (
                        turn_state
                        and turn_state.user_stop_requested
                        and status == 200
                        and observer is not None
                        and observer.embedded_error_type is None
                    ):
                        if span is not None:
                            span.set_attribute("gen_ai.response.status", "cancelled")
                        return response, "cancelled"
                    if span is not None and status < 400:
                        embedded = observer.embedded_error_type if observer is not None else None
                        span.set_status(trace.Status(trace.StatusCode.ERROR, embedded or "client_disconnected"))
                    return response, safe_error_type(downstream_error, "ClientDisconnected")
                return response, None
        except (httpx.HTTPError, ConnectionError) as exc:
            err_type = safe_error_type(exc, "StreamInterrupted")
            if span is not None:
                span.set_status(trace.Status(trace.StatusCode.ERROR, "upstream_error"))
            if response is not None and response.prepared:
                if request.transport is not None:
                    request.transport.close()
                return response, err_type
            if (
                not can_switch
                or response is not None
                or not isinstance(exc, (httpx.ConnectError, httpx.ConnectTimeout, httpx.ReadTimeout))
            ):
                raise web.HTTPBadGateway() from None
            if target := await fallback(
                "first_byte_timeout" if isinstance(exc, httpx.ReadTimeout) else "connect_error"
            ):
                return target, None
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
