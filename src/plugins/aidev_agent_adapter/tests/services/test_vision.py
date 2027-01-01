import json
import os
import stat
import time
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import httpx
import pytest
from acp import image_block, text_block
from acp.schema import PromptResponse
from aidev_agent_adapter.enums import EngineType
from aidev_agent_adapter.packages import storage as storage_mod
from aidev_agent_adapter.protocols.models import Settings
from aidev_agent_adapter.runtimes.openclaw.gateway_client import (
    OpenClawAttachmentsUnsupportedError,
    OpenClawGatewayClient,
    _GatewaySession,
)
from aidev_agent_adapter.runtimes.pi import adapter as pi_adapter_mod
from aidev_agent_adapter.runtimes.pi.adapter import PiAdapter
from aidev_agent_adapter.services import adapter as adapter_mod
from aidev_agent_adapter.services import vision as vision_mod
from aidev_agent_adapter.services.adapter import Adapter
from aidev_agent_adapter.services.config_sync import Snapshot
from aidev_agent_adapter.services.platform import PlatformConfigService
from aidev_agent_adapter.services.vision import (
    MAX_IMAGE_BYTES,
    VISION_UNAVAILABLE_MESSAGE,
    VisionTurnError,
    ensure_session_files_readable,
    load_session_image,
    prepare_turn_images,
)
from aidev_agent_adapter.telemetry.turn_context import get_turn_telemetry
from opentelemetry import context, trace
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

_TINY_PNG = b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR"


def _settings(tmp_path: Path, *, engine: EngineType = EngineType.HERMES, model_url: str = "https://llm.example/v1"):
    return Settings(
        endpoint="https://platform.example",
        agent_code="ai-demo",
        agent_app_code="ai-demo",
        tenant_id="tenant-1",
        access_token="tok-123",
        version="1.0.0",
        engine=engine,
        root=tmp_path,
        platform_model=(engine != EngineType.OPENCLAW),
        openclaw_model_provider="bkaidev" if engine == EngineType.OPENCLAW else None,
        native_config={
            "model": {"base_url": model_url},
            "models": {"providers": {"bkaidev": {"baseUrl": model_url}}},
        },
    )


def _snapshot(tmp_path: Path, *, engine: str = "hermes", support_vision: bool = False, fallback: str | None = None):
    workspace = tmp_path / "workspace"
    workspace.mkdir(parents=True, exist_ok=True)
    return Snapshot(
        path=tmp_path,
        revision="a" * 64,
        engine=engine,
        model_code="chat-model",
        support_vision=support_vision,
        fallback_vision_model=fallback,
    )


async def test_platform_service_reads_vision_fields_into_bundle(tmp_path):
    settings = _settings(tmp_path)
    api = MagicMock(settings=settings)
    api.agent_info = AsyncMock(
        return_value={
            "allowed_access": True,
            "code": "ai-demo",
            "app_code": "ai-demo",
            "prompt": {"content": "hello"},
            "model": {
                "llm_code": "chat-model",
                "support_upload": {"vision": True, "file": True},
                "fallback_vision_model": "bk-vision-auto",
            },
            "mcps": [],
            "skills": [],
        }
    )
    bundle = await PlatformConfigService(api).fetch_agent_info()
    assert bundle.support_vision is True
    assert bundle.fallback_vision_model == "bk-vision-auto"


def test_load_session_image_rejects_symlink_oversize_and_bad_ext(tmp_path):
    session_dir = tmp_path / "sess-1"
    files_dir = session_dir / "files"
    files_dir.mkdir(parents=True)
    outside = tmp_path / "outside.png"
    outside.write_bytes(_TINY_PNG)
    (files_dir / "link.png").symlink_to(outside)
    (files_dir / "doc.txt").write_bytes(b"hello")
    (files_dir / "big.png").write_bytes(b"x" * (MAX_IMAGE_BYTES + 1))

    with pytest.raises(VisionTurnError) as exc_link:
        load_session_image(session_dir, {"path": "files/link.png"})
    assert exc_link.value.code == "IMAGE_NOT_FOUND"

    with pytest.raises(VisionTurnError) as exc_ext:
        load_session_image(session_dir, {"path": "files/doc.txt"})
    assert exc_ext.value.code == "INVALID_IMAGE_ATTACHMENT"

    with pytest.raises(VisionTurnError) as exc_big:
        load_session_image(session_dir, {"path": "files/big.png"})
    assert exc_big.value.code == "IMAGE_TOO_LARGE"


async def test_prepare_turn_images_branches_a_b_c(tmp_path):
    settings = _settings(tmp_path)
    session_dir = tmp_path / "workspace"
    (session_dir / "files").mkdir(parents=True)
    (session_dir / "files" / "shot.png").write_bytes(_TINY_PNG)
    images = [{"path": "files/shot.png", "filename": "shot.png", "mime_type": "image/png"}]

    # 分支 C：非多模态且无视觉模型 -> 明确报错
    with pytest.raises(VisionTurnError) as exc_c:
        await prepare_turn_images(
            settings, _snapshot(tmp_path, support_vision=False, fallback=None), session_dir, "看图", images
        )
    assert exc_c.value.code == "VISION_UNAVAILABLE"
    assert str(exc_c.value) == VISION_UNAVAILABLE_MESSAGE

    # 分支 A：多模态主模型 -> 返回 native_images 供引擎直传
    res_a = await prepare_turn_images(
        settings, _snapshot(tmp_path, support_vision=True, fallback="bk-vision-auto"), session_dir, "看图", images
    )
    assert len(res_a.native_images) == 1
    assert res_a.native_images[0].mime_type == "image/png"
    assert "files/shot.png" in res_a.text

    # 分支 B：非多模态 + bk-vision-auto -> 前置图转文注入上下文，不直传 native_images
    captured = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured["body"] = json.loads(request.content.decode("utf-8"))
        return httpx.Response(
            200,
            json={"choices": [{"message": {"content": json.dumps({"summary": "报错截图", "text": "HTTP 400"})}}]},
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        res_b = await prepare_turn_images(
            settings,
            _snapshot(tmp_path, support_vision=False, fallback="bk-vision-auto"),
            session_dir,
            "帮我排障",
            images,
            client=client,
        )
    assert res_b.native_images == ()
    assert captured["body"]["model"] == "bk-vision-auto"
    assert "摘要：报错截图" in res_b.text
    assert "正文：HTTP 400" in res_b.text
    assert "files/shot.png" in res_b.text


async def test_acp_adapter_sends_image_block_and_openclaw_falls_back_to_vision_model(tmp_path, monkeypatch):
    settings = _settings(tmp_path, engine=EngineType.OPENCLAW)
    snap = _snapshot(tmp_path, engine="openclaw", support_vision=True, fallback="bk-vision-auto")
    (snap.workspace / "files").mkdir(parents=True, exist_ok=True)
    (snap.workspace / "files" / "a.png").write_bytes(_TINY_PNG)

    sent_prompts: list[list] = []
    exporter = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    monkeypatch.setattr(trace, "get_tracer", provider.get_tracer)
    fallback_finished = []

    class FakeConn:
        async def new_session(self, **_kw):
            return type("S", (), {"session_id": "s1"})()

        async def prompt(self, *, session_id, prompt, **_kw):
            sent_prompts.append(prompt)
            if len(sent_prompts) == 1:
                raise OpenClawAttachmentsUnsupportedError("unknown field attachments")
            get_turn_telemetry().observe_model_request(context.get_current(), time.time_ns())
            return PromptResponse(stop_reason="end_turn")

        async def cancel(self, **_kw):
            return None

    async def fake_fallback(*_args, **_kwargs):
        fallback_finished.append(time.time_ns())
        return "base\n\n摘要：回落图转文"

    monkeypatch.setattr("aidev_agent_adapter.services.adapter.fallback_transcribe_turn_images", fake_fallback)
    adapter = Adapter(settings, snap)
    adapter._connection = FakeConn()
    try:
        await adapter.submit(
            "r1", "t1", "看图", images=[{"path": "files/a.png", "filename": "a.png", "mime_type": "image/png"}]
        )
        events = [item async for item in adapter.events("r1")]
    finally:
        await adapter.close()

    assert events[-1]["event"]["type"] == "RUN_FINISHED"
    (phase,) = [s for s in exporter.get_finished_spans() if s.name == "openclaw.acp.prompt_to_first_model_request"]
    assert fallback_finished[0] <= phase.start_time <= phase.end_time
    assert len(sent_prompts) == 2
    assert len(sent_prompts[0]) == 2  # text_block + image_block
    assert len(sent_prompts[1]) == 1  # 回落为纯文本块
    assert "摘要：回落图转文" in sent_prompts[1][0].text


async def test_openclaw_gateway_client_sends_attachments_and_raises_unsupported():
    client = OpenClawGatewayClient(url="ws://127.0.0.1:18789", token="t", on_update=AsyncMock())
    client._sessions["s1"] = _GatewaySession(session_id="s1", session_key="acp-bridge:s1", cwd="/app")

    recorded = {}

    async def fake_request(method, params, **_kw):
        recorded["method"] = method
        recorded["params"] = params
        raise RuntimeError("invalid params: unexpected property attachments")

    client._request = fake_request
    with pytest.raises(OpenClawAttachmentsUnsupportedError):
        await client.prompt(session_id="s1", prompt=[text_block("hi"), image_block("AAAA", "image/png")])

    assert recorded["method"] == "chat.send"
    assert recorded["params"]["attachments"] == [{"type": "image", "mimeType": "image/png", "content": "AAAA"}]


async def test_pi_adapter_sends_images_payload_on_vision_model(tmp_path):
    settings = _settings(tmp_path, engine=EngineType.PI)
    snap = _snapshot(tmp_path, engine="pi", support_vision=True)
    (snap.workspace / "files").mkdir(parents=True, exist_ok=True)
    (snap.workspace / "files" / "p.png").write_bytes(_TINY_PNG)

    sent_cmds = []
    adapter = PiAdapter(settings, snap)
    adapter._ensure_connected = AsyncMock()

    async def fake_select(run_id, thread_id, **_kw):
        adapter.journal.mark_dispatched(run_id)

    async def fake_send(cmd_type, **payload):
        sent_cmds.append((cmd_type, payload))
        return {"success": True, "data": {"disposition": "handled"}}

    adapter._select_session = fake_select
    adapter._send_command = fake_send
    try:
        await adapter.submit(
            "r-pi", "t-pi", "分析图", images=[{"path": "files/p.png", "filename": "p.png", "mime_type": "image/png"}]
        )
        events = [item async for item in adapter.events("r-pi")]
    finally:
        await adapter.close()

    assert events[-1]["event"]["type"] == "RUN_FINISHED"
    assert sent_cmds[0][0] == "prompt"
    assert len(sent_cmds[0][1]["images"]) == 1
    assert sent_cmds[0][1]["images"][0]["type"] == "image"
    assert sent_cmds[0][1]["images"][0]["mimeType"] == "image/png"


async def test_pi_adapter_branch_c_returns_vision_unavailable_error(tmp_path):
    settings = _settings(tmp_path, engine=EngineType.PI)
    snap = _snapshot(tmp_path, engine="pi", support_vision=False, fallback=None)
    adapter = PiAdapter(settings, snap)
    adapter._ensure_connected = AsyncMock()
    try:
        await adapter.submit("r-no-vis", "t-no-vis", "看图", images=[{"path": "files/p.png", "mime_type": "image/png"}])
        events = [item async for item in adapter.events("r-no-vis")]
    finally:
        await adapter.close()

    assert events[-1]["event"]["type"] == "RUN_ERROR"
    assert events[-1]["event"]["code"] == "VISION_UNAVAILABLE"
    assert events[-1]["event"]["message"] == VISION_UNAVAILABLE_MESSAGE
    adapter._ensure_connected.assert_not_awaited()


async def test_pi_adapter_single_uid_mounted_storage_preserves_directory_modes(tmp_path, monkeypatch):
    session_root = tmp_path / "mounted-session"
    session_dir = session_root / "t-pi-mounted"
    files_dir = session_dir / "files"
    files_dir.mkdir(parents=True)
    (files_dir / "p.png").write_bytes(_TINY_PNG)
    session_root.chmod(0o755)
    session_dir.chmod(0o755)

    monkeypatch.setattr(pi_adapter_mod, "SESSION_VOLUME", session_root)
    monkeypatch.setattr(pi_adapter_mod, "engine_identity", lambda: None)
    monkeypatch.setattr(storage_mod, "engine_identity", lambda: None)
    monkeypatch.setattr(vision_mod, "engine_identity", lambda: None)

    settings = _settings(tmp_path, engine=EngineType.PI).model_copy(
        update={"mounted_storage": True, "ephemeral_state": False}
    )
    snap = _snapshot(tmp_path, engine="pi", support_vision=True)

    adapter = PiAdapter(settings, snap)
    adapter._ensure_connected = AsyncMock()

    async def fake_select(run_id, thread_id, **_kw):
        adapter.journal.mark_dispatched(run_id)

    async def fake_send(_cmd_type, **_payload):
        return {"success": True, "data": {"disposition": "handled"}}

    adapter._select_session = fake_select
    adapter._send_command = fake_send
    try:
        # 纯文本轮次与图片轮次均不得在单 UID 模式下 fchmod 共享卷根或会话目录
        await adapter.submit("r-plain", "t-pi-mounted", "你好")
        plain_events = [item async for item in adapter.events("r-plain")]
        assert plain_events[-1]["event"]["type"] == "RUN_FINISHED"
        assert stat.S_IMODE(session_root.stat().st_mode) == 0o755
        assert stat.S_IMODE(session_dir.stat().st_mode) == 0o755

        await adapter.submit(
            "r-img",
            "t-pi-mounted",
            "看图",
            images=[{"path": "files/p.png", "filename": "p.png", "mime_type": "image/png"}],
        )
        img_events = [item async for item in adapter.events("r-img")]
        assert img_events[-1]["event"]["type"] == "RUN_FINISHED"
        assert stat.S_IMODE(session_root.stat().st_mode) == 0o755
        assert stat.S_IMODE(session_dir.stat().st_mode) == 0o755
    finally:
        await adapter.close()


def test_mounted_dual_uid_session_directory_authorizes_files_skips_symlinks_and_missing_dir(tmp_path, monkeypatch):
    fake_uid, fake_gid = os.getuid() + 1000, os.getgid() + 1000

    session_root = tmp_path / "mounted-session"
    session_dir = session_root / "sess-dual"
    files_dir = session_dir / "files"
    nested_dir = files_dir / "nested"
    nested_dir.mkdir(parents=True)
    regular_file = files_dir / "pic.png"
    regular_file.write_bytes(_TINY_PNG)
    nested_file = nested_dir / "doc.txt"
    nested_file.write_text("hello", encoding="utf-8")

    # 目录缺写位（0o500 仍允许非 root 测试进程 O_RDONLY|O_DIRECTORY 打开并遍历），验证双 UID 补齐 0o700
    nested_dir.chmod(0o500)
    regular_file.chmod(0o600)

    outside_dir = tmp_path / "outside-dir"
    outside_dir.mkdir()
    outside_file = tmp_path / "outside.png"
    outside_file.write_bytes(_TINY_PNG)
    (files_dir / "link-file.png").symlink_to(outside_file)
    (files_dir / "link-dir").symlink_to(outside_dir)

    def _ino_key(path: Path) -> tuple[int, int]:
        st = path.lstat()
        return (st.st_dev, st.st_ino)

    ino_to_name = {
        _ino_key(session_root): "session_root",
        _ino_key(session_dir): "session_dir",
        _ino_key(files_dir): "files_dir",
        _ino_key(nested_dir): "nested_dir",
        _ino_key(regular_file): "regular_file",
        _ino_key(nested_file): "nested_file",
        _ino_key(outside_dir): "outside_dir",
        _ino_key(outside_file): "outside_file",
    }

    chown_calls: list[tuple[str, int, int]] = []
    chmod_calls: list[tuple[str, int]] = []

    real_fstat = os.fstat

    def fake_fstat(fd: int):
        st = real_fstat(fd)
        if ino_to_name.get((st.st_dev, st.st_ino)) == "regular_file":
            # 模拟普通文件缺少 owner 读位（0o200），验证 fchmod 会补齐 0o400
            return os.stat_result((stat.S_IFREG | 0o200, *st[1:]))
        return st

    def fake_fchown(fd: int, uid: int, gid: int) -> None:
        st = real_fstat(fd)
        chown_calls.append((ino_to_name.get((st.st_dev, st.st_ino), "unknown"), uid, gid))

    def fake_fchmod(fd: int, mode: int) -> None:
        st = real_fstat(fd)
        chmod_calls.append((ino_to_name.get((st.st_dev, st.st_ino), "unknown"), stat.S_IMODE(mode)))

    monkeypatch.setattr(adapter_mod, "SESSION_VOLUME", session_root)
    monkeypatch.setattr(pi_adapter_mod, "SESSION_VOLUME", session_root)
    monkeypatch.setattr(pi_adapter_mod, "engine_identity", lambda: (fake_uid, fake_gid))
    monkeypatch.setattr(storage_mod, "engine_identity", lambda: (fake_uid, fake_gid))
    monkeypatch.setattr(vision_mod, "engine_identity", lambda: (fake_uid, fake_gid))
    monkeypatch.setattr(os, "fstat", fake_fstat)
    monkeypatch.setattr(os, "fchown", fake_fchown)
    monkeypatch.setattr(os, "fchmod", fake_fchmod)

    try:
        # 1) files/ 不存在时静默跳过，不触发权限变更
        missing_session = session_root / "sess-no-files"
        missing_session.mkdir()
        ensure_session_files_readable(missing_session)
        assert chown_calls == []
        assert chmod_calls == []

        # 2) Adapter.session_directory（mounted_storage=True）双 UID 挂载分支
        acp_root = tmp_path / "acp-root"
        acp_root.mkdir()
        acp_settings = _settings(acp_root, engine=EngineType.HERMES).model_copy(
            update={"mounted_storage": True, "ephemeral_state": False}
        )
        acp_adapter = Adapter(acp_settings, _snapshot(acp_root, engine="hermes"))
        try:
            assert acp_adapter.session_directory("sess-dual") == session_dir
        finally:
            acp_adapter.journal.close()

        chowned_targets = {name for name, uid, gid in chown_calls if (uid, gid) == (fake_uid, fake_gid)}
        assert {"files_dir", "nested_dir", "regular_file", "nested_file"} <= chowned_targets
        assert "outside_file" not in chowned_targets
        assert "outside_dir" not in chowned_targets

        chmod_by_target = dict(chmod_calls)
        assert (chmod_by_target["nested_dir"] & 0o700) == 0o700
        assert (chmod_by_target["regular_file"] & 0o400) == 0o400
        assert "outside_file" not in chmod_by_target
        assert "outside_dir" not in chmod_by_target

        # 3) PiAdapter.session_directory（mounted_storage=True）双 UID 挂载分支
        chown_calls.clear()
        chmod_calls.clear()
        pi_root = tmp_path / "pi-root"
        pi_root.mkdir()
        pi_settings = _settings(pi_root, engine=EngineType.PI).model_copy(
            update={"mounted_storage": True, "ephemeral_state": False}
        )
        pi_adapter = PiAdapter(pi_settings, _snapshot(pi_root, engine="pi"))
        try:
            assert pi_adapter.session_directory("sess-dual") == session_dir
        finally:
            pi_adapter.journal.close()

        pi_chowned = {name for name, uid, gid in chown_calls if (uid, gid) == (fake_uid, fake_gid)}
        assert {"files_dir", "nested_dir", "regular_file", "nested_file"} <= pi_chowned
        assert "outside_file" not in pi_chowned
        assert "outside_dir" not in pi_chowned
    finally:
        # 恢复权限确保 tmp_path 正常清理
        nested_dir.chmod(0o755)
        regular_file.chmod(0o644)


async def test_default_vision_transport_ignores_environment(tmp_path, monkeypatch):
    monkeypatch.setenv("HTTPS_PROXY", "http://proxy.invalid:8888")
    monkeypatch.setenv("SSL_CERT_FILE", str(tmp_path / "absent.pem"))
    original = httpx.AsyncClient
    clients = []

    def create_client(**options):
        # 保留默认 TLS 上下文的构建，仅替换发包动作。
        client = original(**options)
        clients.append(client)
        assert not client.trust_env
        assert not client.follow_redirects
        return client

    async def send(self, request, **kwargs):
        assert str(request.url) == "https://llm.example/v1/chat/completions"
        assert request.headers["Authorization"] == "Bearer tok-123"
        return httpx.Response(
            200,
            request=request,
            json={"choices": [{"message": {"content": json.dumps({"summary": "ok", "text": "example"})}}]},
        )

    monkeypatch.setattr(original, "send", send)
    monkeypatch.setattr(vision_mod.httpx, "AsyncClient", create_client)
    image = vision_mod.LoadedImage("a.png", "/a.png", "a.png", "image/png", _TINY_PNG, "YWJj")
    result = await vision_mod.transcribe_images_with_vision_model(
        _settings(tmp_path), "vision", [image], "", client=None
    )
    assert "example" in result
    assert len(clients) == 1 and clients[0].is_closed
