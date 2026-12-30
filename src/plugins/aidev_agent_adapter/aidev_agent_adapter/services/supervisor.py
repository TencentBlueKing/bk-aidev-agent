"""设备实例只接受声明过的引擎和工作区，断线保留 Journal 和任务，退出先收口轮次。"""

import asyncio
import hashlib
import json
import secrets
import sys
from contextlib import AsyncExitStack
from dataclasses import dataclass
from pathlib import Path

from ag_ui.core import CustomEvent
from opentelemetry import context, trace
from opentelemetry.trace.propagation.tracecontext import TraceContextTextMapPropagator

from .managed import ManagedEnvironment
from .proxies import CredentialStore
from .session_manager import SessionManager
from ..packages.process import spawn_isolated_stdio_transport
from ..packages.storage import private_directory
from ..protocols.events import EventMapper
from ..runtimes.driver import LOCAL_PROVIDERS
from ..telemetry import progress
from ..telemetry.otel import platform_engine_export


@dataclass(frozen=True)
class LocalState:
    journal_path: Path
    identity: str


def confined_command(command, workspace, home):
    """Linux 上固定只读工作区及系统运行库，独立可写 HOME。缺少隔离器时禁止裸跑。"""
    args = ["/usr/bin/bwrap", "--die-with-parent", "--new-session", "--unshare-all", "--share-net"]
    for path in ("/usr", "/bin", "/lib", "/lib64", "/etc/ssl", "/etc/resolv.conf", "/etc/hosts"):
        if Path(path).exists():
            args.extend(("--ro-bind", path, path))
    return [
        *args,
        "--dev",
        "/dev",
        "--proc",
        "/proc",
        "--tmpfs",
        "/tmp",
        "--ro-bind",
        str(workspace),
        "/workspace",
        "--bind",
        str(home),
        "/home/agent",
        "--chdir",
        "/workspace",
        "--",
        *command,
    ]


class LocalApproval:
    """只有设备操作员可明确同意本次操作，网关仅允许拒绝。"""

    def __init__(self):
        self.lock = asyncio.Lock()

    async def confirm(self, run, item, description, future):
        if not sys.stdin.isatty() or not description:
            return False
        async with self.lock:
            if future.done():
                return False
            challenge = secrets.token_hex(4)
            loop = asyncio.get_running_loop()
            fd = sys.stdin.fileno()
            details = json.dumps([run, item, description], ensure_ascii=True)
            print(f"{details} 输入 {challenge} 仅允许此次操作，其他输入拒绝", file=sys.stderr, flush=True)

            def answer():
                if not future.done():
                    future.set_result(sys.stdin.readline().strip() == challenge)

            loop.add_reader(fd, answer)
            try:
                return await future
            finally:
                loop.remove_reader(fd)


class RuntimeInstance(SessionManager):
    def __init__(self, root, identity, command, workspace, approval=None):
        self.root = private_directory(root)
        super().__init__(LocalState(root / "journal", identity))
        self.provider = LOCAL_PROVIDERS[command[0]]
        self.command = self.provider.command
        self.workspace = workspace
        self.approval = approval
        self.approvals = {}

    async def _ask(self, run, item, description):
        # 远程仅能请求，不能从平台下发永久授权。
        if not item or run in self.approvals:
            return False
        future = asyncio.get_running_loop().create_future()
        self.approvals[run] = (item, future)
        try:
            self.journal.append(run, CustomEvent(name="approval.required", value={"item": item}))
            if not self.approval:
                return False
            return await asyncio.wait_for(self.approval.confirm(run, item, description, future), 60)
        except TimeoutError:
            return False
        finally:
            self.approvals.pop(run, None)

    async def handle(self, packet):
        run, thread = packet["run_id"], packet["thread_id"]
        kind = packet["type"]
        if kind == "chat.start":
            text = packet["text"]
            if not isinstance(text, str) or not text or len(text.encode()) > 1024 * 1024:
                raise ValueError
            if len(self._tasks) >= 16 and not self.journal.contains(run):
                raise RuntimeError("queue full")
            if self.journal.claim(run, thread, {"text": text}):
                self._track_turn(run, asyncio.create_task(self._execute(run, thread, text)))
        elif not self.journal.belongs_to(run, thread):
            raise PermissionError
        elif kind == "chat.stop":
            await self.cancel(run)
        elif kind == "chat.reject":
            item, future = self.approvals[run]
            if item != packet["item"] or future.done():
                raise PermissionError
            future.set_result(False)
        elif kind != "chat.resume":
            raise ValueError
        after = packet.get("after", 0)
        if type(after) is not int or after < 0:
            raise ValueError
        rows = self.journal.replay(run, after)
        return {"events": rows, "terminal": self.journal.terminal(run) and not rows}

    async def _execute(self, run, thread, text):
        dispatched = False
        try:
            async with self._serial_turn(thread), asyncio.timeout(600), AsyncExitStack() as stack:
                if self.workspace.resolve(strict=True) != self.workspace:
                    raise PermissionError
                home = private_directory(self.root / hashlib.sha256(thread.encode()).hexdigest())
                args = confined_command(self.command, self.workspace, home)
                reader, writer, _ = await stack.enter_async_context(
                    spawn_isolated_stdio_transport(
                        *args,
                        env={"HOME": "/home/agent", "PATH": "/usr/local/bin:/usr/bin:/bin"},
                        inherit_defaults=False,
                        stderr=asyncio.subprocess.DEVNULL,
                        limit=4 * 1024 * 1024,
                    )
                )
                stack.enter_context(
                    trace.get_tracer(__name__).start_as_current_span(
                        "local.turn",
                        attributes={
                            "aidev.run.id": run,
                            "aidev.session.code": thread,
                            "aidev.engine.code": self.command[0],
                        },
                    )
                )
                mapper = EventMapper(self.journal, run, thread)
                client = self.provider.client(
                    reader, writer, mapper, lambda item, description: self._ask(run, item, description)
                )
                stack.push_async_callback(client.close)
                native = await client.open("/workspace", self.journal.remote_session(thread))
                if not native or self.journal.bound_to_other_thread(thread, native):
                    raise PermissionError
                self.journal.mark_dispatched(run, new_session=(thread, native))
                dispatched = True
                prompt = asyncio.create_task(client.prompt(text))
                try:
                    reason = await asyncio.shield(prompt)
                except asyncio.CancelledError:
                    if run in self.approvals:
                        _, pending = self.approvals[run]
                        if not pending.done():
                            pending.set_result(False)
                    try:
                        async with asyncio.timeout(5):
                            if not prompt.done():
                                await client.cancel()
                            reason = await asyncio.shield(prompt)
                    finally:
                        if not prompt.done():
                            prompt.cancel()
                            await asyncio.gather(prompt, return_exceptions=True)
                if reason == "cancelled":
                    if self.provider.cancel_delay:
                        self._defer_next_turn(thread, self.provider.cancel_delay)
                    self.journal.abort(run, "CANCELLED", "Engine confirmed cancellation")
                else:
                    mapper.finish(reason)
        except (Exception, asyncio.CancelledError):
            self.journal.abort(run, "EXECUTION_UNKNOWN" if dispatched else "NOT_DISPATCHED", "Engine unavailable")

    async def close(self):
        await self._stop_turns()
        self.journal.close()


class RuntimeSupervisor:
    def __init__(self, environment, directory, device_id):
        self.environment = environment
        self.root = directory / device_id
        state = self.root.resolve()
        for workspace in environment.workspaces.values():
            if workspace.is_relative_to(state) or state.is_relative_to(workspace):
                raise PermissionError
        self.instances = {}
        self.approval = LocalApproval() if environment.interactive else None

    @staticmethod
    async def run_managed(launcher, settings, prepared, proxy, carrier, receipt, prompt, credential_store):
        """代次栈在 WSS 重连期间保持不变，代次切换时按逆序排空路由和回收会话。"""
        snapshot = prepared.snapshot
        store = credential_store or CredentialStore(settings.access_token.get_secret_value())
        async with AsyncExitStack() as stack:
            await stack.enter_async_context(platform_engine_export(prepared.effective_trace_targets))
            adapter = await RuntimeSupervisor.managed_generation(stack, settings, snapshot, launcher.create_adapter)
            if proxy is not None:
                route = launcher.build_model_route(settings, snapshot, adapter, store)
                if route is not None:
                    proxy.route = route
                    stack.push_async_callback(proxy.route.retire, proxy)
            await launcher.after_snapshot_prepared(stack, settings, snapshot, store)
            refresh_credential = launcher.make_credential_refresher(store, adapter)

            if prompt is None:
                with progress.phase("runner.connect"):
                    token = context.attach(TraceContextTextMapPropagator().extract(carrier))
                    try:
                        ready_ms = await launcher.ensure_resident_ready(adapter, settings, None)
                    finally:
                        context.detach(token)
                    return await launcher.serve_resident(
                        adapter,
                        receipt=receipt,
                        gateway_ready_ms=ready_ms,
                        startup_trace=carrier,
                        on_credential_refresh=refresh_credential,
                    )
            await launcher.run_single_prompt(adapter, prompt)
        return None

    @staticmethod
    async def managed_generation(stack, settings, snapshot, factory):
        # 代次栈先收回路由并排空代理，再释放适配器的轮次、原生连接和 Journal。
        environment = ManagedEnvironment(settings, snapshot, factory)
        return await stack.enter_async_context(environment.create())

    async def dispatch(self, packet):
        common = {"type", "epoch", "device_id", "instance_id", "workspace_id", "run_id", "thread_id"}
        allowed = {"chat.start": {"text"}, "chat.resume": {"after"}, "chat.stop": set(), "chat.reject": {"item"}}
        if packet["type"] not in allowed or set(packet) != common | allowed[packet["type"]]:
            raise PermissionError
        if packet["device_id"] != self.root.name:
            raise PermissionError
        instance_id = packet["instance_id"]
        command, workspace = self.environment.resolve(instance_id, packet["workspace_id"])
        if instance_id not in self.instances:
            identity = self.environment.fingerprint() + ":" + instance_id
            self.instances[instance_id] = RuntimeInstance(
                self.root / instance_id, identity, command, workspace, self.approval
            )
        return await self.instances[instance_id].handle(packet)

    async def close(self):
        await asyncio.gather(*(instance.close() for instance in self.instances.values()))
