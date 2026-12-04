"""ACP 客户端与可续传的 AG-UI 事件输出，不包含 Channel Server 协议。"""

import asyncio
import logging
import re
import time
from contextlib import AsyncExitStack, suppress
from dataclasses import dataclass
from pathlib import Path

from acp import PROTOCOL_VERSION, RequestError, spawn_agent_process, text_block
from acp.schema import ClientCapabilities, RequestPermissionResponse
from opentelemetry import context, metrics, trace
from opentelemetry.trace.propagation.tracecontext import TraceContextTextMapPropagator

from .config_sync import Snapshot
from .journal import Journal
from ..enums import EngineType
from ..packages.storage import PROJECT_WORKSPACE, private_directory, resolve_writable_directory
from ..protocols.events import EventMapper
from ..protocols.models import Settings
from ..runtimes.hermes.gateway import managed_gateway, watch_gateway
from ..runtimes.hermes.home import prepare_runtime_home
from ..runtimes.hermes.mcp_proxy import runtime_mcp_config
from ..runtimes.hermes.otel_plugin import SOCKET_ENV
from ..telemetry.hermes_model import AFFINITY_SCOPE, HermesModelReceiver, HermesModelSpans, hermes_model_receiver
from ..telemetry.hermes_tools import HermesToolSpans
from ..telemetry.startup import runtime_attributes

logger = logging.getLogger(__name__)
SESSION_VOLUME = Path("/app/.storage/session")
_PROPAGATOR = TraceContextTextMapPropagator()
_METER = metrics.get_meter(__name__)
_ACP_RUNS = _METER.create_counter(
    "aidev_adapter_acp_runs",
    unit="1",
    description="Total ACP runs executed by the sandbox adapter",
)
_ACP_RUN_DURATION = _METER.create_histogram(
    "aidev_adapter_acp_run_duration",
    unit="s",
    description="ACP run execution duration in seconds",
)


@dataclass
class ActiveTurn:
    mapper: EventMapper
    mapping_failed: asyncio.Event
    tools: HermesToolSpans | None
    model: HermesModelSpans | None
    parent: context.Context
    hermes_affinity: str | None = None


class Adapter:
    def __init__(self, settings: Settings, snapshot: Snapshot):
        self.settings = settings
        self.snapshot = snapshot
        self._run_signals: dict[str, set[asyncio.Event]] = {}
        self.journal = Journal(settings.root / "journal", settings.identity, on_event=self._notify_run)
        self._stack = AsyncExitStack()
        self._connection = None
        self._process = None
        self._hermes_receiver: HermesModelReceiver | None = None
        self._sessions: dict[str, str] = {}
        self._active: dict[str, ActiveTurn] = {}
        self._tasks: dict[str, asyncio.Task] = {}
        self._thread_locks: dict[str, asyncio.Lock] = {}
        self._connect_lock = asyncio.Lock()
        self._closed = False
        self._unrecoverable: set[str] = set()
        self._persist_sessions = bool(settings.source_revision) or (
            settings.config_source == "agent_info" and not settings.ephemeral_state and settings.version != "draft"
        )

    async def __aenter__(self) -> "Adapter":
        return self

    async def __aexit__(self, *exc) -> None:
        await self.close()

    def _notify_run(self, run_id: str) -> None:
        for signal in self._run_signals.get(run_id, ()):
            signal.set()

    @property
    def working_directory(self) -> Path:
        return PROJECT_WORKSPACE if self.settings.mounted_storage else self.snapshot.workspace

    def session_directory(self, thread_id: str) -> Path:
        if not self.settings.mounted_storage:
            return self.snapshot.workspace
        if not re.fullmatch(r"[a-zA-Z0-9_-]{1,64}", thread_id):
            raise ValueError("invalid session code")
        root = (
            resolve_writable_directory(SESSION_VOLUME, self.settings.root / "sessions")
            if self.settings.ephemeral_state
            else SESSION_VOLUME
        )
        return private_directory(root / thread_id)

    async def _reset_dead_connection(self) -> None:
        if self._connection is not None and self._process is not None and self._process.returncode is not None:
            self._connection = None
            self._process = None
            self._hermes_receiver = None
            # An inactive session with a durable handle must reload that exact handle.
            # A turn in flight at transport loss stays unrecoverable.
            self._unrecoverable.update(
                thread
                for thread, session in self._sessions.items()
                if session in self._active or not (self._persist_sessions and self.journal.remote_session(thread))
            )
            self._sessions.clear()
            with suppress(Exception):
                await self._stack.aclose()
            self._stack = AsyncExitStack()

    async def _connect(self) -> None:
        await self._reset_dead_connection()
        if self._connection is not None:
            return
        command = self.settings.command or [self.settings.engine, "acp"]
        home = private_directory(self.settings.root / "engine-home")
        environment = {
            "HOME": str(home),
            **self.settings.engine_env,
            **self.snapshot.environment,
            "OPENCLAW_HIDE_BANNER": "1",
            "OPENCLAW_SUPPRESS_NOTES": "1",
        }
        receiver = gateway = None
        async with AsyncExitStack() as startup:
            if self.settings.engine == EngineType.HERMES:
                urls = await startup.enter_async_context(
                    runtime_mcp_config(self.snapshot.mcp_routes, self.settings.access_token.get_secret_value())
                )
                home = prepare_runtime_home(self.settings.root, self.snapshot.path, urls)
                environment["HERMES_HOME"] = str(home)
                try:
                    receiver = startup.enter_context(
                        hermes_model_receiver(self._observe_hermes_model, self._associate_hermes_affinity)
                    )
                except (OSError, NotImplementedError) as exc:
                    logger.warning("Hermes model telemetry unavailable: error=%s", type(exc).__name__)
                else:
                    environment[SOCKET_ENV] = str(receiver.pathname)
                    environment["PYTHONDONTWRITEBYTECODE"] = "1"
                if self.settings.hermes_gateway_command:
                    environment.pop("HERMES_TUI_GATEWAY_URL", None)
                    gateway = await startup.enter_async_context(
                        managed_gateway(
                            self.settings.hermes_gateway_command,
                            home=home,
                            cwd=self.working_directory,
                            environment=environment,
                        )
                    )
            connection, process = await startup.enter_async_context(
                spawn_agent_process(
                    self,
                    *command,
                    env=environment,
                    cwd=self.working_directory,
                    transport_kwargs={"stderr": asyncio.subprocess.DEVNULL},
                )
            )
            await connection.initialize(protocol_version=PROTOCOL_VERSION, client_capabilities=ClientCapabilities())
            if gateway is not None:
                if gateway.returncode is not None:
                    raise RuntimeError("Hermes gateway exited before ACP registration")
                await startup.enter_async_context(watch_gateway(gateway, process))
            self._stack.push_async_callback(startup.pop_all().aclose)
        self._connection = connection
        self._process = process
        self._hermes_receiver = receiver

    def _observe_hermes_model(self, session: str, attempt: str, start_ns: int, end_ns: int, failed: bool) -> None:
        active = self._active.get(session)
        if active is not None and active.model is not None:
            try:
                active.model.observe(attempt, start_ns, end_ns, failed)
            except Exception as exc:
                logger.warning("Hermes model telemetry failed: error=%s", type(exc).__name__)

    def _associate_hermes_affinity(self, session: str, affinity: str, started: int) -> None:
        active = self._active.get(session)
        if active is not None and active.model is not None and active.model.is_current(started):
            active.hermes_affinity = affinity

    def hermes_trace_parent(self, session: str) -> context.Context | None:
        turn = self._active.get(session)
        if turn is not None:
            return turn.parent
        if not AFFINITY_SCOPE.fullmatch(session):
            return None
        # The provider's HTTP request can reach this event loop before its notification
        # handler runs. The associated datagram is already queued before Hermes sends HTTP.
        if self._hermes_receiver is not None:
            self._hermes_receiver.drain()
        candidates = [entry for entry in self._active.values() if entry.hermes_affinity == session]
        if len(candidates) == 1:
            return candidates[0].parent
        return None

    async def ready(self) -> None:
        await self._ensure_connected()

    async def _ensure_connected(self):
        async with self._connect_lock:
            await self._connect()
            return self._connection

    async def request_permission(self, session_id, tool_call, options, **kwargs):
        # 第一版不提供自动授权；后续由 Channel 接入显式用户确认。
        return RequestPermissionResponse(outcome={"outcome": "cancelled"})

    async def session_update(self, session_id, update, **kwargs) -> None:
        active = self._active.get(session_id)
        if active:
            try:
                active.mapper.update(update)
            except Exception as exc:
                logger.warning("ACP event mapping failed: session_id=%s error=%s", session_id, type(exc).__name__)
                active.mapping_failed.set()
                return
            if active.tools is not None and not active.mapper.done:
                try:
                    active.tools.observe(update)
                except Exception as exc:
                    logger.warning("Hermes tool telemetry failed: error=%s", type(exc).__name__)

    async def ext_method(self, method, params):
        raise RequestError.method_not_found(method)

    async def ext_notification(self, method, params) -> None:
        pass

    def on_connect(self, conn) -> None:
        pass

    async def submit(self, run_id: str, thread_id: str, text: str, *, queued_ns: int | None = None) -> None:
        if self._closed:
            raise RuntimeError("adapter closed")
        if not text or len(text.encode("utf-8")) > 1024 * 1024:
            raise ValueError("prompt must be nonempty and at most 1 MiB")
        # 幂等指纹仅绑定稳定业务请求语义，不含每次重启随机生成的 engine_env。
        request = {
            "text": text,
            "revision": self.snapshot.revision,
            "command": self.settings.command,
        }
        if len(self._tasks) >= self.settings.max_pending_runs and not self.journal.contains(run_id):
            raise RuntimeError("adapter request queue is full")
        if self.journal.claim(run_id, thread_id, request):
            now = time.time_ns()
            start = queued_ns if type(queued_ns) is int and 0 < queued_ns <= now else now
            self._tasks[run_id] = asyncio.create_task(self._execute(run_id, thread_id, text, start))
            self._tasks[run_id].add_done_callback(lambda task: self._tasks.pop(run_id, None))

    async def events(self, run_id: str, after: int = 0):
        """断开消费者不会取消执行；每消费者独立 Event，防止重连并发丢失唤醒或泄漏。"""
        signal = asyncio.Event()
        waiters = self._run_signals.setdefault(run_id, set())
        waiters.add(signal)
        try:
            while True:
                signal.clear()
                batch = self.journal.replay(run_id, after)
                for envelope in batch:
                    after = envelope["sequence"]
                    yield envelope
                if batch:
                    continue
                if self.journal.terminal(run_id):
                    return
                with suppress(TimeoutError):
                    await asyncio.wait_for(signal.wait(), timeout=0.5)
        finally:
            waiters.discard(signal)
            if not waiters:
                self._run_signals.pop(run_id, None)

    async def _execute(self, run_id: str, thread_id: str, text: str, queued_ns: int) -> None:
        tracer = trace.get_tracer(__name__)
        attributes = {**runtime_attributes(), "aidev.run.id": run_id, "aidev.session.code": thread_id}
        queue_span = tracer.start_span("turn.queue", start_time=queued_ns, attributes=attributes)
        ended = False
        lock = self._thread_locks.setdefault(thread_id, asyncio.Lock())
        try:
            async with lock:
                queue_span.end()
                ended = True
                with tracer.start_as_current_span("agent.run", attributes=attributes):
                    await self._run_locked(run_id, thread_id, text)
        except asyncio.CancelledError:
            # 取消发生在获取串行锁之前，也需要完整 RUN_STARTED / RUN_ERROR。
            self.journal.abort(run_id, "CANCELLED_BEFORE_DISPATCH", "Request cancelled before dispatch")
            raise
        finally:
            if not ended:
                queue_span.end()
            if not lock.locked() and not getattr(lock, "_waiters", None):
                self._thread_locks.pop(thread_id, None)

    async def _run_locked(self, run_id: str, thread_id: str, text: str) -> None:
        mapper = EventMapper(self.journal, run_id, thread_id)
        mapping_failed = asyncio.Event()
        hermes = self.settings.engine == EngineType.HERMES
        parent = context.get_current()
        tools = HermesToolSpans(parent) if hermes else None
        model = HermesModelSpans(parent) if hermes else None
        entry = ActiveTurn(mapper, mapping_failed, tools, model, parent)
        connection = None
        session_id = None
        started = time.monotonic()
        outcome = "error"
        span = trace.get_current_span()
        span.set_attribute("aidev.engine", self.settings.engine)
        try:
            async with asyncio.timeout(self.settings.prompt_timeout):
                if self.settings.mounted_storage:
                    # ACP 进程由多会话共享，产物目录随本轮请求传递。
                    artifact_dir = self.session_directory(thread_id)
                    text = f"[Save this session's output artifacts in {artifact_dir}/]\n\n{text}"
                connection = await self._ensure_connected()
                # Reconnecting invalidates old in-memory handles; never create a replacement
                # behind an existing AIDev session ID after a child restart.
                saved_session = self.journal.remote_session(thread_id) if self._persist_sessions else None
                if thread_id in self._unrecoverable or (
                    not saved_session and thread_id not in self._sessions and self.journal.has_thread(thread_id, run_id)
                ):
                    outcome = "unrecoverable"
                    span.set_status(trace.StatusCode.ERROR)
                    self.journal.abort(run_id, "SESSION_NOT_RECOVERABLE", "ACP session context cannot be recovered")
                    return
                if thread_id not in self._sessions:
                    if saved_session:
                        await connection.load_session(
                            session_id=saved_session,
                            cwd=str(self.working_directory),
                            mcp_servers=[],
                            _meta={"sessionKey": f"acp-bridge:{saved_session}", "requireExisting": True},
                        )
                        self._sessions[thread_id] = saved_session
                    else:
                        session = await connection.new_session(cwd=str(self.working_directory), mcp_servers=[])
                        self._sessions[thread_id] = session.session_id
                        if self._persist_sessions:
                            self.journal.remember_session(thread_id, session.session_id)
                session_id = self._sessions[thread_id]
                self._active[session_id] = entry
                self.journal.mark_dispatched(run_id)
                response = await self._prompt(connection, session_id, text, mapping_failed)
                mapper.finish(response.stop_reason)
                outcome = "completed"
        except asyncio.CancelledError:
            outcome = "cancelled"
            self._unrecoverable.add(thread_id)
            span.set_status(trace.StatusCode.ERROR)
            self.journal.abort(run_id, "EXECUTION_UNKNOWN", "ACP execution cancelled; outcome unknown")
            raise
        except Exception as exc:
            self._unrecoverable.add(thread_id)
            span.set_status(trace.StatusCode.ERROR)
            code = "EVENT_MAPPING_FAILED" if mapping_failed.is_set() else "EXECUTION_UNKNOWN"
            outcome = code.lower()
            logger.warning("ACP run failed: run_id=%s code=%s error=%s", run_id, code, type(exc).__name__)
            self.journal.abort(run_id, code, "ACP execution interrupted; outcome unknown")
        finally:
            if self._hermes_receiver is not None:
                # The ACP reply may arrive before the separate datagram reader runs.
                self._hermes_receiver.drain()
            if tools is not None:
                with suppress(Exception):
                    tools.close()
            span.set_attribute("aidev.run.outcome", outcome)
            attrs = {"engine": self.settings.engine, "outcome": outcome}
            _ACP_RUNS.add(1, attrs)
            _ACP_RUN_DURATION.record(time.monotonic() - started, attrs)
            if thread_id in self._unrecoverable and self._persist_sessions:
                self.journal.forget_session(thread_id)
            if session_id is not None:
                if self._active.get(session_id) is entry:
                    self._active.pop(session_id, None)
                if thread_id in self._unrecoverable and connection is not None and connection is self._connection:
                    with suppress(Exception):
                        await asyncio.wait_for(connection.cancel(session_id=session_id), timeout=2)

    async def _prompt(self, connection, session_id: str, text: str, mapping_failed: asyncio.Event):
        carrier: dict[str, str] = {}
        if self.settings.engine == "openclaw":
            _PROPAGATOR.inject(carrier)
        prompt = asyncio.create_task(
            connection.prompt(
                session_id=session_id,
                prompt=[text_block(text)],
                **carrier,
            )
        )
        failed = asyncio.create_task(mapping_failed.wait())
        try:
            await asyncio.wait({prompt, failed}, return_when=asyncio.FIRST_COMPLETED)
            if mapping_failed.is_set():
                raise RuntimeError("ACP event conversion failed")
            return await prompt
        finally:
            for task in (prompt, failed):
                if not task.done():
                    task.cancel()
            await asyncio.gather(prompt, failed, return_exceptions=True)

    async def cancel(self, run_id: str) -> None:
        task = self._tasks.get(run_id)
        if task and not task.done():
            # 只取消目标任务；由持有串行锁的任务向 ACP 发送 cancel。
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
            self.journal.abort(run_id, "CANCELLED_BEFORE_DISPATCH", "Request cancelled before dispatch")

    async def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        run_ids = list(self._tasks)
        tasks = list(self._tasks.values())
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        try:
            for run_id in run_ids:
                self.journal.abort(run_id, "EXECUTION_UNKNOWN", "Adapter stopped")
            await self._stack.aclose()
        finally:
            self.journal.close()
