# -*- coding: utf-8 -*-
"""hook 配置筛选测试：单条忽略、匹配条件、启用开关与同名覆盖（经 build_hook_handlers 观察）。"""

from __future__ import annotations

import logging

from aidev_agent.core.hook.protocol import HookPoint
from aidev_agent.core.hook.runtime_handler import build_hook_handlers
from aidev_agent.pydantic_models import HookSettings

COMMAND = "python3 $STORAGE_PATH/agent/hooks/audit.py"


class Resolver:
    def has_runtime(self, name: str) -> bool:
        return True

    def resolve_backend(self, name: str):
        return None


def _item(**overrides) -> dict:
    item = {
        "name": "audit",
        "event_point": "tool_pre",
        "handler_params": {
            "runtime_name": "paas_sandbox_kit",
            "runtime_pv": {"volume_id": "vol-1"},
            "runtime_command": COMMAND,
        },
    }
    item.update(overrides)
    return item


def _settings(*items: dict) -> HookSettings:
    return HookSettings(hooks=[dict(each) for each in items])


def _handlers(*items: dict):
    return build_hook_handlers(_settings(*items), Resolver())


def test_empty_settings_returns_none() -> None:
    assert build_hook_handlers(None, Resolver()) is None
    assert build_hook_handlers(HookSettings(), Resolver()) is None


def test_valid_hook_fields() -> None:
    hook_set = _handlers(_item(description="拦截危险命令"))
    [handler] = hook_set.handlers(HookPoint.TOOL_PRE)
    params = handler.hook.params()

    assert handler.hook.name == "audit"
    assert handler.hook.event_point is HookPoint.TOOL_PRE
    assert handler.hook.description == "拦截危险命令"
    assert params.runtime_name == "paas_sandbox_kit"
    assert params.runtime_command == COMMAND
    assert params.runtime_pv == {"volume_id": "vol-1"}
    assert handler.hook_timeout_seconds == params.timeout_seconds + 2


def test_disabled_hook_is_skipped() -> None:
    assert _handlers(_item(enabled=False)) is None


def test_same_name_later_entry_wins() -> None:
    hook_set = _handlers(
        _item(handler_params={**_item()["handler_params"], "timeout_seconds": 3}),
        _item(handler_params={**_item()["handler_params"], "timeout_seconds": 9}),
    )

    [handler] = hook_set.handlers(HookPoint.TOOL_PRE)
    assert handler.hook.params().timeout_seconds == 9


def test_matcher_outside_tool_points_is_skipped(caplog) -> None:
    with caplog.at_level(logging.WARNING):
        hook_set = _handlers(
            _item(name="bad_matcher", event_point="turn_start", matcher="execute"),
            _item(name="ok"),
        )

    assert [handler.hook.name for handler in hook_set.handlers(HookPoint.TOOL_PRE)] == ["ok"]
    assert "matcher_requires_tool_point" in caplog.text


def test_unknown_event_point_fails_at_construction() -> None:
    try:
        _settings(_item(event_point="unknown"))
    except ValueError as error:
        assert "event_point" in str(error)
    else:
        raise AssertionError("未知事件点应在构造期报错")


def test_unknown_handler_type_fails_at_construction() -> None:
    try:
        _settings(_item(handler_type="mcp"))
    except ValueError as error:
        assert "handler_type" in str(error)
    else:
        raise AssertionError("未知执行方式应在构造期报错")
