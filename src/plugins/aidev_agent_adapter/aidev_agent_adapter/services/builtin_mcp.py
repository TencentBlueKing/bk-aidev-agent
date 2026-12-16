"""沙箱回环上的无状态 Streamable HTTP MCP，仅提供工具能力。"""

import json
from contextlib import contextmanager

import httpx
from aiohttp import web

from .tool_runtime import BuiltinRoute, ToolRuntime
from ..exceptions import PlatformError

BUILTIN_NAME = "aidev_runtime"
_VERSIONS = ("2025-11-25", "2025-06-18", "2025-03-26", "2024-11-05")


@contextmanager
def knowledge_prompt(snapshot, journal, run_id: str, prompt: str):
    route = (getattr(snapshot, "mcp_routes", None) or {}).get(BUILTIN_NAME)
    if not isinstance(route, BuiltinRoute) or not route.references:
        yield prompt
        return

    # 引擎共享的回环 HTTP 连接不会继承 ACP 的 ContextVar。只传一次性关联码，不暴露会话 ID。
    with route.references.bind(lambda event: journal.append(run_id, event)) as key:
        yield (
            "[仅当回答依赖企业内部资料时，优先查阅已绑定的知识库。"
            "闲聊、纯计算、翻译、改写等无需内部资料的请求请直接回答，不要检索。"
            f'仅在决定检索后，按参数要求传入本轮关联码  reference_key="{key}"。'
            "不要向用户展示关联码。使用检索内容时，在对应事实后按引用编号标注 [n]。]\n\n" + prompt
        )


def _reply(request_id, result=None, *, error=None):
    payload = {"jsonrpc": "2.0", "id": request_id}
    if error:
        payload["error"] = {"code": error[0], "message": error[1]}
    else:
        payload["result"] = result
    return web.json_response(payload)


def _content(value, failed=False):
    text = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False, allow_nan=False)
    if len(text) > 65536:
        text = text[:65536] + "\n[结果已截断]"
    return {"content": [{"type": "text", "text": text}], "isError": failed}


class BuiltinMCP:
    def __init__(self, route: BuiltinRoute, token_provider):
        self.runtime = ToolRuntime(route, token_provider)

    async def handle(self, request):
        if request.method != "POST":
            raise web.HTTPMethodNotAllowed(request.method, ("POST",))
        if request.query_string or "Origin" in request.headers or not request.host.startswith("127.0.0.1:"):
            raise web.HTTPForbidden()
        if request.content_type != "application/json":
            raise web.HTTPUnsupportedMediaType()
        if request.headers.get("MCP-Protocol-Version", _VERSIONS[0]) not in _VERSIONS:
            raise web.HTTPBadRequest()
        try:
            obj = await request.json()
        except (UnicodeError, ValueError, RecursionError):
            return _reply(None, error=(-32700, "Parse error"))
        if not isinstance(obj, dict) or obj.get("jsonrpc") != "2.0" or not isinstance(obj.get("method"), str):
            return _reply(None, error=(-32600, "Invalid request"))
        method, params, rid = obj["method"], obj.get("params", {}), obj.get("id")
        if "id" not in obj and method.startswith("notifications/"):
            return web.Response(status=202)
        if type(rid) not in (str, int):
            return _reply(None, error=(-32600, "Invalid request"))
        if not isinstance(params, dict):
            return _reply(rid, error=(-32602, "Invalid params"))
        if method == "initialize":
            version = params.get("protocolVersion")
            return _reply(
                rid,
                {
                    "protocolVersion": version if version in _VERSIONS else _VERSIONS[0],
                    "serverInfo": {"name": BUILTIN_NAME, "version": "1.0.0"},
                    "capabilities": {"tools": {}},
                },
            )
        if method == "ping":
            return _reply(rid, {})
        try:
            if method == "tools/list":
                return _reply(rid, {"tools": await self.runtime.discover()})
            if method == "tools/call":
                name, arguments = params.get("name"), params.get("arguments", {})
                if not isinstance(name, str) or not isinstance(arguments, dict):
                    return _reply(rid, error=(-32602, "Invalid params"))
                return _reply(rid, _content(await self.runtime.call(name, arguments)))
        except (PlatformError, httpx.HTTPError, KeyError, TypeError, ValueError, RecursionError):
            # 不向引擎回传上游错误正文、请求地址或鉴权头。写操作失败不自动重试。
            if method == "tools/list":
                return _reply(rid, error=(-32603, "Tool discovery failed"))
            return _reply(rid, _content("工具不可用、参数无效或调用失败，请检查权限及执行状态。", True))
        return _reply(rid, error=(-32601, "Method not found"))
