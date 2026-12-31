import base64
import hashlib
import io
import json
import os
import zipfile
from contextlib import asynccontextmanager
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest
from aidev_agent_adapter.api import bk_aidev as platform
from aidev_agent_adapter.api.bk_aidev import PlatformClient
from aidev_agent_adapter.enums import EngineType
from aidev_agent_adapter.exceptions import PlatformError
from aidev_agent_adapter.packages.storage import resolve_writable_directory
from aidev_agent_adapter.protocols.models import Settings
from aidev_agent_adapter.runtimes.openclaw import runner
from aidev_agent_adapter.runtimes.openclaw.spec import OpenClawSpec
from aidev_agent_adapter.runtimes.pi.runner import PiLauncher
from aidev_agent_adapter.services import adapter as adapter_module
from aidev_agent_adapter.services import config_sync
from aidev_agent_adapter.services.adapter import Adapter
from aidev_agent_adapter.services.config_sync import ConfigSynchronizer
from aidev_agent_adapter.services.proxies import CredentialStore
from aidev_agent_adapter.telemetry import otel
from opentelemetry import trace
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from opentelemetry.trace.propagation.tracecontext import TraceContextTextMapPropagator


def _skill_detail(request):
    return httpx.Response(
        200,
        json={
            "result": True,
            "data": {
                "id": 10,
                "skill_code": "abc_skill",
                "version": request.url.params["version"],
                "sandbox": {"envs": {"CUSTOM_VALUE": "only-in-memory"}},
            },
        },
    )


def _setup_agent_dir(tmp_path: Path) -> Path:
    agent_dir = tmp_path / "agent"
    agent_dir.mkdir()
    return agent_dir


def _write_skill(volume: Path, code: str, content: str, version: str = "") -> None:
    target = volume / "skills" / code
    target.mkdir(parents=True, exist_ok=True)
    (target / "SKILL.md").write_text(content, encoding="utf-8")
    if version:
        marker_dir = volume / ".skill-versions"
        marker_dir.mkdir(parents=True, exist_ok=True)
        (marker_dir / code).write_text(f"{version}\n", encoding="utf-8")


def _skill_zip(content: str) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr("SKILL.md", content)
    return buffer.getvalue()


def _build_settings(tmp_path: Path, *, version: str = "draft", ephemeral_state: bool = True) -> Settings:
    return Settings(
        endpoint="https://aidev.example",
        agent_code="demo_agent",
        agent_app_code="demo_app",
        tenant_id="system",
        access_token="token-secret",
        version=version,
        engine=EngineType.OPENCLAW,
        config_source="agent_info",
        mounted_storage=True,
        ephemeral_state=ephemeral_state,
        source_revision="a" * 64,
        generation=100,
        root=tmp_path / "adapter-root",
        openclaw_model_provider="bkaidev",
        native_config={
            "models": {
                "providers": {
                    "bkaidev": {
                        "api": "openai-completions",
                        "baseUrl": "https://llm.example/v1",
                        "apiKey": "${OPENCLAW_MODEL_KEY}",
                    }
                }
            }
        },
    )


def _agent_info(*, prompt_text: str = "P", skill_version: str = "0.0.1", **overrides) -> dict:
    """按 develop 的 AgentInfoResponse 构造 agent.info 数据。"""
    data = {
        "code": "demo_agent",
        "app_code": "demo_app",
        "name": "Demo",
        "allowed_access": True,
        "config_generation": 100,
        "model": {"llm_code": "deepseek-r1", "support_upload": {"vision": False}},
        "prompt": {
            "type": "inline",
            "content": prompt_text,
            "prompt_content": [{"role": "system", "content": prompt_text}],
            "collection_content": [{"role": "system", "content": prompt_text}],
            "collection_id": None,
            "collection_variables": None,
        },
        "mcps": [
            {
                "id": 1,
                "type": "resource",
                "code": "ops_mcp",
                "mcp_code": "ops_mcp",
                "mcp_type": "resource",
                "mcp_name": "Ops",
                "description": "",
                "status": "ready",
                "url": "https://aidev.example/mcp/ops",
                "transport": "streamable_http",
                "is_selected_all": True,
                "selected_tools": [],
            }
        ],
        "skills": [
            {
                "code": "abc_skill",
                "id": 10,
                "skill_code": "abc_skill",
                "skill_name": "ABC",
                "version": skill_version,
                "discovery": None,
                "envs": [],
            }
        ],
    }
    data.update(overrides)
    return data


async def _fetch_bundle(tmp_path: Path, data: dict):
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"result": True, "code": "success", "data": data})

    client = PlatformClient(_build_settings(tmp_path), transport=httpx.MockTransport(handler))
    try:
        return await client.fetch_agent_info()
    finally:
        await client.close()


@pytest.mark.parametrize("version", ["draft", "v1.0.0"])
async def test_agent_info_trace_credentials_stay_out_of_bundle(tmp_path, version, monkeypatch):
    monkeypatch.delenv("BKAI_AGENT_OTEL_EXPORTER_TYPE", raising=False)
    raw = base64.b64encode(
        json.dumps(
            {
                "targets": [
                    {"otel_url": "https://collector.invalid:443", "otel_token": "private-trace-token"},
                    {
                        "otel_url": "https://collector-2.invalid/v1/traces",
                        "otel_token": "private-trace-token-2",
                        "protocol": "http",
                    },
                ]
            }
        ).encode()
    ).decode()
    data = _agent_info(otel_info=raw)

    def handler(request):
        assert request.url.params.get("version") == version
        return httpx.Response(200, json={"result": True, "data": data})

    client = PlatformClient(_build_settings(tmp_path, version=version), transport=httpx.MockTransport(handler))
    assert client.trace_target is None
    assert client.trace_targets == ()
    try:
        bundle = await client.fetch()
        assert "otel_info" not in bundle.model_dump()
        assert client.trace_target.protocol == "grpc"
        assert len(client.trace_targets) == 2
        assert "private-trace-token" not in repr(client.trace_target)
        assert "private-trace-token-2" not in repr(client.trace_targets)
        data["allowed_access"] = False
        with pytest.raises(PlatformError, match="not authorized"):
            await client.fetch()
        assert client.trace_target is None
        assert client.trace_targets == ()
    finally:
        await client.close()


async def test_preview_config_auth_failure_clears_previous_trace_targets(tmp_path, monkeypatch):
    """同一客户端先获取多目标配置，随后切换至拒绝访问的 preview_config 时，必须同步清空单目标与多目标。"""
    monkeypatch.delenv("BKAI_AGENT_OTEL_EXPORTER_TYPE", raising=False)
    raw = base64.b64encode(
        json.dumps(
            {
                "targets": [
                    {"otel_url": "https://collector.invalid:443", "otel_token": "private-trace-token"},
                    {
                        "otel_url": "https://collector-2.invalid/v1/traces",
                        "otel_token": "private-trace-token-2",
                        "protocol": "http",
                    },
                ]
            }
        ).encode()
    ).decode()
    data = _agent_info(otel_info=raw)

    def handler(_request):
        return httpx.Response(200, json={"result": True, "data": data})

    settings = _build_settings(tmp_path, version="draft")
    client = PlatformClient(settings, transport=httpx.MockTransport(handler))
    try:
        await client.fetch()
        assert client.trace_target is not None
        assert len(client.trace_targets) == 2

        client.preview_config = {"allowed_access": False, "agent_code": settings.agent_app_code}
        with pytest.raises(PlatformError, match="not authorized"):
            await client.fetch()
        assert client.trace_target is None
        assert client.trace_targets == ()

        # 恢复有效目标后，验证 preview agent_code 不匹配同样同步清空
        client.preview_config = None
        await client.fetch()
        assert len(client.trace_targets) == 2
        client.preview_config = {"allowed_access": True, "agent_code": "other-agent"}
        with pytest.raises(PlatformError, match="identity mismatch"):
            await client.fetch()
        assert client.trace_target is None
        assert client.trace_targets == ()
    finally:
        await client.close()


async def test_agent_info_propagates_config_sync_trace_to_resource(tmp_path, monkeypatch):
    exporter = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    tracer = provider.get_tracer(__name__)
    monkeypatch.setattr(platform, "tracer", tracer)
    propagator = TraceContextTextMapPropagator()
    parent = propagator.extract({"traceparent": "00-" + "1" * 32 + "-" + "2" * 16 + "-01", "tracestate": "bk=dev"})

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.headers["tracestate"] == "bk=dev"
        with tracer.start_as_current_span("Resource GET", context=propagator.extract(request.headers)):
            return httpx.Response(503, json={"error": {"code": "INTERNAL", "message": "private detail"}})

    client = PlatformClient(_build_settings(tmp_path), transport=httpx.MockTransport(handler))
    try:
        with (
            tracer.start_as_current_span("adapter.config.sync", context=parent) as sync,
            pytest.raises(PlatformError, match="AIDev request failed: HTTP 503"),
        ):
            await client.fetch_agent_info()
    finally:
        await client.close()
        provider.shutdown()

    resource, info, _ = exporter.get_finished_spans()
    assert info.name == "agent.info"
    assert info.kind == trace.SpanKind.CLIENT
    assert info.status.status_code == trace.StatusCode.ERROR
    assert info.attributes["http.response.status_code"] == 503
    assert info.status.description == info.attributes["aidev.reason"] == "api_http_503"
    assert info.attributes["aidev.api.error_code"] == "INTERNAL"
    assert "private detail" not in str(info.attributes)
    assert resource.context.trace_id == info.context.trace_id == sync.get_span_context().trace_id
    assert info.parent.span_id == sync.get_span_context().span_id
    assert resource.parent.is_remote and resource.parent.span_id == info.context.span_id


async def test_mounted_startup_records_kernel_mount_flag_before_config_fetch(tmp_path, monkeypatch):
    exporter = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    monkeypatch.setattr(runner, "tracer", provider.get_tracer(__name__))
    monkeypatch.setattr(runner, "AGENT_VOLUME", tmp_path)
    monkeypatch.setattr(OpenClawSpec, "agent_dir", tmp_path / "agent")
    fetch = AsyncMock(side_effect=PlatformError("test config fetch"))
    monkeypatch.setattr(PlatformClient, "fetch", fetch)
    try:
        with pytest.raises(PlatformError, match="test config fetch"):
            await runner.prepare_generation(None, _build_settings(tmp_path), None, "openclaw")
        fetch.assert_awaited_once()
        (sync,) = exporter.get_finished_spans()
        assert sync.name == "adapter.config.sync"
        assert sync.attributes["aidev.sandbox.agent_volume.read_only"] == bool(
            os.statvfs(tmp_path).f_flag & os.ST_RDONLY
        )
    finally:
        provider.shutdown()


@pytest.mark.parametrize(("result", "code"), [(False, "success"), (True, "failed")])
async def test_openapi_rejects_unsuccessful_envelope_on_http_200(tmp_path, result, code):
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"result": result, "code": code, "data": {}})

    client = PlatformClient(_build_settings(tmp_path), transport=httpx.MockTransport(handler))
    try:
        with pytest.raises(PlatformError, match="AIDev API rejected the request"):
            await client.fetch_agent_info()
    finally:
        await client.close()


@pytest.mark.parametrize(
    ("version", "agent_info_skill_version"),
    [
        ("draft", "0.0.1"),
        ("1.0.0", "9.9.9"),
    ],
)
async def test_agent_info_sync_reads_latest_volume_skill_ignoring_agent_info_version(
    tmp_path, monkeypatch, version, agent_info_skill_version
):
    agent_dir = _setup_agent_dir(tmp_path)
    agent_volume = tmp_path / "storage" / "agent"
    _write_skill(agent_volume, "abc_skill", "# latest\nSKILL-LATEST-CONTENT\n", version="0.0.5")
    monkeypatch.setattr(config_sync, "AGENT_VOLUME", agent_volume)
    monkeypatch.setattr(OpenClawSpec, "agent_dir", agent_dir)

    requests_seen: list[tuple[str, dict[str, str]]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.params.get("runtime_env") == "true":
            return _skill_detail(request)
        requests_seen.append((request.url.path, dict(request.url.params)))
        assert request.url.path == "/openapi/aidev/agents/v1/agents/demo_app/"
        assert request.url.params["version"] == version
        return httpx.Response(
            200,
            json={
                "result": True,
                "code": "success",
                "data": _agent_info(prompt_text=f"PROMPT-{version}", skill_version=agent_info_skill_version),
            },
        )

    settings = _build_settings(tmp_path, version=version, ephemeral_state=(version == "draft"))
    client = PlatformClient(settings, transport=httpx.MockTransport(handler))
    try:
        snapshot = await ConfigSynchronizer(settings, client).sync()
    finally:
        await client.close()

    assert requests_seen == [("/openapi/aidev/agents/v1/agents/demo_app/", {"version": version})]
    assert snapshot.skill_env == {"CUSTOM_VALUE": "only-in-memory"}
    assert snapshot.path == agent_dir
    assert not any(entry.is_symlink() for entry in agent_dir.iterdir())
    assert not (agent_dir / "AGENTS.md").exists()
    assert not (agent_dir / ".revisions").exists()
    assert (agent_dir / "SOUL.md").read_text(encoding="utf-8") == f"PROMPT-{version}"
    assert "SKILL-LATEST-CONTENT" in (agent_dir / "skills" / "abc_skill" / "SKILL.md").read_text(encoding="utf-8")
    assert snapshot.skill_versions[0][:2] == ("abc_skill", "0.0.5")
    rendered = json.loads((agent_dir / "openclaw.json").read_text(encoding="utf-8"))
    assert rendered["agents"]["defaults"]["workspace"] == str(agent_dir)
    assert rendered["agents"]["defaults"]["cwd"] == "/app/workspace"
    assert rendered["agents"]["defaults"]["model"] == "bkaidev/deepseek-r1"
    assert rendered["mcp"]["servers"]["ops_mcp"]["transport"] == "streamable-http"
    assert snapshot.engine_config == agent_dir / "openclaw.json"


async def test_agent_info_sync_keeps_previous_generation_when_download_is_invalid(tmp_path, monkeypatch):
    agent_dir = _setup_agent_dir(tmp_path)
    agent_volume = tmp_path / "storage" / "agent"
    _write_skill(agent_volume, "abc_skill", "# v1\n", version="0.0.1")
    monkeypatch.setattr(config_sync, "AGENT_VOLUME", agent_volume)
    monkeypatch.setattr(OpenClawSpec, "agent_dir", agent_dir)

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.params.get("runtime_env") == "true":
            return _skill_detail(request)
        return httpx.Response(
            200,
            json={
                "result": True,
                "code": 0,
                "data": _agent_info(prompt_text="hello", skill_version="0.0.1", mcps=[]),
            },
        )

    settings = _build_settings(tmp_path)
    client = PlatformClient(settings, transport=httpx.MockTransport(handler))
    try:
        synchronizer = ConfigSynchronizer(settings, client)
        original = await synchronizer.sync()
        (agent_volume / "skills" / "abc_skill" / "SKILL.md").unlink()
        with pytest.raises(PlatformError, match="Skill download identity mismatch"):
            await synchronizer.sync()
        assert json.loads((agent_dir / "manifest.json").read_text())["revision"] == original.revision
        assert (agent_dir / "skills/abc_skill/SKILL.md").read_text() == "# v1\n"
    finally:
        await client.close()


async def test_supervise_agent_info_reload_clears_preview_and_fetches_draft_again(tmp_path, monkeypatch):
    settings = _build_settings(tmp_path, version="draft", ephemeral_state=True)
    second = "b" * 64
    seen_previews: list[dict | None] = []

    async def fake_run_generation(profile, preview, binary, prompt, receipt, carrier, *, checkpoint, restore):
        seen_previews.append(preview)
        change = (
            {"revision": second, "generation": 200, "mcp": {}, "proof": "reload-proof", "access_token": "fresh-token"}
            if len(seen_previews) == 1
            else None
        )
        return change, SimpleNamespace(checkpoint=checkpoint)

    monkeypatch.setattr(runner, "run_generation", AsyncMock(side_effect=fake_run_generation))
    await runner.supervise(settings, None, "openclaw", None)
    assert seen_previews == [None, None]


async def test_openclaw_rollback_keeps_rotated_credential_and_old_snapshot_env(tmp_path, monkeypatch):
    profile = _build_settings(tmp_path, version="draft", ephemeral_state=True)
    profile.generation = 1
    profile.engine_env.update(AIDEV_ACCESS_TOKEN="before", AIDEV_MCP_0_HEADER_0="original-mcp")
    calls = []

    async def generation(
        settings,
        preview,
        binary,
        prompt,
        receipt,
        carrier,
        *,
        checkpoint,
        restore,
        model_proxy=None,
        credential_store=None,
    ):
        calls.append(settings.generation)
        if len(calls) == 1:
            return {"revision": "b" * 64, "generation": 2, "access_token": "fresh", "proof": "proof"}, SimpleNamespace(
                checkpoint=checkpoint
            )
        if settings.generation == 2:
            assert "AIDEV_MCP_0_HEADER_0" not in settings.engine_env
            raise ValueError("invalid new configuration")
        assert receipt["reload_failed"]
        assert restore is not None
        assert settings.access_token.get_secret_value() == "fresh"
        assert credential_store is not None and credential_store.token == "fresh"
        assert settings.engine_env["ACCESS_TOKEN"] == "fresh"
        assert "OPENCLAW_MODEL_KEY" not in settings.engine_env
        assert "OPENCLAW_APP_AUTH" not in settings.engine_env
        assert settings.engine_env["AIDEV_MCP_0_HEADER_0"] == "original-mcp"
        return None, restore

    monkeypatch.setattr(runner, "run_generation", generation)
    store = CredentialStore("before")
    await runner.supervise(profile, None, "openclaw", None, credential_store=store)
    assert calls == [1, 2, 1]
    assert store.token == "fresh"


async def test_openclaw_run_routes_model_through_local_proxy_without_engine_credentials(tmp_path, monkeypatch):
    config_file = tmp_path / "profile.json"
    config_file.write_text(
        json.dumps(
            {
                "engine": "openclaw",
                "agent_code": "demo-agent",
                "agent_app_code": "demo-app",
                "tenant_id": "tenant-a",
                "version": "draft",
                "endpoint": "https://aidev.example",
                "root": str(tmp_path / "runtime"),
                "openclaw_model_provider": "bkaidev",
                "native_config": {
                    "models": {
                        "providers": {
                            "bkaidev": {
                                "api": "openai-completions",
                                "baseUrl": "https://llm.example",
                                "apiKey": "${OPENCLAW_MODEL_KEY}",
                                "headers": {"X-Bkapi-Authorization": "${OPENCLAW_APP_AUTH}"},
                            }
                        }
                    }
                },
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setenv("AIDEV_ACCESS_TOKEN", "derived-tok")
    monkeypatch.delenv("OPENCLAW_MODEL_KEY", raising=False)
    monkeypatch.delenv("OPENCLAW_APP_AUTH", raising=False)
    monkeypatch.delenv("OTEL_EXPORTER_OTLP_ENDPOINT", raising=False)
    monkeypatch.setattr(runner.sys, "platform", "linux")
    monkeypatch.setattr(runner.Path, "cwd", staticmethod(lambda: Path("/app/workspace")))
    monkeypatch.setattr(runner.shutil, "which", lambda name: f"/usr/bin/{name}")
    monkeypatch.setattr(runner, "configure_relay_otel", lambda app_code: ())

    @asynccontextmanager
    async def noop_receiver(_settings, *, suppress_tool_spans):
        assert isinstance(suppress_tool_spans, bool)
        yield

    monkeypatch.setattr(runner, "engine_trace_receiver", noop_receiver)

    captured = {}

    async def fake_supervise(settings, preview, binary, prompt, *, model_proxy=None, credential_store=None):
        captured["engine_env"] = dict(settings.engine_env)
        captured["provider"] = dict(settings.native_config["models"]["providers"]["bkaidev"])
        captured["proxy"] = model_proxy
        captured["store"] = credential_store

    monkeypatch.setattr(runner, "supervise", fake_supervise)
    await runner.run(config_file, None)

    assert captured["proxy"] is not None
    assert captured["store"].token == "derived-tok"
    assert captured["provider"]["baseUrl"].startswith("http://127.0.0.1:")
    assert captured["provider"]["apiKey"] == "local-proxy"
    assert "X-Bkapi-Authorization" not in captured["provider"].get("headers", {})
    assert "OPENCLAW_MODEL_KEY" not in captured["engine_env"]
    assert "OPENCLAW_APP_AUTH" not in captured["engine_env"]
    assert "AIDEV_ACCESS_TOKEN" not in captured["engine_env"]
    assert "AIDEV_ACCESS_TOKEN" not in os.environ
    assert "OPENCLAW_MODEL_KEY" not in os.environ
    assert "OPENCLAW_APP_AUTH" not in os.environ


def test_ephemeral_debug_prefers_writable_local_storage_dirs(tmp_path, monkeypatch):
    preferred_session = tmp_path / "local-session"
    preferred_session.mkdir()
    fallback_root = tmp_path / "adapter-root"
    assert resolve_writable_directory(preferred_session, fallback_root / "sessions") == preferred_session

    monkeypatch.setattr(adapter_module, "SESSION_VOLUME", preferred_session)
    settings = _build_settings(tmp_path, ephemeral_state=True)
    snapshot = config_sync.Snapshot(tmp_path / "snap", "a" * 64, EngineType.OPENCLAW)
    adapter = Adapter(settings, snapshot)
    assert adapter.session_directory("sess_1") == preferred_session / "sess_1"


async def test_empty_prompt_removes_managed_soul_on_reload(tmp_path, monkeypatch):
    agent_dir = _setup_agent_dir(tmp_path)
    monkeypatch.setattr(OpenClawSpec, "agent_dir", agent_dir)
    settings = _build_settings(tmp_path)
    prompt = _agent_info()["prompt"]

    def handler(request):
        return httpx.Response(200, json={"data": _agent_info(prompt=prompt, skills=[])})

    client = PlatformClient(settings, transport=httpx.MockTransport(handler))
    try:
        sync = ConfigSynchronizer(settings, client)
        for value in ("", "configured", "  \n"):
            prompt.update(type="inline", content=value, collection_content=[])
            await sync.sync()
            if value.strip():
                assert (agent_dir / "SOUL.md").read_text() == value
            else:
                assert not (agent_dir / "SOUL.md").exists()
        assert json.loads((agent_dir / "openclaw.json").read_text())["agents"]["defaults"]["skipBootstrap"]
    finally:
        await client.close()


async def test_agent_info_collection_prompt_uses_rendered_messages(tmp_path):
    messages = [{"role": "system", "content": "ROLE"}, {"role": "developer", "content": "RULES"}]
    prompt = {
        "type": "collection",
        "code": "ops_role",
        "content": [{"role": "system", "content": "RAW ROLE TEMPLATE"}],
        "prompt_content": None,
        "collection_content": messages,
        "collection_id": 7,
        "collection_variables": [],
    }
    bundle = await _fetch_bundle(tmp_path, _agent_info(prompt=prompt, framework_system_prompt="目录 {session_dir}"))
    assert bundle.framework_system_prompt == "目录 {session_dir}"
    assert bundle.prompt == "ROLE\n\nRULES"


async def test_agent_info_inline_prompt_falls_back_to_content(tmp_path):
    prompt = {**_agent_info()["prompt"], "collection_content": [], "content": "INLINE"}
    bundle = await _fetch_bundle(tmp_path, _agent_info(prompt=prompt))
    assert bundle.prompt == "INLINE"


async def test_agent_info_rejects_user_messages_in_prompt(tmp_path):
    prompt = {**_agent_info()["prompt"], "collection_content": [{"role": "user", "content": "hi"}]}
    with pytest.raises(PlatformError, match="system/developer instructions only"):
        await _fetch_bundle(tmp_path, _agent_info(prompt=prompt))


async def test_agent_info_mcp_selected_tools_and_not_ready_entries(tmp_path):
    ready = {
        **_agent_info()["mcps"][0],
        "is_selected_all": False,
        "selected_tools": [
            {"tool_name": "read", "approval_strategy_id": "", "approval_enabled": False, "executor_identity": "user"},
            {"tool_name": "", "approval_enabled": False},
        ],
    }
    pending = {
        **_agent_info()["mcps"][0],
        "id": 2,
        "code": "draft_mcp",
        "mcp_code": "draft_mcp",
        "status": "pending",
        "url": None,
        "transport": None,
    }
    bundle = await _fetch_bundle(tmp_path, _agent_info(mcps=[ready, pending]))
    assert list(bundle.mcp_servers) == ["ops_mcp"]
    server = bundle.mcp_servers["ops_mcp"]
    assert server["selected_tools"] == ["read"]
    assert server["url"] == "https://aidev.example/mcp/ops"
    assert server["headers"] == {}


async def test_agent_info_selected_all_keeps_full_tool_list(tmp_path):
    item = {**_agent_info()["mcps"][0], "selected_tools": [{"tool_name": "read"}]}
    bundle = await _fetch_bundle(tmp_path, _agent_info(mcps=[item]))
    assert "selected_tools" not in bundle.mcp_servers["ops_mcp"]


async def test_agent_info_empty_selected_tools_with_not_selected_all_fails_closed(tmp_path):
    """OPT-08: is_selected_all=False 且 selected_tools 为空时必须显式保留空列表，拒绝全部工具。"""
    item = {**_agent_info()["mcps"][0], "is_selected_all": False, "selected_tools": []}
    bundle = await _fetch_bundle(tmp_path, _agent_info(mcps=[item]))
    assert bundle.mcp_servers["ops_mcp"]["selected_tools"] == []


async def test_agent_info_credential_proxy_requires_allowed_origin(tmp_path):
    item = {**_agent_info()["mcps"][0], "url": "https://proxy.example/mcp/", "credential_type": "blueapps"}
    with pytest.raises(PlatformError, match="MCP credential destination is not explicitly allowed"):
        await _fetch_bundle(tmp_path, _agent_info(mcps=[item]))


@pytest.mark.parametrize("overrides", [{"code": "other_agent"}, {"app_code": "other_app"}, {"app_code": None}])
async def test_agent_info_rejects_identity_mismatch(tmp_path, overrides):
    with pytest.raises(PlatformError, match="agent identity mismatch"):
        await _fetch_bundle(tmp_path, _agent_info(**overrides))


async def test_agent_info_relays_stage_spans_with_resource_parent(tmp_path, monkeypatch):
    relay = otel.RelaySpanProcessor()
    provider = TracerProvider()
    provider.add_span_processor(relay)
    tracer = provider.get_tracer(__name__)
    monkeypatch.setattr(platform, "tracer", tracer)
    propagator = TraceContextTextMapPropagator()
    startup = propagator.extract({"traceparent": "00-" + "3" * 32 + "-" + "4" * 16 + "-01"})
    seen: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request.headers["traceparent"])
        return httpx.Response(200, json={"result": True, "code": "success", "data": _agent_info()})

    client = PlatformClient(_build_settings(tmp_path), transport=httpx.MockTransport(handler))
    try:
        with (
            tracer.start_as_current_span("adapter.prepare", context=startup),
            tracer.start_as_current_span("adapter.config.sync"),
        ):
            await client.fetch_agent_info()
    finally:
        await client.close()

    spans = {span["name"]: span for span in relay.drain(16)}
    assert set(spans) == {"adapter.prepare", "adapter.config.sync", "agent.info"}
    assert {span["trace_id"] for span in spans.values()} == {"3" * 32}
    assert spans["adapter.prepare"]["parent_span_id"] == "4" * 16
    assert spans["adapter.config.sync"]["parent_span_id"] == spans["adapter.prepare"]["span_id"]
    assert spans["agent.info"]["parent_span_id"] == spans["adapter.config.sync"]["span_id"]
    assert spans["agent.info"]["kind"] == "CLIENT"
    assert spans["agent.info"]["attributes"]["http.response.status_code"] == 200
    _, trace_id, parent_id, _ = seen[0].split("-")
    assert trace_id == "3" * 32 and parent_id == spans["agent.info"]["span_id"]


async def test_first_openclaw_generation_creates_its_private_rollback_checkpoint(tmp_path, monkeypatch):
    agent_dir = _setup_agent_dir(tmp_path)
    monkeypatch.setattr(OpenClawSpec, "agent_dir", agent_dir)
    settings = _build_settings(tmp_path)

    def handler(_request):
        prompt = {"type": "inline", "content": "", "collection_content": []}
        return httpx.Response(200, json={"result": True, "data": _agent_info(prompt=prompt, skills=[])})

    client = PlatformClient(settings, transport=httpx.MockTransport(handler))
    try:
        sync = ConfigSynchronizer(settings, client)
        snapshot = await sync.sync()
        checkpoint = tmp_path / "a"
        assert not checkpoint.exists()
        assert sync.capture_applied(snapshot, checkpoint) == checkpoint
        assert checkpoint.stat().st_mode & 0o777 == 0o700
        assert (checkpoint / "manifest.json").read_bytes() == (agent_dir / "manifest.json").read_bytes()
        assert (checkpoint / "openclaw.json").is_file()
    finally:
        await client.close()


async def test_hermes_renders_bound_volume_skill_into_fresh_snapshot(tmp_path, monkeypatch):
    volume = tmp_path / "volume"
    _write_skill(volume, "abc_skill", "latest skill", version="0.0.5")
    monkeypatch.setattr(config_sync, "AGENT_VOLUME", volume)
    settings = _build_settings(tmp_path)
    settings.engine = EngineType.HERMES
    settings.openclaw_model_provider = None
    transport = httpx.MockTransport(
        lambda request: _skill_detail(request)
        if request.url.params.get("runtime_env")
        else httpx.Response(200, json={"result": True, "data": _agent_info()})
    )
    client = PlatformClient(settings, transport=transport)
    try:
        snapshot = await ConfigSynchronizer(settings, client).sync()
    finally:
        await client.close()
    assert (snapshot.path / "skills" / "abc_skill" / "SKILL.md").read_text() == "latest skill"


@pytest.mark.parametrize(
    "mode", ["download", "markerless", "visible_on_retry", "wrong_digest", "wrong_skill_code", "denied", "symlink"]
)
async def test_pv_skill_visibility_and_exact_fallback(tmp_path, monkeypatch, archive, mode):
    agent_dir = _setup_agent_dir(tmp_path)
    volume = tmp_path / "storage" / "agent"
    monkeypatch.setattr(config_sync, "AGENT_VOLUME", volume)
    monkeypatch.setattr(OpenClawSpec, "agent_dir", agent_dir)
    memory = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(memory))
    monkeypatch.setattr(config_sync, "tracer", provider.get_tracer(__name__))
    if mode == "markerless":
        _write_skill(volume, "abc_skill", "unversioned")
    if mode == "symlink":
        volume.mkdir(parents=True)
        (volume / "skills").symlink_to(tmp_path)
    if mode == "visible_on_retry":

        async def publish(_):
            _write_skill(volume, "abc_skill", "found", version="0.0.5")

        monkeypatch.setattr(config_sync.asyncio, "sleep", publish)

    downloads = []

    def handler(request):
        if request.url.params.get("runtime_env") == "true":
            return _skill_detail(request)
        if request.url.path.endswith("/agents/demo_app/"):
            return httpx.Response(200, json={"data": _agent_info(mcps=[])})
        downloads.append(request.url.path)
        assert request.url.path == "/openapi/aidev/resource/v1/agents/skill/10/"
        assert dict(request.url.params) == {
            "agent_version": "draft",
            "download": "true",
            "download_mode": "url",
        }
        if mode == "denied":
            return httpx.Response(403)
        data = {
            "id": 10,
            "version": "0.0.2",
            "skill_code": "other_skill" if mode == "wrong_skill_code" else "abc_skill",
            "file_md5": "0" * 32 if mode == "wrong_digest" else hashlib.md5(archive, usedforsecurity=False).hexdigest(),
            "archive_base64": base64.b64encode(archive).decode(),
        }
        return httpx.Response(200, json={"data": data})

    profile = _build_settings(tmp_path)
    client = PlatformClient(profile, transport=httpx.MockTransport(handler))
    try:
        sync = ConfigSynchronizer(profile, client)
        if mode in {"download", "markerless", "visible_on_retry"}:
            snapshot = await sync.sync()
            assert snapshot.skill_versions[0][:2] == ("abc_skill", "0.0.5" if mode == "visible_on_retry" else "0.0.2")
            assert (
                (agent_dir / "skills/abc_skill/SKILL.md")
                .read_text()
                .endswith("found" if mode == "visible_on_retry" else "Instruction")
            )
        else:
            with pytest.raises(PlatformError):
                await sync.sync()
            assert not (agent_dir / "manifest.json").exists()
        assert not list(agent_dir.glob(".skills-*"))
        assert len(downloads) == (0 if mode in {"visible_on_retry", "symlink"} else 1)
        spans = {item.name: item for item in memory.get_finished_spans()}
        item = spans["adapter.skill.visibility"]
        assert item.attributes["aidev.skill.code"] == "abc_skill"
        assert "aidev.skill.version" not in item.attributes
        if mode == "visible_on_retry":
            assert item.attributes["aidev.skill.checks"] == 2
            assert item.attributes["aidev.skill.visible"]
        if downloads:
            if mode == "markerless":
                assert (volume / "skills/abc_skill/SKILL.md").read_text() == "unversioned"
                assert snapshot.skill_env == {"CUSTOM_VALUE": "only-in-memory"}
            else:
                assert not volume.exists()
            assert spans["adapter.skill.download"].parent.span_id == item.context.span_id
            assert not item.attributes["aidev.skill.visible"]
            assert item.status.is_ok == (mode in {"download", "markerless"})
    finally:
        await client.close()


@pytest.mark.parametrize("value,expected", [(None, None), ("", None), ("primary", None), ("backup", "backup")])
async def test_bound_fallback(tmp_path, value, expected):
    bundle = await _fetch_bundle(tmp_path, _agent_info(model={"llm_code": "primary", "fallback_model": value}))
    assert bundle.fallback_model == expected


async def test_reject_invalid_fallback(tmp_path):
    with pytest.raises(PlatformError, match="invalid fallback"):
        await _fetch_bundle(tmp_path, _agent_info(model={"llm_code": "primary", "fallback_model": "bad\nmodel"}))


async def test_published_fallback_follows_snapshot_without_exposing_to_engine(tmp_path, monkeypatch):
    monkeypatch.setattr(OpenClawSpec, "agent_dir", _setup_agent_dir(tmp_path))
    settings = _build_settings(tmp_path, version="1.0.0")
    data = _agent_info(model={"llm_code": "primary", "fallback_model": "secondary"}, skills=[], mcps=[])

    def fetch(request):
        return httpx.Response(200, json={"result": True, "data": data})

    client = PlatformClient(settings, transport=httpx.MockTransport(fetch))
    try:
        sync = ConfigSynchronizer(settings, client)
        first = await sync.sync()
        assert first.model_code == "primary" and first.fallback_model == "secondary"
        assert "secondary" not in first.engine_config.read_text()
        data["model"]["fallback_model"] = None
        second = await sync.sync()
        assert first.revision != second.revision and second.fallback_model is None
        data["model"].update(temperature=0.0, max_tokens=10)
        third = await sync.sync()
        assert third.revision != second.revision
        assert third.generation_options.temperature == 0.0
        assert third.generation_options.max_tokens == 10
        assert second.generation_options.temperature is None
        assert second.generation_options.max_tokens is None
        assert (await sync.sync()).revision == third.revision
    finally:
        await client.close()


async def test_pi_routes_generation_options_from_snapshot_without_persisting(tmp_path):
    settings = _build_settings(tmp_path).model_copy(
        update={"engine": EngineType.PI, "openclaw_model_provider": None, "platform_model": True}
    )
    model = {"llm_code": "primary", "fallback_model": "backup", "temperature": 0.9, "max_tokens": 10}

    def fetch(request):
        return httpx.Response(200, json={"data": _agent_info(model=model, skills=[], mcps=[])})

    client = PlatformClient(settings, transport=httpx.MockTransport(fetch))
    try:
        snapshot = await ConfigSynchronizer(settings, client).sync()
        route = PiLauncher().build_model_route(settings, snapshot, SimpleNamespace(), CredentialStore("test"))
        assert route.model == "primary"
        assert route.fallback_model == "backup"
        assert route.generation_options.model_dump() == {"temperature": 0.9, "max_tokens": 10}
        for name in ("manifest.json", "models.json", "settings.json"):
            content = (snapshot.path / name).read_text()
            assert all(key not in content for key in ("temperature", "max_tokens", "backup"))
    finally:
        await client.close()


@pytest.mark.parametrize("bad_archive", [None, "", "not-valid-base64!"])
async def test_download_bound_skill_rejects_missing_or_invalid_archive(tmp_path, bad_archive):
    def handler(_request):
        data = {
            "id": 10,
            "skill_code": "abc_skill",
            "version": "0.0.1",
            "file_md5": "0" * 32,
            "archive_base64": bad_archive,
        }
        return httpx.Response(200, json={"data": data})

    client = PlatformClient(_build_settings(tmp_path), transport=httpx.MockTransport(handler))
    try:
        with pytest.raises(PlatformError, match="archive"):
            await client.download_bound_skill(
                {"id": 10, "skill_code": "abc_skill", "version": "0.0.1"}, trace.INVALID_SPAN
            )
    finally:
        await client.close()


async def test_download_bound_skill_and_bytes_allow_over_32mib(tmp_path):
    payload = b"x" * (33 * 1024 * 1024)
    digest = hashlib.md5(payload, usedforsecurity=False).hexdigest()
    encoded = base64.b64encode(payload).decode("ascii")

    def handler(request):
        if request.url.path.endswith("/archive.zip"):
            return httpx.Response(200, content=payload)
        data = {
            "id": 10,
            "skill_code": "abc_skill",
            "version": "0.0.1",
            "file_md5": digest,
            "archive_base64": encoded,
        }
        return httpx.Response(200, json={"data": data})

    settings = _build_settings(tmp_path).model_copy(update={"max_download_bytes": 1024})
    client = PlatformClient(settings, transport=httpx.MockTransport(handler))
    try:
        bound = await client.download_bound_skill(
            {"id": 10, "skill_code": "abc_skill", "version": "0.0.1"}, trace.INVALID_SPAN
        )
        direct = await client.api.download_bytes("https://aidev.example/archive.zip")
        assert len(bound) == len(payload) and len(direct) == len(payload)
        with pytest.raises(PlatformError, match="origin is not allowed"):
            await client.api.download_bytes("https://evil.example/archive.zip")
    finally:
        await client.close()


async def test_download_bound_skill_prefers_temporary_download_url_without_leaking_auth(tmp_path):
    payload = b"skill-zip-bytes"
    digest = hashlib.md5(payload, usedforsecurity=False).hexdigest()
    seen: list[httpx.Request] = []

    def handler(request):
        seen.append(request)
        if request.url.host == "bkrepo.example":
            assert "x-bkapi-authorization" not in {k.lower() for k in request.headers}
            return httpx.Response(200, content=payload)
        assert request.url.params.get("download") == "true"
        assert request.url.params.get("download_mode") == "url"
        assert "version" not in request.url.params
        return httpx.Response(
            200,
            json={
                "data": {
                    "id": 10,
                    "skill_code": "abc_skill",
                    "version": "0.0.5",
                    "file_md5": digest,
                    "download_url": "https://bkrepo.example/generic/temporary/download/abc.zip?token=t1",
                }
            },
        )

    client = PlatformClient(_build_settings(tmp_path), transport=httpx.MockTransport(handler))
    try:
        skill_meta = {"id": 10, "skill_code": "abc_skill", "version": ""}
        content = await client.download_bound_skill(skill_meta, trace.INVALID_SPAN)
        assert content == payload
        assert skill_meta["version"] == "0.0.5"
        assert len(seen) == 2
    finally:
        await client.close()


async def test_agent_info_sync_downloads_latest_skill_ignoring_legacy_versioned_pv_dir(tmp_path, monkeypatch):
    agent_dir = _setup_agent_dir(tmp_path)
    agent_volume = tmp_path / "storage" / "agent"
    # 模拟旧 PV 仅有版本化子目录 skills/abc_skill/0.0.1/SKILL.md，无平铺最新目录
    legacy_dir = agent_volume / "skills" / "abc_skill" / "0.0.1"
    legacy_dir.mkdir(parents=True)
    (legacy_dir / "SKILL.md").write_text("# stale v1\n", encoding="utf-8")
    monkeypatch.setattr(config_sync, "AGENT_VOLUME", agent_volume)
    monkeypatch.setattr(OpenClawSpec, "agent_dir", agent_dir)
    archive = _skill_zip("# latest skill\n")
    digest = hashlib.md5(archive, usedforsecurity=False).hexdigest()
    skill_requests: list[dict[str, str]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.params.get("runtime_env") == "true":
            return _skill_detail(request)
        if request.url.path == "/openapi/aidev/agents/v1/agents/demo_app/":
            data = _agent_info(prompt_text="latest-prompt", skill_version="0.0.1", mcps=[])
            return httpx.Response(200, json={"result": True, "code": "success", "data": data})
        if request.url.host == "bkrepo.example":
            return httpx.Response(200, content=archive)
        skill_requests.append(dict(request.url.params))
        return httpx.Response(
            200,
            json={
                "result": True,
                "code": "success",
                "data": {
                    "id": 10,
                    "skill_code": "abc_skill",
                    "version": "0.0.9",
                    "file_md5": digest,
                    "download_url": "https://bkrepo.example/generic/temporary/download/latest.zip?token=t3",
                },
            },
        )

    settings = _build_settings(tmp_path)
    client = PlatformClient(settings, transport=httpx.MockTransport(handler))
    try:
        snapshot = await ConfigSynchronizer(settings, client).sync()
    finally:
        await client.close()

    assert skill_requests == [{"agent_version": "draft", "download": "true", "download_mode": "url"}]
    assert (agent_dir / "skills" / "abc_skill" / "SKILL.md").read_text(encoding="utf-8") == "# latest skill\n"
    assert [(code, ver) for code, ver, _ in snapshot.skill_versions] == [("abc_skill", "0.0.9")]


async def test_explicit_skill_version_pin_is_enforced_during_sync(tmp_path, monkeypatch):
    agent_dir = _setup_agent_dir(tmp_path)
    agent_volume = tmp_path / "storage" / "agent"
    # PV 中存放的是最新版 0.0.5，显式 pin 0.0.2 时应跳过 PV 并按 0.0.2 下载
    _write_skill(agent_volume, "abc_skill", "# v5 on pv\n", version="0.0.5")
    monkeypatch.setattr(config_sync, "AGENT_VOLUME", agent_volume)
    monkeypatch.setattr(OpenClawSpec, "agent_dir", agent_dir)
    archive = _skill_zip("# pinned v2\n")
    digest = hashlib.md5(archive, usedforsecurity=False).hexdigest()
    skill_requests: list[dict[str, str]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.params.get("runtime_env") == "true":
            return _skill_detail(request)
        if request.url.path == "/openapi/aidev/agents/v1/agents/demo_app/":
            return httpx.Response(200, json={"result": True, "code": "success", "data": _agent_info(mcps=[])})
        if request.url.host == "bkrepo.example":
            return httpx.Response(200, content=archive)
        skill_requests.append(dict(request.url.params))
        return httpx.Response(
            200,
            json={
                "result": True,
                "code": "success",
                "data": {
                    "id": 10,
                    "skill_code": "abc_skill",
                    "version": "0.0.2",
                    "file_md5": digest,
                    "download_url": "https://bkrepo.example/generic/temporary/download/v2.zip?token=t2",
                },
            },
        )

    settings = _build_settings(tmp_path).model_copy(update={"skill_versions": {10: "0.0.2"}})
    client = PlatformClient(settings, transport=httpx.MockTransport(handler))
    try:
        snapshot = await ConfigSynchronizer(settings, client).sync()
    finally:
        await client.close()

    assert skill_requests == [
        {"agent_version": "draft", "download": "true", "download_mode": "url", "version": "0.0.2"}
    ]
    assert (agent_dir / "skills" / "abc_skill" / "SKILL.md").read_text(encoding="utf-8") == "# pinned v2\n"
    assert [(code, ver) for code, ver, _ in snapshot.skill_versions] == [("abc_skill", "0.0.2")]


@pytest.mark.parametrize(
    ("bad_url", "download_origins", "match"),
    [
        ("http://bkrepo.example/skill.zip", [], "HTTPS URL"),
        ("https://127.0.0.1/skill.zip", [], "loopback or link-local"),
        ("https://user:pass@bkrepo.example/skill.zip", [], "embedded credentials"),
        ("https://other.example/skill.zip", ["https://bkrepo.example"], "origin is not allowed"),
    ],
)
async def test_download_bound_skill_rejects_unsafe_temporary_download_url(tmp_path, bad_url, download_origins, match):
    def handler(_request):
        return httpx.Response(
            200,
            json={
                "data": {
                    "id": 10,
                    "skill_code": "abc_skill",
                    "version": "0.0.1",
                    "file_md5": "0" * 32,
                    "download_url": bad_url,
                }
            },
        )

    settings = _build_settings(tmp_path).model_copy(update={"download_origins": download_origins})
    client = PlatformClient(settings, transport=httpx.MockTransport(handler))
    try:
        with pytest.raises(PlatformError, match=match):
            await client.download_bound_skill(
                {"id": 10, "skill_code": "abc_skill", "version": "0.0.1"}, trace.INVALID_SPAN
            )
    finally:
        await client.close()
