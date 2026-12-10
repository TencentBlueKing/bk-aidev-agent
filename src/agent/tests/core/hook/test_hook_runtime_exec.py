# -*- coding: utf-8 -*-
"""hook 执行测试：命令拼装、运行时解析、state 透传与失败分类。"""

from __future__ import annotations

import subprocess
from types import SimpleNamespace

import pytest
from langchain_core.messages import HumanMessage

from aidev_agent.core.hook.protocol import HookContext, HookPoint
from aidev_agent.core.hook.runtime_handler import HookRuntimeError, build_hook_handlers
from aidev_agent.pydantic_models import HookSettings

COMMAND = "python3 $STORAGE_PATH/agent/hooks/echo.py"


class LocalBashBackend:
    """在本机 bash 中执行命令，模拟运行时 shell 对 $STORAGE_PATH 的展开。"""

    def __init__(self, storage_path: str) -> None:
        self.storage_path = storage_path
        self.calls: list[dict] = []

    def execute(self, command, *, timeout, max_output_size, state):
        self.calls.append({"command": command, "timeout": timeout, "state": state})
        proc = subprocess.run(
            ["bash", "-c", command],
            capture_output=True,
            text=True,
            timeout=timeout,
            env={"STORAGE_PATH": self.storage_path, "PATH": "/usr/bin:/bin"},
        )
        return SimpleNamespace(exit_code=proc.returncode, stdout=proc.stdout)


class FakeResolver:
    def __init__(self, backends: dict) -> None:
        self._backends = backends

    def has_runtime(self, name: str) -> bool:
        return name in self._backends

    def resolve_backend(self, name: str):
        return self._backends[name]


def _write_script(root, body: str) -> None:
    hooks = root / "agent" / "hooks"
    hooks.mkdir(parents=True)
    (hooks / "echo.py").write_text(body)


def _handler(resolver, runtime: str = "kit", timeout: int = 5):
    settings = HookSettings(
        hooks=[
            {
                "name": "echo",
                "event_point": "turn_start",
                "handler_params": {
                    "runtime_name": runtime,
                    "runtime_pv": {"volume_id": "vol-1"},
                    "runtime_command": COMMAND,
                    "timeout_seconds": timeout,
                },
            }
        ]
    )
    [handler] = build_hook_handlers(settings, resolver).handlers(HookPoint.TURN_START)
    return handler


def _context(state: dict | None = None) -> HookContext:
    return HookContext(point=HookPoint.TURN_START, payload=[HumanMessage(content="hi")], state=state or {})


def test_runs_command_in_runtime_and_passes_state(tmp_path) -> None:
    _write_script(tmp_path, 'import json, sys\njson.load(sys.stdin)\nprint(json.dumps({"action": "allow"}))\n')
    backend = LocalBashBackend(str(tmp_path))
    state = {"runtime_paas_sbx_pv": []}

    assert _handler(FakeResolver({"kit": backend}))(_context(state)) is None

    call = backend.calls[0]
    assert call["state"] is state
    assert call["timeout"] == 5
    assert call["command"].endswith(COMMAND)
    assert "base64 -d" in call["command"] and "hi" not in call["command"]


def test_unregistered_runtime_raises() -> None:
    with pytest.raises(HookRuntimeError, match="not registered"):
        _handler(FakeResolver({}))(_context())


def test_missing_script_raises(tmp_path) -> None:
    with pytest.raises(HookRuntimeError, match="code 1|code 2"):
        _handler(FakeResolver({"kit": LocalBashBackend(str(tmp_path))}))(_context())


def test_non_zero_exit_raises(tmp_path) -> None:
    _write_script(tmp_path, "raise SystemExit(3)")
    with pytest.raises(HookRuntimeError, match="code 3"):
        _handler(FakeResolver({"kit": LocalBashBackend(str(tmp_path))}))(_context())


def test_oversized_input_raises_without_executing(tmp_path) -> None:
    backend = LocalBashBackend(str(tmp_path))
    with pytest.raises(HookRuntimeError, match="too large"):
        _handler(FakeResolver({"kit": backend}))(
            HookContext(point=HookPoint.TURN_START, payload=[HumanMessage(content="x" * (300 * 1024))])
        )
    assert backend.calls == []
