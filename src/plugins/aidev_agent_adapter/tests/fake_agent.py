"""真实 stdio JSON-RPC 测试对端；不依赖已安装的协作智能体。"""

import json
import os
import sys
import time
from pathlib import Path

# Runtime 过滤 PYTHONPATH 后，独立测试进程仍应使用本次检出的观察插件。
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from aidev_agent_adapter.runtimes.hermes.otel_plugin import register


def send(message):
    print(json.dumps({"jsonrpc": "2.0", **message}), flush=True)


def update(session, data):
    send({"method": "session/update", "params": {"sessionId": session, "update": data}})


class Hooks(dict):
    def register_hook(self, name, callback):
        self[name] = callback


def report_model_attempts(session):
    hooks = Hooks()
    register(hooks)
    assert set(hooks) == {"pre_api_request"}
    for started in (time.time() - 100, time.time(), time.time()):
        hooks["pre_api_request"](task_id=session, started_at=started, request={"messages": ["test-only input"]})


sessions = 0
for line in sys.stdin:
    request = json.loads(line)
    method = request.get("method")
    request_id = request.get("id")
    if method == "initialize":
        assert not request["params"].get("clientCapabilities", {}).get("terminal")
        assert "AIDEV_ACCESS_TOKEN" not in os.environ
        send({"id": request_id, "result": {"protocolVersion": 1, "agentCapabilities": {}}})
    elif method == "session/new":
        sessions += 1
        send({"id": request_id, "result": {"sessionId": f"session-{sessions}"}})
    elif method == "session/prompt":
        params = request["params"]
        session = params["sessionId"]
        text = params["prompt"][0]["text"]
        if text == "wait-for-cancel":
            update(session, {"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": "started"}})
            cancellation = json.loads(next(sys.stdin))
            assert cancellation["method"] == "session/cancel"
            assert cancellation["params"]["sessionId"] == session
            send({"id": request_id, "result": {"stopReason": "cancelled"}})
            continue
        if text == "crash":
            sys.exit(7)
        if text == "timeout":
            time.sleep(10)
        if text == "slow":
            time.sleep(0.15)
        if text == "permission":
            send(
                {
                    "id": "permission",
                    "method": "session/request_permission",
                    "params": {
                        "sessionId": session,
                        "toolCall": {"toolCallId": "delete", "title": "delete"},
                        "options": [{"optionId": "allow", "name": "Allow", "kind": "allow_once"}],
                    },
                }
            )
            response = json.loads(sys.stdin.readline())
            assert response["result"]["outcome"]["outcome"] == "cancelled"
        for delta in ["hello", "hello"]:
            update(session, {"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": delta}})
        if text == "hermes-model":
            time.sleep(0.01)
            report_model_attempts(session)
        if text == "mapping":
            time.sleep(10)
        update(
            session,
            {
                "sessionUpdate": "tool_call",
                "toolCallId": "tool",
                "title": "search",
                "kind": "execute",
                "status": "in_progress",
                "rawInput": {"q": "partial"},
            },
        )
        if text != "hermes-tool-interrupted":
            packet = {
                "sessionUpdate": "tool_call_update",
                "toolCallId": "tool",
                "status": "failed" if text == "hermes-tool-failure" else "completed",
                "rawInput": {"q": "final"},
                "rawOutput": "found",
            }
            update(session, packet)
            if text == "hermes-tool-failure":
                update(session, packet)  # Duplicate terminal notifications must not make another span.
        send({"id": request_id, "result": {"stopReason": "cancelled" if text == "cancelled" else "end_turn"}})
