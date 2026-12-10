"""P0-10 ~ P0-13 安全与隔离回归测试。"""

import base64
import json
import os
import stat
from pathlib import Path
from types import SimpleNamespace

import pytest
from aidev_agent_adapter.api.base import _is_blocked_local_host, origin
from aidev_agent_adapter.exceptions import PlatformError
from aidev_agent_adapter.packages import isolation
from aidev_agent_adapter.protocols.models import Settings
from aidev_agent_adapter.runtimes.openclaw.acp import OpenClawACP
from aidev_agent_adapter.services import config_sync
from aidev_agent_adapter.services.proxies.mcp_proxy import _check_selected_tools
from aidev_agent_adapter.services.proxies.model_proxy import upstream_chat_url
from aidev_agent_adapter.telemetry.platform_otlp import parse_platform_trace_target
from opentelemetry import trace
from opentelemetry.sdk.trace import TracerProvider


@pytest.mark.parametrize(
    "bad_url",
    [
        "http://127.1/mcp",
        "http://2130706433/mcp",
        "http://0x7f000001/mcp",
        "http://169.254.169.254/latest/meta-data",
        "http://[::ffff:127.0.0.1]/mcp",
    ],
)
def test_ssrf_blocks_non_standard_loopback_and_metadata_ips(bad_url):
    """P0-10: 非标准 IPv4（127.1 / 十进制 / 十六进制）及云元数据 IP 均应被拦截。"""
    with pytest.raises(PlatformError):
        origin(bad_url, allow_http=True, allow_local=False)


def test_ssrf_blocks_dns_resolving_to_loopback_or_metadata(monkeypatch):
    """P0-10: DNS 解析指向 127.0.0.1 或 169.254.169.254 的域名应被拦截。"""
    monkeypatch.setattr(
        "aidev_agent_adapter.api.base.socket.getaddrinfo",
        lambda host, *_args, **_kw: [(2, 1, 6, "", ("127.0.0.1", 0))],
    )
    assert _is_blocked_local_host("rebind.evil.test") is True
    with pytest.raises(PlatformError):
        origin("https://rebind.evil.test/mcp", allow_local=False)

    # Model Proxy 与 OTLP 元数据同样阻断
    bad_model = Settings(
        endpoint="https://platform.example",
        agent_code="a",
        agent_app_code="app",
        tenant_id="t",
        version="1",
        engine="openclaw",
        root=Path("/tmp/aidev-test-ssrf"),
        access_token="tok",
        native_config={"model": {"base_url": "https://rebind.evil.test/v1"}},
    )
    with pytest.raises(ValueError):
        upstream_chat_url(bad_model)

    otlp_raw = base64.b64encode(
        json.dumps({"otel_url": "http://169.254.169.254:4317", "otel_token": "tok"}).encode()
    ).decode()
    assert parse_platform_trace_target(otlp_raw) is None


def test_dual_uid_readonly_snapshot_mode_passes_second_verify(tmp_path, monkeypatch):
    """P0-12: 双 UID 下 grant_engine_readonly_access 改为 0o644/0o755 后，第二次同 revision 校验不再崩溃。"""
    monkeypatch.setattr(config_sync, "engine_identity", lambda: (1000, 1000))
    stage = tmp_path / "stage"
    final = tmp_path / "final"
    stage.mkdir()
    final.mkdir()
    (stage / "SOUL.md").write_text("hello", encoding="utf-8")
    os.chmod(stage / "SOUL.md", 0o600)
    (final / "SOUL.md").write_text("hello", encoding="utf-8")
    os.chmod(final / "SOUL.md", 0o644)

    (stage / "manifest.json").write_text("{}", encoding="utf-8")
    os.chmod(stage / "manifest.json", 0o600)
    (final / "manifest.json").write_text("{}", encoding="utf-8")
    os.chmod(final / "manifest.json", 0o644)

    syncer = object.__new__(config_sync.ConfigSynchronizer)
    syncer.spec = SimpleNamespace(managed_files=lambda: ("SOUL.md",))
    syncer.mounted_layout = False
    # 双 UID 下 0o644 只读权限合法通过
    syncer._verify_managed_files(stage, final)

    # 但若被篡改为可写（0o666）或改了内容，依然严格拒绝
    os.chmod(final / "SOUL.md", 0o666)
    with pytest.raises(ValueError, match="managed snapshot was modified"):
        syncer._verify_managed_files(stage, final)


def test_isolation_uses_nofollow_and_skips_symlinks(tmp_path, monkeypatch):
    """P0-11: grant_engine_readonly_access / reclaim_adapter_directory 使用 O_NOFOLLOW 拒绝/跳过符号链接。"""
    monkeypatch.setattr(isolation, "engine_identity", lambda: (1000, 1000))
    monkeypatch.setattr(isolation.os, "geteuid", lambda: 0)
    monkeypatch.setattr(isolation.os, "getegid", lambda: 0)
    fchown_calls: list[tuple] = []
    monkeypatch.setattr(isolation.os, "fchown", lambda fd, u, g: fchown_calls.append((fd, u, g)))

    outside = tmp_path / "secret.txt"
    outside.write_text("secret", encoding="utf-8")
    os.chmod(outside, 0o600)

    target_dir = tmp_path / "snap"
    target_dir.mkdir()
    (target_dir / "link").symlink_to(outside)
    (target_dir / "normal.txt").write_text("ok", encoding="utf-8")
    os.chmod(target_dir / "normal.txt", 0o600)

    isolation.grant_engine_readonly_access(target_dir, boundary=tmp_path)
    # 外部文件权限绝不被符号链接波及
    assert stat.S_IMODE(outside.stat().st_mode) == 0o600
    assert stat.S_IMODE((target_dir / "normal.txt").stat().st_mode) == 0o644

    with pytest.raises(ValueError, match="symlinked"):
        isolation.reclaim_adapter_directory(target_dir)


def test_mcp_selected_tools_check_fails_closed_on_invalid_json():
    """P0-13: _check_selected_tools 遇非法 JSON 载荷必须 Fail-Closed 拒绝。"""
    denied = _check_selected_tools(b"{invalid-json", frozenset({"read_file"}))
    assert denied is not None
    assert denied["error"]["code"] == -32700


def test_openclaw_acp_tracks_active_turn_trace_parent():
    """P0-13: OpenClawACP 空闲期 trace_parent 返回 None，活跃 turn 内返回有效 Span Context。"""
    runtime = OpenClawACP()
    assert runtime.trace_parent("") is None
    tracer = TracerProvider().get_tracer(__name__)
    with tracer.start_as_current_span("turn"), runtime.turn("sess-1"):
        parent = runtime.trace_parent("")
        assert parent is not None
        assert trace.get_current_span(parent).get_span_context().is_valid
    assert runtime.trace_parent("") is None
