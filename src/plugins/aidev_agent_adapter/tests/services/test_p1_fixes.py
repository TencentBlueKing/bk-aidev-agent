"""Adapter P1-14 / P1-15 回归测试（SessionCodeValidator / CredentialStore / revision 脱敏 / PiAdapter 加固）。"""

import asyncio
import json
import os
import stat
import sys
from unittest.mock import MagicMock

import pytest
from aidev_agent_adapter.enums import EngineType
from aidev_agent_adapter.packages import isolation as isolation_mod
from aidev_agent_adapter.packages import storage as storage_mod
from aidev_agent_adapter.packages.session_code import SessionCodeValidator
from aidev_agent_adapter.protocols import models as models_mod
from aidev_agent_adapter.protocols.models import Bundle, Settings
from aidev_agent_adapter.runtimes.openclaw import runner as openclaw_runner_mod
from aidev_agent_adapter.runtimes.openclaw.runner import OpenClawLauncher
from aidev_agent_adapter.runtimes.pi import adapter as pi_adapter_mod
from aidev_agent_adapter.runtimes.pi.adapter import PiAdapter
from aidev_agent_adapter.runtimes.pi.runner import _configure_proxy_profile
from aidev_agent_adapter.runtimes.pi.spec import PiSpec
from aidev_agent_adapter.runtimes.runner_base import BaseRuntimeRunner
from aidev_agent_adapter.services import adapter as adapter_mod
from aidev_agent_adapter.services.adapter import Adapter
from aidev_agent_adapter.services.config_sync import ConfigSynchronizer, Snapshot
from aidev_agent_adapter.services.proxies import CredentialStore
from pydantic import SecretStr


def test_session_code_validator_unifies_canonical_rules():
    """P1-14: Adapter 与薄壳统一 session_code 规则（允许点号/冒号，拒绝路径穿越与超长）。"""
    assert SessionCodeValidator.is_valid("sess_01.user:1-a") is True
    assert SessionCodeValidator.validate("sess_01.user:1-a") == "sess_01.user:1-a"
    for invalid in ("", "../bad", "a..b", "_leading", "a/b", "x" * 65):
        assert SessionCodeValidator.is_valid(invalid) is False
        with pytest.raises(ValueError, match="invalid session code"):
            SessionCodeValidator.validate(invalid)


def test_credential_store_apply_reload_token_prevents_downgrade():
    """P1-14: 已通过 credential.refresh 升级凭据版本后，无版本 config.reload 旧帧不得回退覆盖新凭据。"""
    store = CredentialStore("tok-v0")
    assert store.update("tok-v2", version=2) is True
    assert store.token == "tok-v2"
    assert store.version == 2

    # 迟到的无版本 reload 帧携带旧 token -> 必须保留 tok-v2
    effective = store.apply_reload_token("tok-v1-stale")
    assert effective == "tok-v2"
    assert store.token == "tok-v2"

    # 携带更高版本的 reload 帧 -> 允许更新
    effective2 = store.apply_reload_token("tok-v3", version=3)
    assert effective2 == "tok-v3"
    assert store.version == 3


def test_runner_apply_reload_change_preserves_fresher_rotated_credential(tmp_path):
    """P1-14: BaseRuntimeRunner / OpenClawLauncher 在 reload 时不得以旧 token 覆盖 CredentialStore 新凭据。"""
    settings = Settings(
        endpoint="https://platform.example",
        agent_code="demo",
        agent_app_code="demo-app",
        tenant_id="default",
        version="draft",
        engine=EngineType.OPENCLAW,
        config_source="agent_info",
        access_token="tok-v1",
        root=tmp_path / "root",
    )
    store = CredentialStore("tok-v1")
    store.update("tok-v5", version=5)
    change = {"access_token": "tok-v1-stale", "revision": "a" * 64, "generation": 2, "mcp": {}}

    updated, _, next_settings, _ = BaseRuntimeRunner().apply_reload_change(settings, None, change, store, None)
    assert updated.access_token.get_secret_value() == "tok-v5"
    assert next_settings.access_token.get_secret_value() == "tok-v5"

    oc_updated, _, oc_next, _ = OpenClawLauncher().apply_reload_change(settings, None, change, store, None)
    assert oc_updated.access_token.get_secret_value() == "tok-v5"
    assert oc_next.access_token.get_secret_value() == "tok-v5"


def test_config_revision_ignores_access_token_rotation(tmp_path):
    """P1-14: _compute_revision 脱敏敏感 MCP 鉴权头，access_token 轮换不改变快照 revision。"""
    s1 = Settings(
        endpoint="https://platform.example",
        agent_code="demo",
        agent_app_code="demo-app",
        tenant_id="default",
        version="1.0.0",
        engine=EngineType.OPENCLAW,
        access_token="secret-token-alpha",
        root=tmp_path / "r1",
    )
    s2 = s1.model_copy(update={"access_token": SecretStr("secret-token-beta"), "root": tmp_path / "r2"})
    sync1 = ConfigSynchronizer(s1, MagicMock())
    sync2 = ConfigSynchronizer(s2, MagicMock())
    b1 = Bundle(
        agent_code="demo",
        version="1.0.0",
        prompt="hello",
        mcp_servers={
            "svc": {
                "url": "https://platform.example/mcp",
                "headers": {
                    "X-Bkapi-Authorization": json.dumps({"access_token": "secret-token-alpha"}),
                    "X-Bk-Tenant-Id": "default",
                },
            }
        },
    )
    b2 = Bundle(
        agent_code="demo",
        version="1.0.0",
        prompt="hello",
        mcp_servers={
            "svc": {
                "url": "https://platform.example/mcp",
                "headers": {
                    "X-Bkapi-Authorization": json.dumps({"access_token": "secret-token-beta"}),
                    "X-Bk-Tenant-Id": "default",
                },
            }
        },
    )
    assert sync1._compute_revision(b1, [], None) == sync2._compute_revision(b2, [], None)


_PI_P1_RPC_SCRIPT = r"""
import json
import os
import sys
from pathlib import Path

agent_dir = Path(os.environ["PI_CODING_AGENT_DIR"])
sessions_dir = agent_dir / "sessions"
sessions_dir.mkdir(parents=True, exist_ok=True)
current_session = sessions_dir / "s1.jsonl"
current_session.write_text("", encoding="utf-8")


def emit(obj):
    sys.stdout.write(json.dumps(obj, ensure_ascii=False) + "\n")
    sys.stdout.flush()


for raw in sys.stdin:
    raw = raw.strip()
    if not raw:
        continue
    req = json.loads(raw)
    cmd = req.get("type")
    req_id = req.get("id")
    if cmd == "get_state":
        emit({"id": req_id, "type": "response", "command": "get_state", "success": True, "data": {"sessionFile": str(current_session)}})
    elif cmd == "new_session":
        current_session = sessions_dir / "new.jsonl"
        current_session.write_text("", encoding="utf-8")
        emit({"id": req_id, "type": "response", "command": "new_session", "success": True, "data": {"cancelled": False}})
    elif cmd == "switch_session":
        emit({"id": req_id, "type": "response", "command": "switch_session", "success": False, "error": "corrupt"})
    elif cmd == "prompt":
        msg = req.get("message", "")
        emit({"id": req_id, "type": "response", "command": "prompt", "success": True, "data": {"disposition": "started"}})
        if msg == "oversize":
            sys.stdout.write("x" * 2048 + "\n")
            sys.stdout.flush()
            continue
        emit({"type": "message_update", "assistantMessageEvent": {"type": "text_delta", "delta": "ok"}})
        emit({"type": "agent_settled"})
"""


async def test_pi_adapter_aborts_unrecoverable_session_and_terminates_oversized_proc(tmp_path, monkeypatch):
    """P1-15: 持久化会话恢复失败报 SESSION_NOT_RECOVERABLE（不静默 new_session）；超限帧主动终止子进程。"""
    fake_pi = tmp_path / "fake_pi_p1.py"
    fake_pi.write_text(_PI_P1_RPC_SCRIPT, encoding="utf-8")
    settings = Settings(
        endpoint="https://platform.example",
        agent_code="demo",
        agent_app_code="demo-app",
        tenant_id="default",
        version="1.0.0",
        engine=EngineType.PI,
        config_source="agent_info",
        platform_model=True,
        ephemeral_state=False,
        access_token="tok-v1",
        root=tmp_path / "root",
        native_config={"model": {"base_url": "https://llm.example/v1"}},
    )
    _configure_proxy_profile(settings, "http://127.0.0.1:44444/v1")
    settings.command = [sys.executable, str(fake_pi)]

    snap_dir = tmp_path / "snap"
    snap_dir.mkdir()
    spec = PiSpec()
    bundle = Bundle(agent_code="demo", version="1.0.0", prompt="hi", model_code="m1", mcp_servers={})
    spec.render_config(snap_dir, snap_dir, settings, bundle, {}, shared=None)
    snapshot = Snapshot(path=snap_dir, revision="rev-p1", engine=EngineType.PI, model_code="m1", mcp_routes={})

    # 缩小单行上限以快速验证超限终止逻辑
    monkeypatch.setattr(pi_adapter_mod, "_MAX_STDOUT_LINE_BYTES", 512)

    async with PiAdapter(settings, snapshot) as adapter:
        await adapter.ready()
        # 1. 构造已持久化但 switch_session 失败的会话，验证不会静默 new_session
        session_file = settings.state_root / "pi-runtime" / "sessions" / "existing.jsonl"
        session_file.parent.mkdir(parents=True, exist_ok=True)
        session_file.write_text("", encoding="utf-8")
        adapter.journal.claim("seed-run", "thread-existing", {"text": "seed"})
        adapter.journal.mark_dispatched("seed-run", new_session=("thread-existing", str(session_file)))

        await adapter.submit("run-switch-fail", "thread-existing", "continue")
        events = [item["event"] async for item in adapter.events("run-switch-fail")]
        assert events[-1]["type"] == "RUN_ERROR"
        assert events[-1]["code"] == "SESSION_NOT_RECOVERABLE"

        # 2. 超限 stdout 行应终止子进程并清空 self._process，后续能自愈重建
        old_proc = adapter._process
        assert old_proc is not None
        await adapter.submit("run-oversize", "thread-new", "oversize")
        oversize_events = [item["event"] async for item in adapter.events("run-oversize")]
        assert oversize_events[-1]["type"] == "RUN_ERROR"
        assert oversize_events[-1]["code"] == "pi_frame_oversized"
        await asyncio.wait_for(old_proc.wait(), timeout=5)
        assert old_proc.returncode is not None
        assert adapter._process is None


def test_dual_uid_fresh_empty_volumes_keep_user_root_0711_and_init_session_and_journal(tmp_path, monkeypatch):
    """双 UID 首次挂载空卷（root:root 0755）：OpenClaw 仅 chown state/ 且根目录保持 0711，session 卷自动初始化，journal 保持 root 0700。"""
    user_vol = tmp_path / "user"
    session_vol = tmp_path / "session"
    user_vol.mkdir(mode=0o755)
    session_vol.mkdir(mode=0o755)
    os.chmod(user_vol, 0o755)
    os.chmod(session_vol, 0o755)

    chowned_inodes: list[tuple[int, int, int]] = []
    monkeypatch.setattr(storage_mod, "engine_identity", lambda: (1000, 1000))
    monkeypatch.setattr(isolation_mod, "engine_identity", lambda: (1000, 1000))
    monkeypatch.setattr(openclaw_runner_mod, "engine_identity", lambda: (1000, 1000))
    monkeypatch.setattr(openclaw_runner_mod, "USER_VOLUME", user_vol)
    monkeypatch.setattr(models_mod, "USER_VOLUME", user_vol)
    monkeypatch.setattr(adapter_mod, "SESSION_VOLUME", session_vol)
    monkeypatch.setattr(
        storage_mod.os,
        "chown",
        lambda path, uid, gid, **_kw: chowned_inodes.append((os.lstat(path).st_ino, uid, gid)),
    )
    monkeypatch.setattr(
        isolation_mod.os,
        "fchown",
        lambda fd, uid, gid: chowned_inodes.append((os.fstat(fd).st_ino, uid, gid)),
    )

    # 1. OpenClaw: 根目录保持 adapter 属主 + 0711，仅 state/ 移交给 UID 1000 (0700)
    settings = Settings(
        endpoint="https://platform.example",
        agent_code="demo",
        agent_app_code="demo-app",
        tenant_id="default",
        version="1.0.0",
        engine=EngineType.OPENCLAW,
        config_source="agent_info",
        mounted_storage=True,
        ephemeral_state=False,
        access_token="tok-1",
        root=tmp_path / "agent-root",
    )
    OpenClawLauncher().prepare_environment(settings, "/usr/bin/openclaw")
    state_dir = user_vol / "state"
    assert settings.engine_env["OPENCLAW_STATE_DIR"] == str(state_dir)
    assert stat.S_IMODE(user_vol.stat().st_mode) == 0o711
    assert stat.S_IMODE(state_dir.stat().st_mode) == 0o700
    assert (state_dir.stat().st_ino, 1000, 1000) in chowned_inodes
    assert (user_vol.stat().st_ino, 1000, 1000) not in chowned_inodes

    # 2. Adapter.session_directory 自动初始化全新 /app/.storage/session 与会话子目录为 1000:1000 0700
    snap = Snapshot(path=tmp_path / "snap", revision="rev", engine=EngineType.HERMES)
    adapter = Adapter(settings, snap)
    try:
        sess_dir = adapter.session_directory("sess-01")
        assert sess_dir == session_vol / "sess-01"
        assert stat.S_IMODE(session_vol.stat().st_mode) == 0o700
        assert stat.S_IMODE(sess_dir.stat().st_mode) == 0o700
        assert (session_vol.stat().st_ino, 1000, 1000) in chowned_inodes
        assert (sess_dir.stat().st_ino, 1000, 1000) in chowned_inodes
    finally:
        adapter.journal.close()

    # 3. Journal 已迁回容器本地 settings.root / "journal" (0700)，不再在 USER_VOLUME 下创建 .aidev-adapter
    assert settings.journal_path == settings.root / "journal"
    assert stat.S_IMODE(settings.journal_path.stat().st_mode) == 0o700
    assert not (user_vol / ".aidev-adapter").exists()
    assert (settings.journal_path.stat().st_ino, 1000, 1000) not in chowned_inodes
