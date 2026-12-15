"""平台托管模型的请求级降级策略。只消费受信配置和 Gateway 的结构化错误。"""

import asyncio
import json
from typing import TYPE_CHECKING

import httpx
from pydantic import SecretStr

from ...api.bk_aidev import PlatformClient
from ...exceptions import PlatformError

if TYPE_CHECKING:
    from .model_proxy import ModelRoute


RETRYABLE_SERVER_STATUSES = (500, 502, 503, 504)
FALLBACK_CANDIDATE_STATUSES = (429, *RETRYABLE_SERVER_STATUSES)


def failure_reason(status: int, content: bytes) -> str | None:
    try:
        payload = json.loads(content)
    except (ValueError, RecursionError):
        payload = None
    error = payload.get("error") if isinstance(payload, dict) else None
    error = error if isinstance(error, dict) else {}
    code = str(error.get("code", ""))
    if status == 429:
        # 普通 429 可能来自应用配额或平台准入，不能按响应文案猜测。
        if code == "42903" or (
            error.get("type") == "provider_rate_limited"
            and error.get("reason") in ("queue_full", "queue_busy", "wait_timeout")
        ):
            return "model_overloaded"
    elif status in RETRYABLE_SERVER_STATUSES:
        if error.get("type") == "provider_quota_unavailable" or code in ("42901", "42902"):
            return None
        return f"http_{status}"
    return None


def compatible(body: dict, properties: dict) -> bool:
    needs_tools = any(body.get(key) for key in ("tools", "functions", "tool_choice", "function_call"))
    messages = body.get("messages", [])
    if not isinstance(messages, list):
        return False
    for message in messages:
        if not isinstance(message, dict):
            return False
        if message.get("role") in ("tool", "function") or message.get("tool_calls") or message.get("function_call"):
            needs_tools = True
        content = message.get("content")
        if isinstance(content, list):
            for part in content:
                if not isinstance(part, dict):
                    return False
                if part.get("type") == "text":
                    continue
                if part.get("type") != "image_url" or properties.get("support_vision") is not True:
                    return False
    return not needs_tools or properties.get("support_tools") is True


async def resolve_fallback(
    client: httpx.AsyncClient,
    endpoint: str,
    route: "ModelRoute",
    body: dict,
    headers: dict,
) -> str | None:
    """只在故障路径查授权模型及其能力，查不到时保持原错误。"""
    try:
        async with asyncio.timeout(3):
            fallback = route.fallback_model
            if route.refresh_draft:
                current = route.settings
                if route.token_provider is not None:
                    current = current.model_copy(update={"access_token": SecretStr(route.token_provider())})
                platform = PlatformClient(current)
                try:
                    fallback = await platform.draft_fallback(route.model)
                finally:
                    await platform.close()
            if not fallback or fallback == route.model:
                return None
            auth = route.auth_headers()
            for key in ("traceparent", "tracestate"):
                if key in headers:
                    auth[key] = headers[key]
            url = endpoint.removesuffix("/chat/completions") + "/models"
            response = await client.get(url, headers=auth, follow_redirects=False)
            response.raise_for_status()
            catalog = response.json()
            cards = catalog.get("data") if isinstance(catalog, dict) else None
            if isinstance(cards, list):
                for card in cards:
                    if isinstance(card, dict) and card.get("id") == fallback:
                        properties = card.get("property") or {}
                        if isinstance(properties, dict) and compatible(body, properties):
                            return fallback
    except (PlatformError, httpx.HTTPError, TimeoutError, ValueError, RecursionError):
        return None
    return None
