"""在两次 Runner 注册之间保留 Gateway，确认运行态已切换后才允许接单。"""

import asyncio
import logging
import os
import shutil
import signal
import tempfile
from contextlib import AsyncExitStack
from pathlib import Path

from .gateway_client import open_gateway_connection
from ...packages.isolation import grant_engine_readonly_access
from ...packages.storage import atomic_write_private
from ...services.config_sync import Snapshot

logger = logging.getLogger(__name__)
RELOAD_TIMEOUT = 5.0


async def _ignore_update(_session, _event):
    # 重载前已排空会话。这条临时连接仅处理控制请求。
    pass


class InheritedGateway:
    """exec 保留父子关系，但原事件循环的 Process 句柄已失效。只接管直接子进程。"""

    def __init__(self, pid: int):
        if type(pid) is not int or pid <= 1:
            raise ValueError("invalid child pid")
        self.pid = pid
        self._status: int | None = None

    @property
    def returncode(self):
        if self._status is None:
            try:
                done, status = os.waitpid(self.pid, os.WNOHANG)
            except ChildProcessError:
                self._status = -1
            else:
                if done:
                    self._status = os.waitstatus_to_exitcode(status)
        return self._status

    async def wait(self):
        while self.returncode is None:
            await asyncio.sleep(0.2)
        return self.returncode

    async def close(self):
        if self.returncode is not None:
            return
        os.kill(self.pid, signal.SIGTERM)
        try:
            await asyncio.wait_for(self.wait(), 10)
        except TimeoutError:
            if self.returncode is None:
                os.kill(self.pid, signal.SIGKILL)
                await self.wait()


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
        if process is not None and process.returncode is None and not rollback and env == self._environment:
            try:
                async with asyncio.timeout(RELOAD_TIMEOUT):
                    await self._refresh(content, snapshot)
                if process.returncode is None:
                    self._skills = snapshot.skill_versions
                    return True
            except Exception as exc:
                logger.warning("OpenClaw reload unconfirmed, restarting Gateway: %s", type(exc).__name__)

        await self.close()
        directory = self.stack.enter_context(tempfile.TemporaryDirectory(prefix="gateway-", dir=self.root))
        self._path = Path(directory) / "openclaw.json"
        grant_engine_readonly_access(Path(directory), boundary=self.root)
        self._environment = env.copy()
        self._skills = snapshot.skill_versions
        self._publish(content)
        env["OPENCLAW_CONFIG_PATH"] = str(self._path)
        return False

    async def _refresh(self, content: bytes, snapshot: Snapshot) -> None:
        assert self._path is not None
        async with open_gateway_connection(
            port=self.port, token=self._environment["OPENCLAW_GATEWAY_TOKEN"], on_update=_ignore_update
        ) as (client, _):
            previous = await client.applied_config_hash()
            if not previous:
                raise RuntimeError("Gateway has no confirmed configuration")
            if self._path.read_bytes() != content:
                self._publish(content)
                # config.get 在 watcher 收到通知前可能仍返回上一份已应用的缓存。
                while True:
                    current = await client.applied_config_hash()
                    if current and current != previous:
                        break
                    await asyncio.sleep(0.1)
            if self._skills != snapshot.skill_versions:
                await client.refresh_skills(snapshot.path)
