"""Best-effort progress for the first bootstrap, before the Runner socket exists."""

import asyncio
import logging
import os
import re
import time
from contextlib import asynccontextmanager, contextmanager
from contextvars import ContextVar

import httpx

from ..protocols.models import gateway_headers

logger = logging.getLogger(__name__)
_active = ContextVar("startup_progress", default=None)


def _reason(exc):
    message = str(exc)
    exited = re.fullmatch(r"OpenClaw Gateway exited (?:unexpectedly )?with status (-?\d{1,3})", message)
    if exited:
        return "gateway_exit_" + exited[1]
    if message.startswith("OpenClaw Gateway readiness timed out; last probe: "):
        http = re.search(r"HTTP (\d{3})$", message)
        return "probe_http_" + http[1] if http else "probe_unreachable"
    reasons = {
        "AIDev API rejected the request": "api_rejected",
        "AIDev API returned invalid envelope": "invalid_envelope",
        "AIDev request failed": "api_unavailable",
        "Channel rejected Runner registration (1008)": "registration_rejected",
        "runner registration rejected": "registration_rejected",
    }
    category = type(exc).__name__
    return reasons.get(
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

    async def send(self, event):
        attempts = 2 if event["outcome"] == "failed" else 1
        for _ in range(attempts):
            try:
                async with asyncio.timeout(2):
                    response = await self.client.post(self.url, json=event, headers={"X-Startup-Ticket": self.ticket})
                if response.is_success or response.status_code == 409:
                    return
                if response.status_code < 500:
                    break
            except (TimeoutError, httpx.HTTPError):
                continue
        logger.warning("Startup progress delivery failed: stage=%s outcome=%s", event["stage"], event["outcome"])

    def emit(self, outcome, detail=""):
        event = {
            "stage": self.stage,
            "outcome": outcome,
            "detail": detail,
            "elapsed_ms": round((time.monotonic() - self.started) * 1000),
        }
        task = asyncio.create_task(self.send(event))
        self.tasks.add(task)
        task.add_done_callback(self.tasks.discard)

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
            if not self.stage:
                self.stage = "adapter.init"
            self.emit("failed", _reason(exc))
            self.done = True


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


@asynccontextmanager
async def reporting():
    url = os.environ.pop("AIDEV_STARTUP_PROGRESS_URL", "")
    ticket = os.environ.pop("AIDEV_STARTUP_PROGRESS_TICKET", "")
    if not url.startswith("https://") or not ticket:
        yield
        return
    # Bootstrap identity is independent of the profile so invalid profiles can still report failures.
    app_code = os.environ.pop("AIDEV_STARTUP_PROGRESS_APP_CODE", "")
    tenant = os.environ.pop("AIDEV_STARTUP_PROGRESS_TENANT_ID", "")
    token = os.environ.get("AIDEV_ACCESS_TOKEN", "")
    headers = gateway_headers(app_code, tenant, token) if app_code and token else {}
    async with httpx.AsyncClient(follow_redirects=False, trust_env=False, headers=headers) as client:
        reporter = StartupReporter(url, ticket, client)
        token = _active.set(reporter)
        try:
            with phase("adapter.init"):
                yield
        finally:
            _active.reset(token)
            if reporter.tasks:
                await asyncio.gather(*reporter.tasks, return_exceptions=True)
