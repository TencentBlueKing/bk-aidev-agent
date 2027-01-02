"""由用户沙箱发起管控连接；支持单 Socket 多路复用并向下兼容旧版独立会话 WS/WSS。"""

import asyncio
import json
import logging
import os
import random
import time
from collections.abc import Callable
from contextlib import AsyncExitStack
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from opentelemetry import context, trace
from opentelemetry.trace.propagation.tracecontext import TraceContextTextMapPropagator
from pydantic import SecretStr
from websockets.asyncio.client import connect
from websockets.exceptions import ConnectionClosed, InvalidHandshake, InvalidStatus

from . import lifecycle, upgrade
from .adapter import Adapter
from .managed import registration_settings as _registration_settings
from .managed import reuse_configuration
from ..protocols.models import ReloadConfiguration
from ..telemetry import progress
from ..telemetry.otel import SERVING_PARENT, drain_relay_spans, relay_enabled, restore_relay_spans
from ..telemetry.startup import startup_span

logger = logging.getLogger(__name__)
HEARTBEAT_INTERVAL = 15.0
BIND_ACK_TIMEOUT = 2.0
FIRST_REGISTRATION_TIMEOUT = 60.0
RECONNECT_JITTER_RATIO = 0.25
RUNNER_SPAN_BATCH_SIZE = 32
MULTIPLEX_EVENT_QUEUE_SIZE = 64
EVENT_ACK_WINDOW = 64
EVENT_ACK_TIMEOUT = 30.0
_PROPAGATOR = TraceContextTextMapPropagator()
_WS_DEFAULT_PORTS = {"ws": 80, "wss": 443}


def _turn_context(frame: dict, run_id: str) -> context.Context:
    parent = _PROPAGATOR.extract(frame, context=context.Context())
    raw = frame.get("serving_trace")
    if not isinstance(raw, dict) or not isinstance(raw.get("traceparent"), str):
        return parent
    remote = _PROPAGATOR.extract({"traceparent": raw["traceparent"]}, context=context.Context())
    client = trace.get_current_span(remote).get_span_context()
    relay = trace.get_current_span(parent).get_span_context()
    if client.is_valid and client.trace_id == relay.trace_id and client.span_id != relay.span_id:
        return context.set_value(SERVING_PARENT, (run_id, relay, client), parent)
    return parent


def _reconnect_sleep_seconds(delay: float) -> float:
    return delay * random.uniform(1 - RECONNECT_JITTER_RATIO, 1 + RECONNECT_JITTER_RATIO)


class DirectConnection(connect):
    def process_redirect(self, exc):
        # Registration credentials are valid only for the configured Channel origin.
        return exc


def control_connection(url, ticket):
    origin(url)
    if not ticket or not ticket.isascii() or not ticket.isprintable() or any(c.isspace() for c in ticket):
        raise ValueError("invalid runner identity")
    # websockets DEBUG logs include handshake headers and payloads.
    wire_log = logging.Logger("runner.transport")
    wire_log.disabled = True
    return DirectConnection(
        url, max_size=2**21, additional_headers={"X-Runner-Ticket": ticket}, proxy=None, logger=wire_log
    )


async def bootstrap_credential(url, ticket, sandbox_id, store, *, after_version=1):
    for attempt in range(9):
        try:
            return await _bootstrap_once(url, ticket, sandbox_id, store, after_version)
        except ConnectionClosed as exc:
            if not exc.rcvd or exc.rcvd.code != 1013 or attempt == 8:
                raise
            await asyncio.sleep(min(2**attempt, 15))


async def _bootstrap_once(url, ticket, sandbox_id, store, after_version):
    async with control_connection(url, ticket) as socket:
        await send_frame(
            socket,
            "runner.register",
            sandbox_id=sandbox_id,
            awaiting_credentials=True,
            **lifecycle.waiting_trial(),
            **({"after_version": after_version} if after_version > 1 else {}),
        )
        while True:
            frame = json.loads(await asyncio.wait_for(socket.recv(), FIRST_REGISTRATION_TIMEOUT))
            if frame.get("type") == "runner.waiting":
                continue
            version = frame.get("version")
            if (
                frame.get("type") != "credential.refresh"
                or type(version) is not int
                or version <= after_version
                or not store.update(frame.get("access_token"), version=version)
            ):
                raise PermissionError("invalid business credential")
            return


async def send_frame(socket, kind: str, **fields: Any) -> None:
    await socket.send(json.dumps({"type": kind, **fields}, ensure_ascii=False))


class _EventWindow:
    """每轮按 Channel 已持久化的连续序号推进，避免单会话占满接收队列。"""

    def __init__(self, after: int):
        self.acked = self.sent = after
        self.progress = asyncio.Event()

    def acknowledge(self, sequence: object) -> None:
        if type(sequence) is int and self.acked < sequence <= self.sent:
            self.acked = sequence
            self.progress.set()

    async def reserve(self, sequence: int) -> None:
        while sequence > self.acked + EVENT_ACK_WINDOW:
            self.progress.clear()
            async with asyncio.timeout(EVENT_ACK_TIMEOUT):
                await self.progress.wait()
        self.sent = sequence


class _MultiplexWriter:
    """Dual-priority outbound writer: control frames always jump ahead of session events."""

    def __init__(self, socket, *, event_queue_size: int = MULTIPLEX_EVENT_QUEUE_SIZE):
        self._socket = socket
        self._prepared_sent = asyncio.Event()
        self._control: asyncio.Queue[tuple[str, dict[str, Any]]] = asyncio.Queue()
        self._events: asyncio.Queue[tuple[str, dict[str, Any]]] = asyncio.Queue(maxsize=event_queue_size)
        self._wakeup = asyncio.Event()
        self.events_pending = False

    async def send_control(self, kind: str, **fields: Any) -> None:
        self._control.put_nowait((kind, fields))
        self._wakeup.set()

    async def report_prepared(self, kind="adapter.prepared", **fields: Any) -> None:
        # 交由唯一写协程发送。断连、背压或写协程已退出时，仍须执行已准备好的升级。
        await self.send_control(kind, **fields)
        try:
            await asyncio.wait_for(self._prepared_sent.wait(), timeout=1)
        except TimeoutError:
            logger.warning("Adapter preparation notice timed out")

    async def send_event(self, kind: str, **fields: Any) -> None:
        await self._events.put((kind, fields))
        self.events_pending = True
        self._wakeup.set()

    def restore_unsent_spans(self, pending: tuple[str, dict[str, Any]] | None = None) -> None:
        batches: list[list[dict[str, Any]]] = []
        if pending is not None and pending[0] == "runner.spans":
            batches.append(pending[1]["spans"])
        while not self._control.empty():
            kind, fields = self._control.get_nowait()
            if kind == "runner.spans":
                batches.append(fields["spans"])
        for spans in reversed(batches):
            restore_relay_spans(spans)

    async def run(self) -> None:
        current_control: tuple[str, dict[str, Any]] | None = None
        try:
            while True:
                while not self._control.empty():
                    current_control = self._control.get_nowait()
                    await send_frame(self._socket, current_control[0], **current_control[1])
                    if current_control[0] == "adapter.prepared" or (
                        current_control[0] == "adapter.updating" and current_control[1].get("installing")
                    ):
                        self._prepared_sent.set()
                    current_control = None
                if not self._events.empty():
                    kind, fields = self._events.get_nowait()
                    await send_frame(self._socket, kind, **fields)
                    self.events_pending = not self._events.empty()
                    continue
                self._wakeup.clear()
                if self._control.empty() and self._events.empty():
                    await self._wakeup.wait()
        except BaseException:
            self.restore_unsent_spans(current_control)
            raise
        finally:
            self._prepared_sent.set()


async def _send_relay_spans_multiplex(writer: _MultiplexWriter, epoch: int) -> None:
    while spans := drain_relay_spans(RUNNER_SPAN_BATCH_SIZE):
        try:
            await writer.send_control("runner.spans", epoch=epoch, spans=spans)
        except BaseException:
            restore_relay_spans(spans)
            raise


def origin(url: str) -> tuple[str, int]:
    if not isinstance(url, str) or any(ch.isspace() or ord(ch) < 32 or ch in "\\\x7f" for ch in url):
        raise ValueError("expected a WebSocket Channel URL")
    try:
        target = urlsplit(url)
        port = target.port
    except ValueError as exc:
        raise ValueError("expected a WebSocket Channel URL") from exc
    if (
        target.scheme != "wss"
        or "?" in url
        or not target.hostname
        or "@" in target.netloc
        or target.username is not None
        or target.password is not None
        or target.netloc.endswith(":")
        or target.fragment
        or "#" in url
        or (port is not None and not 1 <= port <= 65535)
    ):
        raise ValueError("expected a WebSocket Channel URL")
    return target.hostname, _WS_DEFAULT_PORTS[target.scheme] if port is None else port


async def _serve_multiplexed_runner(
    adapter: Adapter,
    socket,
    epoch: int,
    *,
    relay: bool,
    session_binding: bool = True,
    session_binding_ack: bool = False,
    on_credential_refresh: Callable[[str, int], bool] | None = None,
) -> dict[str, Any] | None:
    preparing = None
    writer = _MultiplexWriter(socket)
    writer_task = asyncio.create_task(writer.run())
    status = lifecycle.RuntimeStatus(adapter, epoch)
    senders: dict[str, asyncio.Task] = {}
    cancellations: set[asyncio.Task] = set()
    # 发送任务入队即可能结束，最后一帧仍需等 WebSocket 写完。
    control = lifecycle.Lifecycle(epoch, adapter, lambda: bool(senders or cancellations or writer.events_pending))

    # 每个连接只保留在途轮次。重连时从 Journal 重建，旧连接的确认不能跨代次生效。
    windows: dict[tuple[str, str], _EventWindow] = {}
    bindings: dict[tuple[str, str], tuple[str, asyncio.Event]] = {}

    async def emit_session_bound(session_code: str, run_id: str, remote_session_id: str) -> None:
        if session_binding_ack:
            key = (session_code, run_id)
            if key not in bindings or bindings[key][0] != remote_session_id:
                bindings[key] = (remote_session_id, asyncio.Event())
        await writer.send_control(
            "session.bound",
            epoch=epoch,
            session_code=session_code,
            run_id=run_id,
            remote_session_id=remote_session_id,
        )

    set_bound_cb = getattr(adapter, "set_session_bound_callback", None)
    if session_binding and callable(set_bound_cb):
        set_bound_cb(emit_session_bound)

    def finish_sender(session: str, done: asyncio.Task) -> None:
        if senders.get(session) is done:
            senders.pop(session)
            status.update("finished", len(senders))

    async def confirm_binding(session: str, run_id: str, known_id: str | None) -> None:
        key = (session, run_id)
        if key not in bindings:
            # chat.resume 不经过 submit。若上一条连接在回调前断开，重新发送已持久化的 ID。
            remote = adapter.journal.remote_session(session)
            if not remote or remote == known_id:
                return
            await emit_session_bound(session, run_id, remote)
        remote, ack = bindings[key]
        for _ in range(2):
            try:
                await asyncio.wait_for(ack.wait(), BIND_ACK_TIMEOUT)
                return
            except TimeoutError:
                await emit_session_bound(session, run_id, remote)
        await asyncio.wait_for(ack.wait(), BIND_ACK_TIMEOUT)

    async def stream_session(session: str, run_id: str, after: int, known_id: str | None) -> None:
        key = (session, run_id)
        window = windows[key] = _EventWindow(after)
        try:
            async for envelope in adapter.events(run_id, after):
                try:
                    await window.reserve(envelope["sequence"])
                    if session_binding_ack and envelope["event"]["type"] in {"RUN_FINISHED", "RUN_ERROR"}:
                        await confirm_binding(session, run_id, known_id)
                except TimeoutError:
                    await writer.send_control(
                        "session.error", epoch=epoch, session_code=session, run_id=run_id, error="DeliveryTimeout"
                    )
                    return
                await writer.send_event("session.event", epoch=epoch, session_code=session, **envelope)
            if relay:
                await _send_relay_spans_multiplex(writer, epoch)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.warning("Multiplexed session stream failed: error=%s", type(exc).__name__)
            await writer.send_control(
                "session.error",
                epoch=epoch,
                session_code=session,
                run_id=run_id,
                error=type(exc).__name__,
            )

        finally:
            if windows.get(key) is window:
                windows.pop(key)
                bindings.pop(key, None)

    async def prepare_candidate(frame):
        await control.prepare(frame)
        if control.candidate:
            await control.tick(writer)

    async def heartbeat_loop() -> None:
        if relay:
            await _send_relay_spans_multiplex(writer, epoch)
        if control.enabled:
            await writer.send_control("runner.heartbeat", epoch=epoch, check_adapter=await control.tick(writer))
        while True:
            await asyncio.sleep(HEARTBEAT_INTERVAL)
            check = control.enabled and await control.tick(writer)
            await writer.send_control("runner.heartbeat", epoch=epoch, **({"check_adapter": True} if check else {}))
            if relay:
                await _send_relay_spans_multiplex(writer, epoch)

    heartbeat_task = asyncio.create_task(heartbeat_loop())
    recv_task: asyncio.Task | None = None
    try:
        while True:
            recv_task = asyncio.create_task(socket.recv())
            done, _ = await asyncio.wait(
                {recv_task, writer_task, heartbeat_task},
                return_when=asyncio.FIRST_COMPLETED,
            )
            if writer_task in done:
                writer_task.result()
                return None
            if heartbeat_task in done:
                heartbeat_task.result()
                return None
            raw = recv_task.result()
            recv_task = None
            try:
                frame = json.loads(raw)
            except (json.JSONDecodeError, TypeError):
                logger.warning("Ignoring malformed Runner control frame")
                continue
            if not isinstance(frame, dict):
                logger.warning("Ignoring non-object Runner control frame")
                continue
            kind = frame.get("type")
            if control.enabled and frame.get("epoch") == epoch:
                if kind == "runner.heartbeat_ack":
                    status.update("heartbeat")
                    continue
                if kind == "adapter.check":
                    await writer.send_control("runner.heartbeat", epoch=epoch, check_adapter=True)
                    continue
                if kind == "adapter.offer":
                    if not control.pending and (preparing is None or preparing.done()):
                        preparing = asyncio.create_task(prepare_candidate(frame))
                    continue
                if kind == "adapter.drain_status":
                    if control.drained(frame):
                        await writer.report_prepared(
                            "adapter.updating", epoch=epoch, operation=frame["operation"], installing=True
                        )
                        raise SystemExit(0)
                    continue
                if kind in {"chat.submit", "chat.resume"}:
                    control.idle = time.monotonic()
            if not control.enabled and kind == "adapter.upgrade" and frame.get("epoch") == epoch:
                target = frame.get("version")
                if not upgrade.should_upgrade(target):
                    logger.info(
                        "Skipping Adapter upgrade to %s; current version %s is already equal or newer",
                        target,
                        upgrade.CURRENT_VERSION,
                    )
                    continue
                timings = {}
                timing_token = upgrade.TIMINGS.set(timings)
                try:
                    reload = None
                    source = frame.get("reload", frame)
                    if "reload" in frame:
                        if isinstance(source, dict):
                            timings["generation"] = source.get("generation")
                        reload = ReloadConfiguration.model_validate(source).for_runner(adapter.settings.version)
                        if not adapter.settings.source_revision or reload["generation"] <= adapter.settings.generation:
                            raise ValueError("stale update")
                    carrier = {}
                    _PROPAGATOR.inject(carrier, context=_PROPAGATOR.extract(source))
                    directory = await upgrade.prepare_upgrade(target)
                except Exception as exc:
                    logger.warning("Adapter upgrade failed: %s", type(exc).__name__)
                    await writer.send_control("adapter.upgrade_failed", epoch=epoch, **timings)
                    continue
                finally:
                    upgrade.TIMINGS.reset(timing_token)
                if reload or frame.get("report_upgrade"):
                    await writer.report_prepared(epoch=epoch, **timings)
                raise upgrade.RestartAdapter(directory, adapter.settings, reload, carrier)
            if kind == "config.reload" and frame.get("epoch") == epoch and adapter.settings.source_revision:
                try:
                    if control.enabled and frame.get("reuse_runner_credential") is True:
                        frame["access_token"] = adapter.settings.access_token.get_secret_value()
                    change = ReloadConfiguration.model_validate(frame).for_runner(adapter.settings.version)
                    if change["generation"] <= adapter.settings.generation:
                        logger.info("Ignoring stale configuration generation")
                        continue
                    if (
                        frame.get("allow_config_reuse") is True
                        and not senders
                        and not cancellations
                        and adapter.can_reuse_configuration()
                    ):
                        change["allow_config_reuse"] = True
                    carrier: dict[str, str] = {}
                    _PROPAGATOR.inject(carrier, context=_PROPAGATOR.extract(frame))
                    return {**change, **carrier}
                except ValueError:
                    logger.warning("Invalid configuration reload frame")
                    continue
            if kind == "credential.refresh" and frame.get("epoch") == epoch and on_credential_refresh is not None:
                token = frame.get("access_token")
                version = frame.get("version")
                if isinstance(token, str) and token.strip() and type(version) is int and version > 0:
                    if not on_credential_refresh(token, version):
                        raise PermissionError("credential refresh rejected")
                else:
                    raise PermissionError("invalid credential refresh frame")
                continue
            if frame.get("epoch") != epoch or kind is None:
                continue
            session = frame.get("session_code")
            if not isinstance(session, str) or not session:
                continue
            if kind == "session.close":
                active = senders.pop(session, None)
                if active and not active.done():
                    active.cancel()
                continue
            run_id = frame.get("run_id")
            if not isinstance(run_id, str) or not run_id:
                continue
            if kind == "event.ack":
                window = windows.get((session, run_id))
                if window is not None:
                    window.acknowledge(frame.get("sequence"))
                continue
            if kind == "session.bound.ack":
                pending = bindings.get((session, run_id))
                if pending and pending[0] == frame.get("remote_session_id"):
                    pending[1].set()
                continue
            if kind == "chat.cancel":
                if adapter.journal.belongs_to(run_id, session):
                    cancel_task = asyncio.create_task(adapter.cancel(run_id))
                    cancellations.add(cancel_task)
                    cancel_task.add_done_callback(cancellations.discard)
                continue
            if kind not in {"chat.submit", "chat.resume"}:
                continue
            active = senders.get(session)
            if active and not active.done():
                await writer.send_control("session.busy", epoch=epoch, session_code=session, run_id=run_id)
                continue
            after = frame.get("after", 0)
            if type(after) is not int or after < 0:
                await writer.send_control(
                    "session.error",
                    epoch=epoch,
                    session_code=session,
                    run_id=run_id,
                    error="ValueError",
                )
                continue
            if kind == "chat.submit":
                parent = _turn_context(frame, run_id)
                token = context.attach(parent)
                try:
                    submit_kwargs: dict[str, Any] = {}
                    if frame.get("session_model") is not None:
                        submit_kwargs["session_model"] = frame["session_model"]
                    if frame.get("images") is not None:
                        submit_kwargs["images"] = frame["images"]
                    if frame.get("require_existing") is True:
                        submit_kwargs["require_existing"] = True
                    remote_session_id = frame.get("remote_session_id")
                    if isinstance(remote_session_id, str) and remote_session_id:
                        submit_kwargs["remote_session_id"] = remote_session_id
                    await adapter.submit(
                        run_id,
                        session,
                        frame["text"],
                        queued_ns=frame.get("queued_ns"),
                        **submit_kwargs,
                    )
                except Exception as exc:
                    logger.warning("Multiplexed session submit failed: error=%s", type(exc).__name__)
                    await writer.send_control(
                        "session.error",
                        epoch=epoch,
                        session_code=session,
                        run_id=run_id,
                        error=type(exc).__name__,
                    )
                    continue
                finally:
                    context.detach(token)
            if not adapter.journal.belongs_to(run_id, session):
                await writer.send_control("session.unknown", epoch=epoch, session_code=session, run_id=run_id)
                continue
            task = asyncio.create_task(stream_session(session, run_id, after, frame.get("remote_session_id")))
            senders[session] = task
            status.update("started", len(senders))
            task.add_done_callback(lambda finished, key=session: finish_sender(key, finished))
    finally:
        status.update("disconnected")
        if preparing:
            preparing.cancel()
            await asyncio.gather(preparing, return_exceptions=True)
        if callable(set_bound_cb):
            set_bound_cb(None)
        tasks = [
            task
            for task in (recv_task, heartbeat_task, writer_task, *senders.values(), *cancellations)
            if task is not None
        ]
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        writer.restore_unsent_spans()


def _restart_timings():
    """仅用于首次注册的观测字段，不能参与配置回执重放判断。"""
    prepared = os.environ.pop("AIDEV_UPGRADE_PREPARED_NS", "")
    executed = os.environ.pop("AIDEV_UPGRADE_EXEC_NS", "")
    if not all(value.isdecimal() and len(value) <= 20 for value in (prepared, executed)):
        return {}
    start, end, now = int(prepared), int(executed), time.monotonic_ns()
    if not start <= end <= now:
        return {}
    return {"exit_ms": (end - start) // 1_000_000, "restart_ms": (now - end) // 1_000_000}


async def serve_runner(
    adapter: Adapter,
    url: str,
    ticket_file: Path | SecretStr | str,
    sandbox_id: str,
    *,
    receipt=None,
    gateway_ready_ms: int | None = None,
    startup_trace: dict[str, str] | None = None,
    on_credential_refresh: Callable[[str, int], bool] | None = None,
) -> dict | None:
    receipt = receipt if receipt is not None else {}
    restart_timings = _restart_timings()
    send_receipt = True
    receipt_attempts = 0
    deliveries = 0
    origin(url)
    ticket_value: str | None = (
        ticket_file.get_secret_value().strip()
        if isinstance(ticket_file, SecretStr)
        else (None if isinstance(ticket_file, Path) else str(ticket_file).strip())
    )
    delay = 1
    ever_connected = False
    disconnected_at: float | None = None
    pending = None
    try:
        async with asyncio.timeout(FIRST_REGISTRATION_TIMEOUT) as registration:
            while True:
                selected = _registration_settings(adapter.settings, pending)
                connected = False
                if receipt.get("reload_proof"):
                    receipt_attempts += 1
                    if receipt_attempts > 5 or deliveries >= 3 or (not deliveries and receipt_attempts > 3):
                        raise RuntimeError("reload registration attempts exhausted")
                try:
                    async with AsyncExitStack() as stack:
                        with startup_span(
                            trace.get_tracer(__name__),
                            "runner.connect",
                            context=_PROPAGATOR.extract(startup_trace or {}),
                            include_runtime_identity=False,
                            attributes={"aidev.sandbox.id": int(sandbox_id) if sandbox_id.isdecimal() else sandbox_id},
                        ):
                            if ticket_value is None and isinstance(ticket_file, Path):
                                ticket_value = ticket_file.read_text(encoding="utf-8").strip()
                            socket = await stack.enter_async_context(control_connection(url, ticket_value))
                            grant = receipt if send_receipt else {}
                            if receipt:
                                deliveries += 1
                                send_receipt = not send_receipt
                            carrier = {}
                            _PROPAGATOR.inject(carrier)
                            reconnect_ms = (
                                max(0, int(round((time.monotonic() - disconnected_at) * 1000)))
                                if disconnected_at is not None
                                else None
                            )
                            await send_frame(
                                socket,
                                "runner.register",
                                sandbox_id=sandbox_id,
                                session_multiplex=True,
                                adapter_version=upgrade.CURRENT_VERSION,
                                **lifecycle.registration(),
                                combined_update=True,
                                agent_version=selected.version,
                                **({"credential_refresh": True} if on_credential_refresh is not None else {}),
                                **({"persistent_sessions": True} if selected.persistent_sessions else {}),
                                **(
                                    {
                                        "applied_revision": selected.source_revision,
                                        "generation": selected.generation,
                                    }
                                    if selected.source_revision
                                    else {}
                                ),
                                **grant,
                                **restart_timings,
                                **({"gateway_ready_ms": gateway_ready_ms} if gateway_ready_ms is not None else {}),
                                **({"reconnect_ms": reconnect_ms} if reconnect_ms is not None else {}),
                                **carrier,
                            )
                            ready = json.loads(await asyncio.wait_for(socket.recv(), 15))
                            if ready.get("type") != "runner.ready":
                                raise ValueError("runner registration rejected")
                        lifecycle.confirm(ready, selected)
                        if pending is not None:
                            if not on_credential_refresh(pending["access_token"], pending["credential_version"]):
                                return pending
                            adapter.settings.version = selected.version
                            adapter.settings.source_revision = selected.source_revision
                            adapter.settings.generation = selected.generation
                            pending = None
                        registration.reschedule(None)
                        progress.registered()
                        connected = True
                        ever_connected = True
                        disconnected_at = None
                        gateway_ready_ms = None
                        receipt.clear()
                        deliveries = 0
                        receipt_attempts = 0
                        restart_timings.clear()
                        startup_trace = None
                        epoch = ready["epoch"]
                        relay = relay_enabled() and ready.get("span_relay") is True
                        session_binding = ready.get("session_binding") is True
                        delay = 1
                        change = await _serve_multiplexed_runner(
                            adapter,
                            socket,
                            epoch,
                            relay=relay,
                            session_binding=session_binding,
                            session_binding_ack=session_binding and ready.get("session_binding_ack") is True,
                            on_credential_refresh=on_credential_refresh,
                        )
                        if change is not None:
                            started = time.monotonic()
                            with startup_span(
                                trace.get_tracer(__name__),
                                "adapter.prepare",
                                context=_PROPAGATOR.extract(change),
                                attributes={
                                    "aidev.config.mode": "reuse_check",
                                    "aidev.config.generation": change["generation"],
                                },
                            ) as span:
                                reason = await reuse_configuration(adapter.settings, change, on_credential_refresh)
                                span.set_attribute(
                                    "aidev.reload.result", "reused" if reason == "equivalent" else "reload"
                                )
                                span.set_attribute("aidev.reason", reason)
                            logger.info(
                                "Configuration reload reason=%s reused=%s probe_ms=%d",
                                reason,
                                reason == "equivalent",
                                (time.monotonic() - started) * 1000,
                            )
                            if reason != "equivalent":
                                return change
                            pending = change
                            receipt = {"reload_proof": change["proof"]}
                            registration.reschedule(asyncio.get_running_loop().time() + FIRST_REGISTRATION_TIMEOUT)
                            send_receipt = True
                            startup_trace = {k: change[k] for k in ("traceparent", "tracestate") if k in change}
                            continue
                        if disconnected_at is None:
                            disconnected_at = time.monotonic()
                except InvalidStatus as exc:
                    status_code = getattr(getattr(exc, "response", None), "status_code", 0)
                    if status_code >= 500 or status_code == 429:
                        if ever_connected and disconnected_at is None:
                            disconnected_at = time.monotonic()
                        wait = _reconnect_sleep_seconds(delay)
                        logger.warning("Runner handshake transient HTTP %s; retrying in %.2fs", status_code, wait)
                        await asyncio.sleep(wait)
                        delay = min(30, delay * 2)
                        continue
                    logger.warning("Runner handshake rejected: HTTP %s", status_code)
                    raise
                except (ConnectionClosed, InvalidHandshake, OSError, TimeoutError) as exc:
                    policy_rejected = isinstance(exc, ConnectionClosed) and exc.rcvd and exc.rcvd.code == 1008
                    # A lost reload acknowledgement may require replaying registration without its receipt.
                    if policy_rejected and not connected and not receipt:
                        logger.warning("Channel rejected Runner registration (1008)")
                        raise ValueError("Channel rejected Runner registration (1008)") from exc
                    if ever_connected and disconnected_at is None:
                        disconnected_at = time.monotonic()
                    wait = _reconnect_sleep_seconds(delay)
                    logger.warning("Runner connection interrupted (%s); retrying in %.2fs", type(exc).__name__, wait)
                    await asyncio.sleep(wait)
                    delay = min(30, delay * 2)

    except Exception as exc:
        if pending is None:
            raise
        logger.warning("Reuse registration failed, falling back to full reload: %s", type(exc).__name__)
        return pending
