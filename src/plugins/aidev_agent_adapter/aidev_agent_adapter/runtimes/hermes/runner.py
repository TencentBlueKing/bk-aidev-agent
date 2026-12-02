"""Hermes Runtime 启动器：同步配置快照并通过 ACP 桥接运行常驻 Runner 或单轮推理。"""

import json
import os
import shutil
import uuid
from contextlib import AsyncExitStack
from pathlib import Path

from ..base import RuntimeLauncher
from ...api.platform import PlatformClient
from ...enums import EngineType
from ...packages.storage import private_directory
from ...protocols.models import load_settings
from ...services.adapter import Adapter
from ...services.config_sync import ConfigSynchronizer
from ...services.runner import serve_runner
from ...telemetry.otel import configure_adapter_otel, configure_relay_otel, platform_engine_export


async def run(config: Path, prompt: str | None) -> None:
    settings = load_settings(config)
    if settings.engine != EngineType.HERMES or (prompt is not None and not prompt.strip()):
        raise ValueError("expected a Hermes profile and a nonempty prompt")
    binary = shutil.which("hermes")
    if not binary:
        raise RuntimeError("install hermes in the sandbox first")

    otel_providers = None
    if os.environ.get("OTEL_EXPORTER_OTLP_ENDPOINT"):
        otel_providers = configure_adapter_otel()
    elif prompt is None:
        otel_providers = configure_relay_otel()

    client = PlatformClient(settings)
    preview = os.environ.pop("AIDEV_PREVIEW_CONFIG", None) if prompt is None else None
    if preview is not None and settings.config_source != "agent_info":
        client.preview_config = json.loads(preview)
    try:
        snapshot = await ConfigSynchronizer(settings, client).sync()
    finally:
        await client.close()
    if prompt is None:
        os.environ.pop("AIDEV_ACCESS_TOKEN", None)

    settings.engine_env.update(
        {
            "PATH": os.environ["PATH"],
            "HOME": str(private_directory(settings.root / "engine-home")),
        }
    )
    settings.command = settings.command or [binary, "acp"]

    async with AsyncExitStack() as stack:
        for provider in otel_providers or ():
            stack.callback(provider.shutdown)
        await stack.enter_async_context(platform_engine_export(client.trace_target))
        adapter = await stack.enter_async_context(Adapter(settings, snapshot))
        if prompt is None:
            await serve_runner(
                adapter,
                os.environ["CHANNEL_RUNNER_URL"],
                Path(os.environ["CHANNEL_RUNNER_TICKET_FILE"]),
                os.environ["SANDBOX_ID"],
            )
            return
        run_id = uuid.uuid4().hex
        await adapter.submit(run_id, uuid.uuid4().hex, prompt)
        async for item in adapter.events(run_id):
            print(json.dumps(item["event"], ensure_ascii=False), flush=True)
            if item["event"]["type"] == "RUN_ERROR":
                raise RuntimeError("Hermes run failed")


class HermesLauncher(RuntimeLauncher):
    engine = EngineType.HERMES

    async def run(self, config: Path, prompt: str | None) -> None:
        await run(config, prompt)
