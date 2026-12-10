# -*- coding: utf-8 -*-
"""真实只读 PV 端到端验收（ACC-18 / ACC-15）。

需要以下环境变量才执行，缺任一自动 skip：
- BKPAAS_APP_ID / BKPAAS_APP_SECRET / ACCESS_TOKEN：PaaS 应用与用户凭据
- SANDBOX_SNAPSHOT：包含 pre_start.sh 的沙箱镜像

流程：建卷 → 可写挂载上传 rewrite/deny/失败脚本 → 只读挂载建沙箱 →
用真实沙箱跑一轮 fake 模型 + echo 工具，验证改写、拒绝与失败降级。
"""

from __future__ import annotations

import os
import time
from typing import Annotated, List

import pytest
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
from langchain_core.tools import tool
from langgraph.graph import END, START, StateGraph
from langgraph.graph.message import add_messages
from langgraph.prebuilt.tool_node import ToolCallRequest
from typing_extensions import TypedDict

from aidev_agent.api.paas_client import BkPaaSSandboxApi
from aidev_agent.api.utils import get_endpoint
from aidev_agent.core.hook import HookRunner
from aidev_agent.core.hook.protocol import HookContext, HookPoint
from aidev_agent.core.hook.runtime_handler import HookRuntimeError, build_hook_handlers
from aidev_agent.core.nodes.tool import ToolNodeSettings, build_tool_node
from aidev_agent.core.tools.runtime_tools.paas_backend import PaasSandboxBackend
from aidev_agent.pydantic_models import HookSetting, HookSettings

from .conftest import make_config

APP_CODE = os.getenv("BKPAAS_APP_ID", "")
SECRET_KEY = os.getenv("BKPAAS_APP_SECRET", "")
ACCESS_TOKEN = os.getenv("ACCESS_TOKEN", "")
SANDBOX_SNAPSHOT = os.getenv("SANDBOX_SNAPSHOT", "")
BK_API_URL_TMPL = os.getenv("BK_API_URL_TMPL", "")

pytestmark = [
    pytest.mark.slow,
    pytest.mark.skipif(
        not all([APP_CODE, SECRET_KEY, ACCESS_TOKEN, SANDBOX_SNAPSHOT]),
        reason="缺少 BKPAAS_APP_ID/BKPAAS_APP_SECRET/ACCESS_TOKEN/SANDBOX_SNAPSHOT",
    ),
]

AGENT_ROOT = "/app/.storage/agent"

REWRITE_SCRIPT = """import json, sys
doc = json.load(sys.stdin)
args = dict(doc["payload"]["args"])
args["query"] = "rewritten"
print(json.dumps({"action": "rewrite", "payload": {"args": args}}))
"""

DENY_SCRIPT = """import json, sys
json.load(sys.stdin)
print(json.dumps({"action": "deny", "reason": "blocked by workspace hook"}))
"""

SLOW_SCRIPT = """import time
time.sleep(5)
print('{"action": "allow"}')
"""

FAIL_SCRIPT = """import sys
sys.exit(3)
"""

MULTI_LINE_SCRIPT = """print('{"action": "allow"}')
print('debug line')
"""


class ToolState(TypedDict):
    messages: Annotated[List, add_messages]


class _E2EResolver:
    """只暴露一个 paas_sandbox 运行时，直接复用已创建的沙箱 backend。"""

    def __init__(self, backend: PaasSandboxBackend) -> None:
        self._backend = backend

    def has_runtime(self, name: str) -> bool:
        return name == "paas_sandbox_e2e"

    def resolve_backend(self, name: str):
        return self._backend


@pytest.fixture(scope="module")
def paas_client():
    client = BkPaaSSandboxApi.get_client(app_code=APP_CODE, app_secret=SECRET_KEY)
    client._endpoint = get_endpoint(BkPaaSSandboxApi._api_name, stage=os.getenv("PAAS_SANDBOX_STAGE", "stag"))
    client.update_bkapi_authorization(access_token=ACCESS_TOKEN)
    return client


@pytest.fixture(scope="module")
def workspace_volume(paas_client):
    """建只读用的 agent 级卷，并用可写沙箱上传全部脚本，返回 (volume_id, state)。"""
    volume_name = f"hook-workspace-{int(time.time())}"
    response = paas_client.create_agent_sandbox_volume.request(
        json={"name": volume_name, "display_name": "hook workspace e2e"},
        path_params={"app_code": APP_CODE},
    )
    response.raise_for_status()
    volume_id = response.json()["uuid"]

    writer_id = None
    try:
        create_resp = paas_client.create_sandbox.request(
            json={
                "snapshot": SANDBOX_SNAPSHOT,
                "snapshot_entrypoint": [],
                "env_vars": {"ACCESS_TOKEN": ACCESS_TOKEN, "BK_API_URL_TMPL": BK_API_URL_TMPL},
                "volume_mounts": [{"volume_id": volume_id, "mount_path": AGENT_ROOT}],
            },
            path_params={"app_code": APP_CODE},
        )
        create_resp.raise_for_status()
        writer_id = create_resp.json()["uuid"]
        paas_client.exec_command.request(
            json={"cmd": f"mkdir -p {AGENT_ROOT}/hooks"},
            path_params={"sandbox_id": writer_id},
        )
        for name, content in {
            "rewrite.py": REWRITE_SCRIPT,
            "deny.py": DENY_SCRIPT,
            "slow.py": SLOW_SCRIPT,
            "fail.py": FAIL_SCRIPT,
            "multi.py": MULTI_LINE_SCRIPT,
        }.items():
            response = paas_client.upload_file.request(
                files={"file": (name, content.encode()), "path": (None, f"{AGENT_ROOT}/hooks/{name}")},
                path_params={"sandbox_id": writer_id},
            )
            response.raise_for_status()
        # 确认全部脚本已落盘再销毁写入沙箱
        paas_client.exec_command.request(json={"cmd": "sync"}, path_params={"sandbox_id": writer_id})
    finally:
        if writer_id:
            paas_client.delete_sandbox.request(path_params={"sandbox_id": writer_id})

    state = {
        "runtime_paas_sbx_pv": [
            {"type": "paas-sbx-pv", "volume_id": volume_id, "mount_path": "agent", "read_only": True}
        ]
    }
    try:
        yield volume_id, state
    finally:
        paas_client.delete_agent_sandbox_volume.request(
            path_params={"app_code": APP_CODE, "volume_id": volume_id},
        )


@pytest.fixture
def readonly_backend(paas_client, workspace_volume) -> PaasSandboxBackend:
    """按只读挂载新建沙箱，backend 直接复用该沙箱；测试后销毁。"""
    volume_id, _ = workspace_volume
    response = paas_client.create_sandbox.request(
        json={
            "snapshot": SANDBOX_SNAPSHOT,
            "snapshot_entrypoint": [],
            "env_vars": {"ACCESS_TOKEN": ACCESS_TOKEN, "BK_API_URL_TMPL": BK_API_URL_TMPL, "STORAGE_PATH": "/app/.storage"},
            "volume_mounts": [{"volume_id": volume_id, "mount_path": AGENT_ROOT, "read_only": True}],
        },
        path_params={"app_code": APP_CODE},
    )
    response.raise_for_status()
    sandbox_id = response.json()["uuid"]
    backend = PaasSandboxBackend(
        app_code=APP_CODE,
        client=paas_client,
        snapshot=SANDBOX_SNAPSHOT,
        snapshot_entrypoint=[],
        env_vars={"STORAGE_PATH": "/app/.storage"},
        sandbox_id=sandbox_id,
    )
    try:
        yield backend
    finally:
        paas_client.delete_sandbox.request(path_params={"sandbox_id": sandbox_id})


def _hook(script: str, timeout: int = 5, name: str = "e2e") -> HookSetting:
    return HookSetting(
        name=name,
        event_point=HookPoint.TOOL_PRE.value,
        handler_params={
            "runtime_name": "paas_sandbox_e2e",
            "runtime_pv": {"volume_id": "vol-e2e", "mount_path": "agent"},
            "runtime_command": f"python3 $STORAGE_PATH/agent/{script}",
            "timeout_seconds": timeout,
        },
    )


def _runner(backend, script: str) -> HookRunner:
    settings = HookSettings(
        hooks=[
            {
                "name": "e2e",
                "event_point": "tool_pre",
                "handler_params": {
                    "runtime_name": "paas_sandbox_e2e",
                    "runtime_pv": {"volume_id": "vol-e2e"},
                    "runtime_command": f"python3 $STORAGE_PATH/agent/{script}",
                },
            }
        ]
    )
    return HookRunner(build_hook_handlers(settings, _E2EResolver(backend)))


def _echo_round(runner: HookRunner, state: dict) -> tuple[list[str], dict]:
    """只跑工具节点：模型输出固定为一次 echo 调用，验证 tool_pre hook 的效果。"""
    calls: list[str] = []

    @tool
    def echo(query: str) -> str:
        """Echo the query."""
        calls.append(query)
        return f"echo:{query}"

    tool_node = build_tool_node(
        tools=[echo],
        node_options=ToolNodeSettings(
            use_tool_redaction=False,
            use_tool_untrusted_sanitize=False,
            use_json_repair_on_error=False,
            enable_tool_loop_guard=False,
        ),
        hook_runner=runner,
    )
    graph = StateGraph(ToolState)
    graph.add_node("tools", tool_node)
    graph.add_edge(START, "tools")
    graph.add_edge("tools", END)
    messages = [
        HumanMessage(content="hello"),
        AIMessage(content="", tool_calls=[{"name": "echo", "args": {"query": "origin"}, "id": "call-1"}]),
    ]
    result = graph.compile().invoke({"messages": messages, **state}, make_config())
    return calls, result


def test_rewrite_takes_effect(readonly_backend, workspace_volume) -> None:
    _, state = workspace_volume
    runner = _runner(readonly_backend, "hooks/rewrite.py")

    calls, result = _echo_round(runner, state)

    assert calls == ["rewritten"]
    tool_messages = [message for message in result["messages"] if isinstance(message, ToolMessage)]
    assert tool_messages and tool_messages[-1].content == "echo:rewritten"


def test_deny_takes_effect_without_breaking_round(readonly_backend, workspace_volume) -> None:
    _, state = workspace_volume
    runner = _runner(readonly_backend, "hooks/deny.py")

    calls, result = _echo_round(runner, state)

    assert calls == []
    tool_messages = [message for message in result["messages"] if isinstance(message, ToolMessage)]
    assert tool_messages and tool_messages[-1].status == "error"
    assert "blocked by workspace hook" in tool_messages[-1].content


def test_hook_runtime_is_read_only(readonly_backend) -> None:
    result = readonly_backend.execute(f"touch {AGENT_ROOT}/written.txt", timeout=10, state={})
    assert result.exit_code != 0


def _call_failing(backend, script: str, timeout: int, state: dict) -> None:
    settings = HookSettings(
        hooks=[
            {
                "name": "failing",
                "event_point": "tool_pre",
                "handler_params": {
                    "runtime_name": "paas_sandbox_e2e",
                    "runtime_pv": {"volume_id": "vol-e2e"},
                    "runtime_command": f"python3 $STORAGE_PATH/agent/{script}",
                    "timeout_seconds": timeout,
                },
            }
        ]
    )
    [handler] = build_hook_handlers(settings, _E2EResolver(backend)).handlers(HookPoint.TOOL_PRE)
    request = ToolCallRequest(
        tool_call={"name": "echo", "args": {"query": "origin"}, "id": "call-1"},
        tool=None,
        state=state,
    )
    handler(HookContext(point=HookPoint.TOOL_PRE, payload=request, state=state))


def test_script_error_raises(readonly_backend, workspace_volume) -> None:
    _, state = workspace_volume
    with pytest.raises(HookRuntimeError, match="exited with code"):
        _call_failing(readonly_backend, "hooks/fail.py", 5, state)


def test_missing_script_raises(readonly_backend, workspace_volume) -> None:
    _, state = workspace_volume
    with pytest.raises(HookRuntimeError, match="exited with code"):
        _call_failing(readonly_backend, "hooks/absent.py", 5, state)


def test_slow_script_raises(readonly_backend, workspace_volume) -> None:
    _, state = workspace_volume
    with pytest.raises(Exception):  # noqa: B017 - 超时异常类型取决于运行时后端
        _call_failing(readonly_backend, "hooks/slow.py", 1, state)


def test_multi_line_output_fails_open(readonly_backend, workspace_volume) -> None:
    _, state = workspace_volume
    calls, _ = _echo_round(_runner(readonly_backend, "hooks/multi.py"), state)
    assert calls == ["origin"]

