"""在两次 Runner 注册之间保留 Gateway，确认运行态已切换后才允许接单。"""

from __future__ import annotations

import asyncio
import logging
import math
import os
import shutil
import tempfile
import time
from contextlib import AsyncExitStack
from pathlib import Path
from typing import TYPE_CHECKING

from opentelemetry import trace

from .gateway_client import open_gateway_connection
from ...packages.inherited_gateway import InheritedGateway
from ...packages.isolation import grant_engine_readonly_access
from ...packages.storage import atomic_write_private
from ...telemetry.startup import startup_span

if TYPE_CHECKING:
    from ...services.config_sync import Snapshot

logger = logging.getLogger(__name__)
tracer = trace.get_tracer(__name__)
RELOAD_TIMEOUT = 60.0


def _reload_timeout() -> float:
    """Adapter 环境变量 AIDEV_OPENCLAW_RELOAD_TIMEOUT_SECONDS=5 可恢复旧预算。

    默认 60 秒，覆盖连接至断开的整个确认过程。外层启动超时和各 RPC 自身的限制仍可提前终止等待。
    """
    try:
        value = float(os.environ.get("AIDEV_OPENCLAW_RELOAD_TIMEOUT_SECONDS", RELOAD_TIMEOUT))
    except ValueError:
        return RELOAD_TIMEOUT
    return value if math.isfinite(value) and value > 0 else RELOAD_TIMEOUT


class _ReloadStages:
    """仅记录固定阶段和结果，整个轮询只计时一次。"""

    def __init__(self, span: trace.Span):
        self.span = span
        self.stage = "connect"
        self.started = time.monotonic()

    def finish(self, result: str) -> None:
        elapsed = round((time.monotonic() - self.started) * 1000, 2)
        key = f"aidev.reload.{self.stage}"
        self.span.set_attribute(f"{key}.duration_ms", elapsed)
        self.span.set_attribute(f"{key}.result", result)
        log = logger.warning if result in {"timeout", "error", "process_exited"} else logger.info
        log("OpenClaw reload stage=%s result=%s duration_ms=%s", self.stage, result, elapsed)
        if result in {"timeout", "error", "process_exited", "cancelled"}:
            self.span.set_attribute("aidev.reload.failed_stage", self.stage)
            self.span.set_attribute("aidev.reload.result", result)
            if result != "cancelled":
                self.span.set_status(trace.StatusCode.ERROR, result)

    def advance(self, stage: str, result: str = "success") -> None:
        self.finish(result)
        self.stage = stage
        self.started = time.monotonic()


async def _ignore_update(_session, _event):
    # 重载前已排空会话。这条临时连接仅处理控制请求。
    pass


class ResidentGateway:
    """只跨代保留引擎进程。模型、MCP 代理和 Runner 身份仍按代次重新绑定。"""

    def __init__(self, root: Path, port: int):
        self.root = root
        self.port = port
        self.stack = AsyncExitStack()
        self.process: asyncio.subprocess.Process | InheritedGateway | None = None
        self.adopted = False
        self._environment: dict[str, str] = {}
        self._skills = ()
        self.switch_started = False
        self._path: Path | None = None

    @property
    def live(self) -> bool:
        return self.process is not None and self.process.returncode is None

    @property
    def token(self) -> str:
        return self._environment["OPENCLAW_GATEWAY_TOKEN"]

    def export(self):
        return dict(
            pid=self.process.pid,
            root=str(self.root),
            port=self.port,
            path=str(self._path),
            environment=self._environment,
            skills=self._skills,
        )

    @classmethod
    def adopt(cls, data):
        resident = cls(Path(data["root"]), data["port"])
        path = Path(data["path"])
        if (
            path.parent.parent != resident.root
            or not path.parent.name.startswith("gateway-")
            or path.name != "openclaw.json"
            or path.parent.is_symlink()
            or path.is_symlink()
        ):
            raise ValueError("invalid resident configuration")
        resident._path = path
        resident._environment = data["environment"]
        resident._skills = tuple(tuple(item) for item in data["skills"])
        resident.process = InheritedGateway(data["pid"])
        resident.stack.callback(shutil.rmtree, path.parent, ignore_errors=True)
        resident.stack.push_async_callback(resident.process.close)
        resident.adopted = True
        return resident

    async def close(self) -> None:
        self.adopted = False
        self.process = None
        self._path = None
        self._environment.clear()
        await self.stack.aclose()

    def _publish(self, content: bytes) -> None:
        # openclaw.json 渲染后还要替换 MCP 代理地址。只让原生 watcher 看见最终的只读文件。
        assert self._path is not None
        stage = self._path.with_suffix(".next")
        atomic_write_private(stage, content)
        grant_engine_readonly_access(stage, boundary=self.root)
        stage.replace(self._path)

    async def prepare(self, snapshot: Snapshot, env: dict[str, str], *, rollback: bool) -> bool:
        """返回 True 表示原进程已确认新配置。否则先停止旧进程，再准备常规启动。"""
        assert snapshot.engine_config is not None
        content = snapshot.engine_config.read_bytes()
        process = self.process
        with startup_span(tracer, "openclaw.gateway.reload") as span:
            if process is None:
                reason = "no_process"
            elif process.returncode is not None:
                reason = "process_exited"
            elif rollback:
                reason = "rollback"
            elif env != self._environment:
                reason = "environment_changed"
            else:
                reason = None

            if reason:
                span.set_attribute("aidev.reload.result", "skipped")
                span.set_attribute("aidev.reload.skip_reason", reason)
                logger.info("OpenClaw reload skipped reason=%s", reason)
            else:
                timeout = _reload_timeout()
                span.set_attribute("aidev.reload.timeout_seconds", timeout)
                stages = _ReloadStages(span)
                try:
                    async with asyncio.timeout(timeout):
                        await self._refresh(content, snapshot, stages)
                except asyncio.CancelledError:
                    stages.finish("cancelled")
                    raise
                except TimeoutError:
                    stages.finish("timeout")
                except Exception:
                    stages.finish("error")
                else:
                    if process.returncode is None:
                        stages.finish("success")
                        span.set_attribute("aidev.reload.result", "success")
                        self._skills = snapshot.skill_versions
                        return True
                    stages.advance("process_check")
                    stages.finish("process_exited")

        await self.close()
        directory = self.stack.enter_context(tempfile.TemporaryDirectory(prefix="gateway-", dir=self.root))
        self._path = Path(directory) / "openclaw.json"
        grant_engine_readonly_access(Path(directory), boundary=self.root)
        self._environment = env.copy()
        self._skills = snapshot.skill_versions
        self._publish(content)
        env["OPENCLAW_CONFIG_PATH"] = str(self._path)
        return False

    async def _refresh(self, content: bytes, snapshot: Snapshot, stages: _ReloadStages) -> None:
        assert self._path is not None
        async with open_gateway_connection(
            port=self.port, token=self._environment["OPENCLAW_GATEWAY_TOKEN"], on_update=_ignore_update
        ) as (client, _):
            stages.advance("config_get")
            previous = await client.applied_config_hash()
            if not previous:
                raise RuntimeError("Gateway has no confirmed configuration")
            stages.advance("wait_applied")
            changed = self._path.read_bytes() != content
            if changed:
                self._publish(content)
                # config.get 在 watcher 收到通知前可能仍返回上一份已应用的缓存。
                while True:
                    current = await client.applied_config_hash()
                    if current and current != previous:
                        break
                    await asyncio.sleep(0.1)
            stages.advance("skills_status", "success" if changed else "skipped_unchanged")
            refresh = self._skills != snapshot.skill_versions
            if refresh:
                await client.refresh_skills(snapshot.path)
            stages.advance("disconnect", "success" if refresh else "skipped_unchanged")
