"""独立插件的启动配置和平台资源契约。"""

import hashlib
import json
import os
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, PrivateAttr, SecretStr, field_validator

from ..enums import EngineType


def gateway_headers(app_code: str, tenant_id: str, access_token: str, app_secret: str = "") -> dict[str, str]:
    auth = {"bk_app_code": app_code, "access_token": access_token}
    if app_secret:
        auth["bk_app_secret"] = app_secret
    return {"X-Bkapi-Authorization": json.dumps(auth), "X-Bk-Tenant-Id": tenant_id}


class ReloadConfiguration(BaseModel):
    credential_version: int | None = Field(default=None, ge=1, strict=True)
    revision: str = Field(pattern=r"^[0-9a-f]{64}$")
    generation: int = Field(gt=0, strict=True)
    agent_version: str | None = Field(default=None, min_length=1, max_length=64, pattern=r"^[^\s/\\]+$")
    mcp: dict = Field(default_factory=dict)
    access_token: str = Field(min_length=1, repr=False)
    proof: str = Field(min_length=1, repr=False)

    def for_runner(self, current_version: str) -> dict[str, Any]:
        # 老调试帧未带版本。正式重载必须绑定发布版本，禁止跨草稿和正式配置切换。
        version = self.agent_version
        if current_version == "draft":
            if version not in (None, "draft"):
                raise ValueError("unexpected published config for debug runner")
        elif not version or version == "draft" or self.revision != published_revision(version, self.generation):
            raise ValueError("invalid published configuration")
        return self.model_dump(exclude_none=True)


def published_revision(version: str, generation: int) -> str:
    return hashlib.sha256(f"agent-info:{version}:{generation}".encode()).hexdigest()


USER_VOLUME = Path("/app/.storage/user")


class Settings(BaseModel):
    _credential_version: int = PrivateAttr(default=0)
    _authorization: str | frozenset[str] | None = PrivateAttr(default=None)
    _effective_config: dict[str, str] | None = PrivateAttr(default=None)
    model_config = ConfigDict(extra="forbid")

    endpoint: str
    agent_code: str
    # 当前平台 agent/{agent_code} 路径实际按 app_code 查询，不能隐式等同业务 code。
    agent_app_code: str
    tenant_id: str
    access_token: SecretStr
    app_secret: SecretStr = SecretStr("")
    subject_id: str = ""
    version: str = Field(min_length=1)
    engine: EngineType
    config_source: Literal["agent_info"] = "agent_info"
    mounted_storage: bool = False
    ephemeral_state: bool = False
    source_revision: str = Field(default="", pattern=r"^(?:[0-9a-f]{64})?$")
    generation: int = Field(default=0, ge=0)
    root: Path
    mcp_names: list[str] | None = None
    skill_ids: list[int] | None = None
    skill_versions: dict[int, str] = Field(default_factory=dict)
    include_prompt: bool = True
    download_origins: list[str] = Field(default_factory=list)
    mcp_auth_origins: list[str] = Field(default_factory=list)
    # 兼容历史配置字段：下载链路已取消大小限制，保留字段避免 extra="forbid" 拒绝旧配置。
    max_download_bytes: int | None = Field(default=None, gt=0)
    max_pending_runs: int = Field(default=32, ge=1)
    poll_seconds: float = Field(default=60, ge=1)
    prompt_timeout: float = Field(default=300, gt=0)
    command: list[str] | None = Field(default=None, min_length=1)
    # 子进程仅继承明确的引擎环境；不继承 Adapter 的平台身份。
    engine_env: dict[str, str] = Field(default_factory=dict, repr=False)
    # Enable platform model selection for a deployment-owned OpenClaw provider.
    openclaw_model_provider: str | None = Field(default=None, pattern=r"^[a-zA-Z0-9_-]+$")
    platform_model: bool = False
    hermes_platform_model: bool = False
    hermes_gateway_command: list[str] | None = Field(default=None, min_length=1)
    native_config: dict[str, Any] = Field(default_factory=dict, repr=False)

    @property
    def persistent_sessions(self) -> bool:
        return (
            self.mounted_storage
            and self.config_source == "agent_info"
            and not self.ephemeral_state
            and self.version != "draft"
        )

    @property
    def state_root(self) -> Path:
        return USER_VOLUME if self.persistent_sessions else self.root

    @property
    def journal_path(self) -> Path:
        return self.root / "journal"

    def gateway_headers(self) -> dict[str, str]:
        return gateway_headers(
            self.agent_app_code,
            self.tenant_id,
            self.access_token.get_secret_value(),
            self.app_secret.get_secret_value(),
        )

    @property
    def identity(self) -> str:
        """持久化存储身份：仅绑定不可变业务坐标，不耦合易轮换的 access_token。"""
        parts = [
            self.endpoint.rstrip("/"),
            self.tenant_id,
            self.agent_code,
            self.agent_app_code,
            self.engine,
        ]
        if self.subject_id:
            parts.append(self.subject_id)
        return hashlib.sha256(json.dumps(parts).encode("utf-8")).hexdigest()

    @field_validator("agent_code", "agent_app_code", "tenant_id", "version")
    @classmethod
    def nonempty(cls, value: str) -> str:
        if not value.strip() or any(c in value for c in "\r\n\x00"):
            raise ValueError("identity/version must be nonempty and single-line")
        return value


class GenerationOptions(BaseModel):
    """只保存在本代内存快照，未指定的参数沿用引擎请求。"""

    model_config = ConfigDict(frozen=True, strict=True)

    temperature: float | None = Field(default=None, ge=0, le=2)
    max_tokens: int | None = Field(default=None, gt=0)


class Bundle(BaseModel):
    runtime_knowledge: dict[str, Any] = Field(default_factory=dict, repr=False)
    knowledge_summary: str = Field(default="", repr=False)
    runtime_tools: bool = True
    runtime_generation: int | None = Field(default=None, strict=True, gt=0)
    generation_options: GenerationOptions = Field(default_factory=GenerationOptions)
    agent_code: str
    agent_id: str | None = None
    agent_name: str | None = None
    agent_type: str | None = None
    service_catalogue: str | None = None
    updated_by: str | None = None
    agent_description: str | None = None
    version: str
    model_code: str | None = None
    fallback_model: str | None = None
    support_vision: bool = False
    fallback_vision_model: str | None = None
    framework_system_prompt: str | None = Field(default=None, repr=False)
    prompt: str | None = None
    mcp_servers: dict[str, dict[str, Any]] = Field(default_factory=dict, repr=False)
    skills: list[dict[str, Any]] = Field(default_factory=list, repr=False)


def load_settings(path: Path, *, session_token: str | None = None) -> Settings:
    """从本地 JSON 配置文件加载 Settings，并从环境变量注入平台凭据。"""
    data = json.loads(path.read_text(encoding="utf-8"))
    data["access_token"] = os.environ["AIDEV_ACCESS_TOKEN"] if session_token is None else session_token
    data["app_secret"] = os.environ.get("AIDEV_APP_SECRET", "")
    settings = Settings.model_validate(data)
    if os.environ.get("AIDEV_ADAPTER_SUPERVISED") == "1" and os.environ.get("AIDEV_HANDOFF_ID"):
        settings._credential_version = int(os.environ["AIDEV_CREDENTIAL_VERSION"])
        if settings._credential_version < 1:
            raise ValueError("invalid credential version")
    return settings
