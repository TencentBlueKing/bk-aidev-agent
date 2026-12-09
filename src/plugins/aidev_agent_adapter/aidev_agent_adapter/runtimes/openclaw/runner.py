"""Run OpenClaw inside one user's sandbox. Read the prompt from stdin or run as a Channel runner."""

import argparse
import asyncio
import json
import logging
import os
import re
import secrets
import shutil
import stat
import sys
import tempfile
import uuid
from contextlib import AsyncExitStack, asynccontextmanager, suppress
from dataclasses import dataclass, replace
from pathlib import Path

import httpx
from opentelemetry import trace
from opentelemetry.trace.propagation.tracecontext import TraceContextTextMapPropagator
from pydantic import SecretStr

from ..base import RuntimeLauncher
from ...api.bk_aidev import PlatformClient
from ...enums import EngineType
from ...packages.process import run_until_terminated
from ...packages.storage import (
    atomic_write_private,
    open_private_log,
    private_directory,
    resolve_writable_directory,
    write_private,
)
from ...protocols.models import Settings, load_settings
from ...services.adapter import Adapter
from ...services.config_sync import AGENT_VOLUME, ConfigSynchronizer, Snapshot
from ...services.proxies import (
    CredentialStore,
    ModelRoute,
    PlatformModelProxy,
    runtime_mcp_config,
    serve_model_proxy,
    upstream_chat_url,
)
from ...services.runner import serve_runner
from ...telemetry import progress
from ...telemetry.engine_relay import engine_trace_receiver
from ...telemetry.otel import configure_otel, configure_relay_otel, platform_engine_export
from ...telemetry.platform_otlp import PlatformTraceTarget
from ...telemetry.startup import startup_span

logger = logging.getLogger(__name__)
tracer = trace.get_tracer(__name__)
_PROPAGATOR = TraceContextTextMapPropagator()
GATEWAY_PORT = 18789
GATEWAY_READY_TIMEOUT = 60
LOCK_RECOVER_TIMEOUT = 30.0
DEFAULT_MAX_CONCURRENT_TURNS = 10
_LOCK_CONFIRMATION_RE = re.compile(r"^[a-f0-9]{64}$")
_SANDBOX_DEFAULT_ENV = {
    "OPENCLAW_SKIP_CRON": "1",
    "OPENCLAW_DISABLE_BONJOUR": "1",
    "OPENCLAW_NO_AUTO_UPDATE": "1",
    "OPENCLAW_SKIP_BROWSER_CONTROL_SERVER": "1",
}


def _configure_proxy_profile(settings: Settings, address: str) -> None:
    """将 OpenClaw 平台模型入口改写为本地回环 model_proxy，彻底移除引擎子进程凭据。"""
    name = settings.openclaw_model_provider
    models_cfg = settings.native_config.get("models")
    providers_cfg = models_cfg.get("providers") if isinstance(models_cfg, dict) else None
    provider = providers_cfg.get(name) if isinstance(providers_cfg, dict) and name else None
    if not isinstance(provider, dict):
        raise ValueError("OpenClaw platform model proxy requires configured provider")
    provider["baseUrl"] = address
    provider["apiKey"] = "local-proxy"
    headers = provider.get("headers")
    if isinstance(headers, dict):
        for key in list(headers):
            if key.lower() in {"x-bkapi-authorization", "x-bk-tenant-id", "authorization"}:
                headers.pop(key, None)
    settings.engine_env.pop("OPENCLAW_MODEL_KEY", None)
    settings.engine_env.pop("OPENCLAW_APP_AUTH", None)


def _rewrite_openclaw_mcp_urls(snapshot: Snapshot, urls: dict[str, str]) -> None:
    """将 OpenClaw 快照中的鉴权 MCP 地址改写为当前代次的本地回环 mcp_proxy 地址。"""
    if not urls:
        return
    for filename, root_key in (("openclaw.json", "mcp"), ("mcp.json", "mcpServers")):
        target = snapshot.path / filename
        if not target.is_file():
            continue
        data = json.loads(target.read_text(encoding="utf-8"))
        servers = data.get("mcp", {}).get("servers") if root_key == "mcp" else data.get("mcpServers")
        if not isinstance(servers, dict):
            continue
        changed = False
        for name, proxy_url in urls.items():
            entry = servers.get(name)
            if isinstance(entry, dict):
                entry["url"] = proxy_url
                entry.pop("headers", None)
                changed = True
        if changed:
            atomic_write_private(target, json.dumps(data, ensure_ascii=False, indent=2))


def configure_gateway(settings: Settings) -> None:
    """收口沙箱内 OpenClaw 运行配置：仅回环 ACP 调用、关闭热重载/后台子系统、限制并发与超时。"""
    settings.native_config["gateway"] = {
        "mode": "local",
        "bind": "loopback",
        "port": GATEWAY_PORT,
        "reload": {"mode": "off"},
        "controlUi": {"enabled": False},
    }
    # OpenClaw 沙箱不开放自身 channels 功能，所有调用统一经 ACP 进入。
    settings.native_config.pop("channels", None)

    agents_cfg = settings.native_config.get("agents")
    if not isinstance(agents_cfg, dict):
        agents_cfg = {}
        settings.native_config["agents"] = agents_cfg
    defaults = agents_cfg.get("defaults")
    if not isinstance(defaults, dict):
        defaults = {}
        agents_cfg["defaults"] = defaults
    defaults["skipBootstrap"] = True
    defaults.setdefault("maxConcurrent", DEFAULT_MAX_CONCURRENT_TURNS)
    defaults.setdefault("timeoutSeconds", max(1, int(settings.prompt_timeout)))

    logging_cfg = settings.native_config.get("logging")
    # OpenClaw 2026.11.6 内建日志脱敏；旧配置中的该键会导致 Gateway 拒绝启动。
    if isinstance(logging_cfg, dict):
        logging_cfg.pop("redactSensitive", None)
    elif "logging" in settings.native_config:
        settings.native_config.pop("logging")

    settings.engine_env["OPENCLAW_SKIP_CHANNELS"] = "1"
    for key, value in _SANDBOX_DEFAULT_ENV.items():
        settings.engine_env.setdefault(key, value)


def install_user_config(settings: Settings, snapshot: Snapshot, user_root: Path) -> Snapshot:
    """Compatibility helper for older standalone integrations that request a persisted profile."""
    user_root = private_directory(user_root)
    config = json.loads((snapshot.path / "openclaw.json").read_text(encoding="utf-8"))
    for index, server in enumerate(config.get("mcp", {}).get("servers", {}).values()):
        for position, (key, value) in enumerate(server.get("headers", {}).items()):
            variable = f"AIDEV_MCP_{index}_HEADER_{position}"
            settings.engine_env[variable] = value
            server["headers"][key] = "${" + variable + "}"
    target = user_root / "openclaw.json"
    fd, filename = tempfile.mkstemp(dir=user_root, prefix=".openclaw-")
    stage = Path(filename)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as tmp:
            json.dump(config, tmp, ensure_ascii=False, indent=2)
            tmp.flush()
            os.fsync(tmp.fileno())
        os.replace(stage, target)
    finally:
        stage.unlink(missing_ok=True)
    return replace(snapshot, engine_config=target)


async def wait_for_gateway(gateway: asyncio.subprocess.Process) -> None:
    last_status = "not probed"
    async with httpx.AsyncClient(trust_env=False, timeout=2) as client:
        try:
            async with asyncio.timeout(GATEWAY_READY_TIMEOUT):
                while gateway.returncode is None:
                    try:
                        response = await client.get(f"http://127.0.0.1:{GATEWAY_PORT}/readyz")
                        if response.status_code == 200:
                            return
                        last_status = f"HTTP {response.status_code}"
                    except httpx.RequestError as exc:
                        last_status = type(exc).__name__
                    await asyncio.sleep(1)
                raise RuntimeError(f"OpenClaw Gateway exited with status {gateway.returncode}")
        except TimeoutError as exc:
            raise RuntimeError(f"OpenClaw Gateway readiness timed out; last probe: {last_status}") from exc


async def run_runner_with_gateway(gateway: asyncio.subprocess.Process, runner_coro) -> dict | None:
    """联动监控 Gateway 与 Runner；Gateway 异常退出时立即中止 Runner，避免僵尸心跳。"""
    runner_task = asyncio.create_task(runner_coro)
    gateway_task = asyncio.create_task(gateway.wait())
    try:
        done, pending = await asyncio.wait({runner_task, gateway_task}, return_when=asyncio.FIRST_COMPLETED)
        for task in pending:
            task.cancel()
        await asyncio.gather(*pending, return_exceptions=True)
        if gateway_task in done and runner_task not in done:
            raise RuntimeError(f"OpenClaw Gateway exited unexpectedly with status {gateway_task.result()}")
        return runner_task.result()
    finally:
        for task in (runner_task, gateway_task):
            if not task.done():
                task.cancel()
        await asyncio.gather(runner_task, gateway_task, return_exceptions=True)


async def _run_lock_recover(binary: str, env: dict[str, str], *extra_args: str) -> dict[str, object]:
    proc = await asyncio.create_subprocess_exec(
        binary,
        "gateway",
        "recover-lock",
        "--json",
        *extra_args,
        env=env,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    try:
        async with asyncio.timeout(LOCK_RECOVER_TIMEOUT):
            stdout, _ = await proc.communicate()
    except TimeoutError as exc:
        if proc.returncode is None:
            with suppress(ProcessLookupError):
                proc.terminate()
            try:
                await asyncio.wait_for(proc.wait(), 5)
            except TimeoutError:
                with suppress(ProcessLookupError):
                    proc.kill()
                await proc.wait()
        raise RuntimeError("OpenClaw lock recovery timed out") from exc
    if proc.returncode != 0:
        raise RuntimeError(f"OpenClaw lock recovery failed with status {proc.returncode}")
    try:
        parsed = json.loads(stdout.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise RuntimeError("OpenClaw lock recovery returned invalid JSON") from exc
    if not isinstance(parsed, dict):
        raise RuntimeError("OpenClaw lock recovery returned non-object JSON")
    return parsed


async def recover_stale_gateway_lock(binary: str, env: dict[str, str]) -> str:
    """启动前在持久用户卷上清理前代已停止沙箱遗留的 OpenClaw Gateway 锁。

    Channel 侧 reserve_user_volume 在创建本容器前已通过 PaaS strict 核验确认前代 owner 为 STOPPED，
    因此 Adapter 在启动本地 Gateway 前可直接对检出的锁指纹执行 --confirm 恢复。
    """
    inspection = await _run_lock_recover(binary, env)
    present = inspection.get("present")
    if present is False:
        return "clean_start"
    if present is not True:
        raise RuntimeError("Unexpected OpenClaw lock inspection")
    confirmation = inspection.get("confirmation")
    if not isinstance(confirmation, str) or not _LOCK_CONFIRMATION_RE.fullmatch(confirmation):
        raise RuntimeError("Incomplete OpenClaw lock inspection")
    result = await _run_lock_recover(binary, env, "--confirm", confirmation)
    if result.get("recovered") is not True:
        raise RuntimeError("OpenClaw lock recovery was not confirmed")
    logger.info("Recovered stale OpenClaw gateway lock")
    return "recovered"


@asynccontextmanager
async def _managed_gateway(binary: str, env: dict[str, str], stderr_stream):
    gateway = await asyncio.create_subprocess_exec(
        binary,
        "gateway",
        "run",
        "--bind",
        "loopback",
        "--port",
        str(GATEWAY_PORT),
        "--auth",
        "token",
        env=env,
        stdout=asyncio.subprocess.DEVNULL,
        stderr=stderr_stream,
    )
    try:
        yield gateway
    finally:
        if gateway.returncode is None:
            with suppress(ProcessLookupError):
                gateway.terminate()
            try:
                await asyncio.wait_for(gateway.wait(), 10)
            except TimeoutError:
                with suppress(ProcessLookupError):
                    gateway.kill()
                await gateway.wait()


async def run(config: Path, prompt: str | None) -> None:
    if sys.platform != "linux" or Path.cwd().resolve() not in {Path("/opt/adapter"), Path("/app/workspace")}:
        raise RuntimeError("use the OpenClaw sandbox image entrypoint")
    settings = load_settings(config)
    if settings.engine != EngineType.OPENCLAW or (prompt is not None and not prompt.strip()):
        raise ValueError("expected an OpenClaw profile and a nonempty prompt")
    binary = shutil.which("openclaw")
    if not binary:
        raise RuntimeError("install openclaw in the sandbox first")
    configure_gateway(settings)

    otel_providers = None
    endpoint = os.environ.get("OTEL_EXPORTER_OTLP_ENDPOINT")
    if endpoint:
        otel_providers = configure_otel(settings, endpoint)
    elif prompt is None:
        # Runner 模式没有 OTLP 出口时，阶段 Span 经 Channel 转交，保持与平台同一条 Trace。
        otel_providers = configure_relay_otel()

    raw_preview = os.environ.pop("AIDEV_PREVIEW_CONFIG", None) if prompt is None else None
    preview = (
        None if settings.config_source == "agent_info" else json.loads(raw_preview) if raw_preview is not None else None
    )
    if prompt is None:
        os.environ.pop("AIDEV_ACCESS_TOKEN", None)
        os.environ.pop("AIDEV_APP_SECRET", None)

    # Both processes share the same user-private state, token and immutable config.
    if settings.mounted_storage and not settings.ephemeral_state:
        user_root = Path("/app/.storage/user")
        with suppress(OSError):
            info = user_root.stat()
            if info.st_uid == os.geteuid() and stat.S_IMODE(info.st_mode) != 0o700:
                os.chmod(user_root, 0o700)
        state_dir = private_directory(user_root / "state")
    elif settings.mounted_storage and settings.ephemeral_state:
        user_local = resolve_writable_directory(Path("/app/.storage/user"), settings.root / "openclaw-user")
        state_dir = private_directory(user_local / "state")
    else:
        state_dir = private_directory(settings.root / "openclaw-state")
    settings.engine_env.update(
        {
            "PATH": os.environ["PATH"],
            "HOME": str(private_directory(settings.root / "engine-home")),
            "OPENCLAW_STATE_DIR": str(state_dir),
            "OPENCLAW_GATEWAY_TOKEN": secrets.token_urlsafe(32),
        }
    )
    for name in ("OPENCLAW_MODEL_KEY", "OPENCLAW_APP_AUTH"):
        os.environ.pop(name, None)
    for name in (
        "NODE_EXTRA_CA_CERTS",
        "SSL_CERT_FILE",
        "REQUESTS_CA_BUNDLE",
    ):
        if name in os.environ:
            settings.engine_env[name] = os.environ[name]
    settings.command = [binary, "acp"]
    credential_store = CredentialStore(settings.access_token.get_secret_value())
    try:
        async with AsyncExitStack() as stack:
            proxy: PlatformModelProxy | None = None
            if settings.openclaw_model_provider:
                proxy, address = await stack.enter_async_context(
                    serve_model_proxy(upstream_chat_url(settings), session_header=None)
                )
                _configure_proxy_profile(settings, address)
            if not endpoint and prompt is None:
                await stack.enter_async_context(engine_trace_receiver(settings))
            await supervise(
                settings,
                preview,
                binary,
                prompt,
                model_proxy=proxy,
                credential_store=credential_store,
            )
    finally:
        for provider in otel_providers or ():
            provider.shutdown()


@dataclass(frozen=True)
class AppliedGeneration:
    snapshot: Snapshot
    trace_target: PlatformTraceTarget | None
    checkpoint: Path | None


async def supervise(
    settings,
    preview,
    binary,
    prompt,
    *,
    model_proxy: PlatformModelProxy | None = None,
    credential_store: CredentialStore | None = None,
):
    store = credential_store or CredentialStore(settings.access_token.get_secret_value())
    receipt = {}
    previous = None
    applied = None
    carrier = {
        field: os.environ[name]
        for field, name in (("traceparent", "AIDEV_STARTUP_TRACEPARENT"), ("tracestate", "AIDEV_STARTUP_TRACESTATE"))
        if name in os.environ
    }
    with tempfile.TemporaryDirectory(prefix="aidev-applied-config-") as directory:
        root = Path(directory)
        while True:
            checkpoint = root / "a"
            if applied and applied.checkpoint == checkpoint:
                checkpoint = root / "b"
            if checkpoint.is_dir():
                shutil.rmtree(checkpoint)
            extra_kwargs = {}
            if model_proxy is not None:
                extra_kwargs["model_proxy"] = model_proxy
            if credential_store is not None:
                extra_kwargs["credential_store"] = store
            try:
                change, applied = await run_generation(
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
            except Exception as exc:
                if (
                    previous is None
                    or applied is None
                    or not receipt.get("reload_proof")
                    or receipt.get("reload_failed")
                ):
                    raise
                logger.warning("Configuration reload failed; restoring previous snapshot: %s", type(exc).__name__)
                settings, preview = previous
                previous = None
                receipt["reload_failed"] = True
                continue
            if change is None:
                return
            carrier = {field: change[field] for field in ("traceparent", "tracestate") if field in change}
            # Credential rotation also applies if the new configuration fails.
            token = change["access_token"]
            store.update(token)
            settings = settings.model_copy(deep=True)
            settings.access_token = SecretStr(token)
            if model_proxy is None:
                if "OPENCLAW_MODEL_KEY" in settings.engine_env:
                    settings.engine_env["OPENCLAW_MODEL_KEY"] = token
                if "OPENCLAW_APP_AUTH" in settings.engine_env:
                    settings.engine_env["OPENCLAW_APP_AUTH"] = json.dumps(
                        {"bk_app_code": settings.agent_app_code, "access_token": token}
                    )
            if "AIDEV_ACCESS_TOKEN" in settings.engine_env:
                settings.engine_env["AIDEV_ACCESS_TOKEN"] = token
            previous = settings, preview
            settings = settings.model_copy(deep=True)
            settings.source_revision = change["revision"]
            settings.generation = change["generation"]
            settings.engine_env = {
                key: value
                for key, value in settings.engine_env.items()
                if not key.startswith("AIDEV_MCP_") and key != "AIDEV_ACCESS_TOKEN"
            }
            preview = None if settings.config_source == "agent_info" else {"mcp_server_config": change["mcp"]}
            receipt = {"reload_proof": change["proof"]}


async def prepare_generation(
    stack,
    settings,
    preview,
    binary,
    *,
    checkpoint=None,
    restore=None,
    model_proxy: PlatformModelProxy | None = None,
    credential_store: CredentialStore | None = None,
):
    store = credential_store or CredentialStore(settings.access_token.get_secret_value())
    loop = asyncio.get_running_loop()
    sync_started = loop.time()
    with progress.phase("adapter.config.sync"), startup_span(tracer, "adapter.config.sync") as span:
        if settings.mounted_storage:
            try:
                read_only = bool(os.statvfs(AGENT_VOLUME).f_flag & os.ST_RDONLY)
            except OSError:
                logger.warning("Could not read mount flags for %s", AGENT_VOLUME)
            else:
                span.set_attribute("aidev.sandbox.agent_volume.read_only", read_only)
                logger.info("Agent volume %s read_only=%s", AGENT_VOLUME, read_only)
        client = PlatformClient(settings)
        client.preview_config = preview
        try:
            synchronizer = ConfigSynchronizer(settings, client)
            if restore is None:
                snapshot = await synchronizer.sync()
                applied = AppliedGeneration(
                    snapshot,
                    getattr(client, "trace_target", None),
                    synchronizer.capture_applied(snapshot, checkpoint)
                    if checkpoint is not None and settings.source_revision
                    else None,
                )
            else:
                snapshot = synchronizer.restore_applied(restore.snapshot, restore.checkpoint)
                applied = restore
        finally:
            await client.close()
    await stack.enter_async_context(platform_engine_export(applied.trace_target))
    if model_proxy is not None and snapshot.model_code:
        model_proxy.route = ModelRoute(
            settings=settings,
            model=snapshot.model_code,
            token_provider=store,
            extra_headers={"X-Model-Name": snapshot.model_code},
        )
        stack.callback(setattr, model_proxy, "route", None)
    mcp_routes = getattr(snapshot, "mcp_routes", None)
    if mcp_routes:
        mcp_urls = await stack.enter_async_context(runtime_mcp_config(mcp_routes, store))
        _rewrite_openclaw_mcp_urls(snapshot, mcp_urls)
    logger.info("OpenClaw configuration synchronized in %d ms", round((loop.time() - sync_started) * 1000))
    env = {**settings.engine_env, **snapshot.environment}
    if settings.mounted_storage and not settings.ephemeral_state:
        with progress.phase("openclaw.lock.recover"), startup_span(tracer, "openclaw.lock_recover") as lock_span:
            outcome = await recover_stale_gateway_lock(binary, env)
            lock_span.set_attribute("aidev.lock_recover.outcome", outcome)
    with progress.phase("openclaw.gateway.start"), startup_span(tracer, "openclaw.gateway.start"):
        adapter = await stack.enter_async_context(Adapter(settings, snapshot))
        gateway_log = stack.enter_context(
            open_private_log(private_directory(settings.root / "logs") / "gateway.stderr.log")
        )
        gateway_started = loop.time()
        gateway = await stack.enter_async_context(_managed_gateway(binary, env, gateway_log))
    with progress.phase("openclaw.gateway.wait_ready"), startup_span(tracer, "openclaw.gateway.wait_ready"):
        await wait_for_gateway(gateway)
    return adapter, gateway, round((loop.time() - gateway_started) * 1000), applied


async def run_generation(
    settings,
    preview,
    binary,
    prompt,
    receipt,
    carrier,
    *,
    checkpoint=None,
    restore=None,
    model_proxy: PlatformModelProxy | None = None,
    credential_store: CredentialStore | None = None,
):
    store = credential_store or CredentialStore(settings.access_token.get_secret_value())
    registration_trace = {}
    mode = "rollback" if receipt.get("reload_failed") else "reload" if receipt else "startup"
    async with AsyncExitStack() as stack:
        with startup_span(
            tracer,
            "adapter.prepare",
            context=_PROPAGATOR.extract(carrier),
            attributes={"aidev.config.mode": mode, "aidev.config.generation": settings.generation},
        ):
            adapter, gateway, gateway_ready_ms, applied = await prepare_generation(
                stack,
                settings,
                preview,
                binary,
                checkpoint=checkpoint,
                restore=restore,
                model_proxy=model_proxy,
                credential_store=store,
            )
            if prompt is None:
                async with asyncio.timeout(GATEWAY_READY_TIMEOUT):
                    await adapter.ready(prewarm_sessions=settings.persistent_sessions)
            _PROPAGATOR.inject(registration_trace)
        logger.info("OpenClaw Gateway ready in %d ms", gateway_ready_ms)

        def refresh_credential(token: str, version: int) -> bool:
            updated = store.update(token, version=version)
            if updated:
                adapter.settings.access_token = SecretStr(token)
            return updated

        if prompt is None:
            with progress.phase("runner.connect"):
                change = await run_runner_with_gateway(
                    gateway,
                    serve_runner(
                        adapter,
                        os.environ["CHANNEL_RUNNER_URL"],
                        Path(os.environ["CHANNEL_RUNNER_TICKET_FILE"]),
                        os.environ["SANDBOX_ID"],
                        receipt=receipt,
                        gateway_ready_ms=gateway_ready_ms,
                        startup_trace=registration_trace,
                        on_credential_refresh=refresh_credential,
                    ),
                )
                return change, applied
        run_id = uuid.uuid4().hex
        await adapter.submit(run_id, uuid.uuid4().hex, prompt)
        async for item in adapter.events(run_id):
            print(json.dumps(item["event"], ensure_ascii=False), flush=True)
            if item["event"]["type"] == "RUN_ERROR":
                raise RuntimeError("OpenClaw run failed")
        return None, applied


class OpenClawLauncher(RuntimeLauncher):
    engine = EngineType.OPENCLAW

    async def run(self, config: Path, prompt: str | None) -> None:
        await run(config, prompt)


async def run_bootstrap():
    async with progress.reporting():
        # PaaS supplies bootstrap data as environment variables. Keep credentials off the user PV.
        with tempfile.TemporaryDirectory(prefix="aidev-bootstrap-") as directory:
            profile = Path(directory) / "profile.json"
            write_private(profile, os.environ.pop("AIDEV_ADAPTER_CONFIG"))
            ticket = Path(directory) / "runner.ticket"
            write_private(ticket, os.environ.pop("CHANNEL_RUNNER_TICKET"))
            os.environ["CHANNEL_RUNNER_TICKET_FILE"] = str(ticket)
            await run(profile, None)


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--config", type=Path)
    parser.add_argument("--runner", action="store_true")
    args = parser.parse_args()
    try:
        if args.config:
            asyncio.run(run_until_terminated(run(args.config, None if args.runner else sys.stdin.read())))
        elif args.runner:
            asyncio.run(run_until_terminated(run_bootstrap()))
        else:
            parser.error("--config is required for a single prompt")
    except Exception as exc:
        logger.error("OpenClaw adapter exited with error: %s", type(exc).__name__)
        raise SystemExit(1) from None
