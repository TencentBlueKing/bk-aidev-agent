"""Run OpenClaw inside one user's sandbox. Read the prompt from stdin or run as a Channel runner."""

import argparse
import asyncio
import json
import logging
import os
import re
import secrets
import shutil
import sqlite3
import sys
import tempfile
from contextlib import AsyncExitStack, asynccontextmanager
from dataclasses import replace
from functools import partial
from pathlib import Path

import httpx
from opentelemetry import trace
from opentelemetry.trace.propagation.tracecontext import TraceContextTextMapPropagator
from pydantic import SecretStr

from .acp import OpenClawACP
from .gateway_client import direct_gateway_enabled
from .reload import ResidentGateway
from .spec import OpenClawSpec
from ..runner_base import BaseRuntimeRunner, Prepared
from ...api.bk_aidev import PlatformClient
from ...enums import EngineType
from ...packages import handoff_v1
from ...packages.isolation import (
    clear_runner_ticket,
    engine_identity,
    grant_engine_access,
    grant_engine_readonly_access,
    harden_process,
    load_runner_ticket,
    store_runner_ticket,
    wrap_engine_command,
)
from ...packages.process import BoundedStderrCollector, run_until_terminated, terminate_process_group
from ...packages.storage import (
    atomic_write_private,
    engine_writable_directory,
    private_directory,
    resolve_writable_directory,
    write_private,
)
from ...protocols.models import Settings
from ...services import lifecycle
from ...services.adapter import Adapter
from ...services.config_sync import AGENT_VOLUME, ConfigSynchronizer, Snapshot
from ...services.managed import enter_generation
from ...services.proxies import (
    CredentialStore,
    ModelRoute,
    PlatformModelProxy,
    runtime_mcp_config,
)
from ...services.runner import serve_runner
from ...services.tool_runtime import DiscoveryTracker
from ...telemetry import progress
from ...telemetry.engine_relay import engine_trace_receiver
from ...telemetry.otel import configure_otel, configure_relay_otel, platform_engine_export
from ...telemetry.startup import startup_span

logger = logging.getLogger(__name__)
tracer = trace.get_tracer(__name__)
_PROPAGATOR = TraceContextTextMapPropagator()
USER_VOLUME = Path("/app/.storage/user")
GATEWAY_PORT = 18789
GATEWAY_READY_TIMEOUT = 120
GATEWAY_POLL_INITIAL_SECONDS = 0.05
GATEWAY_POLL_MAX_SECONDS = 0.2
LOCK_RECOVER_TIMEOUT = 30.0
DEFAULT_MAX_CONCURRENT_TURNS = 10
_LOCK_CONFIRMATION_RE = re.compile(r"^[a-f0-9]{64}$")
_SANDBOX_DEFAULT_ENV = {
    "OPENCLAW_SKIP_CRON": "1",
    "OPENCLAW_DISABLE_BONJOUR": "1",
    "OPENCLAW_NO_AUTO_UPDATE": "1",
    "OPENCLAW_SKIP_BROWSER_CONTROL_SERVER": "1",
    "DO_NOT_TRACK": "1",
    "CLAWHUB_DISABLE_TELEMETRY": "1",
}
AppliedGeneration = Prepared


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
    # Workshop 会在会话空闲后自行调用模型，此时没有可绑定的平台轮次。
    # 仅关闭自主复盘，保留已配置的 Skill 和用户轮次内的调用。
    section = settings.native_config
    for key in ("skills", "workshop", "autonomous"):
        section = section.setdefault(key, {})
        if not isinstance(section, dict):
            raise ValueError("Invalid OpenClaw skills.workshop.autonomous configuration")
    section["mode"] = "off"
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
    """收口沙箱内 OpenClaw 运行配置：仅回环 ACP 调用、禁用后台子系统、限制并发与超时。"""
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

    models = settings.native_config.setdefault("models", {})
    if isinstance(models, dict):
        refresh = models.setdefault("catalogRefresh", {})
        if isinstance(refresh, dict):
            refresh.setdefault("enabled", False)

    update_cfg = settings.native_config.setdefault("update", {})
    if isinstance(update_cfg, dict):
        update_cfg.setdefault("checkOnStart", False)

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
    poll_interval = GATEWAY_POLL_INITIAL_SECONDS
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
                    await asyncio.sleep(poll_interval)
                    poll_interval = min(poll_interval * 1.5, GATEWAY_POLL_MAX_SECONDS)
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
    command = wrap_engine_command([binary, "gateway", "recover-lock", "--json", *extra_args])
    proc = await asyncio.create_subprocess_exec(
        *command,
        env=env,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
        start_new_session=True,
    )
    try:
        async with asyncio.timeout(LOCK_RECOVER_TIMEOUT):
            stdout, _ = await proc.communicate()
    except TimeoutError as exc:
        await terminate_process_group(proc, term_timeout=5.0, isolated=True)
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


def fast_recover_stale_gateway_lock(state_dir: Path, *, engine_uid: int | None = None) -> str:
    """在控制面 UserVolumeWriter 确认单写者后，用纯 Python 毫秒级清理前代残留锁文件与 SQLite owner 租约。

    相比串行拉起 2 次 Node.js CLI（`openclaw gateway recover-lock`，实测 1.95s~6.34s），本路径耗时 < 5ms。
    """
    state_dir = state_dir.absolute()
    if any(part.is_symlink() for part in (state_dir, *state_dir.parents)):
        raise ValueError("symlinked OpenClaw state directory is not allowed")

    removed_locks = 0
    tmp_root = state_dir / "tmp"
    if tmp_root.is_dir() and not tmp_root.is_symlink():
        candidate_dirs = [tmp_root / "openclaw"]
        uids = {os.getuid()}
        if engine_uid is not None:
            uids.add(engine_uid)
        for uid in sorted(uids):
            candidate_dirs.append(tmp_root / f"openclaw-{uid}")
        for lock_dir in candidate_dirs:
            if not lock_dir.is_dir() or lock_dir.is_symlink():
                continue
            for entry in lock_dir.iterdir():
                name = entry.name
                if name != "gateway.state.lock" and not (name.startswith("state.") and name.endswith(".lock")):
                    continue
                if entry.is_symlink() or not entry.is_file():
                    continue
                entry.unlink(missing_ok=True)
                removed_locks += 1

    cleared_leases = 0
    sqlite_path = state_dir / "state" / "openclaw.sqlite"
    if sqlite_path.parent.is_symlink():
        raise ValueError("symlinked OpenClaw SQLite directory")
    if sqlite_path.is_file() and not sqlite_path.is_symlink():
        conn = sqlite3.connect(str(sqlite_path), timeout=2.0)
        try:
            exists = conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='state_leases'").fetchone()
            if exists:
                cur = conn.execute("DELETE FROM state_leases WHERE scope = 'gateway-owner' AND lease_key = 'global'")
                cleared_leases = cur.rowcount if cur.rowcount and cur.rowcount > 0 else 0
                conn.commit()
        finally:
            conn.close()

    if removed_locks or cleared_leases:
        logger.info("Fast-recovered OpenClaw gateway lock (files=%d, leases=%d)", removed_locks, cleared_leases)
        return "recovered_fast"
    return "clean_start"


async def recover_stale_gateway_lock(binary: str, env: dict[str, str]) -> str:
    """启动前在持久用户卷上清理前代已停止沙箱遗留的 OpenClaw Gateway 锁。"""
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
    command = wrap_engine_command(
        [
            binary,
            "gateway",
            "run",
            "--bind",
            "loopback",
            "--port",
            str(GATEWAY_PORT),
            "--auth",
            "token",
        ]
    )
    gateway = await asyncio.create_subprocess_exec(
        *command,
        env=env,
        stdout=asyncio.subprocess.DEVNULL,
        stderr=stderr_stream,
        start_new_session=True,
    )
    collector = BoundedStderrCollector(gateway.stderr)
    try:
        yield gateway
    finally:
        try:
            await terminate_process_group(gateway, term_timeout=10.0, isolated=True)
        finally:
            await collector.close()


def _gateway_token() -> str:
    state = handoff_v1.current()
    if state and state.gateway:
        return state.gateway.token
    return secrets.token_urlsafe(32)


class OpenClawLauncher(BaseRuntimeRunner):
    engine = EngineType.OPENCLAW
    binary_name = "openclaw"
    display_name = "OpenClaw"
    ready_timeout = GATEWAY_READY_TIMEOUT
    require_agent_info_for_proxy = False

    def get_tracer(self):
        return tracer

    def validate_runtime_environment(self) -> None:
        if sys.platform != "linux" or Path.cwd().resolve() not in {
            Path("/opt/adapter"),
            Path("/app/workspace"),
            Path("/app/adapter/run"),
        }:
            raise RuntimeError("use the OpenClaw sandbox image entrypoint")

    def resolve_binary(self) -> str:
        binary = shutil.which("openclaw")
        if not binary:
            raise RuntimeError("install openclaw in the sandbox first")
        return binary

    def configure_settings(self, settings: Settings) -> None:
        configure_gateway(settings)

    def uses_platform_model(self, settings: Settings) -> bool:
        return bool(settings.openclaw_model_provider)

    def configure_telemetry(self, settings: Settings, prompt: str | None):
        endpoint = os.environ.get("OTEL_EXPORTER_OTLP_ENDPOINT")
        if endpoint:
            return configure_otel(settings, endpoint)
        if prompt is None or self.uses_platform_model(settings):
            return configure_relay_otel(settings.agent_app_code)
        return None

    def prepare_environment(self, settings: Settings, binary: str) -> None:
        if settings.mounted_storage and not settings.ephemeral_state:
            user_volume = USER_VOLUME.absolute()
            for part in (user_volume, *user_volume.parents):
                if part.is_symlink():
                    raise ValueError("symlinked engine directory is not allowed")
            user_volume.mkdir(parents=True, exist_ok=True, mode=0o711)
            identity = engine_identity()
            if identity is not None:
                # 双 UID 模式保持 /app/.storage/user 根目录归 root (0711)，避免引擎 UID 1000 接触卷根或存量残留 .aidev-adapter；
                # 兼容存量已归 UID 1000 的旧卷，不强行破坏其属主。
                vol_fd = os.open(user_volume, os.O_RDONLY | os.O_DIRECTORY | getattr(os, "O_NOFOLLOW", 0))
                try:
                    if os.fstat(vol_fd).st_uid == os.getuid():
                        os.fchmod(vol_fd, 0o711)
                finally:
                    os.close(vol_fd)
                state_dir = engine_writable_directory(user_volume / "state", boundary=user_volume)
            else:
                user_root = engine_writable_directory(user_volume)
                state_dir = engine_writable_directory(user_root / "state")
        elif settings.mounted_storage and settings.ephemeral_state:
            user_local = resolve_writable_directory(
                USER_VOLUME, settings.root / "openclaw-user", boundary=settings.root
            )
            state_dir = engine_writable_directory(user_local / "state", boundary=settings.root)
        else:
            state_dir = engine_writable_directory(settings.root / "openclaw-state", boundary=settings.root)
        local_tmp = engine_writable_directory(settings.root / "openclaw-tmp", boundary=settings.root)
        local_cache = engine_writable_directory(settings.root / "openclaw-cache", boundary=settings.root)
        settings.engine_env.update(
            {
                "OPENCLAW_STATE_DIR": str(state_dir),
                "OPENCLAW_GATEWAY_TOKEN": _gateway_token(),
                "TMPDIR": str(local_tmp),
                "XDG_CACHE_HOME": str(local_cache),
            }
        )
        for name in ("OPENCLAW_MODEL_KEY", "OPENCLAW_APP_AUTH"):
            os.environ.pop(name, None)
        settings.command = [binary, "acp"]

    def configure_proxy_profile(self, settings: Settings, address: str) -> None:
        _configure_proxy_profile(settings, address)

    async def setup_runtime_services(self, stack: AsyncExitStack, settings: Settings, prompt: str | None) -> None:
        if not os.environ.get("OTEL_EXPORTER_OTLP_ENDPOINT") and prompt is None:
            suppress_tool_spans = direct_gateway_enabled(settings, settings.engine_env)
            await stack.enter_async_context(engine_trace_receiver(settings, suppress_tool_spans=suppress_tool_spans))

    def create_platform_client(self, settings: Settings):
        return PlatformClient(settings)

    def create_synchronizer(self, settings: Settings, client):
        return ConfigSynchronizer(settings, client)

    def create_adapter(self, settings: Settings, snapshot: Snapshot):
        return Adapter(settings, snapshot)

    def before_config_sync(self, settings: Settings, span) -> None:
        if settings.mounted_storage:
            try:
                read_only = bool(os.statvfs(AGENT_VOLUME).f_flag & os.ST_RDONLY)
            except OSError:
                logger.warning("Could not read mount flags for %s", AGENT_VOLUME)
            else:
                span.set_attribute("aidev.sandbox.agent_volume.read_only", read_only)
                logger.info("Agent volume %s read_only=%s", AGENT_VOLUME, read_only)

    def apply_reload_change(
        self,
        settings: Settings,
        preview: dict | None,
        change: dict,
        store: CredentialStore | None,
        model_proxy: PlatformModelProxy | None,
    ) -> tuple[Settings, dict | None, Settings, dict | None]:
        token = change["access_token"]
        if store is not None:
            token = store.apply_reload_token(token, version=change.get("credential_version"))
        updated = settings.model_copy(deep=True)
        updated.access_token = SecretStr(token)
        if model_proxy is None:
            if "OPENCLAW_MODEL_KEY" in updated.engine_env:
                updated.engine_env["OPENCLAW_MODEL_KEY"] = token
            if "OPENCLAW_APP_AUTH" in updated.engine_env:
                updated.engine_env["OPENCLAW_APP_AUTH"] = json.dumps(
                    {"bk_app_code": updated.agent_app_code, "access_token": token}
                )
        if "AIDEV_ACCESS_TOKEN" in updated.engine_env:
            updated.engine_env["AIDEV_ACCESS_TOKEN"] = token
        next_settings = updated.model_copy(deep=True)
        next_settings.version = change.get("agent_version", settings.version)
        next_settings.source_revision = change["revision"]
        next_settings.generation = change["generation"]
        next_settings.engine_env = {
            key: value
            for key, value in next_settings.engine_env.items()
            if not key.startswith("AIDEV_MCP_") and key != "AIDEV_ACCESS_TOKEN"
        }
        next_preview = None if next_settings.config_source == "agent_info" else {"mcp_server_config": change["mcp"]}
        return updated, preview, next_settings, next_preview

    async def serve_resident(
        self,
        adapter,
        *,
        receipt: dict,
        gateway_ready_ms: int | None,
        startup_trace: dict[str, str],
        on_credential_refresh,
    ) -> dict | None:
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
        await supervise(
            settings,
            preview,
            binary,
            prompt,
            model_proxy=model_proxy,
            credential_store=credential_store,
        )


_LAUNCHER = OpenClawLauncher()


async def prepare_generation(
    stack,
    settings,
    preview,
    binary,
    *,
    resident: ResidentGateway | None = None,
    checkpoint=None,
    restore=None,
    model_proxy: PlatformModelProxy | None = None,
    credential_store: CredentialStore | None = None,
):
    store = credential_store or CredentialStore(settings.access_token.get_secret_value())
    loop = asyncio.get_running_loop()
    sync_started = loop.time()
    # 配置预检时旧 Gateway 仍在运行。失败只需重新绑定旧代理和凭据，不强制重启。
    if resident is not None and restore is None:
        resident.switch_started = False
    applied = await _LAUNCHER.sync_snapshot(settings, preview, checkpoint=checkpoint, restore=restore)
    snapshot = applied.snapshot
    await stack.enter_async_context(platform_engine_export(applied.effective_trace_targets))
    active_adapter: list[Adapter | None] = [None]

    def _has_active_turn() -> bool:
        current = active_adapter[0]
        return current.has_active_turn() if current is not None else False

    if model_proxy is not None and snapshot.model_code:
        # 延迟绑定至 Adapter 运行时，Gateway 启动及空闲期拒绝模型请求。
        def _active_model_parent(trace_id: int):
            current = active_adapter[0]
            runtime = getattr(current, "runtime", None) if current is not None else None
            return runtime.model_parent(trace_id) if runtime is not None else None

        model_proxy.route = ModelRoute(
            settings=settings,
            model=snapshot.model_code,
            model_parent=_active_model_parent,
            expected_prompt=snapshot.expected_prompt,
            token_provider=store,
            extra_headers={"X-Model-Name": snapshot.model_code},
            fallback_model=snapshot.fallback_model,
            generation_options=snapshot.generation_options,
            agent_id=snapshot.agent_id,
            agent_name=snapshot.agent_name,
        )
        stack.push_async_callback(model_proxy.route.retire, model_proxy)
    mcp_routes = getattr(snapshot, "mcp_routes", None)
    discovery_tracker = DiscoveryTracker(is_active=_has_active_turn) if mcp_routes else None
    if mcp_routes:
        mcp_urls = await stack.enter_async_context(
            runtime_mcp_config(mcp_routes, store, is_active=_has_active_turn, discovery_tracker=discovery_tracker)
        )
        _rewrite_openclaw_mcp_urls(snapshot, mcp_urls)
    logger.info("OpenClaw configuration synchronized in %d ms", round((loop.time() - sync_started) * 1000))
    env = {**settings.engine_env, **snapshot.environment}
    if snapshot_path := getattr(snapshot, "path", None):
        grant_engine_readonly_access(snapshot_path, boundary=settings.root)
    if engine_home := env.get("HOME"):
        grant_engine_access(Path(engine_home), boundary=settings.root)
    gateway_started = loop.time()
    reused = False
    if resident is not None:
        rollback = restore is not None and resident.switch_started
        resident.switch_started = True
        reused = await resident.prepare(snapshot, env, rollback=rollback)
    if reused:
        gateway = resident.process
        mode = "gateway_adopt" if resident.adopted else "hot_reload"
        trace.get_current_span().set_attribute("aidev.config.mode", mode)
        resident.adopted = False
    else:
        gateway_stack = resident.stack if resident is not None else stack
        gateway, gateway_started = await _start_gateway(gateway_stack, settings, binary, env)
        if resident is not None:
            resident.process = gateway
    # 在 Gateway 启动加载期间同步初始化 Adapter（含本地 WAL Journal），完全隐藏初始化耗时。
    adapter = await enter_generation(stack, settings, snapshot, Adapter)
    adapter._granted_snapshot_path = getattr(snapshot, "path", None)
    active_adapter[0] = adapter
    if discovery_tracker is not None and isinstance(getattr(adapter, "runtime", None), OpenClawACP):
        adapter.runtime.set_discovery_tracker(discovery_tracker)
    if not reused:
        with progress.phase("openclaw.gateway.wait_ready"), startup_span(tracer, "openclaw.gateway.wait_ready"):
            try:
                await wait_for_gateway(gateway)
            except Exception:
                discovery_error = discovery_tracker.unrecovered_failure() if discovery_tracker is not None else None
                if discovery_error is not None:
                    raise discovery_error from None
                raise
    return adapter, gateway, round((loop.time() - gateway_started) * 1000), applied


async def _start_gateway(stack, settings, binary, env):
    if settings.mounted_storage and not settings.ephemeral_state:
        with progress.phase("openclaw.lock.recover"), startup_span(tracer, "openclaw.lock_recover") as lock_span:
            state_dir_env = env.get("OPENCLAW_STATE_DIR")
            identity = engine_identity()
            outcome = None
            # Never open engine-writable SQLite or lock files as the privileged Adapter.
            if state_dir_env and identity is None:
                try:
                    outcome = fast_recover_stale_gateway_lock(Path(state_dir_env))
                except (sqlite3.Error, OSError, ValueError) as exc:
                    logger.warning("Fast OpenClaw lock recovery fell back to CLI: error=%s", type(exc).__name__)
            if outcome is None:
                outcome = await recover_stale_gateway_lock(binary, env)
            lock_span.set_attribute("aidev.lock_recover.outcome", outcome)
    with progress.phase("openclaw.gateway.start"), startup_span(tracer, "openclaw.gateway.start"):
        gateway_log = asyncio.subprocess.PIPE
        started = asyncio.get_running_loop().time()
        gateway = await stack.enter_async_context(_managed_gateway(binary, env, gateway_log))
    return gateway, started


async def run_generation(
    settings,
    preview,
    binary,
    prompt,
    receipt,
    carrier,
    *,
    resident: ResidentGateway | None = None,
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
                resident=resident,
                checkpoint=checkpoint,
                restore=restore,
                model_proxy=model_proxy,
                credential_store=store,
            )
            if prompt is None:
                try:
                    async with asyncio.timeout(GATEWAY_READY_TIMEOUT):
                        await adapter.ready(prewarm_sessions=True)
                except Exception:
                    if isinstance(adapter, Adapter):
                        discovery_error = adapter.unrecovered_discovery_failure()
                        if discovery_error is not None:
                            raise discovery_error from None
                    raise
            _PROPAGATOR.inject(registration_trace)
        logger.info("OpenClaw Gateway ready in %d ms", gateway_ready_ms)
        refresh_credential = _LAUNCHER.make_credential_refresher(store, adapter)

        if prompt is None:
            with progress.phase("runner.connect"):
                change = await run_runner_with_gateway(
                    gateway,
                    _LAUNCHER.serve_resident(
                        adapter,
                        receipt=receipt,
                        gateway_ready_ms=gateway_ready_ms,
                        startup_trace=registration_trace,
                        on_credential_refresh=refresh_credential,
                    ),
                )
                return change, applied
        await _LAUNCHER.run_single_prompt(adapter, prompt)
        return None, applied


async def supervise(
    settings,
    preview,
    binary,
    prompt,
    *,
    model_proxy: PlatformModelProxy | None = None,
    credential_store: CredentialStore | None = None,
):
    async with AsyncExitStack() as stack:
        generation_fn = run_generation
        if (
            prompt is None
            and model_proxy is not None
            and settings.mounted_storage
            and settings.source_revision
            and not OpenClawSpec.agent_dir.is_symlink()
            and direct_gateway_enabled(settings, settings.engine_env)
        ):
            settings.native_config["gateway"]["reload"] = {"mode": "hybrid"}
            # 双 UID 下替换目录会短暂收紧读权限。Native fs.watch 在这段窗口可能因 EACCES 退出。
            # 改由提交后显式调用 skills.status(refresh=true) 刷新会话快照。
            settings.native_config.setdefault("skills", {}).setdefault("load", {})["watch"] = False
            state = handoff_v1.current()
            if state and state.gateway:
                resident = state.gateway
                if resident.root != settings.root or resident.port != GATEWAY_PORT:
                    raise ValueError("inconsistent OpenClaw handoff")
            else:
                resident = ResidentGateway(settings.root, GATEWAY_PORT)
                if state:
                    state.gateway = resident
                    state.stack.push_async_callback(resident.close)
                else:
                    stack.push_async_callback(resident.close)
            generation_fn = partial(run_generation, resident=resident)
        elif (state := handoff_v1.current()) and state.gateway:
            await state.gateway.close()
            state.gateway = None
        await _LAUNCHER.supervise_with_checkpoints(
            settings,
            preview,
            binary,
            prompt,
            model_proxy=model_proxy,
            credential_store=credential_store,
            generation_fn=generation_fn,
        )


async def run(config: Path | dict, prompt: str | None) -> None:
    await _LAUNCHER.run(config, prompt)


async def run_bootstrap():
    harden_process()
    async with progress.reporting():
        # PaaS supplies bootstrap data as environment variables. Keep credentials off the user PV.
        store_runner_ticket(os.environ.pop("CHANNEL_RUNNER_TICKET"))
        os.environ.pop("CHANNEL_RUNNER_TICKET_FILE", None)
        try:
            if os.environ.get("AIDEV_ADAPTER_SUPERVISED") == "1":
                profile = json.loads(os.environ.pop("AIDEV_ADAPTER_CONFIG"))
                await run(lifecycle.restore_profile(profile), None)
                return
            with tempfile.TemporaryDirectory(prefix="aidev-bootstrap-") as directory:
                profile = Path(directory) / "profile.json"
                write_private(profile, os.environ.pop("AIDEV_ADAPTER_CONFIG"))
                os.environ["AIDEV_UNLINK_PROFILE"] = "1"
                await run(profile, None)
        finally:
            os.environ.pop("AIDEV_UNLINK_PROFILE", None)
            clear_runner_ticket()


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
