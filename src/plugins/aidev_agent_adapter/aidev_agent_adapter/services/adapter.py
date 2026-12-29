"""ACP 客户端与可续传的 AG-UI 事件输出，不包含 Channel Server 协议。"""

import asyncio
import inspect
import logging
import time
from collections.abc import Callable
from contextlib import AsyncExitStack, ExitStack, asynccontextmanager, suppress
from contextvars import Context, ContextVar
from dataclasses import dataclass, field
from functools import cached_property
from pathlib import Path
from typing import Any

from acp import PROTOCOL_VERSION, RequestError, connect_to_agent, image_block, text_block
from acp.schema import ClientCapabilities, RequestPermissionResponse
from opentelemetry import context, metrics, trace

from .builtin_mcp import knowledge_prompt
from .config_sync import Snapshot
from .journal import Journal
from .vision import (
    PreparedTurnMedia,
    VisionTurnError,
    ensure_session_files_readable,
    fallback_transcribe_turn_images,
    prepare_turn_images,
    validate_turn_images,
)
from ..packages.framework_prompt import prompt_context
from ..packages.isolation import grant_engine_readonly_access, wrap_engine_command
from ..packages.process import BoundedStderrCollector, spawn_isolated_stdio_transport
from ..packages.session_code import SessionCodeValidator
from ..packages.storage import PROJECT_WORKSPACE, engine_writable_directory, resolve_writable_directory
from ..packages.turn_model import SAFE_MODEL_CODE, SESSION_MODEL
from ..protocols.events import EventMapper
from ..protocols.models import Settings
from ..runtimes.acp import EngineExecutionError, PrewarmTrace
from ..runtimes.driver import EngineDriver, get_engine_driver
from ..runtimes.openclaw.gateway_client import OpenClawAttachmentsUnsupportedError
from ..runtimes.specs import create_acp_runtime
from ..telemetry.startup import runtime_attributes, startup_span
from ..telemetry.turn_context import TurnTelemetryState, build_trusted_tools_from_snapshot
from ..telemetry.turn_spans import TurnSpanHandle, open_turn_spans

logger = logging.getLogger(__name__)
_USER_CANCEL_GRACE = 30.0
SESSION_VOLUME = Path("/app/.storage/session")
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
_CURRENT_TURN_HANDLE: ContextVar[TurnSpanHandle | None] = ContextVar("aidev_current_turn_handle", default=None)


@dataclass
class PromptCancellation:
    handled: bool = False
    confirmed: bool = False


@dataclass
class ActiveTurn:
    mapper: EventMapper
    mapping_failed: asyncio.Event
    turn_telemetry: TurnTelemetryState | None = None
    edit_root: Path | None = None
    stopping: bool = False
    approved_edits: set[str] = field(default_factory=set)


class Adapter:
    def __init__(self, settings: Settings, snapshot: Snapshot):
        self.settings = settings
        self.snapshot = snapshot
        self._run_signals: dict[str, set[asyncio.Event]] = {}
        self.journal = Journal(settings.journal_path, settings.identity, on_event=self._notify_run)
        self._stack = AsyncExitStack()
        self._connection = None
        self._process = None
        self._sessions: dict[str, str] = {}
        self._active: dict[str, ActiveTurn] = {}
        self._stop_requests: set[asyncio.Task] = set()
        self._tasks: dict[str, asyncio.Task] = {}
        self._thread_locks: dict[str, list] = {}
        self._connect_lock = asyncio.Lock()
        self._prewarm_sessions = False
        self._prewarm_trace = PrewarmTrace()
        self._standby_session: asyncio.Task[str | None] | None = None
        self._standby_connection = None
        self._closed = False
        self._granted_snapshot_path: Path | None = None
        self._unrecoverable: set[str] = set()
        self._on_session_bound: Callable[[str, str, str], Any] | None = None
        self._persist_sessions = bool(settings.source_revision) or (
            settings.config_source == "agent_info" and not settings.ephemeral_state and settings.version != "draft"
        )

    def set_session_bound_callback(self, callback: Callable[[str, str, str], Any] | None) -> None:
        self._on_session_bound = callback

    def can_reuse_configuration(self) -> bool:
        return not self._active and not self._tasks and not self._stop_requests and not self._closed

    def has_active_turn(self) -> bool:
        return bool(self._active)

    def unrecovered_discovery_failure(self):
        return self.runtime.unrecovered_discovery_failure()

    async def _emit_session_bound(self, thread_id: str, run_id: str, remote_session_id: str) -> None:
        callback = self._on_session_bound
        if callback is None:
            return
        try:
            result = callback(thread_id, run_id, remote_session_id)
            if inspect.isawaitable(result):
                await result
        except Exception as exc:
            logger.warning("Failed to emit session.bound callback: error=%s", type(exc).__name__)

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
        SessionCodeValidator.validate(thread_id)
        root = (
            resolve_writable_directory(SESSION_VOLUME, self.settings.root / "sessions", boundary=self.settings.root)
            if self.settings.ephemeral_state
            else engine_writable_directory(SESSION_VOLUME, recursive=False)
        )
        boundary = self.settings.root if self.settings.ephemeral_state else None
        session_dir = engine_writable_directory(root / thread_id, boundary=boundary, recursive=False)
        ensure_session_files_readable(session_dir)
        return session_dir

    async def _reset_dead_connection(self) -> None:
        if self._connection is not None and self._process is not None and self._process.returncode is not None:
            await self._discard_standby()
            self._connection = None
            self._process = None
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

    @cached_property
    def driver(self) -> EngineDriver:
        return get_engine_driver(self.settings.engine)

    @cached_property
    def runtime(self):
        return create_acp_runtime(self.settings.engine)

    _SHUTDOWN_TIMEOUT: float = 2.0

    @asynccontextmanager
    async def _start_acp(self, environment):
        command = wrap_engine_command(self.settings.command or [self.settings.engine, "acp"])
        stderr_collector: BoundedStderrCollector | None = None
        try:
            async with spawn_isolated_stdio_transport(
                *command,
                env=environment,
                cwd=self.working_directory,
                stderr=asyncio.subprocess.PIPE,
                shutdown_timeout=self._SHUTDOWN_TIMEOUT,
            ) as (reader, writer, process):
                stderr_collector = BoundedStderrCollector(process.stderr)
                connection = connect_to_agent(self, writer, reader)
                try:
                    try:
                        await connection.initialize(
                            protocol_version=PROTOCOL_VERSION, client_capabilities=ClientCapabilities()
                        )
                    except Exception:
                        if process.returncode is None:
                            with suppress(TimeoutError):
                                await asyncio.wait_for(process.wait(), timeout=0.2)
                        discovery_error = self.runtime.unrecovered_discovery_failure()
                        if discovery_error is not None:
                            logger.warning(
                                "ACP startup failed due to builtin MCP discovery: engine=%s reason=%s status=%s code=%s request_id=%s",
                                self.settings.engine,
                                discovery_error.diagnostic.reason,
                                discovery_error.diagnostic.http_status,
                                discovery_error.diagnostic.error_code,
                                discovery_error.diagnostic.request_id,
                            )
                            raise discovery_error from None
                        if process.returncode is not None:
                            await stderr_collector.wait_drained(timeout=0.2)
                            logger.warning(
                                "ACP process exited during startup: engine=%s status=%s hint=%s",
                                self.settings.engine,
                                process.returncode,
                                stderr_collector.sanitized_hint(),
                            )
                            raise RuntimeError(f"Engine process exited with status {process.returncode}") from None
                        raise
                    yield connection, process
                finally:
                    await connection.close()
        finally:
            if stderr_collector is not None:
                await stderr_collector.close(drain_timeout=0.2)

    async def _connect(self) -> None:
        await self._reset_dead_connection()
        if self._connection is not None:
            return
        engine_home = engine_writable_directory(self.settings.root / "engine-home", boundary=self.settings.root)
        # 仅直接读取快照的引擎需要开放快照目录只读权限；消费运行副本的引擎保持渲染目录 Adapter 私有。
        reads_snapshot = self.driver.reads_snapshot_directly(self.settings)
        if reads_snapshot and self._granted_snapshot_path != self.snapshot.path:
            grant_engine_readonly_access(self.snapshot.path, boundary=self.settings.root)
            self._granted_snapshot_path = self.snapshot.path
        if not self.settings.mounted_storage:
            engine_writable_directory(self.working_directory, boundary=self.settings.root)
        environment = {
            "HOME": str(engine_home),
            **self.settings.engine_env,
            **self.snapshot.environment,
        }
        with self.runtime.phase("connect"):
            self._connection, self._process = await self._stack.enter_async_context(
                self.runtime.connect(self.settings, self.snapshot, self.working_directory, environment, self._start_acp)
            )

    async def ready(self, *, prewarm_sessions: bool = False) -> None:
        connection = await self._ensure_connected()
        self.runtime.mark_discovery_ready()
        self._prewarm_sessions = prewarm_sessions
        self._start_standby(connection)

    def _start_standby(self, connection) -> None:
        if not self._prewarm_sessions or self._closed or connection is None or connection is not self._connection:
            return
        if self._standby_session is not None:
            standby_task = self._standby_session
            if self._standby_connection is connection:
                if not standby_task.done():
                    return
                if (
                    not standby_task.cancelled()
                    and standby_task.exception() is None
                    and standby_task.result() is not None
                ):
                    return
                self._standby_session = None
                self._standby_connection = None
            else:
                self._standby_session = None
                self._standby_connection = None
                if not standby_task.done():
                    standby_task.cancel()
        self._standby_connection = connection
        self._prewarm_trace = PrewarmTrace()
        self._standby_session = asyncio.create_task(self._prepare_session(connection, self._prewarm_trace))

    async def _create_session(self, connection, prewarm: PrewarmTrace | None = None) -> str:
        with self.runtime.phase("new_session", prewarm):
            session = await connection.new_session(cwd=str(self.working_directory), mcp_servers=[])
            return session.session_id

    async def _prepare_session(self, connection, prewarm: PrewarmTrace) -> str | None:
        try:
            async with asyncio.timeout(self.settings.prompt_timeout):
                return await self._create_session(connection, prewarm)
        except Exception as exc:
            logger.warning("ACP session prewarm failed: error=%s", type(exc).__name__)
            return None

    async def _discard_standby(self) -> None:
        standby, self._standby_session = self._standby_session, None
        self._standby_connection = None
        if standby is not None:
            standby.cancel()
            await asyncio.gather(standby, return_exceptions=True)

    async def _new_session_id(self, connection) -> str:
        # 只向全新会话分配一次。恢复已有会话仍走 load_session。
        standby, self._standby_session = self._standby_session, None
        standby_conn, self._standby_connection = self._standby_connection, None
        if standby is not None:
            if standby_conn is not connection:
                standby.cancel()
                await asyncio.gather(standby, return_exceptions=True)
            else:
                try:
                    with self.runtime.phase("prewarm.wait", self._prewarm_trace) as span:
                        session_id = await standby
                        if session_id is None and span is not None:
                            span.set_status(trace.StatusCode.ERROR, "unavailable")
                except BaseException:
                    if not standby.done():
                        standby.cancel()
                    await asyncio.gather(standby, return_exceptions=True)
                    raise
                if session_id is not None:
                    return session_id
        return await self._create_session(connection)

    async def _ensure_connected(self):
        async with self._connect_lock:
            await self._connect()
            return self._connection

    async def request_permission(self, session_id, tool_call, options, **kwargs):
        active = self._active.get(session_id) if isinstance(session_id, str) and session_id else None
        if active and not active.stopping:
            root = active.edit_root if self.settings.mounted_storage else None
            driver = get_engine_driver(self.settings.engine)
            option = driver.edit_permission(root, tool_call, options, active.approved_edits)
            if option is not None:
                return RequestPermissionResponse(outcome={"outcome": "selected", "optionId": option})
        return RequestPermissionResponse(outcome={"outcome": "cancelled"})

    async def session_update(self, session_id, update, **kwargs) -> None:
        active = self._active.get(session_id)
        if active and not active.stopping:
            try:
                active.mapper.update(update)
            except Exception as exc:
                logger.warning("ACP event mapping failed: session_id=%s error=%s", session_id, type(exc).__name__)
                active.mapping_failed.set()
                return
            if active.turn_telemetry is not None:
                source_id = getattr(update, "tool_call_id", None)
                if isinstance(source_id, str) and source_id:
                    mapped = active.mapper.tools.get(source_id)
                    if isinstance(mapped, dict) and isinstance(mapped.get("id"), str):
                        active.turn_telemetry.register_ui_mapping(source_id, mapped["id"])
                if getattr(update, "session_update", None) == "agent_message_chunk":
                    content = getattr(update, "content", None)
                    delta = getattr(content, "text", None) if content is not None else None
                    if isinstance(delta, str) and delta:
                        active.turn_telemetry.append_assistant_text(delta)
            if not active.mapper.done:
                self.runtime.observe_update(session_id, update)

    async def ext_method(self, method, params):
        raise RequestError.method_not_found(method)

    async def ext_notification(self, method, params) -> None:
        pass

    def on_connect(self, conn) -> None:
        pass

    async def submit(
        self,
        run_id: str,
        thread_id: str,
        text: str,
        *,
        queued_ns: int | None = None,
        session_model: str | None = None,
        images: list[dict[str, Any]] | None = None,
        require_existing: bool = False,
        remote_session_id: str | None = None,
    ) -> None:
        if self._closed:
            raise RuntimeError("adapter closed")
        if not isinstance(text, str) or not text or len(text.encode("utf-8")) > 1024 * 1024:
            raise ValueError("prompt must be nonempty and at most 1 MiB")
        validated_images = validate_turn_images(images)
        if remote_session_id is not None and (
            not isinstance(remote_session_id, str)
            or not remote_session_id
            or len(remote_session_id) > 256
            or any(ch in remote_session_id for ch in "\r\n\x00")
        ):
            raise ValueError("invalid remote_session_id")
        # 幂等指纹仅绑定稳定业务请求语义，不含每次重启随机生成的 engine_env。
        request = {
            "text": text,
            "revision": self.snapshot.revision,
            "command": self.settings.command,
        }
        if validated_images:
            request["images"] = validated_images
        if session_model is not None:
            if (
                not self.driver.supports_session_model_for(self.settings)
                or not isinstance(session_model, str)
                or not SAFE_MODEL_CODE.fullmatch(session_model)
            ):
                raise ValueError("invalid session model")
            request["session_model"] = session_model
        if len(self._tasks) >= self.settings.max_pending_runs and not self.journal.contains(run_id):
            raise RuntimeError("adapter request queue is full")
        claimed = self.journal.claim(run_id, thread_id, request)
        # 同一 run 重试和下一轮都可能遇到上次绑定未到达 Channel。
        if (
            not remote_session_id
            and self._persist_sessions
            and self._on_session_bound is not None
            and (saved := self.journal.remote_session(thread_id))
        ):
            await self._emit_session_bound(thread_id, run_id, saved)
        if claimed:
            if remote_session_id and not self.journal.remote_session(thread_id):
                # 在写入持久映射前拒绝冲突，避免新线程污染原会话的归属。
                try:
                    self._check_session_binding(thread_id, remote_session_id)
                except RuntimeError:
                    self.journal.abort(run_id, "SESSION_NOT_RECOVERABLE", "Invalid ACP session binding")
                    return
                self.journal.seed_remote_session(thread_id, remote_session_id)
            if require_existing and not self.journal.remote_session(thread_id):
                self.journal.abort(run_id, "SESSION_NOT_RECOVERABLE", "The persisted ACP session is missing")
                return
            now = time.time_ns()
            start = queued_ns if type(queued_ns) is int and 0 < queued_ns <= now else now
            # create_task 复制当前上下文。立即还原接收循环，防止下一轮或其他会话继承模型。
            token = context.attach(context.set_value(SESSION_MODEL, session_model))
            try:
                self._tasks[run_id] = asyncio.create_task(
                    self._execute(run_id, thread_id, text, start, images=validated_images)
                )
            finally:
                context.detach(token)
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

    async def _execute(
        self,
        run_id: str,
        thread_id: str,
        text: str,
        queued_ns: int,
        *,
        images: list[dict[str, str]] | None = None,
    ) -> None:
        tracer = trace.get_tracer(__name__)
        attributes = {**runtime_attributes(), "aidev.run.id": run_id, "aidev.session.code": thread_id}
        queue_span = tracer.start_span("turn.queue", start_time=queued_ns, attributes=attributes)
        ended = False
        entry = self._thread_locks.get(thread_id)
        if entry is None:
            entry = [asyncio.Lock(), 0]
            self._thread_locks[thread_id] = entry
        lock = entry[0]
        entry[1] += 1
        try:
            async with lock:
                queue_span.end()
                ended = True
                engine_code = (
                    self.settings.engine.value if hasattr(self.settings.engine, "value") else str(self.settings.engine)
                )
                with open_turn_spans(
                    tracer=tracer,
                    engine_code=engine_code,
                    run_id=run_id,
                    thread_id=thread_id,
                    user_input=text,
                    settings=self.settings,
                    snapshot=self.snapshot,
                    trusted_tools=build_trusted_tools_from_snapshot(self.snapshot),
                ) as turn_handle:
                    handle_token = _CURRENT_TURN_HANDLE.set(turn_handle)
                    try:
                        await self._run_locked(run_id, thread_id, text, images=images)
                    finally:
                        _CURRENT_TURN_HANDLE.reset(handle_token)
        except asyncio.CancelledError:
            # 取消发生在获取串行锁之前，也需要完整 RUN_STARTED / RUN_ERROR。
            self.journal.abort(run_id, "CANCELLED_BEFORE_DISPATCH", "Request cancelled before dispatch")
            raise
        finally:
            if not ended:
                queue_span.end()
            entry[1] -= 1
            if entry[1] <= 0 and self._thread_locks.get(thread_id) is entry:
                self._thread_locks.pop(thread_id, None)

    def _check_session_binding(self, thread_id: str, session_id: str) -> None:
        if self.settings.mounted_storage and (
            not isinstance(session_id, str)
            or not session_id.strip()
            or session_id in self._active
            or any(sid == session_id and tid != thread_id for tid, sid in self._sessions.items())
            or (self._persist_sessions and self.journal.bound_to_other_thread(thread_id, session_id))
        ):
            raise RuntimeError("Invalid ACP session binding")

    async def _run_locked(
        self, run_id: str, thread_id: str, text: str, *, images: list[dict[str, str]] | None = None
    ) -> None:
        turn_handle = _CURRENT_TURN_HANDLE.get()
        mapper = EventMapper(self.journal, run_id, thread_id)
        mapping_failed = asyncio.Event()
        entry = ActiveTurn(
            mapper,
            mapping_failed,
            turn_telemetry=turn_handle.turn_telemetry if turn_handle is not None else None,
        )
        observers = ExitStack()
        connection = None
        session_id = None
        started = time.monotonic()
        dispatched = False
        cancellation = PromptCancellation()
        outcome = "error"
        try:
            async with asyncio.timeout(self.settings.prompt_timeout):
                base_text = text
                session_dir = self.session_directory(thread_id)
                prepared: PreparedTurnMedia = await prepare_turn_images(
                    self.settings, self.snapshot, session_dir, base_text, images
                )
                text = prepared.text
                connection = await self._ensure_connected()
                # Reconnecting invalidates old in-memory handles; never create a replacement
                # behind an existing AIDev session ID after a child restart.
                saved_session = self.journal.remote_session(thread_id) if self._persist_sessions else None
                if thread_id in self._unrecoverable or (
                    not saved_session and thread_id not in self._sessions and self.journal.has_thread(thread_id, run_id)
                ):
                    outcome = "unrecoverable"
                    if turn_handle is not None:
                        turn_handle.mark_failed(
                            outcome=outcome,
                            error_type="SessionNotRecoverable",
                            error_message="ACP session context cannot be recovered",
                        )
                    self.journal.abort(run_id, "SESSION_NOT_RECOVERABLE", "ACP session context cannot be recovered")
                    return
                new_session = None
                if thread_id not in self._sessions:
                    if saved_session:
                        self._check_session_binding(thread_id, saved_session)
                        with startup_span(
                            trace.get_tracer(__name__), "adapter.session.load", include_runtime_identity=False
                        ):
                            loaded = await connection.load_session(
                                session_id=saved_session,
                                cwd=str(self.working_directory),
                                mcp_servers=[],
                                _meta={"sessionKey": f"acp-bridge:{saved_session}", "requireExisting": True},
                            )
                        await self.runtime.after_session_load(
                            connection, saved_session, loaded, self.settings, self.snapshot
                        )
                        self._check_session_binding(thread_id, saved_session)
                        self._sessions[thread_id] = saved_session
                    else:
                        new_session = (thread_id, await self._new_session_id(connection))
                session_id = new_session[1] if new_session else self._sessions[thread_id]
                self._check_session_binding(thread_id, session_id)
                observers.callback(
                    context.detach, context.attach(prompt_context(self.settings, self.snapshot, session_dir))
                )
                observers.enter_context(self.runtime.turn(session_id))
                self._active[session_id] = entry
                self.journal.mark_dispatched(run_id, new_session=new_session if self._persist_sessions else None)
                self._sessions[thread_id] = session_id
                if new_session is not None:
                    await self._emit_session_bound(thread_id, run_id, new_session[1])
                if self.settings.mounted_storage:
                    entry.edit_root = session_dir
                dispatched = True
                try:
                    with ExitStack() as prompt_stack:
                        with self.runtime.phase("prompt.prepare"):
                            prompt = prompt_stack.enter_context(
                                knowledge_prompt(self.snapshot, self.journal, run_id, text)
                            )
                            prompt_blocks = [
                                text_block(prompt),
                                *(image_block(img.base64_data, img.mime_type) for img in prepared.native_images),
                            ]
                        self.runtime.prompt_dispatched(session_id)
                        if turn_handle is not None:
                            turn_handle.turn_telemetry.mark_prompt_dispatch()
                        try:
                            response = await self._prompt(
                                connection, session_id, prompt_blocks, mapping_failed, cancellation
                            )
                        except OpenClawAttachmentsUnsupportedError:
                            fallback_text = await fallback_transcribe_turn_images(
                                self.settings,
                                self.snapshot,
                                prepared.loaded_images,
                                base_text,
                            )
                            with knowledge_prompt(
                                self.snapshot, self.journal, run_id, fallback_text
                            ) as fallback_prompt:
                                # 图转文已完成，重新计量纯文本派发到首请求的间隔。
                                if turn_handle is not None:
                                    turn_handle.turn_telemetry.mark_prompt_dispatch()
                                response = await self._prompt(
                                    connection, session_id, [text_block(fallback_prompt)], mapping_failed, cancellation
                                )
                finally:
                    entry.edit_root = None
                mapper.finish(response.stop_reason)
                outcome = "completed"
                if turn_handle is not None:
                    turn_handle.mark_completed(outcome=outcome)
                # A replacement session belongs to a future turn. Keep startup
                # prewarming under its original readiness span.
                Context().run(self._start_standby, connection)
        except VisionTurnError as exc:
            outcome = exc.code.lower()
            if turn_handle is not None:
                turn_handle.mark_failed(outcome=outcome, error_type=exc, error_message=str(exc))
            self.journal.abort(run_id, exc.code, str(exc))
        except EngineExecutionError as exc:
            outcome = "engine_execution_failed"
            if turn_handle is not None:
                turn_handle.mark_failed(
                    outcome=outcome, error_type=exc, error_message="Agent engine reported a failed turn"
                )
            self.journal.abort(run_id, "ENGINE_EXECUTION_FAILED", "Agent engine reported a failed turn")
        except asyncio.CancelledError as exc:
            outcome = "cancelled"
            if turn_handle is not None:
                turn_handle.mark_failed(outcome=outcome, error_type=exc, error_message="ACP execution cancelled")
            if cancellation.confirmed:
                self.journal.abort(run_id, "CANCELLED", "ACP execution cancelled")
            elif dispatched:
                self._unrecoverable.add(thread_id)
                self.journal.abort(run_id, "EXECUTION_UNKNOWN", "ACP execution cancelled; outcome unknown")
            else:
                self.journal.abort(run_id, "CANCELLED_BEFORE_DISPATCH", "Request cancelled before dispatch")
            raise
        except Exception as exc:
            if dispatched:
                self._unrecoverable.add(thread_id)
            code = "EVENT_MAPPING_FAILED" if mapping_failed.is_set() else "EXECUTION_UNKNOWN"
            if not dispatched:
                code = "ACP_NOT_DISPATCHED"
            outcome = code.lower()
            if turn_handle is not None:
                turn_handle.mark_failed(outcome=outcome, error_type=exc, error_message=code)
            logger.warning("ACP run failed: run_id=%s code=%s error=%s", run_id, code, type(exc).__name__)
            self.journal.abort(
                run_id,
                code,
                "ACP execution interrupted; outcome unknown" if dispatched else "ACP request was not dispatched",
            )
        finally:
            observers.close()
            attrs = {"engine": self.settings.engine, "outcome": outcome}
            _ACP_RUNS.add(1, attrs)
            _ACP_RUN_DURATION.record(time.monotonic() - started, attrs)
            if thread_id in self._unrecoverable and self._persist_sessions:
                self.journal.forget_session(thread_id)
            if session_id is not None:
                if self._active.get(session_id) is entry:
                    self._active.pop(session_id, None)
                if (
                    not cancellation.handled
                    and thread_id in self._unrecoverable
                    and connection is not None
                    and connection is self._connection
                ):
                    with suppress(Exception):
                        await asyncio.wait_for(asyncio.shield(connection.cancel(session_id=session_id)), timeout=2)

    async def _prompt(
        self,
        connection,
        session_id: str,
        prompt_blocks: list[Any],
        mapping_failed: asyncio.Event,
        cancellation: PromptCancellation,
    ):
        prompt = asyncio.create_task(
            connection.prompt(
                session_id=session_id,
                prompt=prompt_blocks,
                **self.runtime.prompt_metadata(),
            )
        )
        failed = asyncio.create_task(mapping_failed.wait())
        try:
            await asyncio.wait({prompt, failed}, return_when=asyncio.FIRST_COMPLETED)
            if mapping_failed.is_set():
                raise RuntimeError("ACP event conversion failed")
            return await prompt
        finally:
            # 在取消内部 prompt 任务之前先向引擎发 cancel，确保 OpenClaw 等维护活跃 turn 表的客户端能命中并发送 chat.abort。
            try:
                user_stop = asyncio.current_task() in self._stop_requests
                if user_stop and prompt.done() and not prompt.cancelled() and connection is self._connection:
                    # Stop 与原 prompt 完成同时到达时，不再发送可能误伤下一轮的通知。
                    cancellation.handled = True
                    if not mapping_failed.is_set() and prompt.exception() is None:
                        cancellation.confirmed = prompt.result().stop_reason == "cancelled"
                elif not prompt.done() and connection is self._connection:
                    cancellation.handled = True
                    # 引擎停止工具和模型可能晚于 HTTP 受理。持有原轮锁，停止接收更新和权限请求。
                    grace = 0.5
                    if user_stop:
                        self._active[session_id].stopping = True
                        grace = _USER_CANCEL_GRACE
                    with suppress(Exception):
                        # 等待终态的取消 RPC 和原轮 prompt共用一个预算，不能让迟到的 RPC 脱离轮次锁。
                        waits_for_terminal = (
                            user_stop and getattr(connection, "cancel_waits_for_terminal", False) is True
                        )
                        deadline = asyncio.get_running_loop().time() + grace
                        receipt = await asyncio.wait_for(
                            connection.cancel(session_id=session_id), timeout=grace if waits_for_terminal else 2
                        )
                        # OpenClaw 还可能独立收到 aborted 事件。ACP 通知本身不能证明取消。
                        if receipt is not False and not mapping_failed.is_set():
                            remaining = deadline - asyncio.get_running_loop().time() if waits_for_terminal else grace
                            done, _ = await asyncio.wait({prompt}, timeout=max(0, remaining))
                            if done and not prompt.cancelled() and connection is self._connection:
                                cancellation.confirmed = (
                                    not mapping_failed.is_set() and prompt.result().stop_reason == "cancelled"
                                )
            finally:
                for task in (prompt, failed):
                    if not task.done():
                        task.cancel()
                await asyncio.gather(prompt, failed, return_exceptions=True)

    async def cancel(self, run_id: str) -> None:
        task = self._tasks.get(run_id)
        if task and not task.done():
            # 只取消目标任务；由持有串行锁的任务向 ACP 发送 cancel。
            if not task.cancelling():
                self._stop_requests.add(task)
                task.add_done_callback(self._stop_requests.discard)
                task.cancel()
            # Runner 断连只结束等待，不能再次取消正在收取引擎终态的任务。
            await asyncio.wait({task})
            self.journal.abort(run_id, "CANCELLED_BEFORE_DISPATCH", "Request cancelled before dispatch")

    async def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        await self._discard_standby()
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
