"""Best-effort progress for the first bootstrap, before the Runner socket exists."""

import asyncio
import json
import logging
import os
import re
import time
from contextlib import asynccontextmanager, contextmanager
from contextvars import ContextVar
from urllib.parse import urlsplit

import httpx

from .otel import drain_relay_spans, relay_enabled
from ..exceptions import BuiltinMCPDiscoveryError
from ..protocols.models import gateway_headers

logger = logging.getLogger(__name__)
_active = ContextVar("startup_progress", default=None)
# 单次回调携带的 Span 数量，配合 Channel 侧 64 KiB 的请求体上限。
SPAN_BATCH_SIZE = 16
_MCP_FAILURES = {
    "invalid MCP configuration",
    "duplicate MCP configuration",
    "selected MCP is not bound to this agent",
    "invalid MCP headers",
    "unresolved or privileged MCP credentials are not allowed",
    "invalid MCP name",
    "platform-provided stdio MCP requires a separately approved launcher",
    "remote MCP must use HTTP or HTTPS",
    "remote MCP must use HTTPS",
    "unsupported MCP transport",
    "MCP selected_tools must contain literal tool names",
}
_SKILL_FAILURES = {
    "invalid Skill configuration",
    "Skill code must be explicit",
    "Skill version must be explicit",
    "selected Skill is not bound to this agent",
    "Skill version pins must refer to selected bound Skills",
    "invalid or duplicate Skill code",
}
_MESSAGE_REASONS = {
    "AIDev API rejected the request": "api_rejected",
    "AIDev API returned invalid envelope": "invalid_envelope",
    "AIDev request failed": "api_unavailable",
    "Channel rejected Runner registration (1008)": "registration_rejected",
    "runner registration rejected": "registration_rejected",
    "agent identity mismatch": "identity_mismatch",
    "agent access is not authorized": "access_denied",
    "MCP credential destination is not explicitly allowed": "mcp_auth_origin",
    "OpenClaw platform model selection requires a bound model": "model_missing",
    "platform model selection requires a bound model": "model_missing",
    "invalid platform model code": "model_missing",
    "prompt must contain system/developer instructions only": "invalid_prompt",
    "prompt must be a mapping": "invalid_prompt",
    **dict.fromkeys(_MCP_FAILURES, "invalid_mcp"),
    **dict.fromkeys(_SKILL_FAILURES, "invalid_skill"),
}


def failure_reason(exc):
    if isinstance(exc, BuiltinMCPDiscoveryError):
        return exc.diagnostic.detail_code
    message = str(exc)
    exited = re.fullmatch(r"OpenClaw Gateway exited (?:unexpectedly )?with status (-?\d{1,3})", message)
    if exited:
        return "gateway_exit_" + exited[1]
    engine_exited = re.fullmatch(r"(?:Pi|Engine) process exited with status (-?\d{1,3})", message)
    if engine_exited:
        return "engine_exit_" + engine_exited[1]
    if message.startswith("OpenClaw Gateway readiness timed out; last probe: "):
        http = re.search(r"HTTP (\d{3})$", message)
        return "probe_http_" + http[1] if http else "probe_unreachable"
    status = re.fullmatch(r"AIDev request failed: HTTP (\d{3})", message)
    if status:
        return "api_http_" + status[1]
    if message.startswith("agent volume missing Skill "):
        return "skill_missing"
    if message.startswith("invalid Skill version for "):
        return "invalid_skill"
    category = type(exc).__name__
    return _MESSAGE_REASONS.get(
        message,
        category
        if category
        in {
            "KeyError",
            "ValueError",
            "ValidationError",
            "PlatformError",
            "FileNotFoundError",
            "PermissionError",
            "TimeoutError",
            "ConnectionError",
            "RuntimeError",
            "OSError",
        }
        else "failed",
    )


class StartupReporter:
    def __init__(self, url, ticket, client):
        self.url = url
        self.ticket = ticket
        self.client = client
        self.tasks = set()
        self.stage = ""
        self.started = 0.0
        self.done = False
        self.failed = False

    async def send(self, event):
        await self._post_event(event)

    async def _post_event(self, event, *, legacy_fallback=None):
        attempts = 2 if event["outcome"] == "failed" else 1
        for _ in range(attempts):
            try:
                async with asyncio.timeout(2):
                    response = await self.client.post(self.url, json=event, headers={"X-Startup-Ticket": self.ticket})
                if response.is_success or response.status_code == 409:
                    return
                if response.status_code == 400 and legacy_fallback is not None:
                    # 混合版本兼容：旧版 Channel 不认识新增阶段或结构化诊断时，仅在 400 未落盘后降级补发一次旧格式事件。
                    await self._post_event(legacy_fallback)
                    return
                if response.status_code < 500:
                    break
            except (TimeoutError, httpx.HTTPError):
                continue
        logger.warning("Startup progress delivery failed: stage=%s outcome=%s", event["stage"], event["outcome"])

    async def send_spans(self, spans):
        # Channel 按 span_id 去重，超时后重发不会重复导出。
        for _ in range(2):
            try:
                async with asyncio.timeout(2):
                    response = await self.client.post(
                        self.url, json={"spans": spans}, headers={"X-Startup-Ticket": self.ticket}
                    )
                if response.is_success or response.status_code < 500:
                    if not response.is_success:
                        logger.warning("Startup spans rejected: HTTP %s", response.status_code)
                    return
            except (TimeoutError, httpx.HTTPError):
                continue
        logger.warning("Startup spans delivery failed: count=%d", len(spans))

    def schedule(self, coroutine):
        task = asyncio.create_task(coroutine)
        self.tasks.add(task)
        task.add_done_callback(self.tasks.discard)

    def flush_spans(self):
        while spans := drain_relay_spans(SPAN_BATCH_SIZE):
            self.schedule(self.send_spans(spans))

    def emit(self, outcome, detail="", *, diagnostic=None, elapsed_ms=None, legacy_fallback=None):
        elapsed = round((time.monotonic() - self.started) * 1000) if elapsed_ms is None else max(0, int(elapsed_ms))
        event = {
            "stage": self.stage,
            "outcome": outcome,
            "detail": detail,
            "elapsed_ms": elapsed,
        }
        if diagnostic is not None:
            event["diagnostic"] = diagnostic
        if relay_enabled():
            # 告知 Channel 阶段 Span 由 Adapter 转交，不再按进度事件补记。
            event["relay"] = True
        if legacy_fallback is not None and type(self).send is _DEFAULT_REPORTER_SEND:
            self.schedule(self._post_event(event, legacy_fallback=legacy_fallback))
        else:
            self.schedule(self.send(event))
        # 阶段 Span 先于进度事件结束，随本次事件一起交给 Channel。
        self.flush_spans()

    def advance(self, stage):
        if self.done:
            return
        if self.stage:
            self.emit("ok")
        self.stage = stage
        self.started = time.monotonic()
        if stage:
            self.emit("started")
        else:
            self.done = True

    def finish(self, stage):
        if not self.done and self.stage == stage:
            self.emit("ok")
            self.stage = ""

    def fail(self, exc):
        if not self.done:
            if isinstance(exc, BuiltinMCPDiscoveryError):
                fallback_stage = self.stage or "adapter.init"
                elapsed = (
                    exc.elapsed_ms
                    if exc.elapsed_ms > 0
                    else round((time.monotonic() - self.started) * 1000)
                    if self.started
                    else 0
                )
                legacy = {
                    "stage": fallback_stage,
                    "outcome": "failed",
                    "detail": exc.diagnostic.legacy_detail_code,
                    "elapsed_ms": elapsed,
                }
                if relay_enabled():
                    legacy["relay"] = True
                self.stage = "adapter.mcp.discover"
                self.emit(
                    "failed",
                    exc.diagnostic.detail_code,
                    diagnostic=exc.diagnostic.to_payload(),
                    elapsed_ms=elapsed,
                    legacy_fallback=legacy,
                )
            else:
                if not self.stage:
                    self.stage = "adapter.init"
                detail = failure_reason(exc)
                legacy = None
                if detail.startswith("engine_exit_"):
                    elapsed = round((time.monotonic() - self.started) * 1000) if self.started else 0
                    legacy = {
                        "stage": self.stage,
                        "outcome": "failed",
                        "detail": "RuntimeError",
                        "elapsed_ms": elapsed,
                    }
                    if relay_enabled():
                        legacy["relay"] = True
                self.emit("failed", detail, legacy_fallback=legacy)
            self.done = True
            self.failed = True


_DEFAULT_REPORTER_SEND = StartupReporter.send


def is_bootstrapping() -> bool:
    reporter = _active.get()
    return reporter is not None and not reporter.done


def is_registered() -> bool:
    reporter = _active.get()
    return reporter is not None and reporter.done


@contextmanager
def phase(name):
    reporter = _active.get()
    if reporter:
        reporter.advance(name)
    try:
        yield
    except Exception as exc:
        if reporter:
            reporter.fail(exc)
        raise
    else:
        if reporter:
            reporter.finish(name)


def registered():
    reporter = _active.get()
    if reporter:
        reporter.advance("")


def _profile_identity() -> tuple[str, str, str]:
    raw = os.environ.get("AIDEV_ADAPTER_CONFIG", "")
    if not raw:
        return "", "", ""
    try:
        profile = json.loads(raw)
    except ValueError:
        return "", "", ""
    if not isinstance(profile, dict):
        return "", "", ""
    app_code = profile.get("agent_app_code")
    tenant = profile.get("tenant_id")
    endpoint = profile.get("endpoint")
    return (
        app_code if isinstance(app_code, str) else "",
        tenant if isinstance(tenant, str) else "",
        endpoint if isinstance(endpoint, str) else "",
    )


_DEFAULT_PORTS = {
    "http": 80,
    "https": 443,
    "ws": 80,
    "wss": 443,
}
_PAIRED_HTTP_SCHEME = {
    "http": "http",
    "https": "https",
    "ws": "http",
    "wss": "https",
}


def _parsed_origin(url: str, *, allowed_schemes: set[str]) -> tuple[str, str, int] | None:
    if not isinstance(url, str) or not url or any(ch.isspace() or ord(ch) < 32 or ch in "\\\x7f" for ch in url):
        return None
    try:
        parsed = urlsplit(url)
        port = parsed.port
    except ValueError:
        return None
    if (
        parsed.scheme not in allowed_schemes
        or not parsed.hostname
        or "@" in parsed.netloc
        or parsed.username is not None
        or parsed.password is not None
        or parsed.netloc.endswith(":")
        or parsed.fragment
        or "#" in url
        or (port is not None and not 1 <= port <= 65535)
    ):
        return None
    return parsed.scheme, parsed.hostname.lower(), _DEFAULT_PORTS[parsed.scheme] if port is None else port


def _same_origin(left: str, right: str, *, expected_schemes: set[str]) -> bool:
    left_origin = _parsed_origin(left, allowed_schemes=expected_schemes)
    if left_origin is None:
        return False
    left_scheme, left_host, left_port = left_origin
    paired_scheme = _PAIRED_HTTP_SCHEME.get(left_scheme)
    if paired_scheme is None:
        return False
    right_origin = _parsed_origin(right, allowed_schemes={paired_scheme})
    if right_origin is None:
        return False
    _, right_host, right_port = right_origin
    return left_host == right_host and left_port == right_port


@asynccontextmanager
async def reporting():
    url = os.environ.pop("AIDEV_STARTUP_PROGRESS_URL", "")
    # 兼容历史独立票据，默认复用 CHANNEL_RUNNER_TICKET（保留原变量供后续 bootstrap 落盘）。
    ticket = os.environ.pop("AIDEV_STARTUP_PROGRESS_TICKET", "") or os.environ.get("CHANNEL_RUNNER_TICKET", "")
    if not url or not ticket:
        yield
        return
    parsed_url = _parsed_origin(url, allowed_schemes={"http", "https"})
    if parsed_url is None or urlsplit(url).query:
        logger.warning("Skipping invalid startup progress URL")
        yield
        return
    url_scheme, _, _ = parsed_url
    # 兼容历史独立身份环境变量；默认从 AIDEV_ADAPTER_CONFIG 读取，格式损坏时退化为空以保证失败仍可上报。
    profile_app_code, profile_tenant, profile_endpoint = _profile_identity()
    app_code = os.environ.pop("AIDEV_STARTUP_PROGRESS_APP_CODE", "") or profile_app_code
    tenant = os.environ.pop("AIDEV_STARTUP_PROGRESS_TENANT_ID", "") or profile_tenant
    runner_url = os.environ.get("CHANNEL_RUNNER_URL", "")
    same_channel = _same_origin(runner_url, url, expected_schemes={"ws", "wss"})
    same_platform = _same_origin(profile_endpoint, url, expected_schemes={"https"})
    if url_scheme == "http":
        # 明文 HTTP 仅允许显式与 ws:// CHANNEL_RUNNER_URL 同源（同协议配对、同主机、同端口），绝不放宽到任意 HTTP 主机。
        if not same_channel:
            logger.warning("Skipping untrusted plaintext startup progress URL")
            yield
            return
        logger.warning("Startup progress configured with plaintext http://; use only on trusted networks")
    elif runner_url and not (same_channel or same_platform):
        logger.warning("Skipping startup progress URL due to origin mismatch")
        yield
        return
    token = os.environ.get("ACCESS_TOKEN", os.environ.get("AIDEV_ACCESS_TOKEN", ""))
    # 凭据边界：明文 HTTP 绝不发送 bk_app_secret。
    secret = os.environ.get("AIDEV_APP_SECRET", "") if url_scheme == "https" and (same_channel or same_platform) else ""
    headers = gateway_headers(app_code, tenant, token, secret) if app_code and token else {}
    async with httpx.AsyncClient(follow_redirects=False, trust_env=False, headers=headers) as client:
        reporter = StartupReporter(url, ticket, client)
        active_token = _active.set(reporter)
        try:
            with phase("adapter.init"):
                yield
        finally:
            _active.reset(active_token)
            if reporter.failed:
                # 启动失败时外层 adapter.prepare 在失败事件之后才结束，关闭客户端前补发。
                reporter.flush_spans()
            if reporter.tasks:
                await asyncio.gather(*reporter.tasks, return_exceptions=True)
