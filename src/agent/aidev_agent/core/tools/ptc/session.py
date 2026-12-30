"""Runtime-scoped Runner deployment, serial execution and call-result ledger.

This first version intentionally does not resume across Worker replacement or
human approval. A lost process fails closed; it never re-executes user code.
"""

from __future__ import annotations

import asyncio
import base64
import contextlib
import hashlib
import json
import logging
import math
import shlex
import time
import uuid
from collections.abc import Iterable
from copy import deepcopy
from dataclasses import dataclass, field
from importlib.resources import files
from pathlib import PurePosixPath
from threading import Event, Lock, RLock
from typing import Protocol, runtime_checkable

from aidev_agent.pydantic_models import PtcSettings
from aidev_agent.utils.tracing import recording_span

from .protocol import TERMINAL_EVENTS, PtcError, digest, encode, validate_event

logger = logging.getLogger(__name__)
MAX_RESPONSE = 1024 * 1024
INLINE_REQUEST_LIMIT = 48 * 1024
LOST_EXIT_CODE = 79

# The deployment directory is writable. Pin the SDK bytes outside the sandbox,
# then execute exactly the bytes that were verified, including in child processes.
_RUNNER_BOOTSTRAP = """import hashlib, sys
loader, digest = sys.argv[1:3]
del sys.argv[:3]
path = sys.argv[0]
with open(path, "rb") as file:
    source = file.read(1048577)
if hashlib.sha256(source).hexdigest() != digest:
    sys.exit(79)
exec(compile(source, path, "exec"), dict(__name__="__main__", __file__=path, _loader=loader, _digest=digest))
"""


_EVENT_METADATA = frozenset(
    {"type", "seq", "protocol_version", "execution_id", "runner_instance_id", "worker_pid", "supervisor_pid"}
)


@runtime_checkable
class ResultFinalizer(Protocol):
    """Host policy for one Runtime. Never exposed in the Python environment."""

    def observe(self, sources: Iterable[dict]) -> None: ...
    def __call__(self, result: dict, *, truncated: frozenset[tuple[str, ...]]) -> dict: ...
    def finish(self) -> None: ...
    def clear(self) -> None: ...


@dataclass
class ExecutionRecord:
    execution_id: str
    fingerprint: str
    calls: dict[str, tuple[str, dict]] = field(default_factory=dict)
    result: dict | None = None
    instance_id: str | None = None
    worker_pid: int | None = None


class PtcSessionManager:
    """Own Runner deployment, protocol exchanges and one Runtime's execution ledger."""

    def __init__(self, runtime_resolver, settings: PtcSettings):
        self.backend = None
        self.settings = settings
        self._runtime_resolver = runtime_resolver
        self._runtime_state = {}
        self.directory = PurePosixPath(".ptc") / uuid.uuid4().hex
        self.asset = None
        self._runner_digest: str | None = None
        self._files: set[str] = set()
        self._executions: set[str] = set()
        self._ready = False
        self._closed = Event()
        self._lock = RLock()
        self._records: dict[str, ExecutionRecord] = {}
        self._gate = Lock()
        self._cached_bytes = 0
        self._finalizer: ResultFinalizer | None = None

    def bind_result_finalizer(self, policy: ResultFinalizer) -> ResultFinalizer:
        """Graphs rebuilt on one Runtime share the same result policy and its lifetime."""
        with self._lock:
            if self._closed.is_set():
                raise PtcError("RUNTIME_CLOSED", "PTC Runtime has ended")
            if self._finalizer != policy:
                if self._records:
                    raise PtcError("START_CONFLICT", "Cannot replace the result policy of an active Runtime")
                self._finalizer = policy
            return self._finalizer

    def _write(self, path: str, content: str) -> None:
        self._files.add(path)
        result = self.backend.write(path, content, state=self._runtime_state)
        if result.error:
            raise PtcError("ASSET_WRITE_FAILED", "Runtime could not write the PTC file")

    def _prepare(self) -> None:
        with self._lock:
            if self._closed.is_set():
                raise PtcError("RUNTIME_CLOSED", "PTC Runtime has ended")
            if self._ready:
                return
            if self.backend is None:
                if not self._runtime_resolver.has_runtime("ptc"):
                    raise PtcError("SANDBOX_NOT_CONFIGURED", "No Runtime is bound to the ptc target")
                self.backend = self._runtime_resolver.resolve_backend("ptc")
            # A timed-out write may have succeeded. A new name avoids overwriting it.
            self.asset = str(self.directory / f"runner-{uuid.uuid4().hex[:8]}.py")
            source = files("aidev_agent.core.tools.ptc.sandbox_assets").joinpath("runner.py").read_text()
            self._runner_digest = hashlib.sha256(source.encode()).hexdigest()
            self._write(self.asset, source)
            self._ready = True

    def _runtime_lost(self) -> None:
        """The sandbox was rebuilt or destroyed: drop its deployment, keep the session usable.

        The interrupted execution still fails and its record blocks replay; only new
        executions redeploy the Runner (under a fresh name) into the new sandbox.
        """
        with self._lock:
            self._ready = False
            self._executions.clear()
            self._files.clear()

    def _execute(self, command: list[str], *, timeout: int | None = None):
        """Run a host-built command against the current deployment."""
        script = shlex.join(command)
        # A normal backend may rebuild a lost sandbox. Never redeploy/restart
        # an active execution there: its unique deployment must still exist.
        script = f"test -f {shlex.quote(self.asset)} || exit {LOST_EXIT_CODE}; " + script
        result = self.backend.execute(
            script,
            timeout=timeout or self.settings.http_timeout,
            max_output_size=MAX_RESPONSE + 1,
            state=self._runtime_state,
        )
        if result.exit_code == LOST_EXIT_CODE:
            self._runtime_lost()
            raise PtcError("EXECUTION_LOST", "The original PTC Runner no longer exists")
        return result

    def _run_python(self, code: str, *args: str, timeout: int | None = None):
        """Run fixed SDK code with Python's isolated import path."""
        return self._execute(["python3", "-I", "-c", code, *args], timeout=timeout)

    def _execute_runner(self, execution_id: str, data: bytes, *, timeout: int | None = None):
        """All exchanges, including shutdown, execute only the verified Runner bytes."""
        if not self._ready or self._runner_digest is None:
            raise PtcError("EXECUTION_LOST", "The original PTC Runner no longer exists")
        root = str(self.directory / f"ptc-{execution_id}")
        if len(data) <= INLINE_REQUEST_LIMIT:
            mode, payload = "exchange", base64.b64encode(data).decode("ascii")
        else:
            mode, payload = "exchange-file", str(self.directory / f"payload-{uuid.uuid4().hex}.json")
            with self._lock:
                if self._closed.is_set():
                    raise PtcError("RUNTIME_CLOSED", "PTC Runtime has ended")
                self._write(payload, data.decode("utf-8"))
        # The first copy runs here. The second is passed to the supervisor and worker
        # so both can verify their own bytes without trusting a loader on disk.
        return self._run_python(
            _RUNNER_BOOTSTRAP, _RUNNER_BOOTSTRAP, self._runner_digest, self.asset, mode, root, payload, timeout=timeout
        )

    def _exchange_once(self, request: dict, timeout: int | None = None) -> dict:
        try:
            data = encode(request)
            self._prepare()
            with self._lock:
                if self._closed.is_set():
                    raise PtcError("RUNTIME_CLOSED", "PTC Runtime has ended")
                if request["op"] == "start":
                    self._executions.add(request["execution_id"])
            result = self._execute_runner(request["execution_id"], data, timeout=timeout)

            stdout = result.stdout if result.stdout is not None else result.output
            if result.exit_code != 0 or len(stdout.encode("utf-8")) > MAX_RESPONSE + 1:
                raise PtcError("TRANSPORT_UNCERTAIN", "PTC bridge did not return a complete response")
            try:
                event = json.loads(stdout)
            except (ValueError, TypeError) as error:
                raise PtcError("TRANSPORT_UNCERTAIN", "Invalid PTC bridge response") from error
            if isinstance(event, dict) and "transport_error" in event:
                code = event["transport_error"]
                known = {
                    "START_CONFLICT",
                    "RESUME_CONFLICT",
                    "STALE_CALL",
                    "INVALID_CURSOR",
                    "EXECUTION_LOST",
                    "RUNTIME_CLOSED",
                }
                # One lost Supervisor fails only its execution (record keeps it from replaying);
                # the Runtime and deployed Runner stay usable for new executions.
                raise PtcError(code if code in known else "PROTOCOL_ERROR", "PTC bridge rejected the request")
            return event
        except PtcError:
            raise
        except NotImplementedError as error:
            raise PtcError("UNSUPPORTED_RUNTIME", "The Runtime must implement write and execute") from error
        except Exception as error:
            if getattr(error, "retryable", False):
                raise PtcError("TRANSPORT_UNCERTAIN", "PTC Runtime connection was interrupted") from error
            if getattr(error, "code", None) == "SANDBOX_NOT_FOUND":
                self._runtime_lost()
                raise PtcError("EXECUTION_LOST", "The original PTC Runner no longer exists") from error
            raise PtcError("RUNTIME_ERROR", "PTC Runtime operation failed") from error

    async def exchange(self, request: dict, timeout: int | None = None) -> dict:
        # The worker thread cannot be cancelled; the HTTP timeout is what bounds it.
        return await asyncio.to_thread(self._exchange_once, request, timeout)

    def _shutdown_executions(self, deadline: float) -> None:
        unconfirmed = []
        # Losing the runtime invalidates the live set. Keep the shutdown snapshot stable.
        for execution_id in tuple(self._executions):
            remaining = deadline - time.monotonic()
            if remaining <= 0 or not self._ready:
                unconfirmed.append(execution_id)
                continue
            request = {"protocol_version": 1, "execution_id": execution_id, "op": "shutdown", "wait_seconds": 0}
            try:
                result = self._execute_runner(execution_id, encode(request), timeout=min(5, math.ceil(remaining)))
                if result.exit_code != 0:
                    unconfirmed.append(execution_id)
            except Exception:
                logger.debug("PTC execution %s cleanup failed", execution_id, exc_info=True)
                unconfirmed.append(execution_id)
        if unconfirmed:
            logger.warning(
                "PTC cleanup unconfirmed for %d execution(s); supervisors exit via the close fence: %s",
                len(unconfirmed),
                ", ".join(unconfirmed),
            )

    def close(self):
        with self._lock:
            if self._closed.is_set():
                return
            self._closed.set()
            if self._finalizer is not None:
                self._finalizer.clear()
            if self.backend is None or not self._ready:
                return
            deadline = time.monotonic() + 10
            # Supervisors watch the fence even when shutdown cannot be delivered.
            with contextlib.suppress(Exception):
                self._run_python(
                    "import pathlib,sys; pathlib.Path(sys.argv[1]).touch()", str(self.directory / ".closed"), timeout=2
                )
            self._shutdown_executions(deadline)
            if self._ready:
                with contextlib.suppress(Exception):
                    self._run_python(
                        "import pathlib,sys; [pathlib.Path(p).unlink(missing_ok=True) for p in sys.argv[1:]]",
                        *sorted(self._files),
                        timeout=2,
                    )

    def _charge_result(self, value) -> int:
        size = len(encode(value))
        if self._cached_bytes + size > self.settings.max_cached_bytes:
            raise PtcError("RESULT_BUDGET_EXCEEDED", "PTC Runtime result cache budget exceeded")
        self._cached_bytes += size
        return size

    async def _exchange(self, request, deadline):
        with recording_span(
            "ptc.exchange",
            attributes={
                "ptc.execution_id": request["execution_id"],
                "ptc.operation": request["op"],
                "ptc.op_id": request["op_id"],
                "ptc.retry_count": 0,
            },
        ) as span:
            return await self._exchange_with_retries(request, deadline, span)

    async def _exchange_with_retries(self, request, deadline, span):
        for attempt in range(self.settings.reconnect_attempts + 1):
            if self._closed.is_set():
                raise PtcError("RUNTIME_CLOSED", "PTC Runtime has ended")
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise PtcError("EXECUTION_TIMEOUT", "PTC execution deadline exceeded")
            # Bound the bridge wait and the HTTP request by the remaining execution budget.
            request = {
                **request,
                "wait_seconds": max(0, min(request.get("wait_seconds", self.settings.wait_seconds), remaining - 1)),
            }
            timeout = max(1, min(self.settings.http_timeout, math.ceil(remaining)))
            try:
                return await self.exchange(request, timeout)
            except PtcError as error:
                if error.code != "TRANSPORT_UNCERTAIN":
                    raise
                if attempt == self.settings.reconnect_attempts:
                    span.set_attribute("ptc.retry.exhausted", True)
                    raise
                delay = min(0.1 * 2**attempt, 1)
                cause = error
                while cause.__cause__ is not None:
                    cause = cause.__cause__
                span.set_attribute("ptc.retry_count", attempt + 1)
                span.add_event(
                    "ptc.retry",
                    {
                        "retry.count": attempt + 1,
                        "retry.delay_seconds": delay,
                        "error.type": type(cause).__name__ if cause is not error else error.code,
                    },
                )
                logger.warning(
                    "PTC %s execution=%s: retry %d/%d after transport interruption",
                    request["op"],
                    request["execution_id"],
                    attempt + 1,
                    self.settings.reconnect_attempts,
                )
                await asyncio.sleep(delay)

    def _request(self, record, operation, **fields):
        return {
            "protocol_version": 1,
            "execution_id": record.execution_id,
            "op": operation,
            "op_id": uuid.uuid4().hex,
            "wait_seconds": self.settings.wait_seconds,
            **fields,
        }

    async def execute(
        self,
        key: str,
        code: str,
        inputs: dict,
        invoke_tool,
        *,
        runtime_state: dict | None = None,
        finalize: ResultFinalizer | None = None,
    ):
        if not self._gate.acquire(blocking=False):
            raise PtcError("EXECUTION_BUSY", "Only one PTC execution may run in this Runtime")
        record = None
        try:
            if self._closed.is_set():
                raise PtcError("RUNTIME_CLOSED", "PTC Runtime has ended")
            if runtime_state is not None:
                with self._lock:
                    self._runtime_state = {
                        "runtime_paas_sbx_pv": deepcopy(runtime_state.get("runtime_paas_sbx_pv", []))
                    }
            if len(code.encode("utf-8")) > self.settings.max_code_bytes:
                raise PtcError("CODE_TOO_LARGE", "PTC code exceeds its byte limit")
            # A replay must never return a result produced under a different policy.
            if self._records and finalize is not self._finalizer:
                raise PtcError("START_CONFLICT", "PTC result policy changed")
            self._finalizer = finalize
            identity = digest({"code": code, "inputs": inputs})
            record = self._records.get(key)
            if record is not None:
                if record.fingerprint != identity:
                    raise PtcError("START_CONFLICT", "This tool call already refers to different PTC code")
                if record.result is None:
                    raise PtcError("EXECUTION_LOST", "Previous PTC execution cannot be safely restarted")
                return record.result
            if len(self._records) >= self.settings.max_executions:
                raise PtcError("EXECUTION_BUDGET_EXCEEDED", "PTC Runtime execution budget exceeded")
            record = self._records[key] = ExecutionRecord(uuid.uuid4().hex, identity)
            return await self._run(record, code, inputs, invoke_tool, finalize)
        finally:
            self._gate.release()

    def _observe_call(self, event, response, finalize):
        # Register before resuming the Runner. Later calls can fail or time out without a terminal event.
        sources = [response]
        if response.get("ok") is True:
            sources.append({event["name"]: event["arguments"]})
        with self._lock:
            if self._closed.is_set():
                raise PtcError("RUNTIME_CLOSED", "PTC Runtime has ended")
            finalize.observe(sources)

    def _finalize_result(self, event, finalize):
        # Runner caps stdout in bytes and exception messages in characters.
        # Keep the transport details here. The host policy only needs the affected paths.
        truncated = set()
        if event.get("stdout_truncated"):
            truncated.add(("stdout",))
        error = event.get("error")
        if isinstance(error, dict) and isinstance(error.get("message"), str) and len(error["message"]) == 4096:
            truncated.add(("error", "message"))
        data = {k: v for k, v in event.items() if k not in _EVENT_METADATA}
        with self._lock:
            if self._closed.is_set():
                raise PtcError("RUNTIME_CLOSED", "PTC Runtime has ended")
            event.update(finalize(data, truncated=frozenset(truncated)))

    async def _run(self, record, code, inputs, invoke_tool, finalize):
        deadline = time.monotonic() + self.settings.execution_seconds
        request = self._request(
            record,
            "start",
            code=code,
            inputs=inputs,
            limits={
                "execution_seconds": self.settings.execution_seconds,
                "max_tool_calls": self.settings.max_tool_calls,
                "max_log_bytes": self.settings.max_log_bytes,
            },
        )
        acknowledged = 0
        call_bytes = 0
        try:
            while True:
                event = validate_event(await self._exchange(request, deadline), record.execution_id, record.instance_id)
                if time.monotonic() >= deadline:
                    raise PtcError("EXECUTION_TIMEOUT", "PTC execution deadline exceeded")
                record.instance_id = event["runner_instance_id"]
                if record.worker_pid is not None and event["worker_pid"] != record.worker_pid:
                    raise PtcError("EXECUTION_LOST", "PTC code process changed")
                record.worker_pid = event["worker_pid"]
                kind = event["type"]
                if kind in TERMINAL_EVENTS:
                    if event["seq"] != acknowledged + 1:
                        raise PtcError("PROTOCOL_ERROR", "Invalid PTC terminal sequence")
                    if kind == "finished":
                        encode(event.get("result"), self.settings.max_result_bytes)
                    encode(event, self.settings.max_result_bytes + 32 * 1024)
                    # 子调用原值只供当前执行和协议重试使用；终态回放只读取处理后的结果。
                    if finalize is not None:
                        self._finalize_result(event, finalize)
                    self._charge_result(event)
                    record.result = event
                    return event
                if kind == "running":
                    if event["seq"] != acknowledged:
                        raise PtcError("PROTOCOL_ERROR", "Invalid PTC wait sequence")
                    request = self._request(record, "attach", after_seq=acknowledged)
                    continue
                if event["seq"] != acknowledged + 1:
                    raise PtcError("PROTOCOL_ERROR", "PTC event sequence skipped or moved backwards")
                call_id = event["call_id"]
                identity = digest({"name": event["name"], "arguments": event["arguments"]})
                cached = record.calls.get(call_id)
                if cached is not None:
                    if cached[0] != identity:
                        raise PtcError("PROTOCOL_ERROR", "PTC call changed while replaying")
                    response = cached[1]
                else:
                    if len(record.calls) >= self.settings.max_tool_calls:
                        raise PtcError("TOOL_BUDGET_EXCEEDED", "PTC tool budget exceeded")
                    seconds = min(self.settings.tool_seconds, deadline - time.monotonic())
                    if seconds <= 0:
                        raise PtcError("EXECUTION_TIMEOUT", "PTC execution deadline exceeded")
                    try:
                        response = await asyncio.wait_for(invoke_tool(event), timeout=seconds)
                    except TimeoutError:
                        raise PtcError("TOOL_TIMEOUT", "PTC tool timed out; outcome may be uncertain") from None
                    encode(response, self.settings.max_result_bytes)
                    if finalize is not None:
                        self._observe_call(event, response, finalize)
                    call_bytes += self._charge_result(response)
                    record.calls[call_id] = (identity, response)
                acknowledged = event["seq"]
                request = self._request(record, "resume", call_id=call_id, result=response, after_seq=acknowledged)
        except BaseException as error:
            code = error.code if isinstance(error, PtcError) else "EXECUTION_ABORTED"
            # Store the failure before cleanup: graph replay cannot restart code.
            record.result = {
                "type": "failed",
                "execution_id": record.execution_id,
                "error": {"code": code, "message": code},
            }
            # The bound Runtime lifecycle remains the cleanup backstop. After a Runtime
            # loss there is nothing left to cancel, so do not redeploy just for that.
            if self._ready:
                with contextlib.suppress(Exception):
                    await asyncio.wait_for(
                        self.exchange(self._request(record, "cancel", after_seq=acknowledged)), timeout=5
                    )
            raise
        finally:
            # 只释放本次子调用的缓存占用，终态结果仍需保留用于重放。
            record.calls.clear()
            self._cached_bytes -= call_bytes
            if finalize is not None:
                with self._lock, contextlib.suppress(Exception):
                    if not self._closed.is_set():
                        finalize.finish()
