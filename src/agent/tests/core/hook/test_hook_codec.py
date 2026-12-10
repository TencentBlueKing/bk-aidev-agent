# -*- coding: utf-8 -*-
"""工作区 hook 协议编解码测试：REQ-5 编码、stdout 契约与 rewrite 落地。"""

from __future__ import annotations

import json
from types import SimpleNamespace

import pytest
from langchain_core.messages import AIMessage, HumanMessage, SystemMessage, ToolMessage
from langgraph.prebuilt.tool_node import ToolCallRequest

from aidev_agent.core.hook.codec import (
    MAX_OUTPUT_BYTES,
    InvalidOutput,
    apply_rewrite,
    encode_request,
    parse_output,
)
from aidev_agent.core.hook.protocol import HookIdentity, HookPoint

IDENTITY = HookIdentity(agent_code="agent", session_code="session", turn_id="turn-1")


def _request(tool_call: dict | None = None) -> ToolCallRequest:
    tool_call = tool_call or {"name": "echo", "args": {"query": "origin"}, "id": "call-1"}
    return ToolCallRequest(
        tool_call=tool_call,
        tool=None,
        state={"runtime_paas_sbx_pv": []},
        runtime=SimpleNamespace(config={"configurable": {}}),
    )


def _stdout(**data) -> str:
    return json.dumps(data, ensure_ascii=False)


# ---------------------------------------------------------------------------
# 编码
# ---------------------------------------------------------------------------


def test_encode_turn_start_and_model_pre() -> None:
    messages = [HumanMessage(content="hi", id="m1"), AIMessage(content="", tool_calls=[
        {"name": "echo", "args": {"q": 1}, "id": "c1"}
    ])]
    for point in (HookPoint.TURN_START, HookPoint.MODEL_PRE):
        body = json.loads(encode_request(point, "audit", IDENTITY, messages))
        assert body["point"] == point.value
        assert body["hook"] == "audit"
        assert body["identity"] == {"agent_code": "agent", "session_code": "session", "turn_id": "turn-1"}
        assert body["payload"]["messages"][0] == {"role": "user", "content": "hi"}
        assert body["payload"]["messages"][1]["role"] == "assistant"
        assert body["payload"]["messages"][1]["tool_calls"] == [{"name": "echo", "args": {"q": 1}, "id": "c1"}]


def test_encode_model_post() -> None:
    message = AIMessage(content="done", id="m2")
    body = json.loads(encode_request(HookPoint.MODEL_POST, "audit", IDENTITY, message))
    assert body["payload"] == {"message": {"role": "assistant", "content": "done"}}


def test_encode_tool_pre_and_tool_post() -> None:
    body = json.loads(encode_request(HookPoint.TOOL_PRE, "audit", IDENTITY, _request()))
    assert body["payload"] == {"tool_call_id": "call-1", "name": "echo", "args": {"query": "origin"}}

    message = ToolMessage(content="ok", tool_call_id="call-1", name="echo", status="success")
    body = json.loads(encode_request(HookPoint.TOOL_POST, "audit", IDENTITY, message))
    assert body["payload"] == {"tool_call_id": "call-1", "name": "echo", "content": "ok", "status": "success"}


def test_encode_turn_end() -> None:
    body = json.loads(encode_request(HookPoint.TURN_END, "audit", IDENTITY, None))
    assert body["payload"] == {"finished": True}


def test_encode_non_json_args_degrades_to_string() -> None:
    request = _request({"name": "echo", "args": {"obj": object()}, "id": "call-1"})
    body = json.loads(encode_request(HookPoint.TOOL_PRE, "audit", IDENTITY, request))
    assert isinstance(body["payload"]["args"], str)


# ---------------------------------------------------------------------------
# stdout 解析
# ---------------------------------------------------------------------------


def test_parse_allow_and_deny() -> None:
    assert parse_output(HookPoint.TOOL_PRE, _stdout(action="allow")).action == "allow"
    parsed = parse_output(HookPoint.TOOL_PRE, _stdout(action="deny", reason="nope"))
    assert parsed.reason == "nope"


@pytest.mark.parametrize(
    "stdout",
    [
        "",
        "   ",
        "not json",
        "[]",
        _stdout(action="unknown"),
        _stdout(action="result"),
        _stdout(action="retry"),
        json.dumps({"action": "allow"}) + "\n" + json.dumps({"action": "allow"}),
    ],
)
def test_parse_invalid_output(stdout: str) -> None:
    with pytest.raises(InvalidOutput):
        parse_output(HookPoint.MODEL_PRE, stdout)


def test_parse_rejects_oversized_output() -> None:
    padded = _stdout(action="allow", payload={"x": "a" * MAX_OUTPUT_BYTES})
    with pytest.raises(InvalidOutput):
        parse_output(HookPoint.TURN_END, padded)


def test_result_only_allowed_at_tool_pre() -> None:
    assert parse_output(HookPoint.TOOL_PRE, _stdout(action="result", payload={"content": "x"})).action == "result"
    with pytest.raises(InvalidOutput):
        parse_output(HookPoint.TOOL_POST, _stdout(action="result"))


def test_retry_only_allowed_at_model_post() -> None:
    assert parse_output(HookPoint.MODEL_POST, _stdout(action="retry", reason="again")).action == "retry"
    with pytest.raises(InvalidOutput):
        parse_output(HookPoint.MODEL_PRE, _stdout(action="retry"))


# ---------------------------------------------------------------------------
# rewrite 落地
# ---------------------------------------------------------------------------


def test_rewrite_tool_pre_args() -> None:
    request = _request()
    rewritten = apply_rewrite(HookPoint.TOOL_PRE, request, {"args": {"query": "changed"}})
    assert rewritten is not request
    assert rewritten.tool_call["args"] == {"query": "changed"}
    assert rewritten.tool_call["name"] == "echo"


def test_rewrite_tool_pre_rejects_non_object_args() -> None:
    assert apply_rewrite(HookPoint.TOOL_PRE, _request(), {"args": ["x"]}) is None


def test_rewrite_tool_pre_ignores_name_change() -> None:
    rewritten = apply_rewrite(HookPoint.TOOL_PRE, _request(), {"args": {"query": "x"}, "name": "other"})
    assert rewritten.tool_call["name"] == "echo"


def test_rewrite_tool_post_content_and_status() -> None:
    message = ToolMessage(content="old", tool_call_id="call-1", name="echo", status="success")
    rewritten = apply_rewrite(HookPoint.TOOL_POST, message, {"content": "new", "status": "error"})
    assert (rewritten.content, rewritten.status) == ("new", "error")


def test_rewrite_tool_post_keeps_status_when_invalid() -> None:
    message = ToolMessage(content="old", tool_call_id="call-1", name="echo", status="success")
    rewritten = apply_rewrite(HookPoint.TOOL_POST, message, {"content": "new", "status": "weird"})
    assert rewritten.status == "success"
    assert apply_rewrite(HookPoint.TOOL_POST, message, {"status": "error"}) is None


def test_rewrite_model_post() -> None:
    current = AIMessage(content="old", id="m1")
    rewritten = apply_rewrite(HookPoint.MODEL_POST, current, {"message": {"role": "assistant", "content": "new"}})
    assert isinstance(rewritten, AIMessage)
    assert rewritten.content == "new"
    assert rewritten.id == "m1"


def test_rewrite_message_list_preserves_ids_and_roles() -> None:
    current = [HumanMessage(content="old", id="m1"), SystemMessage(content="sys", id="m2")]
    rewritten = apply_rewrite(
        HookPoint.MODEL_PRE,
        current,
        {"messages": [{"role": "user", "content": "new"}, {"role": "system", "content": "new-sys"}]},
    )
    assert [message.content for message in rewritten] == ["new", "new-sys"]
    assert [message.id for message in rewritten] == ["m1", "m2"]


def test_rewrite_message_list_invalid_payload_returns_none() -> None:
    assert apply_rewrite(HookPoint.MODEL_PRE, [HumanMessage(content="x")], {"messages": "bad"}) is None
    assert (
        apply_rewrite(HookPoint.MODEL_PRE, [HumanMessage(content="x")], {"messages": [{"content": "no role"}]})
        is None
    )


def test_rewrite_turn_end_is_ignored() -> None:
    assert apply_rewrite(HookPoint.TURN_END, None, {"anything": True}) is None


def test_rewrite_tool_message_requires_tool_call_id() -> None:
    payload = {"messages": [{"role": "tool", "content": "x"}]}
    assert apply_rewrite(HookPoint.TURN_START, [], payload) is None
