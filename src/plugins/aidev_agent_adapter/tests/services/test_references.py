import asyncio
import json
import re
import time

import httpx
import pytest
from ag_ui.core import CustomEvent
from aidev_agent_adapter.exceptions import PlatformError
from aidev_agent_adapter.services.builtin_mcp import BUILTIN_NAME, knowledge_prompt
from aidev_agent_adapter.services.config_sync import ConfigSynchronizer
from aidev_agent_adapter.services.journal import Journal
from aidev_agent_adapter.services.platform import knowledge_options
from aidev_agent_adapter.services.proxies.mcp_proxy import runtime_mcp_config
from aidev_agent_adapter.services.references import References, ReferenceTurns
from aidev_agent_adapter.services.tool_runtime import ToolRuntime

PREVIEW = "https://portal/agent-develop/knowledgebase?doc=1"


def results(source):
    return {
        "matched": True,
        "passages": [f"文档标题：Guide\n来源链接：{source}\n\ntext"],
        "sources": [{"display_name": "Guide", "path": source, "preview_path": PREVIEW, "other": "private"}],
    }


def test_reference_contract():
    refs = References()
    result = results("https://example.com/source")
    result["sources"] *= 2
    result["passages"].extend(["来源链接：https://example.com/source\nsecond", "来源链接：https://other/no"])
    answer = refs.result(result, time.monotonic())
    assert len(answer["reference_documents"]) == 1
    doc = answer["reference_documents"][0]
    assert doc == {
        "citation_index": 1,
        "name": "[1] Guide",
        "url": PREVIEW,
        "originFile": "https://example.com/source",
        "metadata": {"display_name": "Guide", "path": "https://example.com/source", "preview_path": PREVIEW},
    }
    assert all(p.startswith("引用编号：[1]") for p in answer["passages"][:2])
    assert answer["passages"][2] == result["passages"][2]
    assert answer["sources"] == result["sources"]
    assert refs.result(results("https://different"), time.monotonic())["reference_documents"][0]["citation_index"] == 2
    assert refs.result(result, time.monotonic())["reference_documents"] == [doc]


def test_uploaded_file_uses_preview_and_invalid_links_are_not_clickable():
    item = results(PREVIEW)
    item["sources"] = [
        {"file_name": "File", "preview_path": PREVIEW.replace("/agent", "//agent")},
        {"path": "javascript:bad"},
        None,
    ]
    (doc,) = References().result(item, time.monotonic())["reference_documents"]
    assert doc["name"] == "[1] File" and doc["url"] == PREVIEW and doc["originFile"] == ""
    assert (
        References().result({"passages": [], "sources": item["sources"]}, time.monotonic())["reference_documents"] == []
    )


def test_cancelled_scope_never_emits_to_next_prompt():
    turns = ReferenceTurns()
    events = []
    with turns.bind(events.append) as key:
        old = turns.resolve(key)
    with turns.bind(events.append) as current:
        assert current != key
        with pytest.raises(PlatformError):
            turns.resolve(key)
        old.result(results("https://old"), time.monotonic())
        assert not events


async def test_concurrent_mcp_reference_events_and_replay(settings, platform, api_data, monkeypatch):
    api_data["agent"].update(
        runtime_mcp=True, config_generation=17, knowledgebases={"items": [{"code": "demo", "id": 7}]}
    )
    snapshot = await ConfigSynchronizer(settings, platform).sync()
    journal = Journal(settings.journal_path, settings.identity)

    async def request(self, token, action, **params):
        if action == "list":
            return {"tools": [], "knowledge": True}
        assert set(params["arguments"]) == {"query"}
        query = params["arguments"]["query"]
        if query == "error":
            raise PlatformError("failed")
        await asyncio.sleep(0)
        return {"result": results("https://example.com/" + query) if query else {}}

    monkeypatch.setattr(ToolRuntime, "_request", request)
    try:
        async with (
            runtime_mcp_config(snapshot.mcp_routes, "test") as urls,
            httpx.AsyncClient(trust_env=False) as client,
        ):

            async def rpc(method, **params):
                res = await client.post(
                    urls[BUILTIN_NAME], json={"id": 1, "jsonrpc": "2.0", "method": method, "params": params}
                )
                return res.json()["result"]

            init = await client.post(
                urls[BUILTIN_NAME], json={"id": 0, "jsonrpc": "2.0", "method": "initialize", "params": {}}
            )
            client.headers["Mcp-Session-Id"] = init.headers["Mcp-Session-Id"]
            schema = (await rpc("tools/list"))["tools"][0]["inputSchema"]
            assert set(schema["required"]) == {"query", "reference_key"}

            async def call(key, query):
                return await rpc(
                    "tools/call", name="knowledge_retrieval", arguments={"query": query, "reference_key": key}
                )

            async def turn(run):
                journal.claim(run, "thread-" + run, {})
                with knowledge_prompt(snapshot, journal, run, "question") as prompt:
                    key = re.search(r'reference_key="([a-f0-9]+)"', prompt)[1]
                    assert "优先查阅已绑定的知识库" in prompt
                    assert "直接回答，不要检索" in prompt
                    assert "knowledge_retrieval" not in prompt
                    assert not (await call(key, run))["isError"]
                    assert (await call(key, "error"))["isError"]
                assert (await call(key, run))["isError"]
                events = [CustomEvent.model_validate(v["event"]) for v in journal.replay(run, 1)]
                assert [v.name for v in events] == [
                    "knowledge_rag_start",
                    "knowledge_rag_result",
                    "knowledge_rag_end",
                    "knowledge_rag_start",
                    "knowledge_rag_end",
                ]
                result = events[1]
                assert result.value[0]["originFile"] == "https://example.com/" + run
                data = result.raw_event["data"]
                assert data["data"] == [
                    {"name": "Guide", "citation_index": 1, "originFile": PREVIEW, "url": "https://example.com/" + run}
                ]
                assert data["message_id"] and data["duration"] >= 0
                assert key not in json.dumps(journal.replay(run))

            await asyncio.gather(turn("first"), turn("second"))
    finally:
        journal.close()


async def test_tool_only_keeps_prompt(settings, platform, api_data):
    api_data["agent"].update(runtime_mcp=True, config_generation=20, knowledgebases={"items": []})
    snapshot = await ConfigSynchronizer(settings, platform).sync()
    with knowledge_prompt(snapshot, None, "id", "prompt") as text:
        assert text == "prompt"


async def test_agent_knowledge_query_direct(settings, platform, api_data, monkeypatch):
    api_data["agent"].update(
        runtime_mcp=True,
        config_generation=17,
        resources=[{"type": "knowledgebase", "id": 5}, {"type": "knowledgebase", "id": 6}],
        knowledgebases={
            "items": [
                {"id": 5, "name": "作业平台", "description": "作业执行\n定时任务", "status": "ready"},
                {"id": 6, "name": "禁用库", "description": "隐藏内容", "status": "denied"},
            ],
            "scalar_expression": "topic == 1",
            "document_fragment_count": 3,
            "recall_channels": ["dense"],
            "knowledge_template_id": 0,
            "space_id": "ignored",
            "rejection_message": "empty",
        },
    )
    snapshot = await ConfigSynchronizer(settings, platform).sync()
    route = snapshot.mcp_routes[BUILTIN_NAME]
    runtime = ToolRuntime(route, lambda: "rotated")
    calls = []

    async def send(self, request, **kwargs):
        assert request.url.path == "/openapi/aidev/resource/v1/knowledgebase/query/"
        assert "rotated" in request.headers["X-Bkapi-Authorization"]
        body = json.loads(request.content)
        assert body["knowledge_base_id"] == [5] and body["query"] == "topic"
        assert body["filter"] == {"scalar": [{"expression": "topic == 1"}]}
        assert body["recall_channels"] == ["dense"] and body["document_fragment_count"] == 3 and body["stream"] is False
        assert not set(body) & {
            "action",
            "arguments",
            "version",
            "call_id",
            "generation",
            "reference_key",
            "knowledge_summary",
            "name",
            "description",
            "space_id",
            "knowledge_template_id",
        }
        calls.append(body)
        fixture = results("https://example.com/help")
        data = (
            {
                "knowledge_content": fixture["passages"],
                "reference_documents": [{"metadata": item} for item in fixture["sources"]],
            }
            if len(calls) == 1
            else {}
        )
        return httpx.Response(200, json={"result": True, "data": data}, request=request)

    monkeypatch.setattr(httpx.AsyncClient, "send", send)
    (tool,) = await runtime.discover()
    assert tool["name"] == "knowledge_retrieval"
    assert "无需内部资料" in tool["description"]
    assert "作业平台：作业执行 定时任务" in tool["description"]
    assert "隐藏内容" not in tool["description"] and "禁用库" not in tool["description"]
    props = tool["inputSchema"]["properties"]
    assert "检索问题" in props["query"]["description"]
    assert "关联码" in props["reference_key"]["description"]
    events = []
    with route.references.bind(events.append) as key:
        args = {"query": "topic", "reference_key": key}
        with pytest.raises(ValueError):
            await runtime.call("knowledge_retrieval", {**args, "knowledge_base_id": [6]})
        result = await runtime.call("knowledge_retrieval", args)
        assert result["matched"] and result["reference_documents"][0]["citation_index"] == 1
        assert result["reference_documents"][0]["url"] == PREVIEW
        assert events[1].name == "knowledge_rag_result"
        miss = await runtime.call("knowledge_retrieval", args)
        assert not miss["matched"] and miss["rejection_message"] == "empty" and not miss["reference_documents"]
    assert len(calls) == 2


async def test_knowledge_scope_fallback_and_refresh(settings, platform, api_data):
    items = [{"id": 1, "name": "使用手册"}, {"id": 1, "name": "重复"}, {"id": 2, "name": "案例", "description": ""}]
    api_data["agent"].update(runtime_mcp=True, config_generation=2, knowledgebases={"items": items})
    sync = ConfigSynchronizer(settings, platform)
    first = (await sync.sync()).mcp_routes[BUILTIN_NAME]
    assert first.knowledge["knowledge_base_id"] == [1, 2]
    assert first.knowledge_summary.splitlines() == ['- "使用手册"', '- "案例"']
    items[0]["description"] = "更新" * 1000
    items.extend({"id": i, "name": "指南", "description": "操作流程" * 100} for i in range(3, 15))
    second = (await sync.sync()).mcp_routes[BUILTIN_NAME]
    assert "更新" in second.knowledge_summary and len(second.knowledge_summary) <= 1024
    assert second.knowledge["knowledge_base_id"] == list(range(1, 15))


def test_knowledge_scope_uses_ready_resources():
    items = [{"id": 7, "name": "空库", "knowledge_count": 0}, {"id": 8, "name": "就绪库"}]
    data = {"knowledgebases": {"items": items}, "resources": []}
    assert knowledge_options(data) == ({}, "")
    data["resources"].append({"type": "tool", "id": 7})
    assert knowledge_options(data) == ({}, "")
    data["resources"].append({"type": "knowledgebase", "id": 8})
    options, summary = knowledge_options(data)
    assert options["knowledge_base_id"] == [8]
    assert "就绪库" in summary and "空库" not in summary
    del data["resources"]
    assert knowledge_options(data)[0]["knowledge_base_id"] == [7, 8]


def test_preview_citation_matches_only_one_original():
    item = results("https://example.com/source")
    item["passages"].insert(0, f"来源链接：{PREVIEW}")
    answer = References().result(item, time.monotonic())
    assert all(text.startswith("引用编号：[1]") for text in answer["passages"])
    assert answer["reference_documents"][0]["citation_index"] == 1
    item["sources"].extend(results("https://example.com/other")["sources"])
    answer = References().result(item, time.monotonic())
    assert answer["passages"][0] == item["passages"][0]
