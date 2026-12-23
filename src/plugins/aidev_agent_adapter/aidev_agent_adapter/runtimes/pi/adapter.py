"""Pi Coding Agent JSONL RPC 适配器：桥接 `pi --mode rpc` 到标准 AG-UI 事件与可续传 Journal。"""

import asyncio
import inspect
import json
import logging
import os
import re
import signal
import stat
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

from .spec import PiSpec
from ..assets import runtime_files
from ...packages.isolation import wrap_engine_command
from ...packages.process import BoundedStderrCollector, signal_process_group, terminate_process_group
from ...packages.storage import PROJECT_WORKSPACE, atomic_write_private, engine_writable_directory
from ...protocols.models import Settings
from ...services.builtin_mcp import BUILTIN_NAME, BuiltinRoute, knowledge_prompt
from ...services.config_sync import Snapshot
from ...services.journal import Journal
from ...services.proxies import runtime_mcp_config
from ...services.tool_runtime import DiscoveryTracker
from ...telemetry import otel
from ...telemetry.genai_contract import (
    DEFAULT_MAX_INPUT_LENGTH,
    DEFAULT_MAX_OUTPUT_LENGTH,
    DESCRIPTION_STRING_LIMIT,
    TOOL_SPAN_NAME,
    build_subject_attributes,
    encode_tool_payload,
    redact_sensitive_text,
    safe_error_type,
    use_legacy_engine_spans,
)
from ...telemetry.startup import runtime_attributes
from ...telemetry.turn_context import (
    TurnTelemetryState,
    attach_turn_telemetry,
    build_trusted_tools_from_snapshot,
    current_trace_id_hex,
    get_turn_telemetry,
)

logger = logging.getLogger(__name__)
tracer = trace.get_tracer(__name__)
_SAFE_MODEL_CODE_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:/-]{0,127}$")
_SAFE_TOOL_NAME_RE = re.compile(r"^[A-Za-z0-9_.:-]{1,64}$")
_CONTEXT_HOOK = "aidev-context.js"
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


def _is_safe_regular_file(path: Path) -> bool:
    """以 O_NOFOLLOW | O_NONBLOCK + S_ISREG 校验路径为常规文件，不读取正文，阻断符号链接/FIFO/设备文件。"""
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    try:
        fd = os.open(path, flags)
    except OSError:
        return False
    try:
        return stat.S_ISREG(os.fstat(fd).st_mode)
    finally:
        os.close(fd)


def _has_nonempty_regular_file(path: Path, *, max_bytes: int = _MAX_PROMPT_BYTES) -> bool:
    """以 O_NOFOLLOW | O_NONBLOCK + S_ISREG + 大小上限安全检查常规文件非空。"""
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    try:
        fd = os.open(path, flags)
    except OSError:
        return False
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            return False
        if st.st_size > max_bytes:
            raise ValueError("AGENTS.md exceeds maximum allowed size")
        data = os.read(fd, max_bytes + 1)
        if len(data) > max_bytes:
            raise ValueError("AGENTS.md exceeds maximum allowed size")
        return bool(data.decode("utf-8").strip())
    finally:
        os.close(fd)


def materialize_pi_home(root: Path, snapshot_path: Path, mcp_urls: dict[str, str] | None = None) -> Path:
    """只替换受管配置，保留 PI_CODING_AGENT_DIR 中的 sessions。"""
    home = engine_writable_directory(root / "pi-runtime", boundary=root, recursive=False)
    with runtime_files(home, snapshot_path, [*PiSpec().managed_files(), _CONTEXT_HOOK]) as stage:
        atomic_write_private(stage / _CONTEXT_HOOK, Path(__file__).with_name(_CONTEXT_HOOK).read_bytes())
        mcp = stage / "mcp.json"
        if mcp_urls and mcp.is_file():
            data = json.loads(mcp.read_text(encoding="utf-8"))
            servers = data.get("mcpServers", {})
            for name, proxy_url in mcp_urls.items():
                entry = servers.get(name)
                if isinstance(entry, dict):
                    entry["url"] = proxy_url
                    entry.pop("headers", None)
            mcp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    return home


class _PiEventTranslator:
    """将单轮 Pi RPC JSONL 事件转换为标准 AG-UI 事件并同步记录工具 OTel Span。"""

    def __init__(
        self,
        journal: Journal,
        run_id: str,
        thread_id: str,
        parent_ctx: otel_context.Context,
        *,
        turn_state: TurnTelemetryState | None = None,
        legacy_mode: bool | None = None,
    ):
        self.journal = journal
        self.run_id = run_id
        self.thread_id = thread_id
        self.parent_ctx = parent_ctx
        self.turn_state = turn_state if turn_state is not None else get_turn_telemetry(parent_ctx)
        self._legacy = use_legacy_engine_spans("pi") if legacy_mode is None else legacy_mode
        self.message_number = 0
        self.active_message_id: str | None = None
        self.tools: dict[str, dict[str, Any]] = {}
        self.tool_spans: dict[str, trace.Span] = {}
        self._closed_tool_ids: set[str] = set()
        self._traced_tool_count = 0
        self.done = False
        self.stop_reason = "end_turn"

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
            raw_source_id = record.get("toolCallId")
            has_real_id = isinstance(raw_source_id, str) and bool(raw_source_id.strip())
            source_id = raw_source_id.strip() if has_real_id else f"tool-{len(self.tools) + 1}"
            raw_tool_name = record.get("toolName")
            has_real_name = isinstance(raw_tool_name, str) and bool(raw_tool_name.strip())
            tool_name = raw_tool_name.strip() if has_real_name else "tool"
            has_args = "args" in record and record["args"] is not None
            raw_args = record.get("args")
            args = raw_args if isinstance(raw_args, dict) else {}
            if source_id in self.tools:
                return False
            tool_id = f"{self.run_id}:tool:{len(self.tools) + 1}"
            self.tools[source_id] = {"id": tool_id, "name": tool_name, "args": args, "done": False}
            if self.turn_state is not None:
                self.turn_state.register_ui_mapping(source_id, tool_id)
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
            if (
                self._traced_tool_count < _MAX_TRACED_TOOLS
                and source_id not in self.tool_spans
                and source_id not in self._closed_tool_ids
            ):
                self._traced_tool_count += 1
                self.tool_spans[source_id] = self._start_tool_span(
                    source_id=source_id,
                    ui_tool_call_id=tool_id,
                    has_real_id=has_real_id,
                    tool_name=tool_name,
                    has_real_name=has_real_name,
                    has_args=has_args,
                    raw_args=raw_args,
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
                self._closed_tool_ids.add(source_id)
                if (
                    not self._legacy
                    and "result" in record
                    and record["result"] is not None
                    and otel.any_target_captures_content()
                ):
                    span.set_attribute(
                        "gen_ai.tool.call.result",
                        encode_tool_payload(record["result"], DEFAULT_MAX_OUTPUT_LENGTH),
                    )
                if record.get("isError"):
                    if not self._legacy:
                        span.set_attribute("error.type", "ToolExecutionError")
                    span.set_status(Status(StatusCode.ERROR, "failed"))
                elif not self._legacy:
                    span.set_status(Status(StatusCode.OK))
                span.end()
            return False

        if kind == "message_end":
            message = record.get("message")
            if isinstance(message, dict) and message.get("stopReason") == "error":
                err_msg = str(message.get("errorMessage") or "Pi model error")
                self.finish(error="pi_model_error", error_message=err_msg)
                return True
            if isinstance(message, dict) and message.get("role", "assistant") == "assistant":
                reason = message.get("stopReason")
                if reason == "aborted":
                    self.finish(error="cancelled", error_message="Pi turn aborted")
                    return True
                self.stop_reason = "max_tokens" if reason in ("length", "max_tokens") else "end_turn"
            return False

        if kind in ("agent_end", "agent_settled"):
            self.finish(stop_reason=self.stop_reason)
            return True

        return False

    def _start_tool_span(
        self,
        *,
        source_id: str,
        ui_tool_call_id: str,
        has_real_id: bool,
        tool_name: str,
        has_real_name: bool,
        has_args: bool,
        raw_args: Any,
    ) -> trace.Span:
        safe_tool_name = tool_name if has_real_name and _SAFE_TOOL_NAME_RE.fullmatch(tool_name) else None
        if self._legacy:
            return tracer.start_span(
                "pi.tool.execution",
                context=self.parent_ctx,
                kind=trace.SpanKind.INTERNAL,
                attributes={"aidev.engine": "pi", "gen_ai.tool.name": safe_tool_name or "tool"},
            )
        if self.turn_state is not None:
            resolved = self.turn_state.resolve_tool_call(source_id, is_synthetic=not has_real_id)
            call_index = self.turn_state.next_tool_call_index()
            subject_attrs = dict(self.turn_state.subject_attrs)
        else:
            resolved = None
            call_index = self._traced_tool_count
            subject_attrs = build_subject_attributes(engine="pi")

        effective_name = safe_tool_name or (resolved.model_name if resolved is not None else None)
        attrs: dict[str, Any] = {
            **subject_attrs,
            "aidev.engine.code": "pi",
            "aidev.telemetry.source": "pi.rpc",
            "gen_ai.operation.name": "execute_tool",
            "gen_ai.tool.type": "function",
            "tool.call_index": call_index,
            "aidev.tool.call_id.ui": ui_tool_call_id,
        }
        if effective_name:
            attrs["gen_ai.tool.name"] = effective_name
            attrs["tool.name"] = effective_name
        if resolved is not None:
            attrs["gen_ai.tool.call.id"] = resolved.call_id
            attrs["aidev.tool.call_id.source"] = resolved.id_source
            if otel.any_target_captures_content():
                desc = resolved.description or (
                    self.turn_state.lookup_description(effective_name) if self.turn_state is not None else None
                )
                if desc:
                    attrs["gen_ai.tool.description"] = redact_sensitive_text(desc)[:DESCRIPTION_STRING_LIMIT]
        else:
            attrs["gen_ai.tool.call.id"] = source_id if has_real_id else ""
            attrs["aidev.tool.call_id.source"] = "execution_only" if has_real_id else "synthetic"

        trusted = self.turn_state.lookup_trusted_tool(effective_name) if self.turn_state is not None else None
        if trusted is not None:
            if trusted.tool_type == "mcp" and trusted.mcp_server_name:
                attrs["tool.type"] = "mcp"
                attrs["mcp.method.name"] = "tools/call"
                attrs["mcp.server.name"] = trusted.mcp_server_name
                attrs["mcp.transport"] = trusted.mcp_transport or "unknown"
            elif trusted.tool_type == "http_api" and trusted.tool_code:
                attrs["tool.type"] = "http_api"
                attrs["tool.code"] = trusted.tool_code

        if has_args and otel.any_target_captures_content():
            encoded_args = encode_tool_payload(raw_args, DEFAULT_MAX_INPUT_LENGTH)
            attrs["gen_ai.tool.call.arguments"] = encoded_args
            attrs["tool.input"] = encoded_args

        return tracer.start_span(
            TOOL_SPAN_NAME,
            context=self.parent_ctx,
            kind=trace.SpanKind.INTERNAL,
            attributes=attrs,
        )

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
        close_error_type = safe_error_type(
            "TimeoutError" if error == "timeout" else ("CancelledError" if error == "cancelled" else error),
            default="MissingToolTerminal",
        )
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
                self._closed_tool_ids.add(source_id)
                if not self._legacy:
                    span.set_attribute("error.type", close_error_type)
                span.set_status(Status(StatusCode.ERROR, close_error_type))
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

    _SHUTDOWN_STDIN_TIMEOUT: float = 3.0
    _SHUTDOWN_TERM_TIMEOUT: float = 2.0

    def __init__(self, settings: Settings, snapshot: Snapshot):
        self.settings = settings
        self.snapshot = snapshot
        self._run_signals: dict[str, set[asyncio.Event]] = {}
        self.journal = Journal(settings.journal_path, settings.identity, on_event=self._notify_run)
        self._stack = AsyncExitStack()
        self._stack_active = False
        self._process: asyncio.subprocess.Process | None = None
        self._reader_task: asyncio.Task | None = None
        self._stderr_collector: BoundedStderrCollector | None = None
        self._discovery_tracker: DiscoveryTracker | None = None
        self._cleanup_tasks: set[asyncio.Task[None]] = set()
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
        for waiter in self._run_signals.get(run_id, ()):
            waiter.set()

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
            tracker = DiscoveryTracker(is_active=self.has_active_turn)
            self._discovery_tracker = tracker
            self._stack_active = True
            mcp_urls = await self._stack.enter_async_context(
                runtime_mcp_config(
                    mcp_routes,
                    lambda: self.settings.access_token.get_secret_value(),
                    is_active=self.has_active_turn,
                    discovery_tracker=tracker,
                )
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
            environment.pop("AIDEV_PI_BUILTIN_MCP", None)
            if isinstance((mcp_routes or {}).get(BUILTIN_NAME), BuiltinRoute):
                environment["AIDEV_PI_BUILTIN_MCP"] = mcp_urls[BUILTIN_NAME]
            cwd = self.working_directory
            cwd.mkdir(parents=True, exist_ok=True)
            if not self.settings.mounted_storage:
                engine_writable_directory(cwd, boundary=self.settings.root)
            process = await asyncio.create_subprocess_exec(
                *command,
                stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                cwd=str(cwd),
                env=environment,
                start_new_session=True,
            )
            self._process = process
            stderr_collector = BoundedStderrCollector(process.stderr)
            self._stderr_collector = stderr_collector
            self._reader_task = asyncio.create_task(self._read_stdout(process))
            # 通过 get_state 握手确认 Pi RPC 进程已就绪
            try:
                state = await self._send_command("get_state")
                if not state.get("success", False):
                    raise RuntimeError(f"Pi RPC handshake failed: {state.get('error')}")
            except asyncio.CancelledError:
                await self._reset_process(clear_tracker=False)
                raise
            except Exception:
                if process.returncode is None:
                    with suppress(TimeoutError):
                        await asyncio.wait_for(process.wait(), timeout=0.2)
                returncode = process.returncode
                await self._reset_process(clear_tracker=False)
                discovery_error = tracker.unrecovered_failure()
                hint = stderr_collector.sanitized_hint()
                if discovery_error is not None:
                    logger.warning(
                        "Pi startup failed due to builtin MCP discovery: reason=%s status=%s code=%s request_id=%s",
                        discovery_error.diagnostic.reason,
                        discovery_error.diagnostic.http_status,
                        discovery_error.diagnostic.error_code,
                        discovery_error.diagnostic.request_id,
                    )
                    raise discovery_error from None
                if returncode is not None:
                    logger.warning("Pi process exited during startup: status=%s hint=%s", returncode, hint)
                    raise RuntimeError(f"Pi process exited with status {returncode}") from None
                raise
            tracker.mark_ready()
            return process

    def _build_command(self, pi_home: Path) -> list[str]:
        cmd = list(self.settings.command) if self.settings.command else ["pi", "--mode", "rpc"]
        if "--mode" not in cmd:
            cmd.extend(["--mode", "rpc"])
        if self.snapshot.model_code and "--model" not in cmd:
            if not _SAFE_MODEL_CODE_RE.fullmatch(self.snapshot.model_code):
                raise ValueError("invalid Pi model code")
            cmd.extend(["--provider", "bkaidev", "--model", self.snapshot.model_code])
        if "--extension" not in cmd:
            cmd.extend(["--extension", str(pi_home / _CONTEXT_HOOK)])
        # 禁止 root 直接读取引擎可写目录中的文件内容；仅从 Adapter 私有只读快照判定非空，并核验目标为常规文件。
        source_agents = self.snapshot.path / "AGENTS.md"
        agents_md = pi_home / "AGENTS.md"
        if _has_nonempty_regular_file(source_agents) and _is_safe_regular_file(agents_md):
            cmd.extend(["--append-system-prompt", str(agents_md)])
        source_skills = self.snapshot.path / "skills"
        skills_dir = pi_home / "skills"
        if (
            not source_skills.is_symlink()
            and source_skills.is_dir()
            and any(source_skills.iterdir())
            and not skills_dir.is_symlink()
            and skills_dir.is_dir()
        ):
            cmd.extend(["--skill", str(skills_dir)])
        sessions_dir = engine_writable_directory(pi_home / "sessions", boundary=pi_home, recursive=False)
        cmd.extend(["--session-dir", str(sessions_dir)])
        return cmd

    async def _teardown_resources(
        self,
        reader: asyncio.Task[None] | None,
        proc: asyncio.subprocess.Process | None,
        stderr_collector: BoundedStderrCollector | None,
        stack: AsyncExitStack | None,
    ) -> None:
        """统一按“停 stdout -> 持续排空 stderr 至进程组终止 -> 收尾 stderr 与本地代理”顺序清理。"""
        try:
            if reader is not None and not reader.done():
                reader.cancel()
                with suppress(asyncio.CancelledError, Exception):
                    await reader
            if proc is not None:
                with suppress(Exception):
                    await terminate_process_group(
                        proc,
                        stdin_timeout=self._SHUTDOWN_STDIN_TIMEOUT,
                        term_timeout=self._SHUTDOWN_TERM_TIMEOUT,
                        close_stdin=True,
                        isolated=True,
                    )
        finally:
            if stderr_collector is not None:
                with suppress(Exception):
                    await stderr_collector.close(drain_timeout=0.2)
            if stack is not None:
                with suppress(Exception):
                    await stack.aclose()

    def _start_cleanup(self, *, clear_tracker: bool) -> asyncio.Task[None] | None:
        reader, self._reader_task = self._reader_task, None
        stderr_collector, self._stderr_collector = self._stderr_collector, None
        proc, self._process = self._process, None
        self._current_thread_id = None
        if clear_tracker:
            self._discovery_tracker = None
        for fut in self._pending_responses.values():
            if not fut.done():
                fut.set_exception(RuntimeError("Pi RPC process closed"))
        self._pending_responses.clear()
        stack: AsyncExitStack | None = None
        if self._stack_active:
            stack = self._stack
            self._stack = AsyncExitStack()
            self._stack_active = False
        if reader is None and proc is None and stderr_collector is None and stack is None:
            return None
        task = asyncio.create_task(self._teardown_resources(reader, proc, stderr_collector, stack))
        self._cleanup_tasks.add(task)
        task.add_done_callback(self._cleanup_tasks.discard)
        return task

    async def _reset_process(self, *, clear_tracker: bool = True) -> None:
        self._start_cleanup(clear_tracker=clear_tracker)
        while pending := [task for task in self._cleanup_tasks if not task.done()]:
            await asyncio.gather(*(asyncio.shield(task) for task in pending))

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
                    signal_process_group(process.pid, signal.SIGTERM)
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

    def has_active_turn(self) -> bool:
        return self._active_translator is not None and not self._active_translator.done

    def unrecovered_discovery_failure(self):
        return self._discovery_tracker.unrecovered_failure() if self._discovery_tracker is not None else None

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
                with (
                    tracer.start_as_current_span("agent.run", attributes=span_attrs),
                    knowledge_prompt(self.snapshot, self.journal, run_id, prompt) as turn_prompt,
                ):
                    await self._ensure_connected()
                    await self._select_session(run_id, thread_id, require_existing=require_existing)
                    dispatched = True
                    turn_telemetry = TurnTelemetryState(
                        engine="pi",
                        run_id=run_id,
                        thread_id=thread_id,
                        trace_id=current_trace_id_hex(),
                        subject_attrs=build_subject_attributes(
                            engine="pi",
                            agent_code=self.settings.agent_code,
                            agent_id=self.snapshot.agent_id,
                            agent_name=self.snapshot.agent_name,
                            conversation_id=thread_id,
                        ),
                        trusted_tools=build_trusted_tools_from_snapshot(self.snapshot),
                    )
                    turn_ctx = attach_turn_telemetry(turn_telemetry)
                    translator = _PiEventTranslator(
                        self.journal,
                        run_id,
                        thread_id,
                        turn_ctx,
                        turn_state=turn_telemetry,
                    )
                    done = asyncio.Event()
                    self._active_translator = translator
                    self._active_done = done
                    self._active_run_id = run_id
                    try:
                        resp = await self._send_command("prompt", message=turn_prompt)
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
