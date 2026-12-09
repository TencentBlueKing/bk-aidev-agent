"""Hermes Runtime 启动器：同步配置快照并通过 ACP 桥接运行常驻 Runner 或单轮推理。"""

import os
from contextlib import AsyncExitStack
from pathlib import Path

from .model_proxy import (
    SESSION_HEADER,
    HermesModelProxy,
    ModelRoute,
    model_proxy_port,
    serve_model_proxy,
    upstream_chat_url,
)
from ..runner_base import BaseRuntimeRunner, Prepared
from ...enums import EngineType
from ...protocols.models import Settings
from ...services.adapter import Adapter
from ...services.config_sync import Snapshot
from ...services.proxies import CredentialStore
from ...services.runner import serve_runner


def _configure_proxy_profile(settings: Settings, address: str) -> None:
    settings.native_config["model"] = {"provider": "custom:bkaidev", "default": "unused"}
    settings.native_config["providers"] = {
        "bkaidev": {
            "api": address,
            "transport": "chat_completions",
            "discover_models": False,
            "session_affinity_header": SESSION_HEADER,
        },
    }
    # No secret token or env substitution for platform credentials reaches the Hermes child.
    settings.engine_env.pop("AIDEV_HERMES_MODEL_TOKEN", None)
    settings.engine_env.pop("AIDEV_HERMES_APP_AUTH", None)


class HermesLauncher(BaseRuntimeRunner):
    engine = EngineType.HERMES
    binary_name = "hermes"
    display_name = "Hermes"
    forward_tls_env = False

    def configure_proxy_profile(self, settings: Settings, address: str) -> None:
        _configure_proxy_profile(settings, address)

    def prepare_environment(self, settings: Settings, binary: str) -> None:
        super().prepare_environment(settings, binary)
        if os.environ.get("AIDEV_HERMES_MANAGED_GATEWAY") == "1":
            settings.hermes_gateway_command = [
                binary,
                "gateway",
                "run",
                "--quiet",
                "--no-supervise",
                "--external-supervisor",
            ]

    async def setup_model_proxy(self, stack: AsyncExitStack, settings: Settings) -> HermesModelProxy | None:
        if not self.uses_platform_model(settings):
            return None
        if settings.config_source != "agent_info":
            raise ValueError("Hermes platform model requires Agent Info")
        proxy, address = await stack.enter_async_context(
            serve_model_proxy(upstream_chat_url(settings), model_proxy_port(settings))
        )
        self.configure_proxy_profile(settings, address)
        return proxy

    def create_adapter(self, settings: Settings, snapshot: Snapshot):
        return Adapter(settings, snapshot)

    def build_model_route(self, settings: Settings, snapshot: Snapshot, adapter, store: CredentialStore) -> ModelRoute:
        if not snapshot.model_code:
            raise ValueError("Hermes requires a bound platform model")
        return ModelRoute(
            settings,
            snapshot.model_code,
            adapter.runtime.trace_parent,
            token_provider=store,
            extra_headers={"X-Model-Name": snapshot.model_code},
        )

    async def serve_resident(
        self,
        adapter,
        *,
        receipt: dict,
        gateway_ready_ms: int | None,
        startup_trace: dict[str, str],
        on_credential_refresh,
    ) -> dict | None:
        return await serve_runner(
            adapter,
            os.environ["CHANNEL_RUNNER_URL"],
            Path(os.environ["CHANNEL_RUNNER_TICKET_FILE"]),
            os.environ["SANDBOX_ID"],
            receipt=receipt,
            gateway_ready_ms=gateway_ready_ms,
            startup_trace=startup_trace,
            on_credential_refresh=on_credential_refresh,
        )

    async def run_supervisor(
        self,
        settings: Settings,
        preview: dict | None,
        binary: str,
        prompt: str | None,
        *,
        model_proxy: HermesModelProxy | None = None,
        credential_store: CredentialStore | None = None,
    ) -> None:
        await supervise(settings, preview, model_proxy, prompt, credential_store=credential_store)


_LAUNCHER = HermesLauncher()


async def _prepare(settings: Settings, preview: dict | None) -> Prepared:
    return await _LAUNCHER.sync_snapshot(settings, preview)


async def _generation(
    settings: Settings,
    prepared: Prepared,
    proxy: HermesModelProxy | None,
    carrier: dict[str, str],
    receipt: dict,
    prompt: str | None,
    credential_store: CredentialStore | None = None,
) -> dict | None:
    return await _LAUNCHER.run_generation_with_prepared(
        settings,
        prepared,
        proxy,
        carrier,
        receipt,
        prompt,
        credential_store=credential_store,
    )


async def supervise(
    settings: Settings,
    preview: dict | None,
    proxy: HermesModelProxy | None,
    prompt: str | None,
    *,
    credential_store: CredentialStore | None = None,
) -> None:
    await _LAUNCHER.supervise_standard(
        settings,
        preview,
        proxy,
        prompt,
        credential_store=credential_store,
        prepare_fn=_prepare,
        generation_fn=_generation,
    )


async def run(config: Path, prompt: str | None) -> None:
    await _LAUNCHER.run(config, prompt)
