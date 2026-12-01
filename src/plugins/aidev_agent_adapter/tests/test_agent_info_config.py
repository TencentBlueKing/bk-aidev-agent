import json
import os
from pathlib import Path
from unittest.mock import AsyncMock

import httpx
import pytest
from aidev_agent_adapter.api import platform
from aidev_agent_adapter.api.platform import PlatformClient
from aidev_agent_adapter.enums import EngineType
from aidev_agent_adapter.exceptions import PlatformError
from aidev_agent_adapter.packages.storage import resolve_writable_directory
from aidev_agent_adapter.protocols.models import Settings
from aidev_agent_adapter.runtimes.openclaw import runner
from aidev_agent_adapter.runtimes.openclaw.spec import OpenClawSpec
from aidev_agent_adapter.services import adapter as adapter_module
from aidev_agent_adapter.services import config_sync
from aidev_agent_adapter.services.adapter import Adapter
from aidev_agent_adapter.services.config_sync import ConfigSynchronizer
from opentelemetry import trace
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from opentelemetry.trace.propagation.tracecontext import TraceContextTextMapPropagator


def _setup_agent_dir(tmp_path: Path) -> Path:
    agent_dir = tmp_path / "agent"
    agent_dir.mkdir()
    return agent_dir


def _write_skill(volume: Path, code: str, version: str, content: str) -> None:
    target = volume / "skills" / code / version
    target.mkdir(parents=True, exist_ok=True)
    (target / "SKILL.md").write_text(content, encoding="utf-8")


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
            return httpx.Response(503)

    client = PlatformClient(_build_settings(tmp_path), transport=httpx.MockTransport(handler))
    try:
        with (
            tracer.start_as_current_span("adapter.config.sync", context=parent) as sync,
            pytest.raises(PlatformError, match="AIDev request failed"),
        ):
            await client.fetch_agent_info()
    finally:
        await client.close()
        provider.shutdown()

    resource, info, _ = exporter.get_finished_spans()
    assert info.name == "agent.info"
    assert info.kind == trace.SpanKind.CLIENT
    assert info.status.status_code == trace.StatusCode.ERROR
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
    ("version", "skill_version", "expected_marker"),
    [
        ("draft", "0.0.1", "SKILL-V1-CONTENT"),
        ("1.0.0", "0.0.2", "SKILL-V2-CONTENT"),
    ],
)
async def test_agent_info_sync_reads_exact_skill_version_without_download(
    tmp_path, monkeypatch, version, skill_version, expected_marker
):
    agent_dir = _setup_agent_dir(tmp_path)
    agent_volume = tmp_path / "storage" / "agent"
    _write_skill(agent_volume, "abc_skill", "0.0.1", "# v1\nSKILL-V1-CONTENT\n")
    _write_skill(agent_volume, "abc_skill", "0.0.2", "# v2\nSKILL-V2-CONTENT\n")
    monkeypatch.setattr(config_sync, "AGENT_VOLUME", agent_volume)
    monkeypatch.setattr(OpenClawSpec, "agent_dir", agent_dir)

    requests_seen: list[tuple[str, dict[str, str]]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests_seen.append((request.url.path, dict(request.url.params)))
        assert request.url.path == "/openapi/aidev/agents/v1/agents/demo_app/"
        assert request.url.params["version"] == version
        return httpx.Response(
            200,
            json={
                "result": True,
                "code": "success",
                "data": {
                    "id": 42,
                    "agent_code": "demo_agent",
                    "allowed_access": True,
                    "model": {"llm_code": "deepseek-r1"},
                    "prompt": {"content": [{"role": "system", "content": f"PROMPT-{version}"}]},
                    "related_mcps": [
                        {
                            "mcp_code": "ops_mcp",
                            "url": "https://aidev.example/mcp/ops",
                            "transport": "http",
                            "headers": {"X-Api-Key": "secret-key"},
                        }
                    ],
                    "related_skills": [
                        {"id": 10, "skill_code": "abc_skill", "version": skill_version, "latest_version": "0.0.2"}
                    ],
                },
            },
        )

    settings = _build_settings(tmp_path, version=version, ephemeral_state=(version == "draft"))
    client = PlatformClient(settings, transport=httpx.MockTransport(handler))
    try:
        snapshot = await ConfigSynchronizer(settings, client).sync()
    finally:
        await client.close()

    assert requests_seen == [("/openapi/aidev/agents/v1/agents/demo_app/", {"version": version})]
    assert snapshot.path == agent_dir
    assert not any(entry.is_symlink() for entry in agent_dir.iterdir())
    assert not (agent_dir / "AGENTS.md").exists()
    assert not (agent_dir / ".revisions").exists()
    assert (agent_dir / "SOUL.md").read_text(encoding="utf-8") == f"PROMPT-{version}"
    assert expected_marker in (agent_dir / "skills" / "abc_skill" / "SKILL.md").read_text(encoding="utf-8")
    rendered = json.loads((agent_dir / "openclaw.json").read_text(encoding="utf-8"))
    assert rendered["agents"]["defaults"]["workspace"] == str(agent_dir)
    assert rendered["agents"]["defaults"]["cwd"] == "/app/workspace"
    assert rendered["agents"]["defaults"]["model"] == "bkaidev/deepseek-r1"
    assert rendered["mcp"]["servers"]["ops_mcp"]["transport"] == "streamable-http"
    assert snapshot.engine_config == agent_dir / "openclaw.json"


async def test_agent_info_sync_rejects_missing_skill_version_without_fallback(tmp_path, monkeypatch):
    agent_dir = _setup_agent_dir(tmp_path)
    agent_volume = tmp_path / "storage" / "agent"
    _write_skill(agent_volume, "abc_skill", "0.0.1", "# v1\n")
    _write_skill(agent_volume, "abc_skill", "0.0.2", "# v2\n")
    monkeypatch.setattr(config_sync, "AGENT_VOLUME", agent_volume)
    monkeypatch.setattr(OpenClawSpec, "agent_dir", agent_dir)

    skill_version = "0.0.1"

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "result": True,
                "code": 0,
                "data": {
                    "id": 42,
                    "agent_code": "demo_agent",
                    "allowed_access": True,
                    "model": {"llm_code": "deepseek-r1"},
                    "prompt": {"content": "hello"},
                    "related_mcps": [],
                    "related_skills": [{"id": 10, "skill_code": "abc_skill", "version": skill_version}],
                },
            },
        )

    settings = _build_settings(tmp_path)
    client = PlatformClient(settings, transport=httpx.MockTransport(handler))
    try:
        synchronizer = ConfigSynchronizer(settings, client)
        original = await synchronizer.sync()
        skill_version = "0.0.3"
        with pytest.raises(PlatformError, match="missing Skill abc_skill version 0.0.3"):
            await synchronizer.sync()
        assert json.loads((agent_dir / "manifest.json").read_text())["revision"] == original.revision
        assert (agent_dir / "skills/abc_skill/SKILL.md").read_text() == "# v1\n"
    finally:
        await client.close()


async def test_supervise_agent_info_reload_clears_preview_and_fetches_draft_again(tmp_path, monkeypatch):
    settings = _build_settings(tmp_path, version="draft", ephemeral_state=True)
    second = "b" * 64
    seen_previews: list[dict | None] = []

    async def fake_run_generation(profile, preview, binary, prompt, receipt, carrier):
        seen_previews.append(preview)
        if len(seen_previews) == 1:
            return {
                "revision": second,
                "generation": 200,
                "mcp": {},
                "proof": "reload-proof",
                "access_token": "fresh-token",
            }
        return None

    monkeypatch.setattr(runner, "run_generation", AsyncMock(side_effect=fake_run_generation))
    await runner.supervise(settings, None, "openclaw", None)
    assert seen_previews == [None, None]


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
