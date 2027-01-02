"""引擎无关的 Runtime 启动与生命周期模板基类（统一配置同步、代理托管、凭据热刷新与热重载回滚）。"""

import asyncio
import json
import logging
import os
import shutil
import tempfile
import uuid
from contextlib import AsyncExitStack
from contextvars import ContextVar
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from opentelemetry import context, trace
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.trace.propagation.tracecontext import TraceContextTextMapPropagator
from pydantic import SecretStr

from .base import RuntimeLauncher
from ..api.bk_aidev import PlatformClient
from ..exceptions import AccessRevoked
from ..packages.isolation import harden_process, load_runner_ticket
from ..packages.storage import engine_writable_directory
from ..protocols.models import Settings, load_settings
from ..services.adapter import Adapter
from ..services.config_sync import ConfigSynchronizer, Snapshot
from ..services.managed import enter_generation
from ..services.proxies import CredentialStore, ModelRoute, PlatformModelProxy, serve_model_proxy, upstream_chat_url
from ..services.proxies.mcp_proxy import resident_mcp_listener
from ..services.runner import bootstrap_credential, serve_runner
from ..services.upgrade import RestartAdapter
from ..telemetry import progress
from ..telemetry.otel import configure_adapter_otel, configure_relay_otel, extra_otel_export, platform_engine_export
from ..telemetry.platform_otlp import PlatformTraceTarget, parse_extra_trace_targets
from ..telemetry.startup import startup_span

logger = logging.getLogger(__name__)
tracer = trace.get_tracer(__name__)
_PROPAGATOR = TraceContextTextMapPropagator()
_TLS_CA_ENV_VARS = ("NODE_EXTRA_CA_CERTS", "SSL_CERT_FILE", "REQUESTS_CA_BUNDLE")
_CURRENT_STAGE: ContextVar[list[str] | None] = ContextVar("adapter_reload_stage", default=None)


def _set_stage(name: str) -> None:
    holder = _CURRENT_STAGE.get()
    if holder is not None:
        holder[0] = name


def _error_http_status(exc: BaseException) -> int | None:
    status = getattr(exc, "status_code", None)
    if type(status) is int:
        return status
    diagnostic_status = getattr(getattr(exc, "diagnostic", None), "http_status", None)
    if type(diagnostic_status) is int:
        return diagnostic_status
    response_status = getattr(getattr(exc, "response", None), "status_code", None)
    return response_status if type(response_status) is int else None


@dataclass(frozen=True)
class Prepared:
    """单代配置同步与追踪目标产物，用于热重载与失败回滚。"""

    snapshot: Snapshot
    trace_target: PlatformTraceTarget | None
    checkpoint: Path | None = None
    trace_targets: tuple[PlatformTraceTarget, ...] = ()

    @property
    def effective_trace_targets(self) -> tuple[PlatformTraceTarget, ...]:
        if self.trace_targets:
            return self.trace_targets
        return (self.trace_target,) if self.trace_target is not None else ()


class BaseRuntimeRunner(RuntimeLauncher):
    """统一第三方引擎沙箱启动、代理托管、热重载回滚与常驻 Runner 生命周期的模板基类。"""

    binary_name: str
    display_name: str
    default_command_args: tuple[str, ...] = ("acp",)
    model_span_name: str | None = None
    ready_timeout: float = 30.0
    prewarm_sessions: bool = False
    forward_tls_env: bool = True
    require_agent_info_for_proxy: bool = True

    def get_tracer(self):
        return tracer

    def validate_runtime_environment(self) -> None:
        """子类可覆写启动前环境校验（如平台/工作目录约束）。"""

    def resolve_binary(self) -> str:
        binary = shutil.which(self.binary_name)
        if not binary:
            raise RuntimeError(f"install {self.binary_name} in the sandbox first")
        return binary

    def configure_settings(self, settings: Settings) -> None:
        """子类可覆写静态配置收口。"""

    def uses_platform_model(self, settings: Settings) -> bool:
        return bool(settings.platform_model or settings.hermes_platform_model)

    def configure_telemetry(self, settings: Settings, prompt: str | None):
        if os.environ.get("OTEL_EXPORTER_OTLP_ENDPOINT"):
            return configure_adapter_otel(settings.agent_app_code)
        if prompt is None or self.uses_platform_model(settings):
            return configure_relay_otel(settings.agent_app_code)
        return None

    def prepare_environment(self, settings: Settings, binary: str) -> None:
        settings.command = settings.command or [binary, *self.default_command_args]

    def configure_proxy_profile(self, settings: Settings, address: str) -> None:
        raise NotImplementedError

    async def setup_model_proxy(self, stack: AsyncExitStack, settings: Settings) -> PlatformModelProxy | None:
        if not self.uses_platform_model(settings):
            return None
        if self.require_agent_info_for_proxy and settings.config_source != "agent_info":
            raise ValueError(f"{self.display_name} platform model requires Agent Info")
        proxy, address = await stack.enter_async_context(
            serve_model_proxy(upstream_chat_url(settings), session_header=None)
        )
        self.configure_proxy_profile(settings, address)
        return proxy

    async def setup_runtime_services(self, stack: AsyncExitStack, settings: Settings, prompt: str | None) -> None:
        """子类可覆写额外常驻辅助服务（如本地 OTLP 接收器）。"""

    def create_platform_client(self, settings: Settings):
        return PlatformClient(settings)

    def create_synchronizer(self, settings: Settings, client: Any):
        return ConfigSynchronizer(settings, client)

    def create_adapter(self, settings: Settings, snapshot: Snapshot):
        return Adapter(settings, snapshot)

    def before_config_sync(self, settings: Settings, span: Any) -> None:
        """子类可在配置同步前记录额外诊断属性。"""

    async def sync_snapshot(
        self,
        settings: Settings,
        preview: dict | None,
        *,
        checkpoint: Path | None = None,
        restore: Prepared | None = None,
    ) -> Prepared:
        _set_stage("config_restore" if restore is not None else "config_sync")
        with progress.phase("adapter.config.sync"), startup_span(self.get_tracer(), "adapter.config.sync") as span:
            self.before_config_sync(settings, span)
            client = self.create_platform_client(settings)
            client.preview_config = preview
            try:
                synchronizer = self.create_synchronizer(settings, client)
                if restore is None:
                    snapshot = await synchronizer.sync()
                    captured = (
                        synchronizer.capture_applied(snapshot, checkpoint)
                        if checkpoint is not None and settings.source_revision
                        else None
                    )
                    trace_targets = tuple(getattr(client, "trace_targets", ()) or ())
                    trace_target = trace_targets[0] if trace_targets else getattr(client, "trace_target", None)
                    return Prepared(snapshot, trace_target, captured, trace_targets=trace_targets)
                async with asyncio.timeout(5):
                    await client.verify_rollback_access()
                snapshot = synchronizer.restore_applied(restore.snapshot, restore.checkpoint)
                return Prepared(snapshot, restore.trace_target, restore.checkpoint, trace_targets=restore.trace_targets)
            finally:
                await client.close()

    def build_model_route(
        self,
        settings: Settings,
        snapshot: Snapshot,
        adapter: Any,
        store: CredentialStore,
    ) -> ModelRoute | None:
        if not snapshot.model_code:
            raise ValueError(f"{self.display_name} requires a bound platform model")
        runtime = getattr(adapter, "runtime", None)
        trace_parent = getattr(adapter, "trace_parent", None) or getattr(runtime, "trace_parent", None)
        model_parent = getattr(adapter, "model_parent", None) or getattr(runtime, "model_parent", None)
        return ModelRoute(
            settings=settings,
            model=snapshot.model_code,
            trace_parent=trace_parent,
            model_parent=model_parent,
            token_provider=store,
            extra_headers={"X-Model-Name": snapshot.model_code},
            fallback_model=snapshot.fallback_model,
            generation_options=snapshot.generation_options,
            span_name=self.model_span_name,
            agent_id=snapshot.agent_id,
            agent_name=snapshot.agent_name,
        )

    async def after_snapshot_prepared(
        self,
        stack: AsyncExitStack,
        settings: Settings,
        snapshot: Snapshot,
        store: CredentialStore,
    ) -> None:
        """子类可在快照落盘后挂载额外本地代理（如 OpenClaw MCP Proxy）。"""

    @staticmethod
    def make_credential_refresher(store: CredentialStore, adapter: Any):
        def refresh_credential(token: str, version: int) -> bool:
            updated = store.update(token, version=version)
            if updated or store.is_current(token, version):
                adapter.settings.access_token = SecretStr(store.token)
                adapter.settings._credential_version = store.version
            return updated or store.is_current(token, version)

        return refresh_credential

    async def ensure_resident_ready(
        self,
        adapter: Any,
        settings: Settings,
        daemon_ready_ms: int | None,
    ) -> int:
        _set_stage("adapter_ready")
        if daemon_ready_ms is not None:
            return daemon_ready_ms
        started = asyncio.get_running_loop().time()
        try:
            async with asyncio.timeout(self.ready_timeout):
                if self.prewarm_sessions:
                    await adapter.ready(prewarm_sessions=True)
                else:
                    await adapter.ready()
        except Exception:
            finder = getattr(adapter, "unrecovered_discovery_failure", None)
            discovery_error = finder() if callable(finder) else None
            if discovery_error is not None:
                raise discovery_error from None
            raise
        return round((asyncio.get_running_loop().time() - started) * 1000)

    async def serve_resident(
        self,
        adapter: Any,
        *,
        receipt: dict,
        gateway_ready_ms: int | None,
        startup_trace: dict[str, str],
        on_credential_refresh,
    ) -> dict | None:
        _set_stage("runner_connect")
        ticket: Path | SecretStr = load_runner_ticket() or Path(os.environ["CHANNEL_RUNNER_TICKET_FILE"])
        return await serve_runner(
            adapter,
            os.environ["CHANNEL_RUNNER_URL"],
            ticket,
            os.environ["SANDBOX_ID"],
            receipt=receipt,
            gateway_ready_ms=gateway_ready_ms,
            startup_trace=startup_trace,
            on_credential_refresh=on_credential_refresh,
        )

    async def run_single_prompt(self, adapter: Any, prompt: str) -> None:
        run_id = uuid.uuid4().hex
        await adapter.submit(run_id, uuid.uuid4().hex, prompt)
        async for item in adapter.events(run_id):
            print(json.dumps(item["event"], ensure_ascii=False), flush=True)
            if item["event"]["type"] == "RUN_ERROR":
                raise RuntimeError(f"{self.display_name} run failed")

    async def run_generation_with_prepared(
        self,
        settings: Settings,
        prepared: Prepared,
        proxy: PlatformModelProxy | None,
        carrier: dict[str, str],
        receipt: dict,
        prompt: str | None,
        *,
        credential_store: CredentialStore | None = None,
    ) -> dict | None:
        snapshot = prepared.snapshot
        store = credential_store or CredentialStore(settings.access_token.get_secret_value())
        async with AsyncExitStack() as stack:
            await stack.enter_async_context(platform_engine_export(prepared.effective_trace_targets))
            adapter = await enter_generation(stack, settings, snapshot, self.create_adapter)
            if proxy is not None:
                route = self.build_model_route(settings, snapshot, adapter, store)
                if route is not None:
                    proxy.route = route
                    stack.push_async_callback(proxy.route.retire, proxy)
            await self.after_snapshot_prepared(stack, settings, snapshot, store)
            refresh_credential = self.make_credential_refresher(store, adapter)

            if prompt is None:
                with progress.phase("runner.connect"):
                    token = context.attach(_PROPAGATOR.extract(carrier))
                    try:
                        ready_ms = await self.ensure_resident_ready(adapter, settings, None)
                    finally:
                        context.detach(token)
                    return await self.serve_resident(
                        adapter,
                        receipt=receipt,
                        gateway_ready_ms=ready_ms,
                        startup_trace=carrier,
                        on_credential_refresh=refresh_credential,
                    )
            await self.run_single_prompt(adapter, prompt)
        return None

    def apply_reload_change(
        self,
        settings: Settings,
        preview: dict | None,
        change: dict,
        store: CredentialStore | None,
        model_proxy: PlatformModelProxy | None,
    ) -> tuple[Settings, dict | None, Settings, dict | None]:
        """应用热重载帧并返回 (rolled_back_settings, rolled_back_preview, next_settings, next_preview)。"""
        token = change["access_token"]
        if store is not None:
            token = store.apply_reload_token(token, version=change.get("credential_version"))
        updated = settings.model_copy(update={"access_token": SecretStr(token)})
        next_settings = updated.model_copy(
            deep=True,
            update={
                "version": change.get("agent_version", settings.version),
                "source_revision": change["revision"],
                "generation": change["generation"],
            },
        )
        return updated, preview, next_settings, preview

    async def supervise_standard(
        self,
        settings: Settings,
        preview: dict | None,
        proxy: PlatformModelProxy | None,
        prompt: str | None,
        *,
        credential_store: CredentialStore | None = None,
        prepare_fn=None,
        generation_fn=None,
    ) -> None:
        generation_cb = generation_fn or self.run_generation_with_prepared

        async def generation(
            selected, cfg, _binary, prompt, receipt, carrier, *, checkpoint, restore, model_proxy=None, **kwargs
        ):
            registration_trace: dict[str, str] = {}
            mode = "rollback" if restore else "reload" if receipt else "startup"
            with startup_span(
                self.get_tracer(),
                "adapter.prepare",
                context=_PROPAGATOR.extract(carrier),
                attributes={"aidev.config.mode": mode, "aidev.config.generation": selected.generation},
            ):
                if prepare_fn is not None and not selected.mounted_storage and restore is None:
                    prepared = await prepare_fn(selected, cfg)
                else:
                    prepared = await self.sync_snapshot(selected, cfg, checkpoint=checkpoint, restore=restore)
                _PROPAGATOR.inject(registration_trace)
            change = await generation_cb(selected, prepared, model_proxy, registration_trace, receipt, prompt, **kwargs)
            return change, prepared

        await self.supervise_with_checkpoints(
            settings,
            preview,
            self.binary_name,
            prompt,
            model_proxy=proxy,
            credential_store=credential_store,
            generation_fn=generation,
        )

    async def supervise_with_checkpoints(
        self,
        settings: Settings,
        preview: dict | None,
        binary: str,
        prompt: str | None,
        *,
        model_proxy: PlatformModelProxy | None = None,
        credential_store: CredentialStore | None = None,
        generation_fn=None,
    ) -> None:
        store = credential_store or CredentialStore(settings.access_token.get_secret_value())
        proof = os.environ.pop("AIDEV_RELOAD_PROOF", None)
        receipt: dict = {"reload_proof": proof} if proof else {}
        previous: tuple[Settings, dict | None] | None = None
        applied: Prepared | None = None
        failed_requested_generation: int | None = None
        carrier = {
            field: os.environ[name]
            for field, name in (
                ("traceparent", "AIDEV_STARTUP_TRACEPARENT"),
                ("tracestate", "AIDEV_STARTUP_TRACESTATE"),
            )
            if name in os.environ
        }
        with tempfile.TemporaryDirectory(prefix="aidev-applied-config-") as directory:
            root = Path(directory)
            while True:
                settings._credential_version = store.version
                checkpoint = root / "a"
                if applied and applied.checkpoint == checkpoint:
                    checkpoint = root / "b"
                if checkpoint.is_dir():
                    shutil.rmtree(checkpoint)
                extra_kwargs: dict[str, Any] = {}
                if model_proxy is not None:
                    extra_kwargs["model_proxy"] = model_proxy
                if credential_store is not None:
                    extra_kwargs["credential_store"] = store
                stage_holder = ["unknown"]
                stage_token = _CURRENT_STAGE.set(stage_holder)
                try:
                    change, applied = await generation_fn(
                        settings,
                        preview,
                        binary,
                        prompt,
                        receipt,
                        carrier,
                        checkpoint=checkpoint,
                        restore=applied if receipt.get("reload_failed") else None,
                        **extra_kwargs,
                    )
                except RestartAdapter as restart:
                    if restart.reload:
                        _, _, restart.settings, _ = self.apply_reload_change(
                            settings, preview, restart.reload, store, model_proxy
                        )
                    raise
                except Exception as exc:
                    # 首次同步遇到过期业务凭据，重新进入等待态，仅接受用户会话提供的更高版本。
                    if (
                        prompt is None
                        and previous is None
                        and applied is None
                        and not receipt
                        and (_error_http_status(exc) == 401 or getattr(exc, "api_code", None) == "UNAUTHENTICATED")
                        and store.version > 1
                        and (ticket := load_runner_ticket())
                    ):
                        await bootstrap_credential(
                            os.environ["CHANNEL_RUNNER_URL"],
                            ticket.get_secret_value(),
                            os.environ["SANDBOX_ID"],
                            store,
                            after_version=store.version,
                        )
                        settings = settings.model_copy(update={"access_token": SecretStr(store.token)})
                        continue
                    if (
                        isinstance(exc, AccessRevoked)
                        or _error_http_status(exc) in (401, 403)
                        or getattr(exc, "api_code", None) in {"UNAUTHENTICATED", "IAM_NO_PERMISSION", "NO_PERMISSION"}
                        or previous is None
                        or applied is None
                        or not receipt.get("reload_proof")
                        or receipt.get("reload_failed")
                    ):
                        if receipt.get("reload_failed"):
                            logger.warning(
                                "Configuration rollback failed; exiting adapter: "
                                "stage=%s error=%s status=%s api_code=%s "
                                "requested_generation=%s applied_generation=%s",
                                stage_holder[0],
                                type(exc).__name__,
                                _error_http_status(exc),
                                getattr(exc, "api_code", None),
                                failed_requested_generation,
                                settings.generation,
                            )
                        raise
                    failed_requested_generation = settings.generation
                    logger.warning(
                        "Configuration reload failed; restoring previous snapshot: %s "
                        "(stage=%s, status=%s, api_code=%s, requested_generation=%s, applied_generation=%s)",
                        type(exc).__name__,
                        stage_holder[0],
                        _error_http_status(exc),
                        getattr(exc, "api_code", None),
                        settings.generation,
                        previous[0].generation,
                    )
                    settings, preview = previous
                    if store.token:
                        settings = settings.model_copy(update={"access_token": SecretStr(store.token)})
                    previous = None
                    receipt["reload_failed"] = True
                    continue
                finally:
                    _CURRENT_STAGE.reset(stage_token)
                failed_requested_generation = None
                if change is None:
                    return
                carrier = {field: change[field] for field in ("traceparent", "tracestate") if field in change}
                prev_settings, prev_preview, settings, preview = self.apply_reload_change(
                    settings, preview, change, store, model_proxy
                )
                previous = prev_settings, prev_preview
                receipt = {"reload_proof": change["proof"]}

    async def run(self, config: Path | dict, prompt: str | None) -> None:
        harden_process()
        self.validate_runtime_environment()
        ticket = load_runner_ticket()
        if isinstance(config, dict) and not ticket:
            raise PermissionError("missing Runner Ticket")
        store = None
        if (
            prompt is None
            and ticket
            and (os.environ.get("AIDEV_ADAPTER_SUPERVISED") == "1" or not os.environ.get("AIDEV_ACCESS_TOKEN"))
        ):
            store = CredentialStore()
            await bootstrap_credential(
                os.environ["CHANNEL_RUNNER_URL"],
                ticket.get_secret_value(),
                os.environ["SANDBOX_ID"],
                store,
            )
            settings = load_settings(config, session_token=store.token)
            settings._credential_version = store.version
        else:
            settings = load_settings(config)
        if isinstance(config, Path) and os.environ.pop("AIDEV_UNLINK_PROFILE", None) == "1":
            config.unlink(missing_ok=True)
        if settings.engine != self.engine or (prompt is not None and not prompt.strip()):
            raise ValueError(f"expected a {self.display_name} profile and a nonempty prompt")
        binary = self.resolve_binary()
        self.configure_settings(settings)

        raw_extra_otel = os.environ.pop("AIDEV_EXTRA_OTEL_TARGETS", None)
        extra_otel_targets = parse_extra_trace_targets(raw_extra_otel) if prompt is None else ()
        otel_providers = self.configure_telemetry(settings, prompt)
        tracer_provider = next(
            (provider for provider in (otel_providers or ()) if isinstance(provider, TracerProvider)),
            None,
        )
        with progress.phase("adapter.init"):
            raw_preview = os.environ.pop("AIDEV_PREVIEW_CONFIG", None) if prompt is None else None
            preview = (
                json.loads(raw_preview) if raw_preview is not None and settings.config_source != "agent_info" else None
            )
            os.environ.pop("AIDEV_ACCESS_TOKEN", None)
            os.environ.pop("AIDEV_APP_SECRET", None)
            settings.engine_env.update(
                {
                    "PATH": os.environ["PATH"],
                    "HOME": str(engine_writable_directory(settings.root / "engine-home", boundary=settings.root)),
                }
            )
            if self.forward_tls_env:
                for name in _TLS_CA_ENV_VARS:
                    if name in os.environ:
                        settings.engine_env[name] = os.environ[name]
            self.prepare_environment(settings, binary)

        async with AsyncExitStack() as stack:
            for provider in otel_providers or ():
                stack.callback(provider.shutdown)
            await stack.enter_async_context(
                extra_otel_export(extra_otel_targets, provider=tracer_provider, app_code=settings.agent_app_code)
            )
            await stack.enter_async_context(resident_mcp_listener())
            proxy = await self.setup_model_proxy(stack, settings)
            await self.setup_runtime_services(stack, settings, prompt)
            credential_store = store or CredentialStore(settings.access_token.get_secret_value())
            await self.run_supervisor(
                settings,
                preview,
                binary,
                prompt,
                model_proxy=proxy,
                credential_store=credential_store,
            )

    async def run_supervisor(
        self,
        settings: Settings,
        preview: dict | None,
        binary: str,
        prompt: str | None,
        *,
        model_proxy: PlatformModelProxy | None = None,
        credential_store: CredentialStore | None = None,
    ) -> None:
        await self.supervise_standard(
            settings,
            preview,
            model_proxy,
            prompt,
            credential_store=credential_store,
        )
