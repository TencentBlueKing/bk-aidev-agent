# -*- coding: utf-8 -*-
"""Test module for PaasSandboxBackend.

测试范围：
- _build_volume_mounts 方法从 state 中构造 volume_mounts 参数
- __del__ 方法已移除
- 上下文管理器协议（__enter__/__exit__）
- destroy_sandbox timeout 参数传递
- kill() 尽力清理（_sandbox_id 始终置 None）
- kill() 无沙箱时提前返回
- __exit__ 异常时仍调用 kill()
- close() 委托给 kill()

注意：该测试不依赖真实的 PaaS 网络环境。
"""

from __future__ import annotations

from unittest.mock import MagicMock, patch

import pytest
from aidev_agent.core.tools.runtime_tools.paas_backend import PaasSandboxBackend

# ---------------------------------------------------------------------------
# Mock helpers
# ---------------------------------------------------------------------------


def _make_backend(**kwargs) -> PaasSandboxBackend:
    """创建一个带默认参数的 PaasSandboxBackend 实例。"""
    defaults = dict(
        app_code="test-app",
        bk_username="test-username",
        client=MagicMock(),
        snapshot="",
        snapshot_entrypoint=[],
        env_vars={"STORAGE_PATH": "/app/storage"},
    )
    defaults.update(kwargs)
    return PaasSandboxBackend(**defaults)


# ---------------------------------------------------------------------------
# _build_volume_mounts 测试
# ---------------------------------------------------------------------------


def test_build_volume_mounts_no_pv():
    """state 为 None 或 runtime_paas_sbx_pv 为空时，返回 None。"""
    backend = _make_backend()

    # state 为 None
    assert backend._build_volume_mounts(None) is None

    # 空列表
    assert backend._build_volume_mounts({"runtime_paas_sbx_pv": []}) is None

    # 缺少 key
    assert backend._build_volume_mounts({}) is None


def test_build_volume_mounts_with_pv():
    """state 包含 PV 信息时，返回正确的 volume_mounts 列表。"""
    backend = _make_backend()

    state = {
        "runtime_paas_sbx_pv": [
            {
                "type": "paas-sbx-pv",
                "volume_id": "vol-uuid-123",
                "volume_name": "agent-pv-thread-1",
                "mount_path": "session",
            }
        ]
    }

    result = backend._build_volume_mounts(state)
    assert result is not None
    assert len(result) == 1
    assert result[0]["volume_id"] == "vol-uuid-123"
    assert result[0]["mount_path"] == "/app/storage/session"


def test_build_volume_mounts_ignores_pv_source_field():
    """source 等 state-only 字段不应透传到 PaaS volume_mounts。"""
    backend = _make_backend()

    state = {
        "runtime_paas_sbx_pv": [
            {
                "type": "paas-sbx-pv",
                "volume_id": "vol-uuid-123",
                "volume_name": "agent-pv-thread-1",
                "mount_path": "session",
                "source": "platform",
            },
            {
                "type": "paas-sbx-pv",
                "volume_id": "vol-uuid-456",
                "volume_name": "agent-pv-thread-2",
                "mount_path": "session",
                "source": "runtime",
            },
        ]
    }

    result = backend._build_volume_mounts(state)
    assert result == [
        {"volume_id": "vol-uuid-123", "mount_path": "/app/storage/session"},
        {"volume_id": "vol-uuid-456", "mount_path": "/app/storage/session"},
    ]
    for mount in result:
        assert set(mount) == {"volume_id", "mount_path"}
        assert "source" not in mount
        assert "volume_name" not in mount


def test_build_volume_mounts_storage_path_trailing_slash():
    """STORAGE_PATH 以 / 结尾时，mount_path 不含双斜杠。"""
    backend = _make_backend(env_vars={"STORAGE_PATH": "/app/storage/"})

    state = {
        "runtime_paas_sbx_pv": [
            {
                "type": "paas-sbx-pv",
                "volume_id": "vol-uuid-456",
                "volume_name": "agent-pv-thread-2",
                "mount_path": "session",
            }
        ]
    }

    result = backend._build_volume_mounts(state)
    assert result is not None
    assert len(result) == 1
    # 不应包含双斜杠
    assert result[0]["mount_path"] == "/app/storage/session"
    assert "//" not in result[0]["mount_path"]


# ---------------------------------------------------------------------------
# 清理行为测试
# ---------------------------------------------------------------------------


class TestNoDelMethod:
    """验证 __del__ 方法已移除。"""

    def test_no_del_method(self):
        assert hasattr(PaasSandboxBackend, "__del__") is False


class TestContextManager:
    """验证上下文管理器协议。"""

    def test_context_manager_calls_kill(self):
        """with 语句退出时调用 kill()。"""
        backend = _make_backend()
        backend._sandbox_id = "sb-test"

        with patch.object(backend, "kill") as mock_kill:
            with backend:
                pass
            mock_kill.assert_called_once()

    def test_enter_returns_self(self):
        """__enter__ 返回 self。"""
        backend = _make_backend()
        assert backend.__enter__() is backend

    def test_exit_calls_kill_on_exception(self):
        """__exit__ 无论异常类型如何都调用 kill()。"""
        backend = _make_backend()
        backend._sandbox_id = "sb-test"

        with patch.object(backend, "kill") as mock_kill:
            with pytest.raises(ValueError), backend:
                raise ValueError("test error")
            mock_kill.assert_called_once()


class TestDestroySandboxTimeout:
    """验证 destroy_sandbox timeout 参数传递。"""

    def test_destroy_sandbox_timeout(self):
        """destroy_sandbox 将 timeout 参数传递给 HTTP 请求。"""
        backend = _make_backend()
        backend.client = MagicMock()
        mock_response = MagicMock()
        mock_response.raise_for_status.return_value = None
        backend.client.delete_sandbox.request.return_value = mock_response

        backend.destroy_sandbox("sb-123")

        backend.client.delete_sandbox.request.assert_called_once_with(path_params={"sandbox_id": "sb-123"}, timeout=10)

    def test_destroy_sandbox_custom_timeout(self):
        """destroy_sandbox 支持自定义 timeout。"""
        backend = _make_backend()
        backend.client = MagicMock()
        mock_response = MagicMock()
        mock_response.raise_for_status.return_value = None
        backend.client.delete_sandbox.request.return_value = mock_response

        backend.destroy_sandbox("sb-123", timeout=30)

        backend.client.delete_sandbox.request.assert_called_once_with(path_params={"sandbox_id": "sb-123"}, timeout=30)


class TestKillBehavior:
    """验证 kill() 行为。"""

    def test_kill_sets_sandbox_id_none_on_failure(self):
        """kill() 在 destroy_sandbox 失败后仍将 _sandbox_id 设为 None（尽力清理）。"""
        backend = _make_backend()
        backend._sandbox_id = "sb-fail"

        with patch.object(
            backend,
            "destroy_sandbox",
            side_effect=Exception("permanent failure"),
        ):
            backend.kill()

        assert backend._sandbox_id is None

    def test_kill_returns_early_when_no_sandbox(self):
        """kill() 在 _sandbox_id 为 None 时立即返回，无 HTTP 调用。"""
        backend = _make_backend()
        assert backend._sandbox_id is None

        with patch.object(backend, "destroy_sandbox") as mock_destroy:
            backend.kill()

        mock_destroy.assert_not_called()

    def test_kill_succeeds(self):
        """kill() 成功时将 _sandbox_id 设为 None。"""
        backend = _make_backend()
        backend._sandbox_id = "sb-ok"

        with patch.object(backend, "destroy_sandbox"):
            backend.kill()

        assert backend._sandbox_id is None


class TestCloseDelegatesToKill:
    """验证 close() 委托给 kill()。"""

    def test_close_calls_kill(self):
        backend = _make_backend()
        backend.kill = MagicMock()
        backend.close()
        backend.kill.assert_called_once()


# ---------------------------------------------------------------------------
# 只读挂载 / 资源上限 / 空闲超时
# ---------------------------------------------------------------------------


def test_build_volume_mounts_passes_read_only():
    """PV 记录带 read_only 时透传为布尔；未带时省略（PaaS 默认可读写）。"""
    backend = _make_backend()
    state = {
        "runtime_paas_sbx_pv": [
            {"type": "paas-sbx-pv", "volume_id": "v-agent", "mount_path": "agent", "read_only": True},
            {"type": "paas-sbx-pv", "volume_id": "v-user", "mount_path": "user", "read_only": False},
            {"type": "paas-sbx-pv", "volume_id": "v-session", "mount_path": "session"},
        ]
    }
    assert backend._build_volume_mounts(state) == [
        {"volume_id": "v-agent", "mount_path": "/app/storage/agent", "read_only": True},
        {"volume_id": "v-user", "mount_path": "/app/storage/user", "read_only": False},
        {"volume_id": "v-session", "mount_path": "/app/storage/session"},
    ]


def _payload_of(backend: PaasSandboxBackend) -> dict:
    return backend.client.create_sandbox.request.call_args.kwargs["json"]


def _backend_with_ok_client(**kwargs) -> PaasSandboxBackend:
    client = MagicMock()
    client.create_sandbox.request.return_value.json.return_value = {"uuid": "sbx-1"}
    return _make_backend(client=client, **kwargs)


def test_create_sandbox_instance_defaults_for_resources_and_idle_timeout():
    backend = _backend_with_ok_client(cpu=4, memory=4, idle_timeout_seconds=86400)
    assert backend.create_sandbox(name="n") == "sbx-1"
    payload = _payload_of(backend)
    assert payload["cpu"] == 4
    assert payload["memory"] == 4
    assert payload["idle_timeout_seconds"] == 86400
    assert "ttl_seconds" not in payload


def test_create_sandbox_method_args_override_instance_defaults():
    backend = _backend_with_ok_client(cpu=4, memory=4, idle_timeout_seconds=86400)
    backend.create_sandbox(cpu=2, memory=1.5, ttl_seconds=600)
    payload = _payload_of(backend)
    assert payload["cpu"] == 2
    assert payload["memory"] == 1.5
    # 方法传了 ttl_seconds 即整体覆盖超时默认值，不能与实例的 idle_timeout 同发
    assert payload["ttl_seconds"] == 600
    assert "idle_timeout_seconds" not in payload


def test_create_sandbox_omits_unset_fields():
    backend = _backend_with_ok_client()
    backend.create_sandbox()
    payload = _payload_of(backend)
    for key in ("cpu", "memory", "ttl_seconds", "idle_timeout_seconds"):
        assert key not in payload


def test_create_sandbox_passes_read_only_in_volume_mounts():
    backend = _backend_with_ok_client()
    mounts = [{"volume_id": "v1", "mount_path": "/app/.storage/agent", "read_only": True}]
    backend.create_sandbox(volume_mounts=mounts)
    assert _payload_of(backend)["volume_mounts"] == mounts


def test_ttl_and_idle_timeout_are_mutually_exclusive():
    with pytest.raises(ValueError):
        _make_backend(ttl_seconds=600, idle_timeout_seconds=600)
    backend = _backend_with_ok_client()
    with pytest.raises(ValueError):
        backend.create_sandbox(ttl_seconds=600, idle_timeout_seconds=600)
    backend.client.create_sandbox.request.assert_not_called()


def test_ensure_sandbox_sends_read_only_and_resources():
    backend = _backend_with_ok_client(cpu=4, memory=4, idle_timeout_seconds=86400)
    state = {
        "runtime_paas_sbx_pv": [
            {"type": "paas-sbx-pv", "volume_id": "v-agent", "mount_path": "agent", "read_only": True},
        ]
    }
    assert backend._ensure_sandbox(state=state) == "sbx-1"
    payload = _payload_of(backend)
    assert payload["volume_mounts"] == [
        {"volume_id": "v-agent", "mount_path": "/app/storage/agent", "read_only": True}
    ]
    assert (payload["cpu"], payload["memory"], payload["idle_timeout_seconds"]) == (4, 4, 86400)
