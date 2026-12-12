"""Pi Coding Agent JSONL RPC 适配器：桥接 `pi --mode rpc` 到标准 AG-UI 事件与可续传 Journal。"""

import asyncio
import inspect
import json
import logging
import os
import re
import shutil
import tempfile
import time
import uuid
from collections.abc import Callable
from contextlib import AsyncExitStack, suppress
from pathlib import Path
from typing import Any

from ag_ui.core import (
    CustomEvent,
    RunErrorEvent,
    RunFinishedEvent,
    TextMessageContentEvent,
    TextMessageEndEvent,
    TextMessageStartEvent,
    ToolCallArgsEvent,
    ToolCallEndEvent,
    ToolCallResultEvent,
    ToolCallStartEvent,
)
from opentelemetry import context as otel_context
from opentelemetry import metrics, trace
from opentelemetry.trace import Status, StatusCode

from ...packages.isolation import grant_engine_access, wrap_engine_command
from ...packages.storage import PROJECT_WORKSPACE, atomic_write_private, engine_writable_directory, write_private
from ...protocols.models import Settings
from ...services.config_sync import Snapshot
from ...services.journal import Journal
from ...services.proxies import runtime_mcp_config
from ...telemetry.startup import runtime_attributes

logger = logging.getLogger(__name__)
tracer = trace.get_tracer(__name__)
_SAFE_MODEL_CODE_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:/-]{0,127}$")
_SAFE_TOOL_NAME_RE = re.compile(r"^[A-Za-z0-9_.:-]{1,64}$")
_MAX_TRACED_TOOLS = 256
_MAX_STDOUT_LINE_BYTES = 16 * 1024 * 1024
_MAX_PROMPT_BYTES = 1024 * 1024
_METER = metrics.get_meter(__name__)
_PI_RUNS = _METER.create_counter(
    "aidev_adapter_pi_runs",
    unit="1",
    description="Total Pi RPC runs executed by the sandbox adapter",
)
_PI_RUN_DURATION = _METER.create_histogram(
    "aidev_adapter_pi_run_duration",
    unit="s",
    description="Pi RPC run execution duration in seconds",
)


def _copy_tree(source: Path, destination: Path) -> None:
    if source.is_symlink():
        raise ValueError("unexpected Pi snapshot symlink")
    if source.is_dir():
        destination.mkdir(parents=True, exist_ok=True, mode=0o700)
        for child in source.iterdir():
            _copy_tree(child, destination / child.name)
    elif source.is_file():
        destination.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        write_private(destination, source.read_bytes())
        destination.chmod(source.stat().st_mode & 0o700)


def materialize_pi_home(root: Path, snapshot_path: Path, mcp_urls: dict[str, str] | None = None) -> Path:
    """将只读配置快照物化到可写的 PI_CODING_AGENT_DIR，保留 sessions/ 并改写鉴权 MCP 地址。"""
    home = engine_writable_directory(root / "pi-runtime", boundary=root, recursive=False)
    for name in ("models.json", "settings.json", "AGENTS.md"):
        src = snapshot_path / name
        if src.is_file() and not src.is_symlink():
            dst = home / name
            atomic_write_private(dst, src.read_bytes())
            grant_engine_access(dst, boundary=root)

    mcp_src = snapshot_path / "mcp.json"
    if mcp_src.is_file() and not mcp_src.is_symlink():
        data = json.loads(mcp_src.read_text(encoding="utf-8"))
        servers = data.get("mcpServers")
        if mcp_urls and isinstance(servers, dict):
            for name, proxy_url in mcp_urls.items():
                entry = servers.get(name)
                if isinstance(entry, dict):
                    entry["url"] = proxy_url
                    entry.pop("headers", None)
        mcp_dst = home / "mcp.json"
        atomic_write_private(mcp_dst, json.dumps(data, ensure_ascii=False, indent=2))
        grant_engine_access(mcp_dst, boundary=root)

    skills_dst = home / "skills"
    skills_src = snapshot_path / "skills"
    staged = Path(tempfile.mkdtemp(dir=home, prefix=".skills-"))
    try:
        os.chmod(staged, 0o700)
        if skills_src.is_dir() and not skills_src.is_symlink():
            _copy_tree(skills_src, staged)
        if skills_dst.is_symlink():
            skills_dst.unlink()
        elif skills_dst.exists():
            shutil.rmtree(skills_dst)
        os.replace(staged, skills_dst)
    except Exception:
        shutil.rmtree(staged, ignore_errors=True)
        raise
    grant_engine_access(skills_dst, boundary=root)
    return home


class _PiEventTranslator:
    """将单轮 Pi RPC JSONL 事件转换为标准 AG-UI 事件并同步记录工具 OTel Span。"""

    def __init__(self, journal: Journal, run_id: str, thread_id: str, parent_ctx: otel_context.Context):
        self.journal = journal
        self.run_id = run_id
        self.thread_id = thread_id
        self.parent_ctx = parent_ctx
        self.message_number = 0
        self.active_message_id: str | None = None
        self.tools: dict[str, dict[str, Any]] = {}
        self.tool_spans: dict[str, trace.Span] = {}
        self._traced_tool_count = 0
        self.done = False

    def _emit(self, event) -> None:
        if not self.done:
            self.journal.append(self.run_id, event)

    def _close_message(self) -> None:
        if self.active_message_id is not None:
            self._emit(TextMessageEndEvent(message_id=self.active_message_id))
            self.active_message_id = None

    def _ensure_message(self) -> str:
        if self.active_message_id is None:
            self.message_number += 1
            self.active_message_id = f"{self.run_id}:message:{self.message_number}"
            self._emit(TextMessageStartEvent(message_id=self.active_message_id))
        return self.active_message_id

    def handle_record(self, record: dict[str, Any]) -> bool:
        """处理一条 Pi RPC JSONL 记录；返回 True 表示本轮已彻底收敛。"""
        if self.done:
            return True
        kind = record.get("type")
        if kind == "message_update":
            update = record.get("assistantMessageEvent")
            if not isinstance(update, dict):
                return False
            sub_type = update.get("type")
            delta = update.get("delta")
            if sub_type == "text_delta" and isinstance(delta, str) and delta:
                msg_id = self._ensure_message()
                self._emit(TextMessageContentEvent(message_id=msg_id, delta=delta))
            elif sub_type == "thinking_delta" and isinstance(delta, str) and delta:
                self._emit(
                    CustomEvent(
                        name="acp.session_update",
                        value={"sessionUpdate": "agent_thought_chunk", "content": {"type": "text", "text": delta}},
                    )
                )
            elif sub_type == "error":
                err_msg = str(update.get("error") or "Pi model error")
                self.finish(error="pi_model_error", error_message=err_msg)
                return True
            return False

        if kind == "tool_execution_start":
            self._close_message()
            source_id = str(record.get("toolCallId") or f"tool-{len(self.tools) + 1}")
            tool_name = str(record.get("toolName") or "tool")
            args = record.get("args") if isinstance(record.get("args"), dict) else {}
            tool_id = f"{self.run_id}:tool:{len(self.tools) + 1}"
            self.tools[source_id] = {"id": tool_id, "name": tool_name, "args": args, "done": False}
            self._emit(ToolCallStartEvent(tool_call_id=tool_id, tool_call_name=tool_name))
            self._emit(
                CustomEvent(
                    name="acp.tool_status",
                    value={
                        "toolCallId": tool_id,
                        "update": {
                            "toolCallId": source_id,
                            "title": tool_name,
                            "status": "in_progress",
                            "rawInput": args,
                        },
                    },
                )
            )
            if self._traced_tool_count < _MAX_TRACED_TOOLS and source_id not in self.tool_spans:
                safe_tool_name = tool_name if _SAFE_TOOL_NAME_RE.fullmatch(tool_name) else "tool"
                self._traced_tool_count += 1
                self.tool_spans[source_id] = tracer.start_span(
                    "pi.tool.execution",
                    context=self.parent_ctx,
                    attributes={"aidev.engine": "pi", "gen_ai.tool.name": safe_tool_name},
                )
            return False

        if kind == "tool_execution_update":
            source_id = str(record.get("toolCallId") or "")
            state = self.tools.get(source_id)
            if state and not state["done"]:
                self._emit(
                    CustomEvent(
                        name="acp.tool_status",
                        value={
                            "toolCallId": state["id"],
                            "update": {
                                "toolCallId": source_id,
                                "title": state["name"],
                                "status": "in_progress",
                                "rawOutput": record.get("partialResult"),
                            },
                        },
                    )
                )
            return False

        if kind == "tool_execution_end":
            source_id = str(record.get("toolCallId") or "")
            state = self.tools.get(source_id)
            if state and not state["done"]:
                status = "failed" if record.get("isError") else "completed"
                output = record.get("result")
                self._emit(
                    CustomEvent(
                        name="acp.tool_status",
                        value={
                            "toolCallId": state["id"],
                            "update": {
                                "toolCallId": source_id,
                                "title": state["name"],
                                "status": status,
                                "rawOutput": output,
                            },
                        },
                    )
                )
                self._emit(
                    ToolCallArgsEvent(tool_call_id=state["id"], delta=json.dumps(state["args"], ensure_ascii=False))
                )
                self._emit(ToolCallEndEvent(tool_call_id=state["id"]))
                self._emit(
                    ToolCallResultEvent(
                        tool_call_id=state["id"],
                        message_id=f"{state['id']}:result",
                        role="tool",
                        content=json.dumps({"status": status, "output": output}, ensure_ascii=False),
                    )
                )
                state["done"] = True
            span = self.tool_spans.pop(source_id, None)
            if span is not None:
                if record.get("isError"):
                    span.set_status(Status(StatusCode.ERROR, "failed"))
                span.end()
            return False

        if kind == "message_end":
            message = record.get("message")
            if isinstance(message, dict) and message.get("stopReason") == "error":
                err_msg = str(message.get("errorMessage") or "Pi model error")
                self.finish(error="pi_model_error", error_message=err_msg)
                return True
            return False

        if kind in ("agent_end", "agent_settled"):
            self.finish(stop_reason="end_turn")
            return True

        return False

    def finish(
        self,
        stop_reason: str | None = None,
        *,
        error: str | None = None,
        error_message: str = "Pi execution interrupted; outcome unknown",
    ) -> None:
        if self.done:
            return
        self._close_message()
        for source_id, state in self.tools.items():
            if not state["done"]:
                self._emit(
                    ToolCallArgsEvent(tool_call_id=state["id"], delta=json.dumps(state["args"], ensure_ascii=False))
                )
                self._emit(ToolCallEndEvent(tool_call_id=state["id"]))
                self._emit(
                    ToolCallResultEvent(
                        tool_call_id=state["id"],
                        message_id=f"{state['id']}:result",
                        role="tool",
                        content=json.dumps({"status": "unknown"}, ensure_ascii=False),
                    )
                )
                state["done"] = True
            span = self.tool_spans.pop(source_id, None)
            if span is not None:
                span.end()
        event = (
            RunErrorEvent(message=error_message, code=error)
            if error
            else RunFinishedEvent(thread_id=self.thread_id, run_id=self.run_id, result={"stopReason": stop_reason})
        )
        self.journal.append(self.run_id, event, terminal=True)
        self.done = True


class _SessionUnrecoverableError(RuntimeError):
    """持久化 Pi 会话无法恢复时抛出，阻止静默重建会话导致历史丢失。"""


class PiAdapter:
    """与 serve_runner 协议完全兼容的 Pi RPC 适配器。"""

    def __init__(self, settings: Settings, snapshot: Snapshot):
        self.settings = settings
        self.snapshot = snapshot
        self._run_signals: dict[str, set[asyncio.Event]] = {}
        self.journal = Journal(settings.journal_path, settings.identity, on_event=self._notify_run)
        self._stack = AsyncExitStack()
        self._process: asyncio.subprocess.Process | None = None
        self._reader_task: asyncio.Task | None = None
        self._pending_responses: dict[str, asyncio.Future[dict[str, Any]]] = {}
        self._active_translator: _PiEventTranslator | None = None
        self._active_done: asyncio.Event | None = None
        self._active_run_id: str | None = None
        self._current_thread_id: str | None = None
        self._pi_home: Path | None = None
        self._connect_lock = asyncio.Lock()
        self._turn_lock = asyncio.Lock()
        self._tasks: dict[str, asyncio.Task] = {}
        self._unrecoverable: set[str] = set()
        self._on_session_bound: Callable[[str, str, str], Any] | None = None
        self._closed = False

    def set_session_bound_callback(self, callback: Callable[[str, str, str], Any] | None) -> None:
        self._on_session_bound = callback

    async def _emit_session_bound(self, thread_id: str, run_id: str, remote_session_id: str) -> None:
        callback = self._on_session_bound
        if callback is None:
            return
        try:
            result = callback(thread_id, run_id, remote_session_id)
            if inspect.isawaitable(result):
                await result
        except Exception as exc:
            logger.warning("Failed to emit Pi session.bound callback: error=%s", type(exc).__name__)

    async def __aenter__(self) -> "PiAdapter":
        return self

    async def __aexit__(self, *exc) -> None:
        await self.close()

    def _notify_run(self, run_id: str) -> None:
        for signal in self._run_signals.get(run_id, ()):
            signal.set()

    @property
    def working_directory(self) -> Path:
        return PROJECT_WORKSPACE if self.settings.mounted_storage else self.snapshot.workspace

    async def _ensure_connected(self) -> asyncio.subprocess.Process:
        async with self._connect_lock:
            if self._closed:
                raise RuntimeError("PiAdapter is closed")
            if self._process is not None and self._process.returncode is None:
                return self._process
            await self._reset_process()
            mcp_routes = getattr(self.snapshot, "mcp_routes", None)
            mcp_urls = await self._stack.enter_async_context(
                runtime_mcp_config(mcp_routes, lambda: self.settings.access_token.get_secret_value())
            )
            pi_home = materialize_pi_home(self.settings.state_root, self.snapshot.path, mcp_urls)
            self._pi_home = pi_home
            command = wrap_engine_command(self._build_command(pi_home))
            engine_home = engine_writable_directory(self.settings.root / "engine-home", boundary=self.settings.root)
            tmp_dir = engine_writable_directory(
                self.settings.root / "pi-tmp", boundary=self.settings.root, recursive=False
            )
            cache_dir = engine_writable_directory(
                self.settings.root / "pi-cache", boundary=self.settings.root, recursive=False
            )
            environment = {
                "HOME": str(engine_home),
                **self.settings.engine_env,
                "TMPDIR": str(tmp_dir),
                "XDG_CACHE_HOME": str(cache_dir),
                "PI_CODING_AGENT_DIR": str(pi_home),
            }
            cwd = self.working_directory
            cwd.mkdir(parents=True, exist_ok=True)
            if not self.settings.mounted_storage:
                engine_writable_directory(cwd, boundary=self.settings.root)
            process = await asyncio.create_subprocess_exec(
                *command,
                stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.DEVNULL,
                cwd=str(cwd),
                env=environment,
            )
            self._process = process
            self._reader_task = asyncio.create_task(self._read_stdout(process))
            # 通过 get_state 握手确认 Pi RPC 进程已就绪
            state = await self._send_command("get_state")
            if not state.get("success", False):
                raise RuntimeError(f"Pi RPC handshake failed: {state.get('error')}")
            return process

    def _build_command(self, pi_home: Path) -> list[str]:
        cmd = list(self.settings.command) if self.settings.command else ["pi", "--mode", "rpc"]
        if "--mode" not in cmd:
            cmd.extend(["--mode", "rpc"])
        if self.snapshot.model_code and "--model" not in cmd:
            if not _SAFE_MODEL_CODE_RE.fullmatch(self.snapshot.model_code):
                raise ValueError("invalid Pi model code")
            cmd.extend(["--provider", "bkaidev", "--model", self.snapshot.model_code])
        agents_md = pi_home / "AGENTS.md"
        if agents_md.is_file() and agents_md.read_text(encoding="utf-8").strip():
            cmd.extend(["--append-system-prompt", str(agents_md)])
        skills_dir = pi_home / "skills"
        if skills_dir.is_dir() and any(skills_dir.iterdir()):
            cmd.extend(["--skill", str(skills_dir)])
        sessions_dir = engine_writable_directory(pi_home / "sessions", boundary=pi_home, recursive=False)
        cmd.extend(["--session-dir", str(sessions_dir)])
        return cmd

    async def _reset_process(self) -> None:
        reader = self._reader_task
        self._reader_task = None
        if reader and not reader.done():
            reader.cancel()
            with suppress(asyncio.CancelledError, Exception):
                await reader
        proc = self._process
        self._process = None
        self._current_thread_id = None
        if proc is not None and proc.returncode is None:
            if proc.stdin is not None:
                with suppress(Exception):
                    proc.stdin.close()
            try:
                await asyncio.wait_for(proc.wait(), timeout=3)
            except TimeoutError:
                with suppress(ProcessLookupError):
                    proc.terminate()
                try:
                    await asyncio.wait_for(proc.wait(), timeout=2)
                except TimeoutError:
                    with suppress(ProcessLookupError):
                        proc.kill()
                    await proc.wait()
        for fut in self._pending_responses.values():
            if not fut.done():
                fut.set_exception(RuntimeError("Pi RPC process closed"))
        self._pending_responses.clear()
        with suppress(Exception):
            await self._stack.aclose()
        self._stack = AsyncExitStack()

    async def _read_stdout(self, process: asyncio.subprocess.Process) -> None:
        """按严格 LF(\\n) 拆帧读取 Pi RPC stdout，不把 Unicode 行分隔符当作边界。"""
        assert process.stdout is not None
        buf = bytearray()
        oversized = False
        try:
            while chunk := await process.stdout.read(65536):
                buf.extend(chunk)
                while (idx := buf.find(b"\n")) != -1:
                    if idx > _MAX_STDOUT_LINE_BYTES:
                        logger.warning("Pi RPC stdout line exceeded maximum size; terminating wedged process")
                        oversized = True
                        return
                    raw = bytes(buf[:idx]).rstrip(b"\r")
                    del buf[: idx + 1]
                    if not raw:
                        continue
                    try:
                        record = json.loads(raw.decode("utf-8"))
                    except (UnicodeDecodeError, json.JSONDecodeError):
                        logger.warning("Ignoring malformed Pi RPC stdout line")
                        continue
                    if isinstance(record, dict):
                        self._dispatch_record(record)
                if len(buf) > _MAX_STDOUT_LINE_BYTES:
                    logger.warning("Pi RPC stdout frame exceeded maximum size without newline; terminating process")
                    oversized = True
                    return
        finally:
            if oversized:
                if process.returncode is None:
                    with suppress(ProcessLookupError):
                        process.terminate()
                if self._process is process:
                    self._process = None
                    self._current_thread_id = None
            if self._active_translator is not None and not self._active_translator.done:
                err_code = "pi_frame_oversized" if oversized else "pi_exited"
                err_msg = (
                    "Pi RPC output frame exceeded maximum size limit" if oversized else "Pi process exited unexpectedly"
                )
                self._active_translator.finish(error=err_code, error_message=err_msg)
            if self._active_done is not None:
                self._active_done.set()
            for fut in self._pending_responses.values():
                if not fut.done():
                    fut.set_exception(RuntimeError("Pi RPC stdout oversized" if oversized else "Pi RPC stdout EOF"))
            self._pending_responses.clear()

    def _dispatch_record(self, record: dict[str, Any]) -> None:
        if record.get("type") == "response":
            req_id = record.get("id")
            if isinstance(req_id, str) and req_id in self._pending_responses:
                fut = self._pending_responses.pop(req_id)
                if not fut.done():
                    fut.set_result(record)
            return
        if self._active_translator is not None:
            settled = self._active_translator.handle_record(record)
            if settled and self._active_done is not None:
                self._active_done.set()

    async def _send_command(self, cmd_type: str, **payload: Any) -> dict[str, Any]:
        proc = self._process
        if proc is None or proc.returncode is not None or proc.stdin is None:
            raise RuntimeError("Pi RPC process is not running")
        req_id = uuid.uuid4().hex
        loop = asyncio.get_running_loop()
        fut: asyncio.Future[dict[str, Any]] = loop.create_future()
        self._pending_responses[req_id] = fut
        frame = {"id": req_id, "type": cmd_type, **payload}
        proc.stdin.write(json.dumps(frame, ensure_ascii=False).encode("utf-8") + b"\n")
        await proc.stdin.drain()
        try:
            return await asyncio.wait_for(fut, timeout=30)
        finally:
            self._pending_responses.pop(req_id, None)

    def trace_parent(self, _session: str = "") -> otel_context.Context | None:
        if self._active_translator is not None and not self._active_translator.done:
            return self._active_translator.parent_ctx
        return None

    async def ready(self, *, prewarm_sessions: bool = False) -> None:
        del prewarm_sessions
        await self._ensure_connected()

    async def submit(
        self,
        run_id: str,
        thread_id: str,
        prompt: str,
        *,
        queued_ns: int | None = None,
        require_existing: bool = False,
        remote_session_id: str | None = None,
    ) -> None:
        if self._closed:
            raise RuntimeError("PiAdapter is closed")
        if not isinstance(prompt, str) or not prompt or len(prompt.encode("utf-8")) > _MAX_PROMPT_BYTES:
            raise ValueError("prompt must be nonempty and at most 1 MiB")
        if remote_session_id is not None and (
            not isinstance(remote_session_id, str)
            or not remote_session_id
            or len(remote_session_id) > 256
            or any(ch in remote_session_id for ch in "\r\n\x00")
        ):
            raise ValueError("invalid remote_session_id")
        if len(self._tasks) >= self.settings.max_pending_runs and not self.journal.contains(run_id):
            raise RuntimeError("adapter request queue is full")
        if not self.journal.claim(run_id, thread_id, {"text": prompt}):
            return
        if remote_session_id and not self.journal.remote_session(thread_id):
            self.journal.seed_remote_session(thread_id, remote_session_id)
        if require_existing and not self.journal.remote_session(thread_id):
            self.journal.abort(run_id, "SESSION_NOT_RECOVERABLE", "The persisted Pi session is missing")
            return
        now = time.time_ns()
        start = queued_ns if type(queued_ns) is int and 0 < queued_ns <= now else now
        parent_ctx = otel_context.get_current()
        task = asyncio.create_task(
            self._run_turn(run_id, thread_id, prompt, parent_ctx, queued_ns=start, require_existing=require_existing)
        )
        self._tasks[run_id] = task
        task.add_done_callback(lambda _done, key=run_id: self._tasks.pop(key, None))

    def _validate_session_file(self, candidate: object) -> str | None:
        if not isinstance(candidate, str) or not candidate or self._pi_home is None:
            return None
        sessions_root = (self._pi_home / "sessions").resolve(strict=False)
        path = Path(candidate)
        if path.is_symlink():
            return None
        resolved = path.resolve(strict=False)
        if resolved == sessions_root or not resolved.is_relative_to(sessions_root):
            return None
        current = path
        while current != current.parent:
            if current.is_symlink():
                return None
            if current.resolve(strict=False) == sessions_root:
                break
            current = current.parent
        return str(resolved)

    async def _select_session(self, run_id: str, thread_id: str, *, require_existing: bool = False) -> None:
        if thread_id in self._unrecoverable:
            raise _SessionUnrecoverableError("Pi session context cannot be recovered")
        if self._current_thread_id == thread_id:
            self.journal.mark_dispatched(run_id)
            return
        raw_saved = self.journal.remote_session(thread_id)
        if raw_saved or require_existing:
            saved = self._validate_session_file(raw_saved)
            if not saved or not Path(saved).is_file():
                raise _SessionUnrecoverableError("The persisted Pi session file is missing or invalid")
            resp = await self._send_command("switch_session", sessionPath=saved)
            if not resp.get("success") or (resp.get("data") or {}).get("cancelled"):
                raise _SessionUnrecoverableError("Failed to switch to the persisted Pi session")
            self.journal.mark_dispatched(run_id)
            self._current_thread_id = thread_id
            return
        await self._send_command("new_session")
        state = await self._send_command("get_state")
        session_file = self._validate_session_file((state.get("data") or {}).get("sessionFile"))
        new_session = (thread_id, session_file) if session_file else None
        self.journal.mark_dispatched(run_id, new_session=new_session)
        if new_session is not None:
            await self._emit_session_bound(thread_id, run_id, new_session[1])
        self._current_thread_id = thread_id

    async def _run_turn(
        self,
        run_id: str,
        thread_id: str,
        prompt: str,
        parent_ctx: otel_context.Context,
        *,
        queued_ns: int | None = None,
        require_existing: bool = False,
    ) -> None:
        started = time.monotonic()
        outcome = "ok"
        dispatched = False
        attrs = {**runtime_attributes(), "aidev.engine": "pi"}
        span_attrs = {**attrs, "aidev.run.id": run_id, "aidev.session.code": thread_id}
        token = otel_context.attach(parent_ctx)
        queue_span = tracer.start_span("turn.queue", start_time=queued_ns, attributes=span_attrs)
        queue_ended = False
        try:
            async with self._turn_lock:
                queue_span.end()
                queue_ended = True
                with tracer.start_as_current_span("agent.run", attributes=span_attrs):
                    await self._ensure_connected()
                    await self._select_session(run_id, thread_id, require_existing=require_existing)
                    dispatched = True
                    translator = _PiEventTranslator(self.journal, run_id, thread_id, otel_context.get_current())
                    done = asyncio.Event()
                    self._active_translator = translator
                    self._active_done = done
                    self._active_run_id = run_id
                    try:
                        resp = await self._send_command("prompt", message=prompt)
                        if not resp.get("success", False):
                            outcome = "error"
                            translator.finish(
                                error="pi_prompt_rejected",
                                error_message=str(resp.get("error") or "Pi prompt rejected"),
                            )
                            return
                        disposition = (resp.get("data") or {}).get("disposition")
                        if disposition == "handled":
                            translator.finish(stop_reason="end_turn")
                            return
                        await asyncio.wait_for(done.wait(), timeout=self.settings.prompt_timeout)
                        if not translator.done:
                            translator.finish(stop_reason="end_turn")
                    except TimeoutError:
                        outcome = "timeout"
                        with suppress(Exception):
                            await self._send_command("abort")
                        translator.finish(error="timeout", error_message="Pi turn timed out")
                    finally:
                        self._active_translator = None
                        self._active_done = None
                        self._active_run_id = None
        except _SessionUnrecoverableError as exc:
            outcome = "unrecoverable"
            self.journal.abort(run_id, "SESSION_NOT_RECOVERABLE", str(exc))
        except asyncio.CancelledError:
            outcome = "cancelled"
            if dispatched:
                self._unrecoverable.add(thread_id)
                self.journal.abort(run_id, "EXECUTION_UNKNOWN", "Pi execution cancelled; outcome unknown")
            else:
                self.journal.abort(run_id, "CANCELLED_BEFORE_DISPATCH", "Request cancelled before dispatch")
            raise
        except Exception as exc:
            outcome = "error"
            if dispatched:
                self._unrecoverable.add(thread_id)
            logger.warning("Pi RPC turn failed: run_id=%s error=%s", run_id, type(exc).__name__)
            self.journal.abort(run_id, type(exc).__name__, "Pi execution failed")
        finally:
            if not queue_ended:
                queue_span.end()
            otel_context.detach(token)
            _PI_RUNS.add(1, {**attrs, "outcome": outcome})
            _PI_RUN_DURATION.record(time.monotonic() - started, {**attrs, "outcome": outcome})

    async def cancel(self, run_id: str) -> None:
        if self._active_run_id == run_id and self._process is not None and self._process.returncode is None:
            with suppress(Exception):
                await self._send_command("abort")
        task = self._tasks.get(run_id)
        if task is not None and not task.done():
            task.cancel()
            with suppress(asyncio.CancelledError, Exception):
                await task
        self.journal.abort(run_id, "cancelled", "Turn cancelled")

    async def events(self, run_id: str, after: int = 0):
        signal = asyncio.Event()
        self._run_signals.setdefault(run_id, set()).add(signal)
        cursor = after
        try:
            while True:
                signal.clear()
                batch = self.journal.replay(run_id, cursor)
                for row in batch:
                    cursor = row["sequence"]
                    yield row
                if batch:
                    continue
                if self.journal.terminal(run_id):
                    break
                with suppress(TimeoutError):
                    await asyncio.wait_for(signal.wait(), timeout=0.5)
        finally:
            waiters = self._run_signals.get(run_id)
            if waiters is not None:
                waiters.discard(signal)
                if not waiters:
                    self._run_signals.pop(run_id, None)

    async def close(self) -> None:
        self._closed = True
        run_ids = list(self._tasks)
        for task in list(self._tasks.values()):
            if not task.done():
                task.cancel()
        if self._tasks:
            await asyncio.gather(*self._tasks.values(), return_exceptions=True)
        self._tasks.clear()
        for run_id in run_ids:
            self.journal.abort(run_id, "EXECUTION_UNKNOWN", "Adapter stopped")
        await self._reset_process()
        self.journal.close()
