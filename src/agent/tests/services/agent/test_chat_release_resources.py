# -*- coding: utf-8 -*-
"""ChatCompletionAgent.release_resources 回归测试。

统一走 ``resolver.close()``，销毁语义由 resolver 按延迟销毁策略分流：
- 延迟销毁启用：close 移交所有权给 LifecycleManager（defer），不立即销毁（D-16）；
- 未启用：立即销毁（D-02）；
- release 幂等：多次调用 resolver.close 多次（close 自身幂等），resolver 置 None。
"""

from __future__ import annotations

import unittest
from types import SimpleNamespace
from unittest import mock

import pytest

from aidev_agent.core.tools.runtime_tools.provider import RuntimeBackendResolver
from aidev_agent.core.tools.runtime_tools.types import RuntimeBackend
from aidev_agent.enums import AgentType
from aidev_agent.pydantic_models import SecuritySettings
from aidev_agent.services.agent import chat
from aidev_agent.services.agent.chat import ChatAgentBuilder, ChatCompletionAgent
from aidev_agent.services.agent.registry import AgentBuildContext


class TestReleaseResources(unittest.TestCase):
    """release_resources 统一走 resolver.close()（销毁语义由 resolver 分流）。"""

    def test_release_resources_calls_close_and_clears_resolver(self):
        """release_resources 调 resolver.close() 一次，并将 resolver 置 None。"""
        agent = ChatCompletionAgent()
        resolver = mock.Mock(spec=RuntimeBackendResolver)
        agent.runtime_backend_resolver = resolver

        agent.release_resources()

        resolver.close.assert_called_once_with()
        self.assertIsNone(agent.runtime_backend_resolver)

    def test_release_resources_idempotent(self):
        """resolver 为 None 时（已释放）重复调用无副作用。"""
        agent = ChatCompletionAgent()
        resolver = mock.Mock(spec=RuntimeBackendResolver)
        agent.runtime_backend_resolver = resolver

        agent.release_resources()
        agent.release_resources()

        resolver.close.assert_called_once_with()  # 第二次直接跳过


class _CloseTrackingBackend(RuntimeBackend):
    """用于 close 幂等测试的真实 RuntimeBackend 子类。

    ExitStack 通过 __exit__ 触发 close()，记录调用次数验证幂等。
    """

    def __init__(self) -> None:
        self.close_count = 0

    def close(self) -> None:  # type: ignore[override]
        self.close_count += 1


@pytest.mark.parametrize("field", ["tenant_id", "agent_code", "username", "session_code"])
def test_chat_sandbox_reuse_requires_matching_identity(monkeypatch, field):
    manager = mock.Mock()
    monkeypatch.setattr(chat, "default_runtime_backend_defer_manager", manager)
    monkeypatch.setattr(chat.settings, "BKAI_RUNTIME_SANDBOX_DEFERRED_DESTROY_ENABLED", True)
    resource_manager = SimpleNamespace(tenant_id="t")
    config = SimpleNamespace(security_settings=SecuritySettings())
    ctx = AgentBuildContext("g", AgentType.CHAT, resource_manager, agent_config=config, username="u", session_code="s")

    def release():
        resolver = ChatAgentBuilder(ctx).build_runtime_backend_resolver()
        assert resolver.security_settings is config.security_settings
        backend = _CloseTrackingBackend()
        resolver.register_runtime("rt", backend)
        resolver.close()
        return backend.close_count

    assert release() == 0
    direct = RuntimeBackendResolver(tenant_id="t", agent_code="g", username="u", session_code="s")
    original = {direct.compose_runtime_id("rt")}
    assert manager.defer.call_args.args[0].keys() == original
    assert release() == 0 and manager.defer.call_args.args[0].keys() == original
    source = resource_manager if field == "tenant_id" else ctx
    setattr(source, field, "other")
    assert release() == 0 and manager.defer.call_args.args[0].keys() != original
    setattr(source, field, " ")
    assert release() == 1
    assert manager.defer.call_count == 3


class TestCloseIdempotent(unittest.TestCase):
    """RuntimeBackendResolver.close() 幂等性回归（D-27）。"""

    def test_close_idempotent_preserved(self):
        """close() 调两次：第二次无异常，backend.close 被调一次（幂等）。"""
        resolver = RuntimeBackendResolver(default_runtime="local")
        backend = _CloseTrackingBackend()
        resolver.register_runtime("paas_sandbox_skill", backend)
        resolver.resolve_backend("paas_sandbox_skill")  # 触发 enter_context

        # 第一次 close：触发 ExitStack 关闭（调用 backend.close）
        resolver.close()
        self.assertEqual(backend.close_count, 1)
        # 第二次 close：幂等，无异常，不重复 close
        resolver.close()  # 不应抛异常
        self.assertEqual(backend.close_count, 1)  # 仍为 1（ExitStack 已重建）


if __name__ == "__main__":
    unittest.main()
