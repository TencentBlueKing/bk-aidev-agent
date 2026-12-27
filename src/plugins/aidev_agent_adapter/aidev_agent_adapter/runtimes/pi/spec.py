"""Pi Coding Agent 配置布局与快照渲染规范。"""

import json
from pathlib import Path
from typing import Any

from ..base import RuntimeSpec, validate_mcp_server
from ...enums import EngineType
from ...packages.storage import write_private
from ...protocols.models import Bundle, Settings
from ...services.builtin_mcp import BUILTIN_NAME


class PiSpec(RuntimeSpec):
    engine = EngineType.PI

    def managed_files(self) -> list[str]:
        return ["models.json", "settings.json", "mcp.json", "AGENTS.md", "skills"]

    def prompt_path(self, stage: Path) -> Path:
        return stage / "AGENTS.md"

    def skills_dir(self, stage: Path) -> Path:
        return stage / "skills"

    def snapshot_environment(self, path: Path, engine_config: Path | None = None) -> dict[str, str]:
        del engine_config
        return {"PI_CODING_AGENT_DIR": str(path)}

    def render_mcp(self, servers: dict[str, dict[str, Any]]) -> dict[str, dict[str, Any]]:
        result: dict[str, dict[str, Any]] = {}
        for name, server in servers.items():
            url, transport, headers, selected = validate_mcp_server(name, server)
            normalized_transport = "sse" if transport == "sse" else "streamable-http"
            # 保留 HTTP/SSE 配置与白名单，内置 MCP 由 aidev-context.js 注册，headers 仅在内存供本地 mcp_proxy 注入。
            entry: dict[str, Any] = {
                "url": url,
                "transport": normalized_transport,
                "headers": headers,
            }
            if selected is not None:
                if not selected:
                    entry["enabled"] = False
                else:
                    entry["selectedTools"] = list(selected)
            result[name] = entry
        return result

    def render_config(
        self,
        stage: Path,
        final: Path,
        settings: Settings,
        bundle: Bundle,
        mcp_servers: dict[str, dict[str, Any]],
        shared: Path | None,
    ) -> None:
        del final, shared
        config = json.loads(json.dumps(settings.native_config))

        # 外部 MCP 均经 Adapter 本地回环 mcp_proxy 转发，不把凭据写入磁盘配置；
        # 内置 aidev_runtime 仅由 aidev-context.js 通过 AIDEV_PI_BUILTIN_MCP 加载，避免重复注册与双握手。
        sanitized_mcp = {
            name: {key: value for key, value in server.items() if key != "headers"}
            for name, server in mcp_servers.items()
            if name != BUILTIN_NAME
        }
        write_private(stage / "mcp.json", json.dumps({"mcpServers": sanitized_mcp}, ensure_ascii=False, indent=2))

        models_doc: dict[str, Any] = {}
        settings_doc: dict[str, Any] = {}
        if isinstance(config.get("models"), dict):
            models_doc = config["models"]
        if isinstance(config.get("settings"), dict):
            settings_doc = config["settings"]
        settings_doc.setdefault("enableInstallTelemetry", False)

        if settings.platform_model or settings.hermes_platform_model:
            if not bundle.model_code:
                raise ValueError("Pi requires a bound platform model")
            providers = models_doc.get("providers")
            bkaidev = providers.get("bkaidev") if isinstance(providers, dict) else None
            if not isinstance(bkaidev, dict) or not bkaidev.get("baseUrl"):
                raise ValueError("Pi platform model requires models.providers.bkaidev.baseUrl configuration")
            # Pi 未声明 input 时默认为纯文本，会将 RPC 图片替换为占位符。
            bkaidev["models"] = [
                {
                    "id": bundle.model_code,
                    "name": bundle.model_code,
                    "input": ["text", "image"] if bundle.support_vision else ["text"],
                }
            ]
            settings_doc["defaultProvider"] = "bkaidev"
            settings_doc["defaultModel"] = bundle.model_code

        write_private(stage / "models.json", json.dumps(models_doc, ensure_ascii=False, indent=2))
        write_private(stage / "settings.json", json.dumps(settings_doc, ensure_ascii=False, indent=2))
