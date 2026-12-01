"""AIDev 当前 OpenAPI 的独立 HTTP 客户端，不加载 Django/Agent 执行图。"""

import hashlib
import json
from urllib.parse import quote, urlsplit

import httpx
from opentelemetry import trace
from opentelemetry.trace.propagation.tracecontext import TraceContextTextMapPropagator

from ..exceptions import PlatformError
from ..protocols.models import Bundle, Settings
from ..telemetry.startup import startup_span

tracer = trace.get_tracer(__name__)
_PROPAGATOR = TraceContextTextMapPropagator()


def origin(url: str) -> str:
    parsed = urlsplit(url)
    if parsed.scheme != "https" or not parsed.hostname or parsed.username or parsed.password:
        raise PlatformError("HTTPS URL without embedded credentials required")
    if parsed.fragment:
        raise PlatformError("URL fragments are not supported")
    return f"https://{parsed.hostname}:{parsed.port or 443}"


class PlatformClient:
    def __init__(self, settings: Settings, transport: httpx.AsyncBaseTransport | None = None):
        self.preview_config: dict | None = None
        self.settings = settings
        origin(settings.endpoint)
        if urlsplit(settings.endpoint).query:
            raise PlatformError("platform endpoint must not contain a query")
        auth = {"bk_app_code": settings.agent_app_code, "access_token": settings.access_token.get_secret_value()}
        if settings.app_secret.get_secret_value():
            auth["bk_app_secret"] = settings.app_secret.get_secret_value()
        self.client = httpx.AsyncClient(
            transport=transport,
            timeout=30,
            follow_redirects=False,
            trust_env=False,
            headers={"X-Bkapi-Authorization": json.dumps(auth), "X-Bk-Tenant-Id": settings.tenant_id},
        )
        # 下载使用无认证独立客户端，绝不泄露平台凭据给制品域名。
        self.download_client = httpx.AsyncClient(
            transport=transport,
            timeout=60,
            follow_redirects=False,
            trust_env=False,
        )
        self.allowed_origins = {origin(settings.endpoint), *(origin(url) for url in settings.download_origins)}

    async def close(self) -> None:
        await self.client.aclose()
        await self.download_client.aclose()

    async def get_openapi(self, path: str, params: dict) -> dict:
        url = self.settings.endpoint.rstrip("/") + "/openapi/aidev/" + path.lstrip("/")
        headers: dict[str, str] = {}
        _PROPAGATOR.inject(headers)
        try:
            response = await self.client.get(url, params=params, headers=headers)
            response.raise_for_status()
            payload = response.json()
            if not isinstance(payload, dict):
                raise PlatformError("AIDev API returned invalid envelope")
            if payload.get("result") is False or payload.get("code", 0) not in (0, "0", "success"):
                raise PlatformError("AIDev API rejected the request")
            data = payload.get("data")
            if not isinstance(data, dict):
                raise PlatformError("AIDev API returned invalid data")
            return data
        except (httpx.HTTPError, ValueError):
            raise PlatformError("AIDev request failed") from None

    async def get(self, path: str, params: dict) -> dict:
        return await self.get_openapi("resource/v1/" + path.lstrip("/"), params)

    @staticmethod
    def _parse_prompt(prompt_obj: dict | None, *, allow_empty: bool = False) -> str:
        prompt_data = prompt_obj or {}
        if not isinstance(prompt_data, dict):
            raise PlatformError("prompt must be a mapping")
        content = prompt_data.get("content")
        if content is None and allow_empty:
            fallback = prompt_data.get("prompt_content")
            if fallback is None:
                return ""
            if isinstance(fallback, str):
                return fallback
            raise PlatformError("prompt must contain system/developer instructions only")
        if isinstance(content, str):
            return content
        if isinstance(content, list) and all(
            isinstance(item, dict)
            and item.get("role") in {"system", "developer"}
            and isinstance(item.get("content"), str)
            for item in content
        ):
            if not content and allow_empty:
                fallback = prompt_data.get("prompt_content")
                if isinstance(fallback, str):
                    return fallback
            return "\n\n".join(item["content"] for item in content)
        raise PlatformError("prompt must contain system/developer instructions only")

    async def fetch_agent_info(self) -> Bundle:
        settings = self.settings
        with startup_span(tracer, "agent.info", kind=trace.SpanKind.CLIENT):
            data = await self.get_openapi(
                f"agents/v1/agents/{quote(settings.agent_app_code, safe='')}/",
                {"version": settings.version},
            )
        if data.get("allowed_access") is not True:
            raise PlatformError("agent access is not authorized")
        if data.get("agent_code") not in {settings.agent_code, settings.agent_app_code}:
            raise PlatformError("agent identity mismatch")
        prompt = self._parse_prompt(data.get("prompt"), allow_empty=True) if settings.include_prompt else None
        raw_mcps = data.get("related_mcps")
        if raw_mcps is None:
            raw_mcps = []
        if not isinstance(raw_mcps, list):
            raise PlatformError("invalid MCP configuration")
        servers: dict[str, dict] = {}
        for item in raw_mcps:
            if not isinstance(item, dict) or not isinstance(item.get("mcp_code"), str) or not item["mcp_code"]:
                raise PlatformError("invalid MCP configuration")
            code = item["mcp_code"]
            if code in servers:
                raise PlatformError("duplicate MCP configuration")
            servers[code] = {key: value for key, value in item.items() if key != "mcp_code"}
        names = list(servers) if settings.mcp_names is None else settings.mcp_names
        if not set(names) <= servers.keys():
            raise PlatformError("selected MCP is not bound to this agent")
        related = data.get("related_skills") or []
        if isinstance(related, dict):
            related = related.get("skills", [])
        if not isinstance(related, list):
            raise PlatformError("invalid Skill configuration")
        bound_by_id: dict[int, dict] = {}
        skills: list[dict] = []
        for item in related:
            if not isinstance(item, dict):
                raise PlatformError("invalid Skill configuration")
            skill_code = item.get("skill_code")
            if not isinstance(skill_code, str) or not skill_code.strip():
                raise PlatformError("Skill code must be explicit")
            skill_id = int(item["id"]) if item.get("id") is not None else None
            if skill_id is not None:
                bound_by_id[skill_id] = item
        if settings.skill_ids is not None:
            if not set(settings.skill_ids) <= bound_by_id.keys():
                raise PlatformError("selected Skill is not bound to this agent")
            if not settings.skill_versions.keys() <= set(settings.skill_ids):
                raise PlatformError("Skill version pins must refer to selected bound Skills")
            selected_items = [bound_by_id[skill_id] for skill_id in settings.skill_ids]
        else:
            if not settings.skill_versions.keys() <= bound_by_id.keys():
                raise PlatformError("Skill version pins must refer to selected bound Skills")
            selected_items = list(related)
        for item in selected_items:
            skill_id = int(item["id"]) if item.get("id") is not None else None
            expected = (
                settings.skill_versions.get(skill_id, item.get("version"))
                if skill_id is not None
                else item.get("version")
            )
            if not isinstance(expected, str) or not expected.strip():
                raise PlatformError("Skill version must be explicit")
            skills.append(
                {
                    "id": skill_id,
                    "skill_code": item["skill_code"],
                    "version": expected,
                }
            )
        model_code = None
        if settings.openclaw_model_provider:
            model_data = data.get("model") or {}
            model_code = model_data.get("llm_code") if isinstance(model_data, dict) else None
            if settings.engine != "openclaw" or not isinstance(model_code, str) or not model_code.strip():
                raise PlatformError("OpenClaw platform model selection requires a bound model")
            if not model_code.isascii() or not model_code.isprintable() or model_code != model_code.strip():
                raise PlatformError("invalid platform model code")
        return Bundle(
            model_code=model_code,
            agent_code=settings.agent_code,
            version=settings.version,
            prompt=prompt,
            mcp_servers={name: self.prepare_mcp(servers[name]) for name in names},
            skills=skills,
        )

    async def fetch(self) -> Bundle:
        settings = self.settings
        if settings.config_source == "agent_info" and self.preview_config is None:
            return await self.fetch_agent_info()
        data = self.preview_config
        if data is None:
            data = await self.get(f"agent/{quote(settings.agent_app_code, safe='')}/", {"version": settings.version})
        if data.get("allowed_access") is not True:
            raise PlatformError("agent access is not authorized")
        if data.get("agent_code") != settings.agent_app_code:
            raise PlatformError("agent identity mismatch")
        prompt = self._parse_prompt(data.get("prompt_setting")) if settings.include_prompt else None
        servers = (data.get("mcp_server_config") or {}).get("mcpServers", {})
        if not isinstance(servers, dict):
            raise PlatformError("invalid MCP configuration")
        names = list(servers) if settings.mcp_names is None else settings.mcp_names
        if not set(names) <= servers.keys():
            raise PlatformError("selected MCP is not bound to this agent")
        related = data.get("related_skills") or []
        if isinstance(related, dict):
            related = related.get("skills", [])
        bound = {int(item["id"]): item for item in related}
        ids = list(bound) if settings.skill_ids is None else settings.skill_ids
        if not set(ids) <= bound.keys():
            raise PlatformError("selected Skill is not bound to this agent")
        if not settings.skill_versions.keys() <= set(ids):
            raise PlatformError("Skill version pins must refer to selected bound Skills")
        skills = []
        for skill_id in ids:
            expected = settings.skill_versions.get(skill_id, bound[skill_id].get("version"))
            if not expected:
                raise PlatformError("Skill version must be explicit")
            skill = await self.get(
                f"agents/skill/{skill_id}/",
                {"version": expected, "agent_version": settings.version},
            )
            if skill.get("id") != skill_id or skill.get("version") != expected:
                raise PlatformError("Skill identity/version mismatch")
            skills.append(skill)
        model_code = None
        if settings.openclaw_model_provider:
            model_code = (data.get("prompt_setting") or {}).get("llm_code")
            if settings.engine != "openclaw" or not isinstance(model_code, str) or not model_code.strip():
                raise PlatformError("OpenClaw platform model selection requires a bound model")
            if not model_code.isascii() or not model_code.isprintable() or model_code != model_code.strip():
                raise PlatformError("invalid platform model code")
        return Bundle(
            model_code=model_code,
            agent_code=settings.agent_code,
            version=settings.version,
            prompt=prompt if settings.include_prompt else None,
            mcp_servers={name: self.prepare_mcp(servers[name]) for name in names},
            skills=skills,
        )

    def prepare_mcp(self, server: dict) -> dict:
        server = dict(server)
        headers = dict(server.get("headers") or {})
        if any(not isinstance(key, str) or not isinstance(value, str) for key, value in headers.items()):
            raise PlatformError("invalid MCP headers")
        needs_auth = (
            server.get("credential_type") == "blueapps"
            or any(key.lower() == "x-bkapi-authorization" for key in headers)
            or any("{{access_token}}" in value for value in headers.values())
        )
        if needs_auth:
            allowed = {origin(self.settings.endpoint), *(origin(url) for url in self.settings.mcp_auth_origins)}
            if origin(server.get("url", "")) not in allowed:
                raise PlatformError("MCP credential destination is not explicitly allowed")
            headers = {
                key: value
                for key, value in headers.items()
                if key.lower() not in {"x-bkapi-authorization", "x-bk-tenant-id"}
            }
            headers["X-Bk-Tenant-Id"] = self.settings.tenant_id
            headers["X-Bkapi-Authorization"] = json.dumps(
                {"access_token": self.settings.access_token.get_secret_value()}
            )
        if any("{{" in value or "bk_app_secret" in value for value in headers.values()):
            raise PlatformError("unresolved or privileged MCP credentials are not allowed")
        server["headers"] = headers
        return server

    async def download(self, skill: dict) -> bytes:
        url = skill.get("url", "")
        if origin(url) not in self.allowed_origins:
            raise PlatformError("Skill download origin is not allowed")
        chunks = bytearray()
        try:
            async with self.download_client.stream("GET", url) as response:
                response.raise_for_status()  # redirects are rejected, never followed
                async for chunk in response.aiter_bytes():
                    chunks.extend(chunk)
                    if len(chunks) > self.settings.max_download_bytes:
                        raise PlatformError("Skill download exceeds size limit")
        except httpx.HTTPError:
            raise PlatformError("Skill download failed") from None
        digest = skill.get("file_md5")
        if not digest or hashlib.md5(chunks, usedforsecurity=False).hexdigest() != digest.lower():
            raise PlatformError("Skill checksum missing or mismatched")
        return bytes(chunks)
