"""复用当前沙箱的托管 Gateway。配置代次和 ACP 连接的生命周期仍然独立。"""

import asyncio
import hashlib
import json
from contextlib import AsyncExitStack
from pathlib import Path

from opentelemetry import trace

from .gateway import _wait_ready, managed_gateway, refresh_prompts
from .spec import observer_revision
from ...packages.inherited_gateway import InheritedGateway
from ...telemetry.startup import startup_span

tracer = trace.get_tracer(__name__)


def _identity(command, home, cwd, env, snapshot):
    # config.yaml 含当前模型和 MCP 代理地址。仅 SOUL 变化可以由原生刷新机制处理。
    identity = [command, str(home), str(cwd), env, snapshot.skill_versions, observer_revision()]
    digest = hashlib.sha256(json.dumps(identity, sort_keys=True).encode())
    digest.update((snapshot.path / "config.yaml").read_bytes())
    return digest.hexdigest()


class HermesGateway:
    def __init__(self):
        self.stack = AsyncExitStack()
        self.process: asyncio.subprocess.Process | InheritedGateway | None = None
        self.identity = ""
        self.prompt = ""
        self.adopted = False

    @property
    def live(self):
        return self.process is not None and self.process.returncode is None

    def export(self):
        return dict(engine="hermes", pid=self.process.pid, identity=self.identity, prompt=self.prompt)

    @classmethod
    def adopt(cls, data):
        if data.get("engine") != "hermes":
            raise ValueError("unexpected Hermes handoff")
        gateway = cls()
        gateway.identity, gateway.prompt = data["identity"], data["prompt"]
        gateway.process = InheritedGateway(data["pid"])
        gateway.stack.push_async_callback(gateway.process.close)
        gateway.adopted = True
        return gateway

    async def close(self):
        await self.stack.aclose()
        self.process = None
        self.adopted = False
        self.identity = self.prompt = ""

    async def prepare(self, command, home: Path, cwd, env, snapshot):
        identity = _identity(command, home, cwd, env, snapshot)
        soul = snapshot.path / "SOUL.md"
        prompt = hashlib.sha256(soul.read_bytes() if soul.exists() else b"").hexdigest()
        # 已排空旧轮次。MCP 路由持有代次专属令牌和端口，只能由新进程重新加载。
        if not self.live or identity != self.identity or snapshot.mcp_routes:
            await self.close()
        try:
            if (home / "state.db").is_file() and (not self.live or prompt != self.prompt):
                with startup_span(tracer, "hermes.prompt.refresh"):
                    await refresh_prompts(command[0], cwd, env)
            with startup_span(tracer, "hermes.gateway.ready") as span:
                if self.live:
                    try:
                        async with asyncio.timeout(1):
                            await _wait_ready(self.process, home)
                    except (TimeoutError, RuntimeError, ValueError):
                        # 只关闭本进程拥有的子进程。不可根据卷上的 PID 杀进程。
                        await self.close()
                if self.live:
                    mode = "gateway_adopt" if self.adopted else "hot_reload"
                else:
                    mode = "startup"
                    self.process = await self.stack.enter_async_context(
                        managed_gateway(command, home=home, cwd=cwd, environment=env)
                    )
                span.set_attribute("aidev.config.mode", mode)
            self.identity, self.prompt = identity, prompt
            self.adopted = False
            return self.process
        except BaseException:
            # 刷新结果未知时禁止把旧进程交给回滚代次。
            await self.close()
            raise
