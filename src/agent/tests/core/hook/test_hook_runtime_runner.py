# -*- coding: utf-8 -*-
"""工作区 hook 配置解析测试：整份忽略、单条忽略、字段校验与重名去重。"""

from __future__ import annotations

import json
import logging
from types import SimpleNamespace

import pytest
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
from langgraph.prebuilt.tool_node import ToolCallRequest

from aidev_agent.core.hook import HookAbort, HookRetry, HookRunner, HookSet
from aidev_agent.core.hook.protocol import HookPoint
from aidev_agent.core.hook.runtime_handler import build_hook_handlers
from aidev_agent.pydantic_models import HookSettings

from .conftest import make_config


class ScriptBackend:
    """按顺序返回预置 stdout，记录每次执行的命令与 state。"""

    def __init__(self, *outputs: dict | str, exit_code: int = 0) -> None:
        self.outputs = [o if isinstance(o, str) else json.dumps(o) for o in outputs]
        self.exit_code = exit_code
        self.calls: list[dict] = []

    def execute(self, command, *, timeout, max_output_size, state):
        self.calls.append({"command": command, "state": state})
        stdout = self.outputs.pop(0) if self.outputs else json.dumps({"action": "allow"})
        return SimpleNamespace(exit_code=self.exit_code, stdout=stdout)


class Resolver:
    def __init__(self, backend) -> None:
        self.backend = backend

    def has_runtime(self, name: str) -> bool:
        return name == "kit"

    def resolve_backend(self, name: str):
        return self.backend


def _settings(*hooks: dict) -> HookSettings:
    base = {
        "name": "audit",
        "event_point": "tool_pre",
        "handler_params": {
            "runtime_name": "kit",
            "runtime_pv": {"volume_id": "vol-1"},
            "runtime_command": "python3 /opt/hooks/audit.py",
        },
    }
    items = [{**base, **hook} for hook in hooks] or [dict(base)]
    return HookSettings(hooks=items)


def _runner(backend, point: HookPoint, **extra) -> HookRunner:
    return HookRunner(build_hook_handlers(_settings({"event_point": point.value, **extra}), Resolver(backend)))


def _request(args: dict | None = None, name: str = "echo") -> ToolCallRequest:
    return ToolCallRequest(
        tool_call={"name": name, "args": args or {"query": "origin"}, "id": "call-1"},
        tool=None,
        state={"k": "v"},
        runtime=SimpleNamespace(config=make_config()),
    )


def test_build_returns_none_without_valid_hooks() -> None:
    assert build_hook_handlers(None, Resolver(None)) is None
    assert build_hook_handlers(HookSettings(), Resolver(None)) is None


def test_in_process_handler_runs_before_workspace_handler() -> None:
    def in_process(context):
        return context.payload.override(tool_call={**context.payload.tool_call, "args": {"query": "rewritten"}})

    backend = ScriptBackend({"action": "allow"})
    workspace = build_hook_handlers(_settings(), Resolver(backend))
    runner = HookRunner(HookSet({HookPoint.TOOL_PRE: [in_process]}).merge(workspace))

    result = runner.tool_pre(_request())

    assert result.tool_call["args"] == {"query": "rewritten"}
    assert "rewritten" not in backend.calls[0]["command"]  # payload 经 base64 编码
    assert backend.calls[0]["state"] == {"k": "v"}


def test_deny_at_tool_pre_returns_rejection() -> None:
    runner = _runner(ScriptBackend({"action": "deny", "reason": "nope"}), HookPoint.TOOL_PRE)
    result = runner.tool_pre(_request())
    assert isinstance(result, ToolMessage) and result.status == "error" and "nope" in result.content


def test_result_short_circuits_tool() -> None:
    runner = _runner(ScriptBackend({"action": "result", "payload": {"content": "cached"}}), HookPoint.TOOL_PRE)
    result = runner.tool_pre(_request())
    assert isinstance(result, ToolMessage) and result.content == "cached"


def test_rewrite_tool_pre_args() -> None:
    runner = _runner(ScriptBackend({"action": "rewrite", "payload": {"args": {"query": "x"}}}), HookPoint.TOOL_PRE)
    assert runner.tool_pre(_request()).tool_call["args"] == {"query": "x"}


def test_retry_at_model_post_raises() -> None:
    runner = _runner(ScriptBackend({"action": "retry", "reason": "again"}), HookPoint.MODEL_POST)
    ctx = SimpleNamespace(config=make_config(), response=AIMessage(content="a"), state=None)
    with pytest.raises(HookRetry):
        runner.model_post(ctx)


def test_deny_outside_tool_pre_aborts() -> None:
    runner = _runner(ScriptBackend({"action": "deny"}), HookPoint.TURN_START)
    with pytest.raises(HookAbort):
        runner.turn_start(make_config(), [HumanMessage(content="hi")])


def test_tools_filter_skips_other_tools() -> None:
    backend = ScriptBackend()
    runner = _runner(backend, HookPoint.TOOL_PRE, matcher="read")
    runner.tool_pre(_request(name="echo"))
    assert backend.calls == []


@pytest.mark.parametrize("stdout, exit_code", [("not json", 0), ("", 0), ('{"action":"allow"}', 1)])
def test_failures_fail_open(caplog, stdout, exit_code) -> None:
    runner = _runner(ScriptBackend(stdout, exit_code=exit_code), HookPoint.TOOL_PRE)
    request = _request()
    with caplog.at_level(logging.WARNING):
        assert runner.tool_pre(request) is request
    assert "degraded" in caplog.text


def test_unregistered_runtime_fails_open(caplog) -> None:
    hook_set = build_hook_handlers(
        _settings({"handler_params": {"runtime_name": "missing", "runtime_pv": {}, "runtime_command": "x"}}),
        Resolver(None),
    )
    request = _request()
    with caplog.at_level(logging.WARNING):
        assert HookRunner(hook_set).tool_pre(request) is request
    assert "degraded" in caplog.text
