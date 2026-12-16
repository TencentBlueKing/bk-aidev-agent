"""Hermes 轻量镜像未包含可选的 mcp 依赖。此插件只连接 Adapter 内置 MCP。"""

import json
import os
import re
from functools import partial
from http.client import HTTPConnection
from uuid import uuid4

PLUGIN_NAME = "aidev-runtime"
TOOLSET = "aidev_tools"
ENDPOINT_ENV = "AIDEV_HERMES_BUILTIN_MCP"


def _rpc(endpoint, method, params):
    match = re.fullmatch(r"http://127\.0\.0\.1:(\d+)(/[a-zA-Z0-9_-]{32})", endpoint)
    if not match:
        raise ValueError("Invalid Adapter MCP endpoint")
    request = {"jsonrpc": "2.0", "method": method, "params": params}
    if method != "notifications/initialized":
        request["id"] = uuid4().hex
    client = HTTPConnection("127.0.0.1", int(match[1]), timeout=65 if method == "tools/call" else 10)
    try:
        client.request(
            "POST",
            match[2],
            body=json.dumps(request).encode(),
            headers={"Content-Type": "application/json", "Accept": "application/json, text/event-stream"},
        )
        response = client.getresponse()
        if "id" not in request and response.status == 202:
            return None
        if response.status != 200:
            raise RuntimeError("Adapter MCP request failed")
        reply = json.loads(response.read())
        if reply.get("id") != request["id"] or "result" not in reply:
            raise RuntimeError("Adapter MCP error")
        return reply["result"]
    finally:
        client.close()


def _call(endpoint, name, args, **kwargs):
    result = _rpc(endpoint, "tools/call", {"name": name, "arguments": args})
    if result.get("isError"):
        return json.dumps({"error": "Adapter MCP tool failed"})
    return "\n".join(item["text"] for item in result["content"] if item["type"] == "text")


def register(ctx):
    endpoint = os.environ.get(ENDPOINT_ENV)
    if not endpoint:
        return
    _rpc(
        endpoint,
        "initialize",
        {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "aidev-hermes", "version": "1"}},
    )
    _rpc(endpoint, "notifications/initialized", {})
    for tool in _rpc(endpoint, "tools/list", {})["tools"]:
        name = tool["name"]
        ctx.register_tool(
            name=name,
            toolset=TOOLSET,
            schema={"name": name, "description": tool["description"], "parameters": tool["inputSchema"]},
            description=tool["description"],
            handler=partial(_call, endpoint, name),
        )
