"""沙箱回环上的Streamable HTTP MCP，仅提供工具能力。"""

import json
import logging
import secrets
from collections import OrderedDict
from collections.abc import Callable
from contextlib import contextmanager
from typing import Any

import httpx
from aiohttp import web

from .tool_runtime import BuiltinRoute, DiscoveryTracker, ToolRuntime
from ..exceptions import PlatformError

BUILTIN_NAME = "aidev_runtime"
logger = logging.getLogger(__name__)
_SESSION = "Mcp-Session-Id"
_MAX_SESSIONS = 64
_VERSIONS = ("2025-11-25", "2025-06-18", "2025-03-26", "2024-11-05")


def _reject_duplicate_keys(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    obj: dict[str, Any] = {}
    for key, value in pairs:
        if key in obj:
            raise ValueError(f"duplicate JSON key: {key}")
        obj[key] = value
    return obj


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
    def __init__(
        self,
        route: BuiltinRoute,
        token_provider,
        *,
        is_active: Callable[[], bool] | None = None,
        discovery_tracker: DiscoveryTracker | None = None,
    ):
        self.route = route
        self.token_provider = token_provider
        self.is_active = is_active
        self.discovery_tracker = discovery_tracker
        self._sessions: OrderedDict[str, ToolRuntime] = OrderedDict()

    def _initialize(self, rid, version):
        # 一个回环地址可能服务多个 MCP 客户端，按协议会话隔离发现记录，不依赖 TCP 连接。
        session_id = secrets.token_urlsafe(24)
        self._sessions[session_id] = ToolRuntime(self.route, self.token_provider, tracker=self.discovery_tracker)
        if len(self._sessions) > _MAX_SESSIONS:
            self._sessions.popitem(last=False)
        response = _reply(
            rid,
            {
                "protocolVersion": version if version in _VERSIONS else _VERSIONS[0],
                "serverInfo": {"name": BUILTIN_NAME, "version": "1.0.0"},
                "capabilities": {"tools": {}},
            },
        )
        response.headers[_SESSION] = session_id
        return response

    async def handle(self, request, *, is_current=None):
        if request.query_string or "Origin" in request.headers or not request.host.startswith("127.0.0.1:"):
            raise web.HTTPForbidden()
        if request.method not in ("POST", "DELETE"):
            raise web.HTTPMethodNotAllowed(request.method, ("POST", "DELETE"))
        session_id = request.headers.get(_SESSION)
        if session_id is not None and session_id not in self._sessions:
            raise web.HTTPNotFound()
        if request.method == "DELETE":
            if not session_id:
                raise web.HTTPBadRequest()
            del self._sessions[session_id]
            return web.Response(status=204)
        if request.content_type != "application/json":
            raise web.HTTPUnsupportedMediaType()
        if request.headers.get("MCP-Protocol-Version", _VERSIONS[0]) not in _VERSIONS:
            raise web.HTTPBadRequest()
        try:
            raw = await request.read()
            if is_current is not None and not is_current():
                raise web.HTTPNotFound()
            obj = json.loads(raw, object_pairs_hook=_reject_duplicate_keys)
        except (UnicodeError, ValueError, RecursionError):
            return _reply(None, error=(-32700, "Parse error"))
        if not isinstance(obj, dict) or obj.get("jsonrpc") != "2.0" or not isinstance(obj.get("method"), str):
            return _reply(None, error=(-32600, "Invalid request"))
        method, params, rid = obj["method"], obj.get("params", {}), obj.get("id")
        if not isinstance(params, dict):
            return _reply(rid, error=(-32602, "Invalid params"))
        if method == "initialize" and type(rid) in (str, int):
            return self._initialize(rid, params.get("protocolVersion"))
        if not session_id:
            raise web.HTTPBadRequest()
        # 读取请求体期间可能收到 DELETE 或发生淘汰，旧会话不得自动重建。
        runtime = self._sessions.get(session_id)
        if runtime is None:
            raise web.HTTPNotFound()
        self._sessions.move_to_end(session_id)
        if "id" not in obj and method.startswith("notifications/"):
            return web.Response(status=202)
        if type(rid) not in (str, int):
            return _reply(None, error=(-32600, "Invalid request"))
        if method == "ping":
            return _reply(rid, {})
        try:
            if method == "tools/list":
                return _reply(rid, {"tools": await runtime.discover()})
            if method == "tools/call":
                if self.is_active is not None and not self.is_active():
                    return web.json_response(
                        {
                            "jsonrpc": "2.0",
                            "id": rid,
                            "error": {"code": -32001, "message": "No active turn for MCP request"},
                        },
                        status=403,
                    )
                name, arguments = params.get("name"), params.get("arguments", {})
                if not isinstance(name, str) or not isinstance(arguments, dict):
                    return _reply(rid, error=(-32602, "Invalid params"))
                return _reply(rid, _content(await runtime.call(name, arguments)))
        except (PlatformError, httpx.HTTPError, KeyError, TypeError, ValueError, RecursionError) as exc:
            # 不向引擎回传上游错误正文、请求地址或鉴权头。写操作失败不自动重试。
            if method == "tools/list":
                logger.warning(
                    "Builtin MCP tool discovery failed: error=%s status=%s api_code=%s generation=%s",
                    type(exc).__name__,
                    getattr(exc, "status_code", None),
                    getattr(exc, "api_code", None),
                    self.route.settings.generation or self.route.generation,
                )
                return _reply(rid, error=(-32603, "Tool discovery failed"))
            return _reply(rid, _content("工具不可用、参数无效或调用失败，请检查权限及执行状态。", True))
        return _reply(rid, error=(-32601, "Method not found"))
