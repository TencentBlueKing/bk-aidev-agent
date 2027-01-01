"""内置 MCP 工具发现失败诊断、子进程受限 stderr 采集与四框架复用回归测试。"""

import asyncio
import json
import os
import sys
import time
from contextlib import AsyncExitStack
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest
from aidev_agent_adapter.enums import EngineType
from aidev_agent_adapter.exceptions import (
    BuiltinMCPDiscoveryDiagnostic,
    BuiltinMCPDiscoveryError,
    PlatformAPIError,
    PlatformError,
)
from aidev_agent_adapter.packages.process import BoundedStderrCollector
from aidev_agent_adapter.protocols.models import Bundle, Settings
from aidev_agent_adapter.runtimes.hermes.runner import HermesLauncher
from aidev_agent_adapter.runtimes.hermes.runner import _configure_proxy_profile as _configure_hermes_proxy
from aidev_agent_adapter.runtimes.hermes.spec import HermesSpec
from aidev_agent_adapter.runtimes.openclaw import runner as openclaw_runner
from aidev_agent_adapter.runtimes.opencode.runner import OpenCodeLauncher
from aidev_agent_adapter.runtimes.opencode.runner import _configure_proxy_profile as _configure_opencode_proxy
from aidev_agent_adapter.runtimes.opencode.spec import OpenCodeSpec
from aidev_agent_adapter.runtimes.pi import adapter as pi_adapter_mod
from aidev_agent_adapter.runtimes.pi.adapter import PiAdapter
from aidev_agent_adapter.runtimes.pi.runner import PiLauncher, _configure_proxy_profile
from aidev_agent_adapter.runtimes.pi.spec import PiSpec
from aidev_agent_adapter.services.adapter import Adapter
from aidev_agent_adapter.services.builtin_mcp import BUILTIN_NAME
from aidev_agent_adapter.services.config_sync import Snapshot
from aidev_agent_adapter.services.tool_runtime import (
    BuiltinRoute,
    DiscoveryTracker,
    ToolRuntime,
    classify_discovery_error,
)
from aidev_agent_adapter.telemetry import otel, progress
from opentelemetry import trace
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

_FAKE_PI_MCP_PROBE = r"""
import json
import os
import sys
import urllib.request

url = os.environ["AIDEV_PI_BUILTIN_MCP"]


def post(payload, sid=None):
    headers = {"Content-Type": "application/json", "Accept": "application/json, text/event-stream"}
    if sid:
        headers["Mcp-Session-Id"] = sid
    req = urllib.request.Request(url, data=json.dumps(payload).encode(), headers=headers, method="POST")
    with urllib.request.urlopen(req, timeout=5) as resp:
        return resp.status, resp.headers.get("Mcp-Session-Id"), resp.read()


_, sid, _ = post({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2025-06-18"}})
post({"jsonrpc": "2.0", "method": "notifications/initialized", "params": {}}, sid)
_, _, body = post({"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}}, sid)
reply = json.loads(body)
if "error" in reply:
    sys.stderr.write(("Adapter MCP error Bearer secret-token-leak " + "x" * 1024 + "\n") * 20)
    sys.stderr.flush()
    sys.exit(1)

for raw in sys.stdin:
    req = json.loads(raw)
    if req.get("type") == "get_state":
        sys.stdout.write(json.dumps({"id": req["id"], "type": "response", "success": True, "data": {}}) + "\n")
        sys.stdout.flush()
"""

_FAKE_ACP_MCP_PROBE = r"""
import json
import os
import sys
import urllib.request
from pathlib import Path

url = os.environ.get("AIDEV_HERMES_BUILTIN_MCP")
if not url:
    cfg = json.loads(Path(os.environ["OPENCODE_CONFIG"]).read_text(encoding="utf-8"))
    url = cfg["mcp"]["servers"]["aidev_runtime"]["url"]


def post(payload, sid=None):
    headers = {"Content-Type": "application/json", "Accept": "application/json, text/event-stream"}
    if sid:
        headers["Mcp-Session-Id"] = sid
    req = urllib.request.Request(url, data=json.dumps(payload).encode(), headers=headers, method="POST")
    with urllib.request.urlopen(req, timeout=5) as resp:
        return resp.headers.get("Mcp-Session-Id"), resp.read()


sid, _ = post({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2025-06-18"}})
post({"jsonrpc": "2.0", "method": "notifications/initialized", "params": {}}, sid)
_, body = post({"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}}, sid)
if "error" in json.loads(body):
    sys.stderr.write("Adapter MCP error secret-stderr-token\n")
    sys.stderr.flush()
    sys.exit(1)
"""


def _make_settings(tmp_path: Path, engine: EngineType) -> Settings:
    return Settings(
        endpoint="https://platform.example",
        agent_code="demo",
        agent_app_code="demo-app",
        tenant_id="default",
        version="1.0.0",
        engine=engine,
        config_source="agent_info",
        platform_model=True,
        access_token="tok-secret",
        root=tmp_path / f"root-{engine.value}",
        native_config={"model": {"base_url": "https://llm.example/v1"}},
    )


def _make_pi_snapshot(tmp_path: Path, settings: Settings) -> Snapshot:
    _configure_proxy_profile(settings, "http://127.0.0.1:44444/v1")
    snap_dir = tmp_path / "pi-snap"
    snap_dir.mkdir(exist_ok=True)
    spec = PiSpec()
    bundle = Bundle(agent_code="demo", version="1.0.0", model_code="deepseek-v3", mcp_servers={})
    spec.render_config(snap_dir, snap_dir, settings, bundle, {}, shared=None)
    return Snapshot(
        path=snap_dir,
        revision="rev-1",
        engine=EngineType.PI,
        model_code="deepseek-v3",
        mcp_routes={BUILTIN_NAME: BuiltinRoute(settings=settings, generation=1)},
    )


@pytest.mark.parametrize(
    ("scenario", "expected_reason", "expected_status", "expected_code", "expected_req_id"),
    [
        (
            lambda req: httpx.Response(
                404,
                request=req,
                headers={"X-Bkapi-Request-Id": "req-404-apigw"},
                json={"code": 1640401, "message": "API not found secret-body"},
            ),
            "route_not_found",
            404,
            "1640401",
            "req-404-apigw",
        ),
        (
            lambda req: httpx.Response(
                403,
                request=req,
                headers={"X-Request-Id": "req_403_auth"},
                json={"result": False, "error": {"code": "NO_PERMISSION"}},
            ),
            "auth_failed",
            403,
            "NO_PERMISSION",
            "req_403_auth",
        ),
        (
            lambda req: (_ for _ in ()).throw(httpx.ReadTimeout("timed out", request=req)),
            "timeout",
            None,
            None,
            None,
        ),
        (
            lambda req: (_ for _ in ()).throw(httpx.ConnectError("refused", request=req)),
            "unavailable",
            None,
            None,
            None,
        ),
        (
            lambda req: httpx.Response(
                503,
                request=req,
                headers={"X-Bkapi-Request-Id": "bad id /token\r\n"},
                json={"result": False, "error": {"code": "INTERNAL"}},
            ),
            "unavailable",
            503,
            "INTERNAL",
            None,
        ),
        (
            lambda req: httpx.Response(
                200,
                request=req,
                headers={"X-Bkapi-Request-Id": "req-200-bad"},
                text="not-json-body",
            ),
            "invalid_response",
            200,
            None,
            "req-200-bad",
        ),
        (
            lambda req: httpx.Response(
                200,
                request=req,
                headers={"X-Bkapi-Request-Id": "req-200-shape"},
                json={"result": True, "code": 0, "data": {"tools": "not-a-list"}},
            ),
            "invalid_response",
            200,
            None,
            "req-200-shape",
        ),
    ],
)
async def test_discovery_classifies_errors_and_records_sanitized_span(
    tmp_path, monkeypatch, scenario, expected_reason, expected_status, expected_code, expected_req_id
):
    settings = _make_settings(tmp_path, EngineType.PI)
    exporter = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    monkeypatch.setattr("aidev_agent_adapter.services.tool_runtime.tracer", provider.get_tracer(__name__))

    async def send(self, request, **kwargs):
        return scenario(request)

    monkeypatch.setattr(httpx.AsyncClient, "send", send)
    tracker = DiscoveryTracker()
    runtime = ToolRuntime(BuiltinRoute(settings=settings, generation=1), lambda: "tok-secret", tracker=tracker)
    with pytest.raises(PlatformError):
        await runtime.discover()

    recorded = tracker.unrecovered_failure()
    assert recorded is not None
    diag = recorded.diagnostic
    assert diag.reason == expected_reason
    assert diag.path == "/openapi/aidev/agents/v1/runtime/tools/"
    assert diag.http_status == expected_status
    assert diag.error_code == expected_code
    assert diag.request_id == expected_req_id
    assert "secret" not in json.dumps(diag.to_payload())

    (span,) = exporter.get_finished_spans()
    assert span.name == "adapter.mcp.discover"
    assert span.attributes["url.path"] == "/openapi/aidev/agents/v1/runtime/tools/"
    assert span.attributes["aidev.reason"] == f"mcp_discover_{expected_reason}"
    if expected_status is not None:
        assert span.attributes["http.response.status_code"] == expected_status
    if expected_code is not None:
        assert span.attributes["aidev.api.error_code"] == expected_code
    if expected_req_id is not None:
        assert span.attributes["bk.apigw.request_id"] == expected_req_id
    else:
        assert "bk.apigw.request_id" not in span.attributes


async def test_tracker_ignores_recoverable_post_registration_runtime_and_isolates_concurrency(tmp_path, monkeypatch):
    settings = _make_settings(tmp_path, EngineType.PI)
    fail_mode = {"fail": True}

    async def send(self, request, **kwargs):
        if fail_mode["fail"]:
            return httpx.Response(503, request=request, headers={"X-Bkapi-Request-Id": "req-503"}, text="down")
        return httpx.Response(
            200,
            request=request,
            json={
                "result": True,
                "code": 0,
                "data": {
                    "tools": [
                        {
                            "name": "ping",
                            "description": "ping",
                            "inputSchema": {"type": "object", "properties": {}},
                            "revision": "r1",
                            "credential_type": "null",
                        }
                    ]
                },
            },
        )

    monkeypatch.setattr(httpx.AsyncClient, "send", send)

    # 1. 有知识库时 503 降级为知识库工具，不记录启动失败。
    kb_tracker = DiscoveryTracker()
    kb_runtime = ToolRuntime(
        BuiltinRoute(settings=settings, generation=1, knowledge={"knowledge_base_id": [1]}),
        lambda: "tok",
        tracker=kb_tracker,
    )
    assert [t["name"] for t in await kb_runtime.discover()] == ["knowledge_retrieval"]
    assert kb_tracker.unrecovered_failure() is None

    # 2. 启动期首次失败后若重试恢复成功，清空启动失败；并发独立 tracker 互不串扰。
    t_a, t_b = DiscoveryTracker(), DiscoveryTracker()
    rt_a = ToolRuntime(BuiltinRoute(settings=settings, generation=1), lambda: "tok-fail", tracker=t_a)
    rt_b = ToolRuntime(BuiltinRoute(settings=settings, generation=1), lambda: "tok-ok", tracker=t_b)

    async def send_by_token(self, request, **kwargs):
        auth = request.headers.get("X-Bkapi-Authorization", "")
        if "tok-fail" in auth and fail_mode["fail"]:
            return httpx.Response(503, request=request, headers={"X-Bkapi-Request-Id": "req-503"}, text="down")
        return httpx.Response(
            200,
            request=request,
            json={
                "result": True,
                "code": 0,
                "data": {
                    "tools": [
                        {
                            "name": "ping",
                            "description": "ping",
                            "inputSchema": {"type": "object", "properties": {}},
                            "revision": "r1",
                            "credential_type": "null",
                        }
                    ]
                },
            },
        )

    monkeypatch.setattr(httpx.AsyncClient, "send", send_by_token)
    res_a, res_b = await asyncio.gather(rt_a.discover(), rt_b.discover(), return_exceptions=True)
    assert isinstance(res_a, PlatformAPIError)
    assert isinstance(res_b, list) and res_b[0]["name"] == "ping"
    assert t_a.unrecovered_failure() is not None
    assert t_b.unrecovered_failure() is None
    fail_mode["fail"] = False
    assert await rt_a.discover()
    assert t_a.unrecovered_failure() is None
    monkeypatch.setattr(httpx.AsyncClient, "send", send)

    # 3. 注册后 / 运行中发现失败以及活跃轮次中均不误报为启动失败。
    t_a.mark_ready()
    fail_mode["fail"] = True
    with pytest.raises(PlatformAPIError):
        await rt_a.discover()
    assert t_a.unrecovered_failure() is None

    active_tracker = DiscoveryTracker(is_active=lambda: True)
    rt_active = ToolRuntime(BuiltinRoute(settings=settings, generation=1), lambda: "tok", tracker=active_tracker)
    with pytest.raises(PlatformAPIError):
        await rt_active.discover()
    assert active_tracker.unrecovered_failure() is None


async def test_pi_startup_404_preserves_discovery_root_cause_over_eof_and_reports_progress(tmp_path, monkeypatch):
    fake_pi = tmp_path / "fake_pi_mcp.py"
    fake_pi.write_text(_FAKE_PI_MCP_PROBE, encoding="utf-8")
    settings = _make_settings(tmp_path, EngineType.PI)
    settings.command = [sys.executable, str(fake_pi)]
    snapshot = _make_pi_snapshot(tmp_path, settings)

    events = []
    relay = otel.RelaySpanProcessor()
    provider = TracerProvider()
    provider.add_span_processor(relay)
    monkeypatch.setattr(otel, "_relay", relay)
    monkeypatch.setattr("aidev_agent_adapter.services.tool_runtime.tracer", provider.get_tracer(__name__))

    async def send(self, request, **kwargs):
        if request.url.path == "/openapi/aidev/agents/v1/runtime/tools/":
            return httpx.Response(
                404,
                request=request,
                headers={"X-Bkapi-Request-Id": "req-pi-404"},
                json={"code": 1640401, "message": "API not found"},
            )
        return httpx.Response(204, request=request)

    async def report_post(client, url, *, json, headers):
        events.append(json)
        return httpx.Response(204)

    monkeypatch.setattr(httpx.AsyncClient, "send", send)
    monkeypatch.setattr(httpx.AsyncClient, "post", report_post)
    monkeypatch.setenv("CHANNEL_RUNNER_URL", "wss://channel.example/ws")
    monkeypatch.setenv("AIDEV_STARTUP_PROGRESS_URL", "https://channel.example/progress")
    monkeypatch.setenv("AIDEV_STARTUP_PROGRESS_TICKET", "ticket-1")

    with pytest.raises(BuiltinMCPDiscoveryError) as exc_info:
        async with progress.reporting(), PiAdapter(settings, snapshot) as adapter:
            with progress.phase("runner.connect"):
                await adapter.ready()

    assert exc_info.value.diagnostic == BuiltinMCPDiscoveryDiagnostic(
        reason="route_not_found",
        http_status=404,
        error_code="1640401",
        request_id="req-pi-404",
    )
    failed = [item for item in events if item.get("outcome") == "failed"]
    assert len(failed) == 1
    assert failed[0]["stage"] == "adapter.mcp.discover"
    assert failed[0]["detail"] == "mcp_discover_route_not_found"
    assert failed[0]["diagnostic"]["http_status"] == 404
    assert failed[0]["diagnostic"]["error_code"] == "1640401"
    assert failed[0]["diagnostic"]["request_id"] == "req-pi-404"
    assert "secret-token-leak" not in json.dumps(events)


async def test_pi_non_mcp_exit_reports_exit_status_without_leaking_stderr(tmp_path):
    crash_script = tmp_path / "crash_pi.py"
    crash_script.write_text(
        "import sys\nsys.stderr.write(('secret-user-input ' * 100 + '\\n') * 60)\nsys.stderr.flush()\nsys.exit(2)\n",
        encoding="utf-8",
    )
    settings = _make_settings(tmp_path, EngineType.PI)
    settings.command = [sys.executable, str(crash_script)]
    snapshot = _make_pi_snapshot(tmp_path, settings)
    async with PiAdapter(settings, snapshot) as adapter:
        with pytest.raises(RuntimeError, match="Pi process exited with status 2") as exc_info:
            await adapter.ready()
    assert "secret-user-input" not in str(exc_info.value)


@pytest.mark.parametrize("engine", [EngineType.HERMES, EngineType.OPENCODE])
async def test_hermes_and_opencode_preserve_discovery_root_cause_on_acp_exit(tmp_path, monkeypatch, engine):
    fake_acp = tmp_path / f"fake_{engine.value}_acp.py"
    fake_acp.write_text(_FAKE_ACP_MCP_PROBE, encoding="utf-8")
    settings = _make_settings(tmp_path, engine)
    settings.command = [sys.executable, str(fake_acp)]

    snap_dir = tmp_path / f"snap-{engine.value}"
    snap_dir.mkdir()
    if engine == EngineType.OPENCODE:
        _configure_opencode_proxy(settings, "http://127.0.0.1:44444/v1")
        spec = OpenCodeSpec()
        bundle = Bundle(
            agent_code="demo",
            version="1.0.0",
            model_code="deepseek-v3",
            mcp_servers={BUILTIN_NAME: {"url": "https://aidev-runtime.invalid/mcp"}},
        )
        spec.render_config(snap_dir, snap_dir, settings, bundle, bundle.mcp_servers, shared=None)
    else:
        _configure_hermes_proxy(settings, "http://127.0.0.1:44444/v1")
        spec = HermesSpec()
        bundle = Bundle(
            agent_code="demo",
            version="1.0.0",
            model_code="deepseek-v3",
            mcp_servers={BUILTIN_NAME: {"url": "https://aidev-runtime.invalid/mcp"}},
        )
        spec.render_config(snap_dir, snap_dir, settings, bundle, bundle.mcp_servers, shared=None)

    snapshot = Snapshot(
        path=snap_dir,
        revision="rev-1",
        engine=engine,
        model_code="deepseek-v3",
        mcp_routes={BUILTIN_NAME: BuiltinRoute(settings=settings, generation=1)},
    )

    async def send(self, request, **kwargs):
        return httpx.Response(
            404,
            request=request,
            headers={"X-Bkapi-Request-Id": f"req-{engine.value}-404"},
            json={"code": 1640401, "message": "API not found"},
        )

    monkeypatch.setattr(httpx.AsyncClient, "send", send)
    async with Adapter(settings, snapshot) as adapter:
        with pytest.raises(BuiltinMCPDiscoveryError) as exc_info:
            await adapter.ready()
    assert exc_info.value.diagnostic.reason == "route_not_found"
    assert exc_info.value.diagnostic.http_status == 404
    assert exc_info.value.diagnostic.error_code == "1640401"
    assert exc_info.value.diagnostic.request_id == f"req-{engine.value}-404"


async def test_openclaw_wait_for_gateway_preserves_discovery_root_cause(tmp_path, monkeypatch):
    settings = _make_settings(tmp_path, EngineType.OPENCLAW)
    snap_dir = tmp_path / "openclaw-snap"
    snap_dir.mkdir()
    (snap_dir / "openclaw.json").write_text(
        json.dumps({"mcp": {"servers": {BUILTIN_NAME: {"url": "https://aidev-runtime.invalid/mcp"}}}}),
        encoding="utf-8",
    )
    snapshot = Snapshot(
        path=snap_dir,
        revision="rev-1",
        engine=EngineType.OPENCLAW,
        model_code="deepseek-v3",
        mcp_routes={BUILTIN_NAME: BuiltinRoute(settings=settings, generation=1)},
    )

    async def fake_sync(*args, **kwargs):
        return openclaw_runner.Prepared(snapshot=snapshot, trace_target=None, checkpoint=None)

    async def fake_start_gateway(stack, settings, binary, env):
        return SimpleNamespace(returncode=1), 0.0

    async def fake_wait_for_gateway(gateway):
        url = json.loads((snap_dir / "openclaw.json").read_text())["mcp"]["servers"][BUILTIN_NAME]["url"]
        async with httpx.AsyncClient(trust_env=False) as client:
            init = await client.post(
                url,
                json={"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2025-06-18"}},
            )
            sid = init.headers["Mcp-Session-Id"]
            await client.post(
                url,
                headers={"Mcp-Session-Id": sid},
                json={"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}},
            )
        raise RuntimeError("OpenClaw Gateway exited with status 1")

    async def send(self, request, **kwargs):
        if request.url.path == "/openapi/aidev/agents/v1/runtime/tools/":
            return httpx.Response(
                404,
                request=request,
                headers={"X-Bkapi-Request-Id": "req-openclaw-404"},
                json={"code": 1640401, "message": "API not found"},
            )
        return await original_send(self, request, **kwargs)

    original_send = httpx.AsyncClient.send
    monkeypatch.setattr(httpx.AsyncClient, "send", send)
    monkeypatch.setattr(openclaw_runner._LAUNCHER, "sync_snapshot", fake_sync)
    monkeypatch.setattr(openclaw_runner, "_start_gateway", fake_start_gateway)
    monkeypatch.setattr(openclaw_runner, "wait_for_gateway", fake_wait_for_gateway)

    async with AsyncExitStack() as stack:
        with pytest.raises(BuiltinMCPDiscoveryError) as exc_info:
            await openclaw_runner.prepare_generation(stack, settings, None, "openclaw")
    assert exc_info.value.diagnostic.reason == "route_not_found"
    assert exc_info.value.diagnostic.http_status == 404
    assert exc_info.value.diagnostic.error_code == "1640401"
    assert exc_info.value.diagnostic.request_id == "req-openclaw-404"


async def test_bounded_stderr_collector_drains_large_output_without_blocking_or_leaking():
    proc = await asyncio.create_subprocess_exec(
        sys.executable,
        "-c",
        "import sys\nsys.stderr.write(('Adapter MCP error secret-token ' + 'A' * 2048 + '\\n') * 50)\nsys.stderr.flush()",
        stdout=asyncio.subprocess.DEVNULL,
        stderr=asyncio.subprocess.PIPE,
    )
    collector = BoundedStderrCollector(proc.stderr, max_bytes=1024)
    try:
        await asyncio.wait_for(proc.wait(), timeout=5)
        await collector.close(drain_timeout=1.0)
    finally:
        await collector.close()
    assert collector.total_bytes > 65536
    assert collector.truncated is True
    assert len(collector._buffer) <= 1024
    assert collector.sanitized_hint() == "mcp_error"


def test_classify_discovery_error_handles_unexpected_exceptions_safely():
    diag = classify_discovery_error(RuntimeError("sensitive-stack-trace-token"))
    assert diag.reason == "failed"
    assert diag.detail_code == "mcp_discover_failed"
    assert "sensitive" not in json.dumps(diag.to_payload())


@pytest.mark.parametrize(
    "bad_tool",
    [
        {"name": "lookup", "revision": "r1", "inputSchema": {"type": "object", "properties": {}}},
        {"name": "lookup", "revision": "r1", "description": "desc"},
        {"name": "lookup", "revision": "r1", "description": "desc", "inputSchema": "not-a-dict"},
    ],
)
async def test_missing_tool_description_or_schema_records_invalid_response_without_clearing_tracker(
    tmp_path, monkeypatch, bad_tool
):
    settings = _make_settings(tmp_path, EngineType.PI)
    monkeypatch.setattr("aidev_agent_adapter.services.tool_runtime.tracer", trace.NoOpTracerProvider().get_tracer("t"))

    async def send(self, request, **kwargs):
        return httpx.Response(
            200,
            request=request,
            headers={"X-Bkapi-Request-Id": "req-schema-200"},
            json={"result": True, "code": 0, "data": {"tools": [bad_tool]}},
        )

    monkeypatch.setattr(httpx.AsyncClient, "send", send)
    tracker = DiscoveryTracker()
    runtime = ToolRuntime(BuiltinRoute(settings=settings, generation=1), lambda: "tok", tracker=tracker)
    with pytest.raises(PlatformError):
        await runtime.discover()
    assert runtime.catalog is None
    recorded = tracker.unrecovered_failure()
    assert recorded is not None
    assert recorded.diagnostic == BuiltinMCPDiscoveryDiagnostic(
        reason="invalid_response",
        http_status=200,
        request_id="req-schema-200",
    )


async def test_unsampled_noop_tracer_preserves_http_status_and_request_id_on_format_error(tmp_path, monkeypatch):
    settings = _make_settings(tmp_path, EngineType.PI)
    monkeypatch.setattr("aidev_agent_adapter.services.tool_runtime.tracer", trace.NoOpTracerProvider().get_tracer("t"))

    async def send(self, request, **kwargs):
        return httpx.Response(
            200,
            request=request,
            headers={"X-Bkapi-Request-Id": "req-unsampled-200"},
            json={"result": True, "code": 0, "data": {"tools": "not-a-list"}},
        )

    monkeypatch.setattr(httpx.AsyncClient, "send", send)
    tracker = DiscoveryTracker()
    runtime = ToolRuntime(BuiltinRoute(settings=settings, generation=1), lambda: "tok", tracker=tracker)
    with pytest.raises(PlatformError):
        await runtime.discover()
    recorded = tracker.unrecovered_failure()
    assert recorded is not None
    assert recorded.diagnostic == BuiltinMCPDiscoveryDiagnostic(
        reason="invalid_response",
        http_status=200,
        request_id="req-unsampled-200",
    )


_HANG_AFTER_MCP_SCRIPT = r"""
import json
import os
import time
import urllib.request
from pathlib import Path

mode = os.environ["TEST_HANG_MODE"]
if mode != "plain_timeout":
    url = os.environ.get("AIDEV_PI_BUILTIN_MCP") or os.environ.get("AIDEV_HERMES_BUILTIN_MCP")
    if not url:
        cfg = json.loads(Path(os.environ["OPENCODE_CONFIG"]).read_text(encoding="utf-8"))
        url = cfg["mcp"]["servers"]["aidev_runtime"]["url"]

    def post(payload, sid=None):
        headers = {"Content-Type": "application/json", "Accept": "application/json, text/event-stream"}
        if sid:
            headers["Mcp-Session-Id"] = sid
        req = urllib.request.Request(url, data=json.dumps(payload).encode(), headers=headers, method="POST")
        with urllib.request.urlopen(req, timeout=5) as resp:
            return resp.headers.get("Mcp-Session-Id"), resp.read()

    sid, _ = post({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2025-06-18"}})
    post({"jsonrpc": "2.0", "method": "notifications/initialized", "params": {}}, sid)
    post({"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}}, sid)

time.sleep(30)
"""


def _build_engine_adapter_and_launcher(tmp_path: Path, engine: EngineType, script: Path, hang_mode: str):
    settings = _make_settings(tmp_path, engine)
    settings.command = [sys.executable, str(script)]
    settings.engine_env["TEST_HANG_MODE"] = hang_mode
    snap_dir = tmp_path / f"hang-snap-{engine.value}-{hang_mode}"
    snap_dir.mkdir(exist_ok=True)
    bundle = Bundle(
        agent_code="demo",
        version="1.0.0",
        model_code="deepseek-v3",
        mcp_servers={BUILTIN_NAME: {"url": "https://aidev-runtime.invalid/mcp"}},
    )
    if engine == EngineType.PI:
        _configure_proxy_profile(settings, "http://127.0.0.1:44444/v1")
        PiSpec().render_config(snap_dir, snap_dir, settings, bundle, {}, shared=None)
        snapshot = Snapshot(
            path=snap_dir,
            revision="rev-1",
            engine=engine,
            model_code="deepseek-v3",
            mcp_routes={BUILTIN_NAME: BuiltinRoute(settings=settings, generation=1)},
        )
        launcher = PiLauncher()
        launcher.ready_timeout = 0.8
        return PiAdapter(settings, snapshot), launcher, settings
    if engine == EngineType.OPENCODE:
        _configure_opencode_proxy(settings, "http://127.0.0.1:44444/v1")
        OpenCodeSpec().render_config(snap_dir, snap_dir, settings, bundle, bundle.mcp_servers, shared=None)
        launcher = OpenCodeLauncher()
    else:
        _configure_hermes_proxy(settings, "http://127.0.0.1:44444/v1")
        HermesSpec().render_config(snap_dir, snap_dir, settings, bundle, bundle.mcp_servers, shared=None)
        launcher = HermesLauncher()
    launcher.ready_timeout = 0.8
    snapshot = Snapshot(
        path=snap_dir,
        revision="rev-1",
        engine=engine,
        model_code="deepseek-v3",
        mcp_routes={BUILTIN_NAME: BuiltinRoute(settings=settings, generation=1)},
    )
    return Adapter(settings, snapshot), launcher, settings


@pytest.mark.parametrize("engine", [EngineType.HERMES, EngineType.OPENCODE, EngineType.PI])
@pytest.mark.parametrize("mode", ["mcp_404_hang", "plain_timeout", "external_cancel"])
async def test_handshake_hang_timeout_and_external_cancel_preserve_root_cause_and_cancel_semantics(
    tmp_path, monkeypatch, engine, mode
):
    script = tmp_path / "hang_probe.py"
    script.write_text(_HANG_AFTER_MCP_SCRIPT, encoding="utf-8")
    discovered = asyncio.Event()

    async def send(self, request, **kwargs):
        discovered.set()
        return httpx.Response(
            404,
            request=request,
            headers={"X-Bkapi-Request-Id": f"req-hang-{engine.value}"},
            json={"code": 1640401, "message": "API not found"},
        )

    monkeypatch.setattr(httpx.AsyncClient, "send", send)
    adapter, launcher, settings = _build_engine_adapter_and_launcher(tmp_path, engine, script, mode)
    async with adapter:
        if mode == "mcp_404_hang":
            with pytest.raises(BuiltinMCPDiscoveryError) as exc_info:
                await launcher.ensure_resident_ready(adapter, settings, None)
            assert exc_info.value.diagnostic == BuiltinMCPDiscoveryDiagnostic(
                reason="route_not_found",
                http_status=404,
                error_code="1640401",
                request_id=f"req-hang-{engine.value}",
            )
        elif mode == "plain_timeout":
            launcher.ready_timeout = 0.3
            with pytest.raises(TimeoutError):
                await launcher.ensure_resident_ready(adapter, settings, None)
        else:
            launcher.ready_timeout = 10.0
            task = asyncio.create_task(launcher.ensure_resident_ready(adapter, settings, None))
            await asyncio.wait_for(discovered.wait(), timeout=5.0)
            await asyncio.sleep(0.05)
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task


_PI_FAIL_AFTER_MCP_AND_STAY_ALIVE_SCRIPT = r"""
import json
import os
import signal
import sys
import time
import urllib.request
from pathlib import Path

signal.signal(signal.SIGTERM, signal.SIG_IGN)
Path(os.environ["TEST_PID_FILE"]).write_text(str(os.getpid()), encoding="utf-8")

url = os.environ["AIDEV_PI_BUILTIN_MCP"]


def post(payload, sid=None):
    headers = {"Content-Type": "application/json", "Accept": "application/json, text/event-stream"}
    if sid:
        headers["Mcp-Session-Id"] = sid
    req = urllib.request.Request(url, data=json.dumps(payload).encode(), headers=headers, method="POST")
    with urllib.request.urlopen(req, timeout=5) as resp:
        return resp.headers.get("Mcp-Session-Id"), resp.read()


sid, _ = post({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2025-06-18"}})
post({"jsonrpc": "2.0", "method": "notifications/initialized", "params": {}}, sid)
post({"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}}, sid)

line = sys.stdin.readline()
req = json.loads(line)
sys.stdout.write(json.dumps({"type": "response", "id": req["id"], "success": False, "error": "handshake failed"}) + "\n")
sys.stdout.flush()
time.sleep(30)
"""


@pytest.mark.parametrize("mode", ["timeout_during_cleanup", "external_cancel_during_cleanup"])
async def test_pi_failure_cleanup_interrupted_by_timeout_or_cancel_preserves_cause_and_reaps_process(
    tmp_path, monkeypatch, mode
):
    script = tmp_path / "pi_cleanup_race.py"
    script.write_text(_PI_FAIL_AFTER_MCP_AND_STAY_ALIVE_SCRIPT, encoding="utf-8")
    pid_file = tmp_path / f"pi-{mode}.pid"

    async def send(self, request, **kwargs):
        return httpx.Response(
            404,
            request=request,
            headers={"X-Bkapi-Request-Id": "req-pi-cleanup-404"},
            json={"code": 1640401, "message": "API not found"},
        )

    terminate_started = asyncio.Event()
    terminate_finished = asyncio.Event()
    real_terminate = pi_adapter_mod.terminate_process_group

    async def tracked_terminate(*args, **kwargs):
        terminate_started.set()
        try:
            return await real_terminate(*args, **kwargs)
        finally:
            terminate_finished.set()

    monkeypatch.setattr(httpx.AsyncClient, "send", send)
    monkeypatch.setattr(pi_adapter_mod, "terminate_process_group", tracked_terminate)
    monkeypatch.setattr(PiAdapter, "_SHUTDOWN_STDIN_TIMEOUT", 1.2)
    monkeypatch.setattr(PiAdapter, "_SHUTDOWN_TERM_TIMEOUT", 0.3)

    adapter, launcher, settings = _build_engine_adapter_and_launcher(tmp_path, EngineType.PI, script, mode)
    settings.engine_env["TEST_PID_FILE"] = str(pid_file)

    async with adapter:
        if mode == "timeout_during_cleanup":
            launcher.ready_timeout = 0.8
            with pytest.raises(BuiltinMCPDiscoveryError) as exc_info:
                await launcher.ensure_resident_ready(adapter, settings, None)
            assert terminate_started.is_set()
            assert not terminate_finished.is_set()
            assert exc_info.value.diagnostic == BuiltinMCPDiscoveryDiagnostic(
                reason="route_not_found",
                http_status=404,
                error_code="1640401",
                request_id="req-pi-cleanup-404",
            )
        else:
            launcher.ready_timeout = 10.0
            task = asyncio.create_task(launcher.ensure_resident_ready(adapter, settings, None))
            await asyncio.wait_for(terminate_started.wait(), timeout=5.0)
            assert not terminate_finished.is_set()
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
            assert not terminate_finished.is_set()

    assert terminate_finished.is_set()
    assert not adapter._cleanup_tasks
    child_pid = int(pid_file.read_text(encoding="utf-8").strip())
    with pytest.raises(ProcessLookupError):
        os.kill(child_pid, 0)


_PI_STDERR_FLOOD_ON_SHUTDOWN_SCRIPT = r"""
import json
import os
import signal
import sys
import time
from pathlib import Path

signal.signal(signal.SIGTERM, signal.SIG_IGN)
Path(os.environ["TEST_PID_FILE"]).write_text(str(os.getpid()), encoding="utf-8")

line = sys.stdin.readline()
req = json.loads(line)
sys.stdout.write(json.dumps({"type": "response", "id": req["id"], "success": False, "error": "boom"}) + "\n")
sys.stdout.flush()

sys.stdin.read()
chunk = ("Adapter MCP shutdown flood " + "X" * 4096 + "\n").encode("utf-8")
for _ in range(90):
    try:
        os.write(2, chunk)
    except OSError:
        break
time.sleep(60)
"""


async def test_pi_shutdown_drains_stderr_flood_and_exits_bounded_when_sigterm_ignored(tmp_path, monkeypatch):
    script = tmp_path / "pi_stderr_flood.py"
    script.write_text(_PI_STDERR_FLOOD_ON_SHUTDOWN_SCRIPT, encoding="utf-8")
    pid_file = tmp_path / "pi-flood.pid"

    monkeypatch.setattr(PiAdapter, "_SHUTDOWN_STDIN_TIMEOUT", 0.2)
    monkeypatch.setattr(PiAdapter, "_SHUTDOWN_TERM_TIMEOUT", 0.2)

    adapter, _launcher, settings = _build_engine_adapter_and_launcher(tmp_path, EngineType.PI, script, "flood")
    settings.engine_env["TEST_PID_FILE"] = str(pid_file)

    started = time.monotonic()
    async with adapter:
        with pytest.raises(RuntimeError, match="Pi RPC handshake failed"):
            await adapter.ready()
    elapsed = time.monotonic() - started

    assert elapsed < 2.5
    child_pid = int(pid_file.read_text(encoding="utf-8").strip())
    with pytest.raises(ProcessLookupError):
        os.kill(child_pid, 0)


_ACP_STDERR_FLOOD_ON_SHUTDOWN_SCRIPT = r"""
import json
import os
import signal
import sys
import time
from pathlib import Path

signal.signal(signal.SIGTERM, signal.SIG_IGN)
Path(os.environ["TEST_PID_FILE"]).write_text(str(os.getpid()), encoding="utf-8")

line = sys.stdin.readline()
msg = json.loads(line)
if os.environ["TEST_ACP_MODE"] == "handshake_fail":
    reply = {"jsonrpc": "2.0", "id": msg["id"], "error": {"code": -32000, "message": "init failed"}}
else:
    reply = {
        "jsonrpc": "2.0",
        "id": msg["id"],
        "result": {
            "protocolVersion": msg["params"]["protocolVersion"],
            "agentCapabilities": {},
        },
    }
sys.stdout.write(json.dumps(reply) + "\n")
sys.stdout.flush()

sys.stdin.read()
chunk = ("Adapter MCP shutdown flood " + "Y" * 4096 + "\n").encode("utf-8")
for _ in range(90):
    try:
        os.write(2, chunk)
    except OSError:
        break
time.sleep(60)
"""


@pytest.mark.parametrize("mode", ["handshake_fail", "normal_exit"])
async def test_acp_shutdown_drains_stderr_flood_and_exits_bounded_when_sigterm_ignored(tmp_path, monkeypatch, mode):
    script = tmp_path / f"acp_stderr_flood_{mode}.py"
    script.write_text(_ACP_STDERR_FLOOD_ON_SHUTDOWN_SCRIPT, encoding="utf-8")
    pid_file = tmp_path / f"acp-flood-{mode}.pid"

    monkeypatch.setattr(Adapter, "_SHUTDOWN_TIMEOUT", 0.2)

    adapter, _launcher, settings = _build_engine_adapter_and_launcher(tmp_path, EngineType.HERMES, script, mode)
    settings.engine_env["TEST_PID_FILE"] = str(pid_file)
    settings.engine_env["TEST_ACP_MODE"] = mode

    started = time.monotonic()
    async with adapter:
        if mode == "handshake_fail":
            with pytest.raises(Exception):
                await adapter.ready()
        else:
            await adapter.ready()
    elapsed = time.monotonic() - started

    assert elapsed < 2.5
    child_pid = int(pid_file.read_text(encoding="utf-8").strip())
    with pytest.raises(ProcessLookupError):
        os.kill(child_pid, 0)
