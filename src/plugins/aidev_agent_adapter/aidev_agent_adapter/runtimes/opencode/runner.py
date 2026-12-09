"""OpenCode Runtime 启动器：同步配置快照、托管公共代理并通过 ACP 桥接运行常驻 Runner。"""

import asyncio
import json
import logging
import os
import shutil
import uuid
from contextlib import AsyncExitStack
from dataclasses import dataclass
from pathlib import Path

from opentelemetry import trace
from opentelemetry.trace.propagation.tracecontext import TraceContextTextMapPropagator
from pydantic import SecretStr

from ..base import RuntimeLauncher
from ...api.bk_aidev import PlatformClient
from ...enums import EngineType
from ...packages.storage import private_directory
from ...protocols.models import Settings, load_settings
from ...services.adapter import Adapter
from ...services.config_sync import ConfigSynchronizer, Snapshot
from ...services.proxies import CredentialStore, ModelRoute, PlatformModelProxy, serve_model_proxy, upstream_chat_url
from ...services.runner import serve_runner
from ...telemetry import progress
from ...telemetry.otel import configure_adapter_otel, configure_relay_otel, platform_engine_export
from ...telemetry.platform_otlp import PlatformTraceTarget
from ...telemetry.startup import startup_span

logger = logging.getLogger(__name__)
tracer = trace.get_tracer(__name__)
_PROPAGATOR = TraceContextTextMapPropagator()


@dataclass
class Prepared:
    snapshot: Snapshot
    trace_target: PlatformTraceTarget | None


def _configure_proxy_profile(settings: Settings, address: str) -> None:
    """将 OpenCode 平台模型入口指向本地回环 model_proxy，彻底移除引擎子进程凭据。"""
    settings.native_config.pop("model", None)
    settings.native_config["providers"] = {
        "bkaidev": {
            "name": "AIDev Platform",
            "package": "@ai-sdk/openai-compatible",
            "settings": {
                "baseURL": address,
                "apiKey": "local-proxy",
            },
            "models": {},
        }
    }
    settings.engine_env.pop("OPENAI_API_KEY", None)


async def _prepare(settings: Settings, preview: dict | None) -> Prepared:
    with progress.phase("adapter.config.sync"), startup_span(tracer, "adapter.config.sync"):
        client = PlatformClient(settings)
        client.preview_config = preview
        try:
            snapshot = await ConfigSynchronizer(settings, client).sync()
            return Prepared(snapshot, client.trace_target)
        finally:
            await client.close()


async def _generation(
    settings: Settings,
    prepared: Prepared,
    proxy: PlatformModelProxy | None,
    carrier: dict[str, str],
    receipt: dict,
    prompt: str | None,
    credential_store: CredentialStore | None = None,
) -> dict | None:
    snapshot = prepared.snapshot
    store = credential_store or CredentialStore(settings.access_token.get_secret_value())
    async with AsyncExitStack() as stack:
        await stack.enter_async_context(platform_engine_export(prepared.trace_target))
        adapter = await stack.enter_async_context(Adapter(settings, snapshot))
        if proxy is not None:
            if not snapshot.model_code:
                raise ValueError("OpenCode requires a bound platform model")
            proxy.route = ModelRoute(
                settings=settings,
                model=snapshot.model_code,
                trace_parent=adapter.runtime.trace_parent,
                token_provider=store,
                extra_headers={"X-Model-Name": snapshot.model_code},
                span_name="opencode.model.call",
            )
            stack.callback(setattr, proxy, "route", None)

        def refresh_credential(token: str, version: int) -> bool:
            updated = store.update(token, version=version)
            if updated:
                adapter.settings.access_token = SecretStr(token)
            return updated

        if prompt is None:
            with progress.phase("runner.connect"):
                started = asyncio.get_running_loop().time()
                async with asyncio.timeout(30):
                    await adapter.ready()
                ready_ms = round((asyncio.get_running_loop().time() - started) * 1000)
                return await serve_runner(
                    adapter,
                    os.environ["CHANNEL_RUNNER_URL"],
                    Path(os.environ["CHANNEL_RUNNER_TICKET_FILE"]),
                    os.environ["SANDBOX_ID"],
                    receipt=receipt,
                    gateway_ready_ms=ready_ms,
                    startup_trace=carrier,
                    on_credential_refresh=refresh_credential,
                )
        run_id = uuid.uuid4().hex
        await adapter.submit(run_id, uuid.uuid4().hex, prompt)
        async for item in adapter.events(run_id):
            print(json.dumps(item["event"], ensure_ascii=False), flush=True)
            if item["event"]["type"] == "RUN_ERROR":
                raise RuntimeError("OpenCode run failed")
    return None


async def supervise(
    settings: Settings,
    preview: dict | None,
    proxy: PlatformModelProxy | None,
    prompt: str | None,
    *,
    credential_store: CredentialStore | None = None,
) -> None:
    carrier = {
        field: os.environ[name]
        for field, name in (("traceparent", "AIDEV_STARTUP_TRACEPARENT"), ("tracestate", "AIDEV_STARTUP_TRACESTATE"))
        if name in os.environ
    }
    receipt: dict = {}
    previous = None
    prepared = None
    while True:
        mode = "rollback" if receipt.get("reload_failed") else "reload" if receipt else "startup"
        registration_trace: dict[str, str] = {}
        try:
            with startup_span(
                tracer,
                "adapter.prepare",
                context=_PROPAGATOR.extract(carrier),
                attributes={"aidev.config.mode": mode, "aidev.config.generation": settings.generation},
            ):
                if prepared is None:
                    prepared = await _prepare(settings, preview)
                _PROPAGATOR.inject(registration_trace)
            extra_kwargs = {"credential_store": credential_store} if credential_store is not None else {}
            change = await _generation(settings, prepared, proxy, registration_trace, receipt, prompt, **extra_kwargs)
        except Exception as exc:
            if previous is None or not receipt.get("reload_proof") or receipt.get("reload_failed"):
                raise
            logger.warning(
                "OpenCode configuration reload failed; restoring applied snapshot: error=%s", type(exc).__name__
            )
            settings, prepared = previous
            client = PlatformClient(settings)
            try:
                ConfigSynchronizer(settings, client).restore_applied(prepared.snapshot, None)
            finally:
                await client.close()
            previous = None
            receipt["reload_failed"] = True
            continue
        if change is None:
            return
        if credential_store is not None:
            credential_store.update(change["access_token"])
        settings = settings.model_copy(update={"access_token": SecretStr(change["access_token"])})
        previous = settings, prepared
        prepared = None
        settings = settings.model_copy(
            deep=True,
            update={
                "source_revision": change["revision"],
                "generation": change["generation"],
            },
        )
        carrier = {field: change[field] for field in ("traceparent", "tracestate") if field in change}
        receipt = {"reload_proof": change["proof"]}


async def run(config: Path, prompt: str | None) -> None:
    settings = load_settings(config)
    if settings.engine != EngineType.OPENCODE or (prompt is not None and not prompt.strip()):
        raise ValueError("expected an OpenCode profile and a nonempty prompt")
    binary = shutil.which("opencode")
    if not binary:
        raise RuntimeError("install opencode in the sandbox first")

    use_platform_model = settings.platform_model or settings.hermes_platform_model
    otel_providers = None
    if os.environ.get("OTEL_EXPORTER_OTLP_ENDPOINT"):
        otel_providers = configure_adapter_otel()
    elif prompt is None or use_platform_model:
        otel_providers = configure_relay_otel()

    with progress.phase("adapter.init"):
        preview = os.environ.pop("AIDEV_PREVIEW_CONFIG", None) if prompt is None else None
        preview = json.loads(preview) if preview is not None and settings.config_source != "agent_info" else None
        if prompt is None:
            os.environ.pop("AIDEV_ACCESS_TOKEN", None)
            os.environ.pop("AIDEV_APP_SECRET", None)

        settings.engine_env.update(
            {
                "PATH": os.environ["PATH"],
                "HOME": str(private_directory(settings.root / "engine-home")),
            }
        )
        for name in ("NODE_EXTRA_CA_CERTS", "SSL_CERT_FILE", "REQUESTS_CA_BUNDLE"):
            if name in os.environ:
                settings.engine_env[name] = os.environ[name]
        settings.command = settings.command or [binary, "acp"]

    async with AsyncExitStack() as stack:
        for provider in otel_providers or ():
            stack.callback(provider.shutdown)
        proxy = None
        if use_platform_model:
            if settings.config_source != "agent_info":
                raise ValueError("OpenCode platform model requires Agent Info")
            proxy, address = await stack.enter_async_context(
                serve_model_proxy(upstream_chat_url(settings), session_header=None)
            )
            _configure_proxy_profile(settings, address)
        credential_store = CredentialStore(settings.access_token.get_secret_value())
        await supervise(settings, preview, proxy, prompt, credential_store=credential_store)


class OpenCodeLauncher(RuntimeLauncher):
    engine = EngineType.OPENCODE

    async def run(self, config: Path, prompt: str | None) -> None:
        await run(config, prompt)
