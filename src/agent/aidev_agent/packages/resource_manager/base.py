# -*- coding: utf-8 -*-
"""``BaseResourceManager``：资源管理器通用业务基类。

本基类收敛资源方法的业务装配和构造函数：
- 构造函数接收 app_code / app_secret / access_token / username 等通用参数；
- path_params / params / data 的组织；
- 后端响应 ``data`` 字段抽取；
- tool 结构转换。

Client 的创建、认证信息注入由 ``get_client()`` 负责，子类可覆写。
"""

from __future__ import annotations

import abc
import asyncio
import json
import time
from collections.abc import Awaitable, Callable
from copy import deepcopy
from functools import partial
from logging import getLogger
from typing import TYPE_CHECKING, Any, List, Optional

import httpx
from ag_ui.core import BaseEvent
from langchain_core.tools import StructuredTool
from langchain_mcp_adapters.client import MultiServerMCPClient
from langchain_mcp_adapters.interceptors import MCPToolCallRequest, MCPToolCallResult

from aidev_agent.api.constants import AUTHORIZATION_HEADER, MCP_ALLOWED_HEADERS_HEADER, TENANT_HEADER
from aidev_agent.api.paas_client import BkPaaSSandboxApi
from aidev_agent.api.utils import resolve_app_tenant_id
from aidev_agent.config import settings
from aidev_agent.enums import CredentialType
from aidev_agent.packages.langchain_core.tools import Tool, make_structured_tool
from aidev_agent.packages.langchain_core.tools.base import (
    MCPExceptionWrapper,
    McpToolFetchFailure,
    McpToolsResult,
    _extract_mcp_tools_error_detail,
)
from aidev_agent.pydantic_models import AgentConfig, SecuritySettings
from aidev_agent.utils.executor_identity import approver_authorization
from aidev_agent.utils.loop import run_coro_sync
from aidev_agent.utils.tracing import CLIENT_SPAN_KIND, recording_span, trace_headers

try:
    import bkoauth
except ImportError:
    bkoauth = None

if TYPE_CHECKING:
    from aidev_agent.api.bk_aidev import Client
    from aidev_agent.services.messages_handler.producer import ProducerRunner

_logger = getLogger(__name__)

OBSERVABILITY_REQUEST_TIMEOUT = 3
DISABLED_OBSERVABILITY_PAYLOAD: dict[str, str | bool] = {
    "enabled": False,
    "bkmonitor_url": "",
    "space_uid": "",
    "app_name": "",
    "trace_url_template": "",
}


def normalize_observability_environment(environment: str | None) -> str:
    """将插件运行环境归一为平台观测查询环境（stag -> stag，其余均回落 prod）。"""
    normalized = (environment or "").strip().lower()
    return "stag" if normalized == "stag" else "prod"


def normalize_observability_payload(raw: Any) -> dict[str, str | bool]:
    """校验并归一消息栏观测配置；任意字段不合法均 fail-closed 返回关闭态。"""
    if not isinstance(raw, dict) or raw.get("enabled") is not True:
        return dict(DISABLED_OBSERVABILITY_PAYLOAD)

    template = raw.get("trace_url_template")
    if (
        not isinstance(template, str)
        or not template.strip().startswith(("http://", "https://"))
        or "{trace_id}" not in template
    ):
        return dict(DISABLED_OBSERVABILITY_PAYLOAD)

    bkmonitor_url = raw.get("bkmonitor_url") if isinstance(raw.get("bkmonitor_url"), str) else ""
    space_uid = raw.get("space_uid") if isinstance(raw.get("space_uid"), str) else ""
    app_name = raw.get("app_name") if isinstance(raw.get("app_name"), str) else ""
    return {
        "enabled": True,
        "bkmonitor_url": bkmonitor_url.strip().rstrip("/"),
        "space_uid": space_uid.strip(),
        "app_name": app_name.strip(),
        "trace_url_template": template.strip(),
    }


def construct_tools_safely(
    construct_fn: Callable[..., StructuredTool],
    tool_codes: list[str],
    *,
    username: str | None = None,
    executor_info: dict | None = None,
    ssl_verify: bool = True,
    builtin_fields: dict | None = None,
    **kwargs,
) -> list[StructuredTool]:
    """按编码列表批量装配工具，单个工具解析失败仅跳过留痕，不阻断其余工具。"""
    call_kwargs: dict[str, Any] = {
        "username": username,
        "executor_info": executor_info,
        "ssl_verify": ssl_verify,
        **kwargs,
    }
    if builtin_fields is not None:
        call_kwargs["builtin_fields"] = builtin_fields
    tools: list[StructuredTool] = []
    for tool_code in tool_codes:
        try:
            tools.append(construct_fn(tool_code, **call_kwargs))
        except Exception as exc:  # noqa: BLE001 单工具解析失败隔离，详细异常进日志便于定位
            _logger.warning(
                "[construct_tools] construct_tool failed, skipped tool_code=%s, error=%s",
                tool_code,
                exc,
                exc_info=True,
            )
    return tools


def _inject_mcp_trace_headers(server_config: dict[str, dict[str, Any]]) -> None:
    """Inject active W3C context into MCP discovery and initialization calls."""

    current_headers = trace_headers()
    if not current_headers:
        return
    for connection in server_config.values():
        if not connection.get("url"):
            continue
        headers = connection.get("headers")
        if not isinstance(headers, dict):
            headers = {}
            connection["headers"] = headers
        headers.update(current_headers)


def _create_mcp_http_client(
    headers: dict[str, str] | None = None,
    timeout: httpx.Timeout | None = None,
    auth: httpx.Auth | None = None,
    *,
    ssl_verify: bool,
) -> httpx.AsyncClient:
    """创建 MCP HTTP 客户端，并保留 MCP 依赖的默认连接行为。"""
    kwargs: dict[str, Any] = {"follow_redirects": True, "verify": ssl_verify}
    kwargs["timeout"] = timeout or httpx.Timeout(30.0, read=300.0)
    if headers is not None:
        kwargs["headers"] = headers
    if auth is not None:
        kwargs["auth"] = auth
    return httpx.AsyncClient(**kwargs)


def _inject_mcp_http_client_factory(server_config: dict[str, dict[str, Any]], ssl_verify: bool) -> None:
    """为 HTTP MCP 注入使用指定证书校验策略的客户端工厂。"""
    for connection in server_config.values():
        if connection.get("transport") in {"sse", "streamable_http"}:
            connection["httpx_client_factory"] = partial(_create_mcp_http_client, ssl_verify=ssl_verify)


async def _mcp_trace_context_interceptor(
    request: MCPToolCallRequest,
    handler: Callable[[MCPToolCallRequest], Awaitable[MCPToolCallResult]],
) -> MCPToolCallResult:
    """Refresh W3C trace headers when an MCP tool creates its HTTP session."""

    current_headers = trace_headers()
    if not current_headers:
        return await handler(request)
    headers = {**(request.headers or {}), **current_headers}
    return await handler(request.override(headers=headers))


async def _mcp_approver_identity_interceptor(
    request: MCPToolCallRequest,
    handler: Callable[[MCPToolCallRequest], Awaitable[MCPToolCallResult]],
) -> MCPToolCallResult:
    """审批通过且配置审批人身份时，按次改写 MCP 调用凭证。"""

    approver_auth = approver_authorization("mcp", f"{request.server_name}/{request.name}")
    if approver_auth is None:
        return await handler(request)
    headers = {**(request.headers or {}), AUTHORIZATION_HEADER: approver_auth}
    return await handler(request.override(headers=headers))


def _mcp_tool_interceptors(server_config: dict[str, Any]) -> list:
    """审批人凭证仅替换已有的 APIGW 凭证头；request.headers 看不到连接级请求头，需按 server 配置挂载。"""
    if AUTHORIZATION_HEADER in (server_config.get("headers") or {}):
        return [_mcp_trace_context_interceptor, _mcp_approver_identity_interceptor]
    return [_mcp_trace_context_interceptor]


def _get_access_token_by_user(username: str) -> str | None:
    """通过 bkoauth 获取用户 access_token（延迟访问，依赖 Django AppConfig.ready 调用 _init_function）。"""
    fn = getattr(bkoauth, "get_access_token_by_user", None) if bkoauth else None
    if fn is None:
        return None
    try:
        token = fn(username)
        return getattr(token, "access_token", None) if token else None
    except Exception as e:
        _logger.warning(f"Failed to get access_token by username {username}: {e}")
        return None


class BaseResourceManager(abc.ABC):
    """资源管理器通用业务基类。

    子类需实现 ``get_client()`` 返回已完成认证注入的 ``Client``。

    :param app_code: 应用编码，用于创建 API Client。
    :param app_secret: 应用密钥，用于创建 API Client。
    :param access_token: 用户 access_token，注入到 X-Bkapi-Authorization。
    :param username: 用户名
    """

    def __init__(
        self,
        app_code: str = "",
        app_secret: str = "",
        access_token: str = "",
        username: str = "",
        tenant_id: str = "",
        **kwargs: Any,
    ) -> None:
        self.app_code = app_code or settings.APP_CODE
        self.app_secret = app_secret or settings.SECRET_KEY
        self.access_token = access_token
        self.username = username
        self.tenant_id = tenant_id or resolve_app_tenant_id()
        self._extra = kwargs

    def get_producer_runner(self) -> ProducerRunner | None:
        """可选 producer 策略；默认由 SDK 启动后台线程。"""
        return None

    def get_client(self, **kwargs: Any) -> Client:
        """获取已完成认证信息注入的 API Client。子类必须实现。"""
        raise NotImplementedError

    def _inject_tenant_header(self, client: Any) -> None:
        """为 bkapi client 注入 ``X-Bk-Tenant-Id``（网关对全租户应用强校验该头非空）。"""
        if self.tenant_id:
            client.update_headers({TENANT_HEADER: self.tenant_id})

    def get_agent_code(self, **kwargs: Any) -> str:
        """获取resource manager的agent code。子类可覆写按照其他场景获取agent code"""
        return self.app_code

    def publish_event(self, event: BaseEvent) -> None:
        """Optional integration boundary; standalone agents have no event backend."""

    def event_publishing_enabled(self) -> bool:
        return False

    def resolve_access_token(self, username: str = None) -> str:
        """获取 access_token，优先级：self.access_token > username 参数 > self.username > 空字符串。

        :param username: 用户名，用于 fallback 获取 access_token；未传入时使用 self.username
        :return: access_token 字符串
        """
        access_token = self.access_token or ""
        _username = username or self.username
        if not access_token and _username:
            access_token = _get_access_token_by_user(_username) or ""
            if not access_token:
                _logger.warning(
                    f"[credential] resolve_access_token: empty result, "
                    f"app_code={self.app_code}, username={_username}, rm_type={type(self).__name__}"
                )
        return access_token

    def get_paas_sbx_client(self, executor_info: dict, **kwargs) -> Any:
        """构造 PaaS 沙箱 apigw client 并挂载鉴权头。

        用户认证支持两种凭证（互不冲突，可共存）：
        - ``access_token``：服务端 bkoauth 换取，适用于后台调用。
        - ``bk_ticket_key`` + ``bk_ticket_value``：cookie 里的用户票据，适用于前端直调 View。
          key 名（``bk_ticket`` / ``bk_token``）由调用方按环境决定并传入。
        """
        app_code = executor_info.get("app_code", "")
        app_secret = executor_info.get("app_secret", "")
        bk_username = executor_info.get("executor", "")
        access_token = executor_info.get("access_token", "")
        bk_ticket_key = executor_info.get("bk_ticket_key", "")
        bk_ticket_value = executor_info.get("bk_ticket_value", "")
        tenant_id = executor_info.get("tenant_id", "")

        if app_code and app_secret:
            client = BkPaaSSandboxApi.get_client(app_code=app_code, app_secret=app_secret)
        else:
            client = BkPaaSSandboxApi.get_client_by_username(bk_username)

        auth_kwargs: dict = {
            "access_token": access_token or None,
            "bk_username": bk_username or "",
        }
        if bk_ticket_key and bk_ticket_value:
            auth_kwargs[bk_ticket_key] = bk_ticket_value
        client.update_bkapi_authorization(**auth_kwargs)
        if tenant_id:
            client.update_headers({TENANT_HEADER: tenant_id})
        return client

    # ---------- 资源方法 (7) ----------

    def retrieve_knowledgebase(self, id: int, **kwargs) -> dict:
        client = self.get_client()
        return client.api.appspace_retrieve_knowledgebase(path_params={"id": id}, **kwargs).get("data", {})

    def retrieve_knowledge(self, id: int, **kwargs) -> dict:
        client = self.get_client()
        return client.api.appspace_retrieve_knowledge(path_params={"id": id}, **kwargs).get("data", {})

    def get_chat_session_context(self, session_code: str, **kwargs) -> list[dict]:
        client = self.get_client()
        return client.api.get_chat_session_context(path_params={"session_code": session_code}, **kwargs).get("data", [])

    def get_chat_session_contents(self, session_code: str, **kwargs) -> list[dict]:
        """取回会话全部落库内容记录（与前端历史消息接口同源，property 不含 builtin_property）。

        封装 GET /openapi/aidev/resource/v1/chat/session_content/content/ 接口，
        使用 query 参数传 ``session_code``（该端点无路径占位符，必须用 ``params=``）。
        返回结构 = 后端 ``data`` 记录列表；失败时回退空列表。快照 messages 数据源以此为准。
        """
        client = self.get_client()
        return client.api.get_chat_session_contents(params={"session_code": session_code}, **kwargs).get("data", [])

    def is_resume_session(self, session_code: str, **kwargs) -> bool:
        """查询会话是否为续流（resume）会话。

        封装 GET /openapi/aidev/resource/v1/agent/session/{session_code}/is_resume/ 接口，
        返回平台 ``data`` 布尔值；失败时回退 ``False``。
        """
        client = self.get_client()
        return client.api.is_resume_session(path_params={"session_code": session_code}, **kwargs).get("data", False)

    def _memory_client(self, username: str) -> Client:
        """返回以指定用户身份完成鉴权注入的 API Client，用于个人记忆接口。

        `username` 为空时抛 `ValueError`；若当前管理器持有显式 `access_token`，它必须属于同一用户，
        防止把一个用户的凭证用于另一个用户的记忆。鉴权信息通过 `update_bkapi_authorization` 写入 client。
        """
        if not isinstance(username, str) or not username.strip():
            raise ValueError("Personal memory requires an authenticated username")
        if self.access_token and self.username != username:
            raise ValueError("A personal-memory access_token must be bound to the requested username")
        client = self.get_client()
        client.update_bkapi_authorization(
            bk_username=username, access_token=self.resolve_access_token(username) or None
        )
        return client

    @staticmethod
    def _memory_headers(headers: dict | None) -> dict:
        """清洗调用方传入的记忆请求头。

        出现 `X-Bkapi-Authorization`（大小写不敏感）时抛 `ValueError`，鉴权只能由资源管理器注入；
        同时移除 `X-BKAIDEV-USER`，避免调用方覆盖用户身份。
        """
        if any(key.lower() == AUTHORIZATION_HEADER.lower() for key in (headers or {})):
            raise ValueError("Personal-memory authorization must come from the resource manager")
        return {key: value for key, value in (headers or {}).items() if key.lower() != "x-bkaidev-user"}

    def memory_schemas(self, *, username: str, agent_code: str, **kwargs) -> dict:
        """以用户身份获取智能体的个人记忆策略与工具 schema，返回平台 ``data`` 字段。

        `agent_code` 为空时抛 `ValueError`；请求头经 `_memory_headers` 清洗，平台请求异常直接抛出。
        """
        headers = self._memory_headers(kwargs.pop("headers", None))
        if not isinstance(agent_code, str) or not agent_code.strip():
            raise ValueError("Personal memory requires an agent code")
        return self._memory_client(username).api.memory_schemas(
            params={"agent_code": agent_code},
            headers=headers,
            **kwargs,
        )["data"]

    def memory_tool(self, payload: dict, *, username: str, **kwargs) -> dict:
        """以用户身份调用平台记忆工具接口（写入/更新/检索），返回平台 ``data`` 字段；异常直接抛出。"""
        headers = self._memory_headers(kwargs.pop("headers", None))
        return self._memory_client(username).api.memory_tool(json=payload, headers=headers, **kwargs)["data"]

    def complete_memory_round(self, payload: dict, *, username: str, **kwargs) -> dict:
        """以用户身份提交一轮完整回答的会话快照与引用记忆 ID，返回平台 ``data`` 字段；异常直接抛出。"""
        headers = self._memory_headers(kwargs.pop("headers", None))
        return self._memory_client(username).api.complete_memory_round(json=payload, headers=headers, **kwargs)["data"]

    def create_tool_approval(self, payload: dict, *, username: str | None = None, **kwargs) -> dict:
        """创建工具调用审批单。

        封装 POST /openapi/aidev/resource/v1/agent/tool_approval/ 接口，
        将 ``payload`` 作为 json body 提交；当传入 ``username`` 时注入 ``X-BKAIDEV-USER`` 请求头。
        返回平台 ``data`` 字段；失败时回退空 dict。
        """
        headers = dict(kwargs.pop("headers", None) or {})
        if username:
            headers["X-BKAIDEV-USER"] = username
        if headers:
            kwargs["headers"] = headers
        client = self.get_client()
        return client.api.create_tool_approval(json=payload, **kwargs).get("data", {})

    def retrieve_chat_session(self, session_code: str, **kwargs) -> dict:
        client = self.get_client()
        return client.api.retrieve_chat_session(path_params={"session_code": session_code}, **kwargs).get("data", {})

    def get_or_create_session(
        self,
        session_code: str,
        session_name: str,
        *,
        protocol_version: str = "",
        is_temporary: bool = False,
        session_type: str = "",
        channel_type: str = "",
        **kwargs,
    ) -> dict:
        """调用平台 get_or_create 幂等接口，替代 retrieve+create 两步操作。

        优先调用 POST /api/bkaidev/resource/chat/v1/session/get_or_create/ 幂等接口。
        命中已有 session 时直接返回（不更新任何字段）；未命中则创建。
        并发唯一键冲突时自动 re-fetch，对调用方仍表现为幂等。

        当幂等接口不可用（如返回 405）时，回退到旧实现：
        先执行 retrieve_chat_session，若 retrieve 失败则执行 create_chat_session。
        这与旧版 get_or_create_by_thread_id 的行为完全一致。
        """
        client = self.get_client()
        payload: dict = {"session_code": session_code, "session_name": session_name}
        if protocol_version:
            payload["protocol_version"] = protocol_version
        if is_temporary is not None:
            payload["is_temporary"] = is_temporary
        if session_type:
            payload["session_type"] = session_type
        if channel_type:
            payload["channel_type"] = channel_type
        try:
            return client.api.get_or_create_chat_session(json=payload, **kwargs).get("data", {})
        except Exception as e:
            if hasattr(e, "response") and getattr(e.response, "status_code", None) == 405:
                _logger.warning("get_or_create 接口不可用(405)，回退到 retrieve+create: %s", e, exc_info=True)
                try:
                    return client.api.retrieve_chat_session(path_params={"session_code": session_code}, **kwargs).get(
                        "data", {}
                    )
                except Exception as retrieve_exc:
                    _logger.info(
                        "retrieve 失败，尝试 create: session_code=%s, error=%s",
                        session_code,
                        retrieve_exc,
                        exc_info=True,
                    )
                    try:
                        return client.api.create_chat_session(json=payload, **kwargs).get("data", {})
                    except Exception:
                        _logger.error("create_chat_session 也失败: session_code=%s", session_code, exc_info=True)
                        raise
            raise

    def update_session_status(self, session_code: str, status: str, **kwargs) -> dict:
        """更新会话状态到平台（如 running、finished、failed）。

        封装 PUT /api/bkaidev/resource/chat/v1/session/{session_code}/ 接口。
        对应 AG-UI writer 的 _update_session_status 逻辑，
        确保通过 resource_manager 创建的 session 也有正确的状态。

        Args:
            session_code: 会话 code
            status: 会话状态（"running", "finished", "failed", "cancelled" 等）
            **kwargs: 透传给 client.api.update_chat_session 的额外参数

        Returns:
            更新后的 session 数据字典
        """
        client = self.get_client()
        return client.api.update_chat_session(
            path_params={"session_code": session_code},
            json={"status": status},
            **kwargs,
        ).get("data", {})

    def save_session_content(self, session_code: str, role: str, content: str, **kwargs) -> dict:
        """保存单条会话内容到平台。

        封装 POST /api/bkaidev/resource/chat/v1/session_content/ 接口。
        供 LocalBackend 等通过 resource_manager 直接写回 session_content，
        不经过 BkAiBackend.save_session_content（BkAiBackend 是远端子 Agent 写入路径）。

        Args:
            session_code: 会话 code
            role: 消息角色（"user" 或 "assistant"）
            content: 消息内容
            **kwargs: 透传给 client.api.create_chat_session_content 的额外参数

        Returns:
            后端返回的 data 字段（dict），失败时返回空 dict
        """
        return (
            self.get_client()
            .api.create_chat_session_content(
                json={"session_code": session_code, "role": role, "content": content},
                **kwargs,
            )
            .get("data", {})
        )

    def update_chat_session_sandbox_pv_id(self, session_code: str, sandbox_pv_id: str, **kwargs) -> dict:
        client = self.get_client()
        return client.api.update_chat_session(
            path_params={"session_code": session_code},
            json={"session_property": {"sandbox_pv_id": sandbox_pv_id}},
            **kwargs,
        ).get("data", {})

    def update_chat_session_caller_context(self, session_code: str, caller_context: dict, **kwargs) -> dict:
        """更新会话 ``session_property.caller_context`` 并返回后端 ``data`` 字段。"""
        client = self.get_client()
        return client.api.update_chat_session(
            path_params={"session_code": session_code},
            json={"session_property": {"caller_context": caller_context}},
            **kwargs,
        ).get("data", {})

    def retrieve_agent_config(self, agent_code: str, version: Optional[str] = None, **kwargs) -> dict:
        agent_code = agent_code or self.app_code
        params = kwargs.pop("params", None) or {}
        if version is not None:
            params["version"] = version
        if params:
            kwargs["params"] = params
        client = self.get_client()
        return client.api.retrieve_agent_config(path_params={"agent_code": agent_code}, **kwargs).get("data", {})

    def get_agent_observability(self, *, username: str, environment: str = "", **kwargs) -> dict:
        """查询当前智能体的消息栏监控观测配置；缺用户或平台异常均 fail-closed。"""
        normalized_user = (username or "").strip()
        if not normalized_user:
            return dict(DISABLED_OBSERVABILITY_PAYLOAD)

        resolved_env = normalize_observability_environment(environment or settings.BKPAAS_ENVIRONMENT)
        headers = dict(kwargs.pop("headers", None) or {})
        headers["X-BKAIDEV-USER"] = normalized_user
        params = dict(kwargs.pop("params", None) or {})
        params["environment"] = resolved_env
        timeout = kwargs.pop("timeout", OBSERVABILITY_REQUEST_TIMEOUT)

        try:
            client = self.get_client()
            resp = client.api.get_agent_observability(params=params, headers=headers, timeout=timeout, **kwargs)
        except Exception:
            _logger.warning(
                "[observability] 查询智能体消息栏观测配置失败，降级关闭入口: environment=%s",
                resolved_env,
                exc_info=True,
            )
            return dict(DISABLED_OBSERVABILITY_PAYLOAD)

        data = resp.get("data") if isinstance(resp, dict) else None
        return normalize_observability_payload(data)

    def get_agent_config(self, agent_code: str, version: Optional[str] = None, **kwargs) -> AgentConfig:
        """取回装配后的 ``AgentConfig``。

        - 透传 ``version`` 给 ``retrieve_agent_config``；为 ``None`` 时由后端返回最新版。
        - 取回失败统一抛 ``ValueError``，与历史 ``AgentConfigManager.get_config`` 行为对齐。
        - 装配规则（与历史一致）：
          * ``prompt_setting`` / ``knowledgebase_settings`` / ``intent_recognition`` → ``model_context_options_data``；
          * ``conversation_settings.commands`` → ``command_agent_mapping``。
        """
        try:
            res = self.retrieve_agent_config(agent_code, version=version, **kwargs)
        except Exception as e:
            raise ValueError(f"Failed to retrieve agent config: {e}")

        # 模型上下文相关的配置
        prompt_setting = res.get("prompt_setting", {}) or {}
        role_prompts = prompt_setting.get("content")
        knowledgebase_settings_data = res.get("knowledgebase_settings") or {}
        intent_recognition_data = res.get("intent_recognition") or {}

        # 构建知识库查询相关配置，由于历史原因，有一部分值在平台保存在 intent_recognition_data 中
        # 这一部分现在需要移动到 knowledge_query_options_data 中
        knowledge_query_options_data = dict(knowledgebase_settings_data)
        for key in (
            "with_index_specific_search_init",
            "with_index_specific_search_translation",
        ):
            if key in intent_recognition_data:
                knowledge_query_options_data[key] = intent_recognition_data[key]

        # 平台字段映射：document_fragment_count > 0 时映射为 knowledge_resource_rough_recall_topk
        if (
            "document_fragment_count" in knowledge_query_options_data
            and knowledge_query_options_data["document_fragment_count"] > 0
        ):
            knowledge_query_options_data["knowledge_resource_rough_recall_topk"] = knowledge_query_options_data.pop(
                "document_fragment_count"
            )

        # 平台可能返回空字符串 rejection_message，pop 掉以使用 Pydantic 默认值
        if knowledge_query_options_data.get("rejection_message") == "":
            knowledge_query_options_data.pop("rejection_message")

        # 构建模型上下文需要的值，主要来源是 prompt_setting
        model_context_options_data = dict(prompt_setting)
        if intent_recognition_data.get("agent_type"):
            model_context_options_data["llm_code_agent_type"] = intent_recognition_data["agent_type"]

        # 环境变量覆盖：BKAI_ENABLE_JUDGE_RESPONSE 不为 None 时覆盖平台配置, 环境变量优先
        if settings.BKAI_ENABLE_JUDGE_RESPONSE is not None:
            model_context_options_data["enable_judge_response"] = settings.BKAI_ENABLE_JUDGE_RESPONSE

        conversation_settings = res.get("conversation_settings", {}) or {}
        raw_commands = conversation_settings.get("commands", []) or []
        related_agents_raw = res.get("related_agents") or []
        related_agents = [
            {
                "agent_code": agent.get("agent_code", ""),
                "agent_name": agent.get("agent_name", ""),
                "description": agent.get("description", ""),
                "api_url": agent.get("api_url", ""),
            }
            for agent in related_agents_raw
            if agent.get("agent_code")
        ]
        # 构造 agent_info：完整的原始配置字典（不对 otel_info 解码，保持原始数据）
        agent_info = dict(res)

        # 兼容 related_tools 新协议：可能为 list[str] 或 dict{"tools": [...]}
        # 平台已将 APIGW 来源工具按 tool_type 合并下发到 tools，不再设置独立 apigws 键（唯一入口）。
        related_tools_data = res.get("related_tools") or []
        if isinstance(related_tools_data, dict):
            tool_codes = list(
                dict.fromkeys(
                    code
                    for each in related_tools_data.get("tools") or []
                    if (code := each.get("tool_code") if isinstance(each, dict) else each) and isinstance(code, str)
                )
            )
        else:
            tool_codes = related_tools_data

        # 兼容 related_skills 新协议：可能为 list 或 dict{"skills": [...]}
        related_skills_data = res.get("related_skills") or []
        if isinstance(related_skills_data, dict):
            related_skills = related_skills_data.get("skills") or []
        else:
            related_skills = related_skills_data

        support_upload = prompt_setting.get("support_upload") or {}
        return AgentConfig(
            agent_code=agent_code,
            agent_name=res["agent_name"],
            chat_model=prompt_setting.get("llm_code", ""),
            support_vision=bool(support_upload.get("vision", False)),
            fallback_model=prompt_setting.get("fallback_model"),
            non_thinking_llm=prompt_setting.get("non_thinking_llm") or prompt_setting.get("llm_code", ""),
            fast_llm=settings.BKAI_FAST_LLM if settings.BKAI_FAST_LLM else prompt_setting.get("fast_llm", ""),
            role_prompts=role_prompts or None,
            knowledgebase_ids=res["knowledgebase_settings"]["knowledgebases"],
            tool_codes=tool_codes,
            related_tools=related_tools_data,
            opening_mark=conversation_settings.get("opening_remark"),
            mcp_server_config=res.get("mcp_server_config", {}).get("mcpServers", {}),
            tool_ssl_verify=res.get("tool_ssl_verify", True),
            related_skills=related_skills,
            approval_settings=res.get("approval_settings") or {},
            resources=res.get("resources") or [],
            agent_options=None,
            model_context_options_data=model_context_options_data,
            knowledge_query_options_data=knowledge_query_options_data,
            command_agent_mapping={each["id"]: each["agent_code"] for each in raw_commands},
            related_agents=related_agents,
            temperature=prompt_setting.get("temperature"),
            max_tokens=prompt_setting.get("max_tokens"),
            reasoning_effort=prompt_setting.get("reasoning_effort"),
            agent_info=agent_info,
            security_settings=SecuritySettings(**(agent_info.get("security_settings") or {})),
            ptc_settings=agent_info.get("ptc_settings") or {},
        )

    def check_agent_call_permission(self, caller_app_code: str, username: Optional[str] = None, **kwargs) -> dict:
        """被调方校验主调方智能体调用权限。

        被调方（当前 resource manager 对应的 app_code）以自身身份调用平台接口，
        传入主调方智能体 ``caller_app_code``；使用用户通过 ``X-BKAIDEV-USER`` 头透传。
        返回平台 ``data``（含 ``allowed`` 等字段），调用方据 ``allowed`` 判定是否放行。
        """
        headers = dict(kwargs.pop("headers", None) or {})
        if username:
            headers["X-BKAIDEV-USER"] = username
        if headers:
            kwargs["headers"] = headers
        client = self.get_client()
        return client.api.check_agent_call_permission(data={"caller_app_code": caller_app_code}, **kwargs).get(
            "data", {}
        )

    def retrieve_skill(
        self,
        skill_id: str,
        version: str | None = None,
        callee_agent_code: str | None = None,
        **kwargs,
    ) -> dict:
        params = kwargs.pop("params", {})
        if version is not None:
            params["version"] = version
        if callee_agent_code is not None:
            params["callee_agent_code"] = callee_agent_code
        client = self.get_client()
        return client.api.retrieve_resource_v1_skill(path_params={"skill_id": skill_id}, params=params, **kwargs).get(
            "data", {}
        )

    def construct_tool(
        self,
        tool_code: str,
        username: str | None = None,
        executor_info: dict | None = None,
        ssl_verify: bool = True,
        builtin_fields: dict | None = None,
        **kwargs,
    ) -> StructuredTool:
        operation_name = "retrieve_tool" if kwargs.pop("appspace", True) else "appspace_retrieve_tool"
        client = self.get_client()
        operation = getattr(client.api, operation_name)
        result = operation(path_params={"tool_code": tool_code}, **kwargs)
        return self.construct_tool_from_detail(
            Tool.model_validate(result["data"]),
            username=username,
            executor_info=executor_info,
            ssl_verify=ssl_verify,
            builtin_fields=builtin_fields,
        )

    def construct_tool_from_detail(
        self,
        tool: Tool,
        *,
        username: str | None = None,
        executor_info: dict | None = None,
        ssl_verify: bool = True,
        builtin_fields: dict | None = None,
    ) -> StructuredTool:
        """平台内调试和已部署智能体共用工具身份装配逻辑。"""
        # 参数构建会改写嵌套的 property，身份和参数都应只属于当前工具实例。
        tool = tool.model_copy(deep=True)
        if tool.use_proxy or tool.credential_type != CredentialType.NULL.value:
            # 归一化用户名来源：显式 username > self.username；
            resolved_username = username or self.username or None
            app_code = (executor_info or {}).get("app_code") or self.app_code
            app_secret = (executor_info or {}).get("app_secret") or self.app_secret
            access_token = (executor_info or {}).get("access_token") or self.resolve_access_token(resolved_username)
            bk_ticket_key = (executor_info or {}).get("bk_ticket_key") or ""
            bk_ticket_value = (executor_info or {}).get("bk_ticket_value") or ""

            if access_token:
                auth_info: dict = {"access_token": access_token}
            else:
                auth_info = {
                    "bk_app_code": app_code,
                    "bk_app_secret": app_secret,
                }
                # 仅在用户名非空时携带 bk_username，与 construct_mcp 分支保持一致。
                if resolved_username:
                    auth_info["bk_username"] = resolved_username
                # 兼容社区版 bk_token 与内部版 bk_ticket，前端直调缺 access_token 时透传用户票据
                if bk_ticket_key and bk_ticket_value:
                    auth_info[bk_ticket_key] = bk_ticket_value

            headers = {AUTHORIZATION_HEADER: json.dumps(auth_info)}
            tenant_id = (executor_info or {}).get("tenant_id") or self.tenant_id
            if tenant_id:
                headers[TENANT_HEADER] = tenant_id
            extra = tool.extra or {}
            reserved = {AUTHORIZATION_HEADER.lower(), TENANT_HEADER.lower()}
            custom_headers = {
                key: value for key, value in (extra.get("header") or {}).items() if key.lower() not in reserved
            }
            tool.extra = {**extra, "header": {**custom_headers, **headers}}

            _logger.info(
                f"[credential] construct_tool: tool_code={tool.tool_code}, "
                f"app_code={self.app_code}, rm_type={type(self).__name__}, "
                f"has_executor_info={bool(executor_info)}, "
                f"has_access_token={bool(access_token)}, "
                f"tenant_id={tenant_id or 'empty'}, "
                f"username={resolved_username or ''}"
            )
        return make_structured_tool(tool, ssl_verify=ssl_verify, builtin_fields=builtin_fields)

    def construct_tools(
        self,
        tool_codes: list[str],
        username: str | None = None,
        executor_info: dict | None = None,
        ssl_verify: bool = True,
        builtin_fields: dict | None = None,
        **kwargs,
    ) -> list[StructuredTool]:
        """按编码列表批量装配工具，单个工具解析失败时跳过留痕不阻断其余工具。"""
        return construct_tools_safely(
            self.construct_tool,
            tool_codes,
            username=username,
            executor_info=executor_info,
            ssl_verify=ssl_verify,
            builtin_fields=builtin_fields,
            **kwargs,
        )

    def construct_mcp(
        self,
        mcp_config: dict,
        agent_options: Any = None,
        username: str = None,
        executor_info: dict | None = None,
        ssl_verify: bool = True,
        **kwargs,
    ) -> Any:
        """按 MCP 配置装配 LangChain ``StructuredTool`` 列表。

        使用 ``langchain_mcp_adapters`` 连接 MCP 服务器并获取工具列表。
        支持凭证处理、selected_tools 过滤、异常处理等功能。

        :param mcp_config: MCP 客户端配置字典，格式为 ``{"server_name": {"url": ..., "transport": ...}}``
        :param agent_options: Agent 选项，用于异常处理
        :param username: 用户名，用于 BLUEAPPS 认证
        :param executor_info: 执行用户信息（含 app_code/app_secret/access_token），
            优先用于 MCP 凭证注入，与 skill sandbox 保持一致
        :return: McpToolsResult 对象，包含 tools 和 fetch_failures
        """
        new_server_config = deepcopy(mcp_config)

        # 提取每个 MCP Server 的 selected_tools 配置
        selected_tools_map: dict[str, list[str]] = {}
        for server_name, _server_config in new_server_config.items():
            selected_tools = _server_config.pop("selected_tools", None)
            if selected_tools:
                selected_tools_map[server_name] = selected_tools

        # 处理凭证：优先使用 executor_info 中的凭证（与 skill sandbox 一致），回退到 resource_manager
        _blueapps_servers = []
        _non_blueapps_servers = []
        for _server_config in new_server_config.values():
            if "mcp_type" in _server_config:
                _server_config.pop("mcp_type")
            if _server_config.pop("credential_type", "") == CredentialType.BLUEAPPS.value:
                _blueapps_servers.append(_server_config)
                # 凭证来源：executor_info > resource_manager
                app_code = (executor_info or {}).get("app_code") or self.app_code
                app_secret = (executor_info or {}).get("app_secret") or self.app_secret
                access_token = (executor_info or {}).get("access_token") or self.resolve_access_token(username)
                tenant_id = (executor_info or {}).get("tenant_id") or self.tenant_id
                # 根据是否拿到 access_token 决定认证方式
                if access_token:
                    auth_info = {"access_token": access_token}
                elif username:
                    auth_info = {
                        "bk_app_code": app_code,
                        "bk_app_secret": app_secret,
                        "bk_username": username,
                    }
                else:
                    auth_info = {"bk_app_code": app_code, "bk_app_secret": app_secret}
                _server_config["headers"] = {AUTHORIZATION_HEADER: json.dumps(auth_info)}
                _server_config["headers"]["X-Bkapi-Timeout"] = str(settings.BKAI_MCP_TIMEOUT)
                # 多租户：链路为 SDK → 网关 → mcp-proxy → 业务网关。
                # X-Bk-Tenant-Id 仅作用于第一跳；需用 X-Bkapi-Allowed-Headers 声明，
                # 网关才会把它透传给后端业务网关（否则第二跳缺租户头，全租户应用被 403）。
                if tenant_id:
                    _server_config["headers"][TENANT_HEADER] = tenant_id
                    _server_config["headers"][MCP_ALLOWED_HEADERS_HEADER] = TENANT_HEADER
            else:
                _non_blueapps_servers.append(_server_config)

        _logger.info(
            f"[credential] construct_mcp: "
            f"app_code={self.app_code}, rm_type={type(self).__name__}, "
            f"blueapps={len(_blueapps_servers)}, non_blueapps={len(_non_blueapps_servers)}, "
            f"from_executor_info={bool(executor_info and executor_info.get('app_code'))}, "
            f"username={username or ''}"
        )

        # 重试2次；返回 (tools, failure | None)，失败时返回 McpToolFetchFailure
        total_servers = len(new_server_config)
        _logger.info(f"[MCP] start loading {total_servers} server(s): {list(new_server_config.keys())}")

        async def _load_tool(server_name, selected_tools_map, index) -> tuple[list[StructuredTool], Any | None]:
            _start = time.monotonic()
            server_config = new_server_config[server_name]
            transport = str(server_config.get("transport") or "unknown")
            for _i in range(2):
                try:
                    with recording_span(
                        "mcp.tools.list",
                        kind=CLIENT_SPAN_KIND,
                        use_global_tracer=True,
                        attributes={
                            "mcp.operation.name": "tools/list",
                            "mcp.server.name": server_name,
                            "mcp.transport": transport,
                            "mcp.retry.count": _i,
                        },
                    ) as span:
                        client_config = deepcopy(new_server_config)
                        _inject_mcp_trace_headers(client_config)
                        _inject_mcp_http_client_factory(client_config, ssl_verify)
                        client = MultiServerMCPClient(
                            client_config,
                            tool_interceptors=_mcp_tool_interceptors(server_config),
                        )
                        tools: list[StructuredTool] = await client.get_tools(server_name=server_name)
                        span.set_attribute("mcp.tool.count", len(tools))
                    total_count = len(tools)
                    if selected_tools_map.get(server_name):
                        tools = [each for each in tools if each.name in selected_tools_map[server_name]]
                    tool_names = [t.name for t in tools]
                    _logger.info(
                        f"[MCP] {index}/{total_servers} server={server_name}: "
                        f"fetched={total_count}, after_filter={len(tools)}, "
                        f"tools={tool_names}, "
                        f"cost={time.monotonic() - _start:.2f}s"
                    )
                    for each in tools:
                        each.coroutine = MCPExceptionWrapper(each.coroutine, agent_options)
                        if not each.metadata:
                            each.metadata = {}
                        each.metadata["mcp_name"] = server_name
                        each.metadata["mcp_transport"] = transport
                    return (tools, None)
                except Exception as err:
                    error_detail = _extract_mcp_tools_error_detail(err)
                    error_msg = f"获取MCP工具列表失败: {error_detail}"
                    if _i == 0:
                        continue
                    _logger.warning(
                        f"[MCP] {index}/{total_servers} server={server_name}: failed, "
                        f"cost={time.monotonic() - _start:.2f}s, error={error_msg}",
                        exc_info=err,
                    )
                    return (
                        [],
                        McpToolFetchFailure(
                            server_name=server_name,
                            message=error_msg,
                            error_type=type(err).__name__,
                        ),
                    )

        async def _load_all_tools():
            coros = [
                _load_tool(server_name, selected_tools_map, i + 1) for i, server_name in enumerate(new_server_config)
            ]
            return await asyncio.gather(*coros)

        coro_results = run_coro_sync(_load_all_tools)
        tools_list: List[StructuredTool] = []
        failures: List[McpToolFetchFailure] = []
        for tlist, fail in coro_results:
            tools_list.extend(tlist)
            if fail is not None:
                failures.append(fail)
        return McpToolsResult(tools=tools_list, fetch_failures=failures)

    def knowledge_query(self, data: dict[str, Any]) -> dict:
        client = self.get_client()
        return client.api.create_knowledgebase_query(data=data).get("data", {})

    # ---------- Flow Agent 方法 (8) ----------

    def start_flow_agent(self, data: dict, **kwargs) -> dict:
        client = self.get_client()
        return client.api.flow_agent_start(data=data, **kwargs).get("data", {})

    def get_flow_agent_task_info(self, task_id: str, **kwargs) -> dict:
        client = self.get_client()
        return client.api.flow_agent_task_info(path_params={"task_id": task_id}, **kwargs).get("data", {})

    def retry_flow_agent_node(self, session_code: str, node_id: str, **kwargs) -> dict:
        client = self.get_client()
        return client.api.flow_agent_retry_node(
            path_params={"session_code": session_code, "node_id": node_id}, **kwargs
        ).get("data", {})

    def skip_flow_agent_node(self, session_code: str, node_id: str, **kwargs) -> dict:
        client = self.get_client()
        return client.api.flow_agent_skip_node(
            path_params={"session_code": session_code, "node_id": node_id}, **kwargs
        ).get("data", {})

    def stop_flow_agent_task(self, session_code: str, **kwargs) -> dict:
        client = self.get_client()
        return client.api.flow_agent_task_stop(data={"session_code": session_code}, **kwargs).get("data", {})

    def pause_flow_agent_task(self, session_code: str, **kwargs) -> dict:
        client = self.get_client()
        return client.api.flow_agent_task_pause(data={"session_code": session_code}, **kwargs).get("data", {})

    def resume_flow_agent_task(self, session_code: str, **kwargs) -> dict:
        client = self.get_client()
        return client.api.flow_agent_task_resume(data={"session_code": session_code}, **kwargs).get("data", {})

    def get_flow_agent_task_node_info(self, task_id: str, node_id: str, **kwargs) -> dict:
        client = self.get_client()
        return client.api.flow_agent_task_node_info(path_params={"task_id": task_id, "node_id": node_id}, **kwargs).get(
            "data", {}
        )
