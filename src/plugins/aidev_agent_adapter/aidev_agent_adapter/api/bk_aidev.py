"""AIDev OpenAPI 轻量异步客户端，与 aidev_agent.api.bk_aidev.OpenApiGroup 声明对齐。"""

import httpx
from opentelemetry import trace

from .base import AsyncBaseClient, Operation, OperationGroup, bind_group, origin
from ..protocols.models import Settings
from ..services.platform import PlatformConfigService
from ..telemetry.startup import startup_span

__all__ = ["OpenApiGroup", "PlatformAPI", "PlatformClient", "origin"]


tracer = trace.get_tracer(__name__)


class OpenApiGroup(OperationGroup):
    """与 aidev_agent.api.bk_aidev.OpenApiGroup 保持同名同路径声明。"""

    retrieve_agent_info = Operation(
        name="retrieve_agent_info",
        method="GET",
        path="/openapi/aidev/agents/v1/agents/{agent_code}/",
    )
    retrieve_resource_v1_skill = Operation(
        name="retrieve_resource_v1_skill",
        method="GET",
        path="/openapi/aidev/resource/v1/agents/skill/{skill_id}/",
    )


class PlatformAPI(AsyncBaseClient):
    api = bind_group(OpenApiGroup)

    async def agent_info(self, app_code: str, version: str) -> dict:
        with startup_span(tracer, "agent.info", kind=trace.SpanKind.CLIENT) as span:
            return await self.api.retrieve_agent_info(
                {"version": version},
                path_params={"agent_code": app_code},
                span=span,
            )

    async def download_bound_skill(
        self,
        skill_id: int,
        agent_version: str,
        *,
        span: trace.Span,
        version: str | None = None,
    ) -> dict:
        params: dict[str, str] = {"agent_version": agent_version, "download": "true", "download_mode": "url"}
        if version:
            params["version"] = version
        return await self.api.retrieve_resource_v1_skill(
            params,
            path_params={"skill_id": skill_id},
            span=span,
        )

    async def skill_detail(self, skill_id: int, version: str, agent_version: str) -> dict:
        return await self.api.retrieve_resource_v1_skill(
            {"version": version, "agent_version": agent_version, "runtime_env": "true"},
            path_params={"skill_id": skill_id},
        )


class PlatformClient(PlatformConfigService):
    """保留已有 SDK 调用方的构造方式与请求方法。"""

    def __init__(self, settings: Settings, transport: httpx.AsyncBaseTransport | None = None):
        super().__init__(PlatformAPI(settings, transport))

    async def get(self, path: str, params: dict) -> dict:
        return await self.api.get(path, params)

    async def get_openapi(self, path: str, params: dict, *, span: trace.Span | None = None) -> dict:
        return await self.api.get_openapi(path, params, span=span)
