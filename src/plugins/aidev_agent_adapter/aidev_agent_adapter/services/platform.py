"""将平台配置解析为引擎运行所需的 Bundle，并校验关联资源。"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import logging
from typing import TYPE_CHECKING, Any

from opentelemetry import trace

from ..api.base import origin
from ..enums import EngineType
from ..exceptions import AccessRevoked, PlatformAPIError, PlatformError
from ..packages.turn_model import SAFE_MODEL_CODE
from ..protocols.models import Bundle, GenerationOptions, published_revision
from ..telemetry.platform_otlp import (
    PlatformTraceTarget,
    parse_platform_trace_targets,
)

if TYPE_CHECKING:
    from ..api.bk_aidev import PlatformAPI


def _knowledge_summary(items: list[dict]) -> str:
    """仅用于工具发现。限制元信息占用的上下文，检索范围仍包含所有就绪库。"""
    lines = []
    remaining = 1024
    for item in items:
        name = " ".join((item.get("name") or "").split())[:64]
        if not name:
            continue
        description = " ".join((item.get("description") or "").split())[:160]
        label = f"{name}：{description}" if description else name
        line = "- " + json.dumps(label, ensure_ascii=False)
        if len(line) + 2 > remaining:
            lines.append("…")
            break
        lines.append(line)
        remaining -= len(line) + 1
    return "\n".join(lines)


def knowledge_options(data: dict) -> tuple[dict, str]:
    knowledge = data.get("knowledgebases") or {}
    # resources 是平台过滤内容和授权后的就绪集合。仅旧协议缺少该字段时按 items 回退。
    ready_ids = None
    if "resources" in data:
        ready_ids = {
            resource["id"]
            for resource in data["resources"]
            if resource.get("type") == "knowledgebase" and type(resource.get("id")) is int
        }
    ready = {}
    for item in knowledge.get("items") or []:
        if item.get("status", "ready") != "ready":
            continue
        if type(item.get("id")) is not int or item["id"] <= 0:
            raise PlatformError("invalid bound knowledge base")
        if ready_ids is not None and item["id"] not in ready_ids:
            continue
        ready.setdefault(item["id"], item)
    if not ready:
        return {}, ""
    keys = (
        "recall_channels",
        "rrf_weights",
        "retriever_code",
        "document_fragment_count",
        "knowledge_resource_fine_grained_score_type",
        "knowledge_resource_reject_threshold",
        "independent_query_mode",
        "origin",
        "polish",
        "rejection_message",
        "is_response_when_no_knowledgebase_match",
    )
    options = {key: knowledge[key] for key in keys if knowledge.get(key) is not None}
    options.update(
        knowledge_base_id=list(ready),
        stream=False,
        llm_code=(data.get("model") or {}).get("llm_code") or "",
    )
    for key in ("knowledge_template_id", "query_function"):
        if knowledge.get(key):
            options[key] = knowledge[key]
    if expression := knowledge.get("scalar_expression"):
        options["filter"] = {"scalar": [{"expression": expression}]}
    return options, _knowledge_summary(list(ready.values()))


logger = logging.getLogger(__name__)
_STANDARD_PLATFORM_MODEL_ENGINES = frozenset({EngineType.HERMES, EngineType.OPENCODE, EngineType.PI})
_DRAFT_CONFLICT_RETRY_DELAYS: tuple[float, ...] = (1.0, 2.0, 4.0)


def _authorization_digest(data: dict) -> str:
    fields = (
        "code",
        "app_code",
        "allowed_access",
        "user_scope",
        "approval_settings",
        "runtime_mcp",
        "resources",
        "mcps",
        "skills",
        "subagents",
        "knowledgebases",
        "model",
    )
    return hashlib.sha256(json.dumps({key: data.get(key) for key in fields}, sort_keys=True).encode()).hexdigest()


def _draft_grants(data: dict) -> frozenset[str]:
    """草稿可前进。只保留分项授权摘要，允许增加绑定，旧授权缺失时拒绝恢复。"""
    grants = set()

    def add(kind, value):
        grants.add(hashlib.sha256(json.dumps([kind, value], sort_keys=True).encode()).hexdigest())

    add("identity", [data.get("code"), data.get("app_code"), data.get("id")])
    add("approval", data.get("approval_settings"))
    add("scope", data.get("user_scope"))
    if data.get("user_scope") == "public":
        add("scope", "custom")
    if data.get("runtime_mcp") is True:
        add("runtime_mcp", True)
    for key in ("resources", "skills", "subagents"):
        for item in data.get(key) or []:
            add(key, item)
    knowledge = data.get("knowledgebases") or {}
    for item in knowledge.get("items") or []:
        add("knowledge", [item, knowledge.get("scalar"), knowledge.get("scalar_expression")])
    for item in data.get("mcps") or []:
        if item.get("status") != "ready" or not item.get("url"):
            continue
        endpoint = [item.get(key) for key in ("id", "mcp_code", "url", "transport", "credential_type")]
        add("mcp", endpoint)
        if item.get("is_selected_all") is False:
            for tool in item.get("selected_tools") or []:
                add("mcp_tool", [endpoint, tool])
        else:
            add("mcp_all", endpoint)
    return frozenset(grants)


def effective_config(settings, data: dict) -> dict[str, str] | None:
    """仅在依赖可完整核对时生成进程内摘要。挂载内容及动态工具不能仅凭绑定标识判等。"""
    if (
        settings.version == "draft"
        or not settings.generation
        or settings.source_revision != published_revision(settings.version, settings.generation)
        or data.get("is_third_party_agent") is not True
        or data.get("allowed_access") is not True
        or any(not isinstance(data.get(key), list) for key in ("skills", "mcps", "subagents"))
        or not isinstance(data.get("knowledgebases"), dict)
        or not isinstance(data["knowledgebases"].get("items"), list)
        or not data.get("engine_code")
        or not data.get("model")
        or not data.get("prompt")
    ):
        return None
    fields = {
        key: value
        for key, value in data.items()
        if key
        not in {
            "config_generation",
            "version",
            "updated_by",
            "description",
            "user_guide",
            "tag_names",
            "tag_name",
            "adapter_version",
            "icon",
            "business_ids",
            "expected_efficiency_minutes",
            "service_catalogue",
        }
    }
    groups = {
        "prompt": [fields.pop(key, None) for key in ("prompt", "framework_system_prompt")],
        "model": fields.pop("model"),
        "engine": [
            settings.identity,
            fields.pop("engine_code"),
            settings.command,
            settings.native_config,
            settings.engine_env,
        ],
        "dynamic_dependencies": [
            fields.pop(key, None)
            for key in ("resources", "skills", "mcps", "subagents", "knowledgebases", "runtime_mcp")
        ],
        "dependencies": fields,
    }
    return {
        key: hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=False).encode()).hexdigest()
        for key, value in groups.items()
    }


class PlatformConfigService:
    def __init__(self, api: PlatformAPI):
        self.api = api
        self.settings = api.settings
        self.preview_config: dict | None = None
        self.trace_target: PlatformTraceTarget | None = None
        self.trace_targets: tuple[PlatformTraceTarget, ...] = ()

    async def close(self) -> None:
        await self.api.close()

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

    @classmethod
    def _parse_agent_info_prompt(cls, prompt: Any) -> str:
        """collection_content 是平台渲染后的完整消息；缺失时回退到 inline 的首条内容。"""
        if not isinstance(prompt, dict):
            raise PlatformError("prompt must be a mapping")
        messages = prompt.get("collection_content")
        if messages not in (None, []):
            return cls._parse_prompt({"content": messages})
        content = prompt.get("content")
        if isinstance(content, str):
            return content
        raise PlatformError("prompt must contain system/developer instructions only")

    @staticmethod
    def _parse_agent_info_mcps(raw_mcps: Any) -> dict[str, dict]:
        """按 mcp_code 收集可连接的 MCP；未就绪或没有地址的条目跳过。"""
        if raw_mcps is None:
            return {}
        if not isinstance(raw_mcps, list):
            raise PlatformError("invalid MCP configuration")
        seen: set[str] = set()
        servers: dict[str, dict] = {}
        for item in raw_mcps:
            if not isinstance(item, dict) or not isinstance(item.get("mcp_code"), str) or not item["mcp_code"]:
                raise PlatformError("invalid MCP configuration")
            code = item["mcp_code"]
            if code in seen:
                raise PlatformError("duplicate MCP configuration")
            seen.add(code)
            if item.get("status") != "ready" or not item.get("url"):
                logger.warning("Skipping MCP that is not ready: mcp_code=%s", code)
                continue
            server = {key: item[key] for key in ("url", "transport", "credential_type") if item.get(key) is not None}
            tools = item.get("selected_tools") or []
            if not isinstance(tools, list):
                raise PlatformError("invalid MCP configuration")
            names = [
                tool["tool_name"]
                for tool in tools
                if isinstance(tool, dict) and isinstance(tool.get("tool_name"), str) and tool["tool_name"]
            ]
            # is_selected_all=False 时无条件写入 selected_tools；空列表表示禁用全部工具（Fail-Closed）。
            if item.get("is_selected_all") is False:
                server["selected_tools"] = names
            servers[code] = server
        return servers

    async def _fetch_agent_info_with_retry(self, *, retry_draft_conflict: bool) -> dict:
        settings = self.settings
        delays = _DRAFT_CONFLICT_RETRY_DELAYS if (retry_draft_conflict and settings.version == "draft") else ()
        attempt = 0
        while True:
            try:
                return await self.api.agent_info(settings.agent_app_code, settings.version)
            except PlatformAPIError as exc:
                if exc.status_code != 409 or exc.api_code not in (None, "ABORTED") or attempt >= len(delays):
                    raise
                delay = delays[attempt]
                attempt += 1
                logger.warning(
                    "Agent Info draft conflict (HTTP 409); retrying in %.1fs (attempt=%d/%d, requested_generation=%s)",
                    delay,
                    attempt,
                    len(delays),
                    settings.generation,
                )
                await asyncio.sleep(delay)

    async def _authorized_agent_info(self, *, retry_draft_conflict: bool = False, rollback: bool = False) -> dict:
        settings = self.settings
        data = await self._fetch_agent_info_with_retry(retry_draft_conflict=retry_draft_conflict)
        if data.get("allowed_access") is not True:
            raise AccessRevoked("agent access is not authorized")
        if data.get("code") not in {settings.agent_code, settings.agent_app_code} or (
            data.get("app_code") != settings.agent_app_code
        ):
            raise PlatformError("agent identity mismatch")
        if settings.version == "draft" and settings.generation:
            actual_generation = data.get("config_generation")
            if (
                type(actual_generation) is not int
                or actual_generation < settings.generation
                or (not rollback and actual_generation != settings.generation)
            ):
                logger.warning(
                    "Agent Info draft generation mismatch: requested_generation=%s current_generation=%s",
                    settings.generation,
                    actual_generation if type(actual_generation) is int else None,
                )
                raise PlatformError("Agent Info draft generation does not match the requested configuration")
        elif settings.generation and settings.source_revision == published_revision(
            settings.version, settings.generation
        ):
            actual_generation = data.get("config_generation")
            if type(actual_generation) is not int or actual_generation != settings.generation:
                raise PlatformError("Agent Info published version does not match the requested configuration")
        return data

    @staticmethod
    def _fallback(model: dict, primary: str) -> str | None:
        candidate = model.get("fallback_model")
        if not candidate or candidate == primary:
            return None
        if not isinstance(candidate, str) or not SAFE_MODEL_CODE.fullmatch(candidate):
            raise PlatformError("invalid fallback model code")
        return candidate

    @staticmethod
    def _vision_capabilities(model_data: Any, prompt_setting: Any = None) -> tuple[bool, str | None]:
        """从 agent_info 的 model（或旧版 prompt_setting）读取主模型视觉能力与兜底视觉模型。"""
        sources = [src for src in (model_data, prompt_setting) if isinstance(src, dict)]
        support_vision = False
        for src in sources:
            support_upload = src.get("support_upload")
            if isinstance(support_upload, dict) and "vision" in support_upload:
                support_vision = bool(support_upload.get("vision"))
                break
        fallback_vision_model: str | None = None
        for src in sources:
            candidate = src.get("fallback_vision_model")
            if isinstance(candidate, str) and candidate.strip():
                cleaned = candidate.strip()
                if not SAFE_MODEL_CODE.fullmatch(cleaned):
                    raise PlatformError("invalid fallback vision model code")
                fallback_vision_model = cleaned
                break
        return support_vision, fallback_vision_model

    async def draft_fallback(self, primary: str) -> str | None:
        # 单改备选模型不改变草稿世代。仅在主请求失败时查当前草稿，不能跨世代拼装配置。
        data = await self._authorized_agent_info()
        model = data.get("model")
        if not isinstance(model, dict) or model.get("llm_code") != primary:
            return None
        return self._fallback(model, primary)

    async def verify_rollback_access(self) -> None:
        """用当前凭据复核权限，不将可变草稿重新渲染为回滚快照。"""
        if not self.settings._authorization:
            raise PlatformError("missing rollback authorization")
        data = await self._authorized_agent_info(rollback=True)
        if self.settings.version == "draft":
            previous = self.settings._authorization
            if not isinstance(previous, frozenset) or not previous.issubset(_draft_grants(data)):
                raise AccessRevoked("draft rollback authorization changed")
        elif _authorization_digest(data) != self.settings._authorization:
            raise PlatformError("rollback authorization changed")

    async def fetch_agent_info(self) -> Bundle:
        settings = self.settings
        self.trace_target = None
        self.trace_targets = ()
        data = await self._authorized_agent_info(retry_draft_conflict=True)
        settings._effective_config = effective_config(settings, data)
        prompt = self._parse_agent_info_prompt(data.get("prompt")) if settings.include_prompt else None
        servers = self._parse_agent_info_mcps(data.get("mcps"))
        names = list(servers) if settings.mcp_names is None else settings.mcp_names
        if not set(names) <= servers.keys():
            raise PlatformError("selected MCP is not bound to this agent")
        related = data.get("skills") or []
        if not isinstance(related, list):
            raise PlatformError("invalid Skill configuration")
        bound_by_id: dict[int, dict] = {}
        skills: list[dict] = []
        selected_items = []
        for item in related:
            if not isinstance(item, dict):
                raise PlatformError("invalid Skill configuration")
            if item.get("enabled") is False or item.get("is_enabled") is False:
                continue
            selected_items.append(item)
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
        for item in selected_items:
            skill_id = int(item["id"]) if item.get("id") is not None else None
            raw_version = settings.skill_versions.get(skill_id, "") if skill_id is not None else ""
            expected = raw_version.strip() if isinstance(raw_version, str) else ""
            skills.append(
                {
                    "id": skill_id,
                    "skill_code": item["skill_code"],
                    "version": expected,
                }
            )
        model_code = None
        fallback_model = None
        options = GenerationOptions()
        model_data = data.get("model") if isinstance(data.get("model"), dict) else {}
        support_vision, fallback_vision_model = self._vision_capabilities(model_data, data.get("prompt_setting"))
        uses_standard_platform_model = settings.platform_model or settings.hermes_platform_model
        if settings.openclaw_model_provider or uses_standard_platform_model:
            model_code = model_data.get("llm_code") if isinstance(model_data, dict) else None
            valid_engine = (
                (settings.engine == EngineType.OPENCLAW and not uses_standard_platform_model)
                if settings.openclaw_model_provider
                else (
                    settings.engine == EngineType.HERMES
                    if settings.hermes_platform_model and not settings.platform_model
                    else settings.engine in _STANDARD_PLATFORM_MODEL_ENGINES
                )
            )
            if not valid_engine or not isinstance(model_code, str) or not model_code.strip():
                raise PlatformError("platform model selection requires a bound model")
            if not SAFE_MODEL_CODE.fullmatch(model_code):
                raise PlatformError("invalid platform model code")
            fallback_model = self._fallback(model_data, model_code)
            options = GenerationOptions.model_validate(model_data)
        self.trace_targets = parse_platform_trace_targets(data.get("otel_info"))
        self.trace_target = self.trace_targets[0] if self.trace_targets else None
        generation = data.get("config_generation") if data.get("runtime_mcp") is True else None
        if data.get("runtime_mcp") is True and (type(generation) is not int or generation < 1):
            raise PlatformError("runtime MCP requires a valid config generation")
        knowledge, summary = knowledge_options(data) if generation else ({}, "")
        raw_agent_id = data.get("id")
        if raw_agent_id is None:
            raw_agent_id = data.get("agent_id")
        if type(raw_agent_id) is int and raw_agent_id > 0:
            agent_id = str(raw_agent_id)
        elif isinstance(raw_agent_id, str) and raw_agent_id.strip():
            agent_id = raw_agent_id.strip()
        else:
            agent_id = None
        raw_agent_name = data.get("name") or data.get("agent_name")
        agent_name = raw_agent_name.strip() if isinstance(raw_agent_name, str) and raw_agent_name.strip() else None
        raw_agent_type = data.get("agent_type") or data.get("type")
        agent_type = raw_agent_type.strip() if isinstance(raw_agent_type, str) and raw_agent_type.strip() else None
        raw_catalogue = data.get("service_catalogue")
        service_catalogue = raw_catalogue.strip() if isinstance(raw_catalogue, str) and raw_catalogue.strip() else None
        raw_updated_by = data.get("updated_by")
        updated_by = raw_updated_by.strip() if isinstance(raw_updated_by, str) and raw_updated_by.strip() else None
        raw_description = data.get("description")
        agent_description = raw_description.strip() if isinstance(raw_description, str) else None
        settings._authorization = _draft_grants(data) if settings.version == "draft" else _authorization_digest(data)
        return Bundle(
            runtime_generation=generation,
            runtime_knowledge=knowledge,
            knowledge_summary=summary,
            runtime_tools=any(item.get("type") == "tool" for item in data.get("resources", []))
            if "resources" in data
            else True,
            model_code=model_code,
            fallback_model=fallback_model,
            support_vision=support_vision,
            fallback_vision_model=fallback_vision_model,
            generation_options=options,
            agent_code=settings.agent_code,
            agent_id=agent_id,
            agent_name=agent_name,
            agent_type=agent_type,
            service_catalogue=service_catalogue,
            updated_by=updated_by,
            agent_description=agent_description,
            version=settings.version,
            framework_system_prompt=data.get("framework_system_prompt"),
            prompt=prompt,
            mcp_servers={name: self.prepare_mcp(servers[name]) for name in names},
            skills=skills,
        )

    async def fetch(self) -> Bundle:
        settings = self.settings
        if self.preview_config is None:
            return await self.fetch_agent_info()
        self.trace_target = None
        self.trace_targets = ()
        data = self.preview_config
        if data.get("allowed_access") is not True:
            raise AccessRevoked("agent access is not authorized")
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
            skill = await self.api.skill_detail(skill_id, expected, settings.version)
            if skill.get("id") != skill_id or skill.get("version") != expected:
                raise PlatformError("Skill identity/version mismatch")
            skills.append(skill)
        model_code = None
        if settings.openclaw_model_provider:
            model_code = (data.get("prompt_setting") or {}).get("llm_code")
            expected_engine = "hermes" if settings.hermes_platform_model else "openclaw"
            if (
                settings.engine != expected_engine
                or (settings.hermes_platform_model and settings.openclaw_model_provider)
                or not isinstance(model_code, str)
                or not model_code.strip()
            ):
                raise PlatformError("platform model selection requires a bound model")
            if not SAFE_MODEL_CODE.fullmatch(model_code):
                raise PlatformError("invalid platform model code")
        prompt_setting = data.get("prompt_setting") if isinstance(data.get("prompt_setting"), dict) else {}
        support_vision, fallback_vision_model = self._vision_capabilities(data.get("model"), prompt_setting)
        return Bundle(
            model_code=model_code,
            support_vision=support_vision,
            fallback_vision_model=fallback_vision_model,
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
            allowed = {
                origin(self.settings.endpoint, allow_http=True),
                *(origin(url, allow_http=True) for url in self.settings.mcp_auth_origins),
            }
            if origin(server.get("url", ""), allow_http=True) not in allowed:
                raise PlatformError("MCP credential destination is not explicitly allowed")
            headers = {
                key: value
                for key, value in headers.items()
                if key.lower() not in {"x-bkapi-authorization", "x-bk-tenant-id"}
            }
            headers["X-Bk-Tenant-Id"] = self.settings.tenant_id
            headers["X-Bkapi-Authorization"] = json.dumps(
                {
                    "access_token": "${ACCESS_TOKEN}"
                    if self.settings.engine == "hermes"
                    else self.settings.access_token.get_secret_value()
                }
            )
        if any("{{" in value or "bk_app_secret" in value for value in headers.values()):
            raise PlatformError("unresolved or privileged MCP credentials are not allowed")
        server["headers"] = headers
        return server

    async def download_bound_skill(self, skill: dict, span: trace.Span) -> bytes:
        skill_id = skill.get("id")
        if not isinstance(skill_id, int) or skill_id <= 0:
            raise PlatformError("Skill id required for download")
        pinned_version = skill.get("version").strip() if isinstance(skill.get("version"), str) else ""
        detail = await self.api.download_bound_skill(
            skill_id, self.settings.version, span=span, version=pinned_version or None
        )
        if any(detail.get(key) != skill[key] for key in ("id", "skill_code")) or (
            pinned_version and detail.get("version") != pinned_version
        ):
            raise PlatformError("Skill download identity mismatch")
        resolved_version = detail.get("version")
        if isinstance(resolved_version, str) and resolved_version.strip():
            skill["version"] = resolved_version.strip()
        download_url = detail.get("download_url")
        if isinstance(download_url, str) and download_url.strip():
            content = await self.api.download_temporary_bytes(download_url.strip())
            return self._verified_content(detail, content)
        encoded = detail.get("archive_base64")
        if not isinstance(encoded, str) or not encoded:
            raise PlatformError("Skill archive missing")
        try:
            content = base64.b64decode(encoded, validate=True)
        except ValueError:
            raise PlatformError("Invalid Skill archive encoding") from None
        return self._verified_content(detail, content)

    async def download(self, skill: dict) -> bytes:
        content = await self.api.download_bytes(skill.get("url", ""))
        return self._verified_content(skill, content)

    @staticmethod
    def _verified_content(skill: dict, content: bytes) -> bytes:
        digest = skill.get("file_md5")
        if not isinstance(digest, str) or hashlib.md5(content, usedforsecurity=False).hexdigest() != digest.lower():
            raise PlatformError("Skill checksum missing or mismatched")
        return content
