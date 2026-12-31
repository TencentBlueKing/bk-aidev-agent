import asyncio
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock
from urllib.parse import urlsplit

import httpx
import pytest
from aidev_agent_adapter.api.bk_aidev import PlatformAPI, PlatformClient
from aidev_agent_adapter.enums import EngineType
from aidev_agent_adapter.exceptions import AccessRevoked, PlatformError
from aidev_agent_adapter.protocols.models import published_revision
from aidev_agent_adapter.runtimes.pi.adapter import PiAdapter
from aidev_agent_adapter.runtimes.pi.runner import PiLauncher
from aidev_agent_adapter.runtimes.runner_base import BaseRuntimeRunner
from aidev_agent_adapter.services import config_sync, runner
from aidev_agent_adapter.services.adapter import Adapter
from aidev_agent_adapter.services.proxies import CredentialStore, ModelRoute, PlatformModelProxy
from aidev_agent_adapter.services.proxies.mcp_proxy import resident_mcp_listener, serve_mcp_routes
from aidev_agent_adapter.services.tool_runtime import BuiltinRoute, ToolRuntime
from aiohttp import web
from websockets.exceptions import ConnectionClosedError
from websockets.frames import Close

from tests.services.test_agent_info_config import _agent_info, _build_settings


@pytest.fixture
async def published(tmp_path, monkeypatch):
    settings = _build_settings(tmp_path, version="1")
    settings.source_revision = published_revision("1", 100)
    data = _agent_info(
        skills=[], mcps=[], subagents=[], knowledgebases={"items": []}, is_third_party_agent=True, engine_code="custom"
    )
    monkeypatch.setattr(PlatformAPI, "agent_info", AsyncMock(return_value=data))
    client = PlatformClient(settings)
    try:
        await client.fetch_agent_info()
    finally:
        await client.close()
    data["config_generation"] = 101
    change = dict(
        agent_version="2",
        generation=101,
        revision=published_revision("2", 101),
        access_token="rotated",
        credential_version=2,
        proof="receipt",
        allow_config_reuse=True,
    )
    store = CredentialStore("old")
    adapter = SimpleNamespace(settings=settings, can_reuse_configuration=lambda: True)
    refresh = BaseRuntimeRunner.make_credential_refresher(store, adapter)
    return adapter, change, refresh, store, data


@pytest.mark.parametrize("engine", list(EngineType))
async def test_equivalent_release_reauthorizes_and_updates_generation(published, engine):
    adapter, change, refresh, store, data = published
    settings = adapter.settings
    settings.engine = engine
    if engine != EngineType.OPENCLAW:
        settings.openclaw_model_provider = None
        settings.platform_model = True
    client = PlatformClient(settings)
    data["config_generation"] = 100
    try:
        await client.fetch_agent_info()
    finally:
        await client.close()
    data["config_generation"] = 101
    assert await runner.reuse_configuration(settings, change, refresh) == "equivalent"
    assert (settings.version, settings.generation, store.token) == ("1", 100, "old")


@pytest.mark.parametrize(
    ("delta", "reason"),
    [
        ({"framework_system_prompt": "changed"}, "prompt"),
        ({"prompt": _agent_info(prompt_text="changed")["prompt"]}, "prompt"),
        ({"knowledgebases": {"items": [{"id": 1}]}}, "dynamic_dependencies"),
        ({"mcps": _agent_info()["mcps"]}, "dynamic_dependencies"),
        ({"model": {"llm_code": "other"}}, "model"),
        ({"engine_code": "other"}, "engine"),
        ({"runtime_mcp": True}, "dynamic_dependencies"),
        ({"resources": [{"type": "tool"}]}, "dynamic_dependencies"),
        ({"allowed_access": False}, "probe_failed"),
        ({"config_generation": 99}, "probe_failed"),
        ({"skills": [{"id": 1, "skill_code": "demo", "envs": ["changed"]}]}, "dynamic_dependencies"),
    ],
)
async def test_non_equivalent_candidate_does_not_mutate_live_state(published, delta, reason):
    adapter, change, refresh, store, data = published
    data.update(delta)
    assert await runner.reuse_configuration(adapter.settings, change, refresh) == reason
    assert (adapter.settings.generation, store.token) == (100, "old")


async def test_legacy_and_out_of_order_credentials(published):
    adapter, change, refresh, store, _ = published
    assert (
        await runner.reuse_configuration(adapter.settings, {**change, "allow_config_reuse": False}, refresh)
        == "unverified"
    )
    refresh("latest", 3)
    assert not refresh(change["access_token"], change["credential_version"])
    assert await runner.reuse_configuration(adapter.settings, change, refresh) == "credential_conflict"
    assert (adapter.settings.generation, store.token) == (100, "latest")


async def test_listener_retires_paths_without_changing_port():
    def respond(request):
        return httpx.Response(200, content=b"ok")

    routes = {"demo": {"url": "https://example.com/mcp"}}
    async with (
        resident_mcp_listener(),
        httpx.AsyncClient(transport=httpx.MockTransport(respond)) as upstream,
        httpx.AsyncClient(trust_env=False) as client,
    ):
        async with serve_mcp_routes(routes, upstream) as first:
            assert (await client.get(first["demo"])).status_code == 200
        async with serve_mcp_routes(routes, upstream) as second:
            assert urlsplit(first["demo"]).netloc == urlsplit(second["demo"]).netloc
            assert (await client.get(first["demo"])).status_code == 404
            assert (await client.get(second["demo"])).status_code == 200


async def test_stale_then_equivalent_registration(published, monkeypatch):
    adapter, change, refresh, _, _ = published
    sent = []
    socket = AsyncMock()
    socket.__aenter__.return_value = socket
    monkeypatch.setattr(runner, "DirectConnection", lambda *a, **kw: socket)
    ready = {"type": "runner.ready", "epoch": 3, "session_multiplex": True}
    frame = {**change, "type": "config.reload", "epoch": 3}
    stale = {**frame, "generation": 100, "revision": published_revision("2", 100), "proof": "stale"}
    socket.recv.side_effect = [json.dumps(x) for x in (ready, stale, frame, ready)] + [asyncio.CancelledError()]

    async def capture(raw):
        sent.append(json.loads(raw))

    socket.send.side_effect = capture
    with pytest.raises(asyncio.CancelledError):
        await runner.serve_runner(adapter, "wss://example.com", "test", "1", on_credential_refresh=refresh)
    registrations = [item for item in sent if item["type"] == "runner.register"]
    assert [item["generation"] for item in registrations] == [100, 101]
    assert [item["credential_version"] for item in registrations] == [0, 2]
    assert registrations[-1]["reload_proof"] == "receipt"
    assert (
        adapter.settings.version,
        adapter.settings.generation,
        adapter.settings.access_token.get_secret_value(),
    ) == ("2", 101, "rotated")


async def test_retiring_model_route_drains_and_rejects_late_body(settings):
    started, release = asyncio.Event(), asyncio.Event()

    async def read():
        started.set()
        await release.wait()
        return {"model": "one"}

    proxy = PlatformModelProxy(AsyncMock(), "https://example.com")
    route = proxy.route = ModelRoute(settings, "one")
    request = asyncio.create_task(proxy.chat(SimpleNamespace(json=read)))
    await started.wait()
    retiring = asyncio.create_task(route.retire(proxy))
    await asyncio.sleep(0)
    assert proxy.route is None and not retiring.done()
    proxy.route = ModelRoute(settings, "two")
    release.set()
    with pytest.raises(web.HTTPServiceUnavailable):
        await request
    await retiring
    assert not route.pending and proxy.route.model == "two"
    proxy.client.stream.assert_not_called()


@pytest.mark.parametrize(
    "revoked", [{"allowed_access": False}, {"resources": [{"type": "tool"}]}, {"approval_settings": {"required": True}}]
)
async def test_rollback_revalidates_permissions(published, revoked):
    adapter, _, _, _, data = published
    data["config_generation"] = 100
    client = PlatformClient(adapter.settings)
    try:
        await client.verify_rollback_access()
        data.update(revoked)
        with pytest.raises(PlatformError):
            await client.verify_rollback_access()
    finally:
        await client.close()


async def test_same_credential_version_is_idempotent(published):
    adapter, change, refresh, store, _ = published
    assert refresh("rotated", 2)
    assert await runner.reuse_configuration(adapter.settings, change, refresh) == "equivalent"
    assert (store.token, store.version) == ("rotated", 2)


async def test_registration_retry_is_bounded(published, monkeypatch):
    adapter, _, refresh, _, _ = published
    connection = AsyncMock()
    connection.__aenter__.side_effect = OSError()
    monkeypatch.setattr(runner, "DirectConnection", lambda *a, **kw: connection)
    monkeypatch.setattr(runner, "_reconnect_sleep_seconds", lambda _: 0)
    with pytest.raises(RuntimeError, match="attempts exhausted"):
        await runner.serve_runner(
            adapter,
            "wss://example.com",
            "test",
            "1",
            receipt={"reload_proof": "receipt"},
            on_credential_refresh=refresh,
        )
    assert connection.__aenter__.await_count == 3


async def test_active_turn_does_not_take_reuse_path(published):
    adapter, change, _, _, _ = published
    adapter.can_reuse_configuration = lambda: False
    socket = AsyncMock()
    socket.recv.return_value = json.dumps({**change, "type": "config.reload", "epoch": 3})
    result = await runner._serve_multiplexed_runner(adapter, socket, 3, relay=False)
    assert result["generation"] == 101
    assert "allow_config_reuse" not in result


@pytest.mark.parametrize("kind", ["legacy", "embedded_credentials", "private", "empty"])
async def test_incomplete_reuse_contract(published, kind):
    adapter, change, refresh, _, _ = published
    if kind == "legacy":
        del change["credential_version"]
    elif kind == "embedded_credentials":
        adapter.settings.engine_env["AIDEV_MCP_KEY"] = "local"
    elif kind == "private":
        change["mcp"] = {"private": {}}
    else:
        adapter.settings._effective_config = None
    assert await runner.reuse_configuration(adapter.settings, change, refresh) == (
        "unverified" if kind in ("private", "empty") else kind
    )


@pytest.mark.parametrize("cls", [Adapter, PiAdapter])
def test_actual_adapter_gates(settings, cls):
    settings.root.mkdir()
    adapter = cls(settings, Mock())
    assert adapter.can_reuse_configuration()
    adapter._tasks["turn"] = Mock()
    assert not adapter.can_reuse_configuration()
    adapter._tasks.clear()
    adapter._closed = True
    assert not adapter.can_reuse_configuration()


def registration_socket(monkeypatch, events):
    socket = AsyncMock()
    socket.__aenter__.return_value = socket
    socket.recv.side_effect = events
    monkeypatch.setattr(runner, "DirectConnection", lambda *a, **kw: socket)
    monkeypatch.setattr(runner, "_reconnect_sleep_seconds", lambda _: 0)
    return socket


READY = json.dumps({"type": "runner.ready", "epoch": 3, "session_multiplex": True})


@pytest.mark.parametrize("reuse", [True, False])
async def test_lost_receipt_replayed_after_1008(monkeypatch, published, reuse):
    adapter, change, refresh, store, _ = published
    frame = json.dumps({**change, "type": "config.reload", "epoch": 3})
    events = [READY, frame] if reuse else []
    events.extend([TimeoutError(), ConnectionClosedError(Close(1008, ""), None), READY, asyncio.CancelledError()])
    socket = registration_socket(monkeypatch, events)
    with pytest.raises(asyncio.CancelledError):
        await runner.serve_runner(
            adapter,
            "wss://example.com",
            "test",
            "1",
            receipt={} if reuse else {"reload_proof": "receipt"},
            on_credential_refresh=refresh,
        )
    sent = [json.loads(c.args[0]) for c in socket.send.await_args_list]
    frames = [f for f in sent if f["type"] == "runner.register"]
    assert [f.get("reload_proof") for f in frames[-3:]] == ["receipt", None, "receipt"]
    assert store.token == ("rotated" if reuse else "old")


@pytest.mark.parametrize(
    "failure", [OSError(), ConnectionClosedError(Close(1008, ""), None), TimeoutError(), json.dumps({"type": "denied"})]
)
async def test_reuse_registration_failure_returns_full_reload(monkeypatch, published, failure):
    adapter, change, refresh, store, _ = published
    registration_socket(
        monkeypatch, [READY, json.dumps({**change, "type": "config.reload", "epoch": 3})] + [failure] * 3
    )
    result = await runner.serve_runner(adapter, "wss://example.com", "test", "1", on_credential_refresh=refresh)
    assert result["proof"] == "receipt"
    assert (adapter.settings.version, adapter.settings.generation, store.token) == ("1", 100, "old")


@pytest.mark.parametrize("builtin", [True, False])
async def test_late_body_cannot_invoke_retired_handler(settings, builtin):
    started, release = asyncio.Event(), asyncio.Event()

    async def read():
        started.set()
        await release.wait()
        return b'{"jsonrpc":"2.0","method":"initialize","id":1}'

    upstream = Mock()
    route = BuiltinRoute(settings, 1) if builtin else {"url": "https://example.com/mcp"}
    async with resident_mcp_listener() as listener:
        binding = serve_mcp_routes({"tool": route}, upstream)
        urls = await binding.__aenter__()
        request = SimpleNamespace(
            match_info={"key": urlsplit(urls["tool"]).path[1:]},
            method="POST",
            headers={},
            host="127.0.0.1:123",
            query_string="",
            content_type="application/json",
            read=read,
        )
        task = asyncio.create_task(listener.dispatch(request))
        await started.wait()
        closing = asyncio.create_task(binding.__aexit__(None, None, None))
        await asyncio.sleep(0)
        assert not listener.handlers and not closing.done()
        release.set()
        with pytest.raises(web.HTTPNotFound):
            await task
        await closing
        upstream.stream.assert_not_called()


async def test_timeout_cancels_pending_handlers(settings, monkeypatch):
    wait = asyncio.wait
    monkeypatch.setattr(asyncio, "wait", lambda tasks, timeout: wait(tasks, timeout=0))
    route = ModelRoute(settings, "one")
    stalled = asyncio.create_task(asyncio.Event().wait())
    route.pending.add(stalled)
    await route.retire(SimpleNamespace(route=route))
    assert stalled.cancelled()
    async with resident_mcp_listener() as listener:
        async with listener.bind(lambda key: True, AsyncMock()):
            _, pending = next(iter(listener.handlers.values()))
            stalled = asyncio.create_task(asyncio.Event().wait())
            pending.add(stalled)
        assert stalled.cancelled()


@pytest.mark.parametrize("missing", [True, False])
async def test_draft_rollback_denied_before_restore(published, monkeypatch, missing):
    adapter, _, _, _, data = published
    settings = adapter.settings
    settings.version = "draft"
    data["config_generation"] = 100
    client = PlatformClient(settings)
    try:
        await client.fetch_agent_info()
    finally:
        await client.close()
    assert settings._authorization
    if missing:
        settings._authorization = None
    data["config_generation"] = 101
    data["allowed_access"] = False
    launcher = PiLauncher()
    sync = Mock()
    monkeypatch.setattr(launcher, "create_synchronizer", lambda *a: sync)
    with pytest.raises(PlatformError):
        await launcher.sync_snapshot(settings, None, restore=Mock())
    sync.restore_applied.assert_not_called()


async def test_resource_equivalence_ignores_release_metadata(published, monkeypatch):
    adapter, change, refresh, _, data = published
    data.update(
        config_generation=100,
        mcps=_agent_info()["mcps"],
        runtime_mcp=True,
        resources=[{"type": "knowledgebase", "id": 1}, {"type": "tool", "id": 2}],
        knowledgebases={"items": [{"id": 1, "name": "docs"}]},
        subagents=[{"agent_code": "child"}],
    )
    client = PlatformClient(adapter.settings)
    try:
        await client.fetch_agent_info()
    finally:
        await client.close()
    catalog = {"tools": []}
    monkeypatch.setattr(ToolRuntime, "_request", AsyncMock(return_value=catalog))
    runtime = ToolRuntime(BuiltinRoute(adapter.settings, 100), None)
    await runtime.discover()
    data.update(
        config_generation=101,
        updated_by="new",
        description="new",
        user_guide="new",
        tag_names=["new"],
        adapter_version="next",
    )
    assert await runner.reuse_configuration(adapter.settings, change, refresh) == "equivalent"
    catalog["tools"].append(dict(name="new", description="", inputSchema={}, revision="r2"))
    assert await runner.reuse_configuration(adapter.settings, change, refresh) == "tool_catalog"


async def test_skill_environment_and_files_are_checked(published, monkeypatch, settings):
    adapter, change, refresh, _, data = published
    data.update(config_generation=100, skills=[{"skill_code": "sample", "id": 10, "version": "1"}])
    markers = config_sync.AGENT_VOLUME / ".skill-versions"
    markers.mkdir(exist_ok=True)
    (markers / "sample").write_text("1")
    detail = {"id": 10, "version": "1", "skill_code": "sample", "sandbox": {"envs": {"MODE": "one"}}}
    monkeypatch.setattr(PlatformAPI, "skill_detail", AsyncMock(return_value=detail))
    client = PlatformClient(adapter.settings)
    try:
        bundle = await client.fetch_agent_info()
        await config_sync.ConfigSynchronizer.fingerprint_skills(client, bundle.skills)
    finally:
        await client.close()
    data["config_generation"] = 101
    assert await runner.reuse_configuration(adapter.settings, change, refresh) == "equivalent"
    detail["sandbox"]["envs"]["MODE"] = "two"
    assert await runner.reuse_configuration(adapter.settings, change, refresh) == "skill_environment"
    detail["sandbox"]["envs"]["MODE"] = "one"
    (config_sync.AGENT_VOLUME / "skills" / "sample" / "SKILL.md").write_text("new")
    assert await runner.reuse_configuration(adapter.settings, change, refresh) == "skill_environment"


async def test_supervisor_denies_rollback_on_revocation(published):
    adapter, change, _, _, _ = published
    generation = AsyncMock()
    generation.side_effect = [(change, Mock()), AccessRevoked("denied")]
    with pytest.raises(AccessRevoked):
        await PiLauncher().supervise_with_checkpoints(adapter.settings, None, "pi", None, generation_fn=generation)
    assert generation.await_count == 2


async def test_handshake_failure_does_not_consume_proof(monkeypatch, published):
    adapter, _, refresh, _, _ = published
    socket = registration_socket(
        monkeypatch, [ConnectionClosedError(Close(1008, ""), None), READY, asyncio.CancelledError()]
    )
    socket.__aenter__.side_effect = [OSError(), socket, socket]
    with pytest.raises(asyncio.CancelledError):
        await runner.serve_runner(
            adapter,
            "wss://example.com",
            "test",
            "1",
            receipt={"reload_proof": "receipt"},
            on_credential_refresh=refresh,
        )
    frames = [json.loads(c.args[0]) for c in socket.send.await_args_list]
    assert [f.get("reload_proof") for f in frames if f["type"] == "runner.register"] == ["receipt", None]


async def test_reuse_registration_deadline_restores_previous_state(monkeypatch, published):
    adapter, change, refresh, store, _ = published
    socket = registration_socket(monkeypatch, [])
    events = iter([READY, json.dumps({**change, "type": "config.reload", "epoch": 3})])

    async def receive():
        event = next(events, None)
        if event is None:
            await asyncio.Event().wait()
        return event

    socket.recv.side_effect = receive
    monkeypatch.setattr(runner, "FIRST_REGISTRATION_TIMEOUT", 0.2)
    result = await runner.serve_runner(adapter, "wss://example.com", "test", "1", on_credential_refresh=refresh)
    assert result["proof"] == change["proof"]
    assert adapter.settings.generation == 100 and store.version == 0


@pytest.mark.parametrize(
    "delta",
    [
        {"config_generation": 99},
        {"config_generation": True},
        {"config_generation": None},
        {"user_scope": "custom"},
        {"approval_settings": {"required": True}},
        {"code": "other"},
        {"resources": []},
        {"mcps": []},
        {"skills": []},
        {"subagents": []},
        {"knowledgebases": {"items": []}},
        {"runtime_mcp": False},
    ],
)
async def test_advanced_draft_rejects_revoked_grants_or_invalid_generation(published, delta):
    adapter, _, _, _, data = published
    settings = adapter.settings
    settings.version = "draft"
    data.update(
        config_generation=100,
        user_scope="public",
        runtime_mcp=True,
        resources=[{"type": "tool", "id": 2}],
        mcps=_agent_info()["mcps"],
        skills=[{"skill_code": "demo", "id": 1}],
        subagents=[{"code": "child"}],
        knowledgebases={"items": [{"id": 3}]},
    )
    client = PlatformClient(settings)
    try:
        await client.fetch_agent_info()
        data.update(config_generation=101)
        data.update(delta)
        with pytest.raises(PlatformError):
            await client.verify_rollback_access()
    finally:
        await client.close()


async def test_advanced_draft_only_permitted_for_rollback(published):
    adapter, _, _, _, data = published
    settings = adapter.settings
    settings.version = "draft"
    data.update(config_generation=100, user_scope="custom", mcps=_agent_info()["mcps"])
    client = PlatformClient(settings)
    try:
        await client.fetch_agent_info()
        data.update(config_generation=102, user_scope="public", skills=[{"id": 2, "skill_code": "new"}])
        await client.verify_rollback_access()
        with pytest.raises(PlatformError, match="generation"):
            await client.fetch_agent_info()
    finally:
        await client.close()


async def test_same_token_reuse_advertises_pending_version_only_on_candidate(published, monkeypatch):
    adapter, change, refresh, store, _ = published
    assert refresh("same", 1)
    adapter.settings._engine_has_token = True
    change["access_token"] = "same"
    sent = []
    socket = AsyncMock()
    socket.__aenter__.return_value = socket
    monkeypatch.setattr(runner, "DirectConnection", lambda *args, **kwargs: socket)
    ready = {"type": "runner.ready", "epoch": 3}
    reload_frame = {**change, "type": "config.reload", "epoch": 3}
    socket.recv.side_effect = [json.dumps(frame) for frame in (ready, reload_frame, {**ready, "epoch": 4})] + [
        asyncio.CancelledError()
    ]

    async def capture(raw):
        frame = json.loads(raw)
        if frame["type"] == "runner.register":
            sent.append((frame["credential_version"], adapter.settings._credential_version, store.version))

    socket.send.side_effect = capture
    with pytest.raises(asyncio.CancelledError):
        await runner.serve_runner(adapter, "wss://example.com", "test", "1", on_credential_refresh=refresh)
    assert sent == [(1, 1, 1), (2, 1, 1)]
    assert adapter.settings._credential_version == store.version == 2


@pytest.mark.parametrize("version", [0, 1, 2, 3])
async def test_ignored_rotation_reconnects_with_live_version(published, monkeypatch, version):
    adapter, _, refresh, store, _ = published
    assert refresh("current", 2)
    adapter.drain_turns = AsyncMock()
    rejected = Mock(return_value=False)
    socket = AsyncMock()
    socket.__aenter__.return_value = socket
    monkeypatch.setattr(runner, "DirectConnection", lambda *args, **kwargs: socket)
    ready = {"type": "runner.ready", "epoch": 3}
    rotate = {"type": "credential.rotate", "epoch": 3, "version": version, "access_token": "candidate"}
    socket.recv.side_effect = [json.dumps(frame) for frame in (ready, rotate, {**ready, "epoch": 4})] + [
        asyncio.CancelledError()
    ]
    with pytest.raises(asyncio.CancelledError):
        await runner.serve_runner(adapter, "wss://example.com", "test", "1", on_credential_refresh=rejected)
    frames = [json.loads(call.args[0]) for call in socket.send.await_args_list]
    assert [f["credential_version"] for f in frames if f["type"] == "runner.register"] == [2, 2]
    assert rejected.call_count == adapter.drain_turns.await_count == int(version > 2)
    assert store.version == 2 and store.token == "current"
