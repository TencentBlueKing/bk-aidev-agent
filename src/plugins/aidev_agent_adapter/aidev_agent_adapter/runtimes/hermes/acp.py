"""管理一次 Hermes ACP 连接依赖的资源，并关联并发会话的引擎观测事件。"""

import asyncio
import logging
from contextlib import AsyncExitStack, asynccontextmanager, contextmanager, suppress
from dataclasses import dataclass

from opentelemetry import context, trace

from .builtin_plugin import ENDPOINT_ENV
from .gateway import managed_gateway, refresh_prompts, watch_gateway
from .home import prepare_runtime_home
from .mcp_proxy import runtime_mcp_config
from .otel_plugin import SOCKET_ENV
from .resident import HermesGateway
from ..acp import ACPRuntime, PrewarmTrace
from ...packages import handoff_v1
from ...packages.storage import engine_writable_directory
from ...services.builtin_mcp import BUILTIN_NAME, BuiltinRoute
from ...services.tool_runtime import DiscoveryTracker
from ...telemetry.hermes_model import AFFINITY_SCOPE, HermesModelReceiver, HermesModelSpans, hermes_model_receiver
from ...telemetry.hermes_tools import HermesToolSpans
from ...telemetry.startup import startup_span

logger = logging.getLogger(__name__)
tracer = trace.get_tracer(__name__)


@dataclass
class HermesTurn:
    parent: context.Context
    tools: HermesToolSpans
    model: HermesModelSpans
    affinity: str | None = None


class HermesACP(ACPRuntime):
    isolate_replacement_prewarm = True

    def __init__(self):
        self.receiver: HermesModelReceiver | None = None
        self.turns: dict[str, HermesTurn] = {}
        self._discovery_tracker: DiscoveryTracker | None = None

    def unrecovered_discovery_failure(self):
        return self._discovery_tracker.unrecovered_failure() if self._discovery_tracker is not None else None

    def mark_discovery_ready(self) -> None:
        if self._discovery_tracker is not None:
            self._discovery_tracker.mark_ready()

    @asynccontextmanager
    async def connect(self, settings, snapshot, cwd, env, start_acp):
        async with AsyncExitStack() as stack:
            tracker = DiscoveryTracker(is_active=self.has_active_turn)
            self._discovery_tracker = tracker
            urls = await stack.enter_async_context(
                runtime_mcp_config(
                    snapshot.mcp_routes,
                    lambda: settings.access_token.get_secret_value(),
                    is_active=self.has_active_turn,
                    discovery_tracker=tracker,
                )
            )
            with startup_span(tracer, "hermes.home.prepare"):
                home = prepare_runtime_home(settings.state_root, snapshot.path, urls, staging_root=settings.root)
            tmp_dir = engine_writable_directory(settings.root / "hermes-tmp", boundary=settings.root, recursive=False)
            cache_dir = engine_writable_directory(
                settings.root / "hermes-cache", boundary=settings.root, recursive=False
            )
            env["HERMES_HOME"] = str(home)
            env.pop(ENDPOINT_ENV, None)
            if isinstance((snapshot.mcp_routes or {}).get(BUILTIN_NAME), BuiltinRoute):
                env[ENDPOINT_ENV] = urls[BUILTIN_NAME]
            env["TMPDIR"] = str(tmp_dir)
            env["XDG_CACHE_HOME"] = str(cache_dir)
            try:
                receiver = stack.enter_context(hermes_model_receiver(self._observe_model, self._associate_affinity))
            except (OSError, NotImplementedError) as exc:
                logger.warning("Hermes model telemetry unavailable: error=%s", type(exc).__name__)
            else:
                self.receiver = receiver
                stack.callback(setattr, self, "receiver", None)
                env[SOCKET_ENV] = str(receiver.pathname)
                env["PYTHONDONTWRITEBYTECODE"] = "1"
            gateway = None
            try:
                if settings.hermes_gateway_command:
                    env.pop("HERMES_TUI_GATEWAY_URL", None)
                    state = handoff_v1.current()
                    if state is not None and settings.config_source == "agent_info":
                        if state.gateway is None:
                            state.gateway = HermesGateway()
                            state.stack.push_async_callback(state.gateway.close)
                        gateway = await state.gateway.prepare(settings.hermes_gateway_command, home, cwd, env, snapshot)
                    else:
                        if settings.config_source == "agent_info" and (home / "state.db").is_file():
                            await refresh_prompts(settings.hermes_gateway_command[0], cwd, env)
                        gateway = await stack.enter_async_context(
                            managed_gateway(settings.hermes_gateway_command, home=home, cwd=cwd, environment=env)
                        )
                with startup_span(tracer, "hermes.acp.initialize"):
                    connection, process = await stack.enter_async_context(start_acp(env))
                if gateway is not None:
                    if gateway.returncode is not None:
                        raise RuntimeError("Hermes gateway exited before ACP registration")
                    await stack.enter_async_context(watch_gateway(gateway, process))
            except Exception:
                discovery_error = tracker.unrecovered_failure()
                if discovery_error is not None:
                    raise discovery_error from None
                raise
            yield connection, process

    @staticmethod
    def _session_model(response) -> str | None:
        return next(
            (
                option.current_value
                for option in getattr(response, "config_options", None) or ()
                if option.id == "model"
            ),
            None,
        )

    async def after_session_load(self, connection, session_id, response, settings, snapshot) -> None:
        if not (settings.platform_model or settings.hermes_platform_model) or not snapshot.model_code:
            return
        # Hermes 的 session/load 恢复持久化模型，可能覆盖新 config.yaml 的默认值。
        # 保持回环代理的模型白名单不变，只请求平台指定的 provider 和模型。
        target = f"custom:bkaidev:{snapshot.model_code}"
        expected = (target, snapshot.model_code)
        # 托管 Gateway 会话还会保存上一进程的代理端口。即使模型同名，也需重新绑定当前 provider。
        if not settings.hermes_gateway_command and self._session_model(response) in expected:
            return
        with startup_span(tracer, "hermes.model.rebind", include_runtime_identity=False):
            updated = await connection.set_config_option(config_id="model", session_id=session_id, value=target)
        if self._session_model(updated) not in expected:
            raise RuntimeError("Hermes did not apply the configured session model")

    @contextmanager
    def turn(self, session):
        parent = context.get_current()
        active = HermesTurn(parent, HermesToolSpans(parent), HermesModelSpans(parent))
        self.turns[session] = active
        try:
            yield
        finally:
            if self.receiver is not None:
                self.receiver.drain()
            with suppress(Exception):
                active.tools.close()
            if self.turns.get(session) is active:
                self.turns.pop(session)

    @contextmanager
    def phase(self, name: str, prewarm: PrewarmTrace | None = None):
        with startup_span(trace.get_tracer(__name__), f"hermes.acp.{name}", include_runtime_identity=False) as span:
            if name == "new_session":
                span.set_attribute("aidev.hermes.prewarm.enabled", prewarm is not None)
                if prewarm is not None:
                    prewarm.context = span.get_span_context()
            try:
                yield span
            except asyncio.CancelledError:
                span.set_status(trace.StatusCode.ERROR, "cancelled")
                raise
            finally:
                # A producer may start only after we yield to it. Relay records
                # omit OTEL links, so also carry the two opaque span identifiers.
                if name == "prewarm.wait" and prewarm is not None:
                    source = prewarm.context
                    if source is not None and source.is_valid:
                        span.add_link(source)
                        span.set_attribute("aidev.hermes.prewarm.trace_id", trace.format_trace_id(source.trace_id))
                        span.set_attribute("aidev.hermes.prewarm.span_id", trace.format_span_id(source.span_id))

    def prompt_dispatched(self, session: str) -> None:
        if active := self.turns.get(session):
            active.model.prompt_dispatched()

    def observe_update(self, session, update):
        if active := self.turns.get(session):
            try:
                active.tools.observe(update)
            except Exception as exc:
                logger.warning("Hermes tool telemetry failed: error=%s", type(exc).__name__)

    def _observe_model(self, session, attempt, start_ns, end_ns, failed):
        if active := self.turns.get(session):
            try:
                active.model.observe(attempt, start_ns, end_ns, failed)
            except Exception as exc:
                logger.warning("Hermes model telemetry failed: error=%s", type(exc).__name__)

    def _associate_affinity(self, session, affinity, started):
        active = self.turns.get(session)
        if active is not None and active.model.is_current(started):
            if affinity is not None:
                active.affinity = affinity
            active.model.before_request(started)

    def trace_parent(self, session: str) -> context.Context | None:
        if turn := self.turns.get(session):
            return turn.parent
        if not AFFINITY_SCOPE.fullmatch(session):
            return None
        if self.receiver is not None:
            self.receiver.drain()
        candidates = [turn for turn in self.turns.values() if turn.affinity == session]
        return candidates[0].parent if len(candidates) == 1 else None

    def has_active_turn(self) -> bool:
        return bool(self.turns)
