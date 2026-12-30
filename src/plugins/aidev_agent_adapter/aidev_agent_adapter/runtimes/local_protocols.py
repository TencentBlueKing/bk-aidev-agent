"""单轮独占协议连接。只接受本地 Journal 记录的原生 ID，不从远端请求恢复。"""

import asyncio
import json
from contextlib import suppress
from dataclasses import dataclass

from acp import PROTOCOL_VERSION, connect_to_agent, text_block
from acp.schema import ClientCapabilities, RequestPermissionResponse
from ag_ui.core import CustomEvent, TextMessageContentEvent, TextMessageStartEvent


class ACPClient:
    def __init__(self, reader, writer, mapper, approval):
        self.mapper = mapper
        self.approval = approval
        self.session = None
        self.connection = connect_to_agent(self, writer, reader)

    def on_connect(self, conn):
        pass

    async def open(self, cwd, saved):
        hello = await self.connection.initialize(
            protocol_version=PROTOCOL_VERSION, client_capabilities=ClientCapabilities()
        )
        if hello.protocol_version != PROTOCOL_VERSION:
            raise ValueError("unsupported ACP version")
        if saved:
            if not hello.agent_capabilities.load_session:
                raise RuntimeError("cannot restore ACP session")
            await self.connection.load_session(session_id=saved, cwd=cwd, mcp_servers=[])
            self.session = saved
        else:
            result = await self.connection.new_session(cwd=cwd, mcp_servers=[])
            self.session = result.session_id
        return self.session

    async def request_permission(self, session_id, tool_call, options, **kwargs):
        if self.session and self.session == session_id:
            once = next((opt for opt in options if opt.kind == "allow_once"), None)
            if once and await self.approval(tool_call.tool_call_id, tool_call.title):
                return RequestPermissionResponse(outcome={"outcome": "selected", "optionId": once.option_id})
        return RequestPermissionResponse(outcome={"outcome": "cancelled"})

    async def session_update(self, session_id, update, **kwargs):
        if self.session and self.session == session_id:
            self.mapper.update(update)

    async def prompt(self, text):
        result = await self.connection.prompt(session_id=self.session, prompt=[text_block(text)])
        return self.stop_reason(result)

    def stop_reason(self, result):
        return result.stop_reason

    async def cancel(self):
        await self.connection.cancel(session_id=self.session)

    async def close(self):
        await self.connection.close()


class CodeBuddyClient(ACPClient):
    """白名单提取结果分类，避免将原始诊断、命令和凭据转发到平台。"""

    def stop_reason(self, result):
        meta = result.field_meta
        outcome = meta.get("codebuddy.ai/outcome") if isinstance(meta, dict) else None
        if isinstance(outcome, dict):
            status = outcome.get("status")
            if status in ("failed", "error", "cancelled", "completed", "success"):
                self.mapper.emit(CustomEvent(name="codebuddy.outcome", value={"status": status}))
                if status in ("failed", "error"):
                    raise RuntimeError("CodeBuddy execution failed")
        return result.stop_reason


class CodexClient:
    """原生 app-server JSONL。读取循环不会被异步审批或 interrupt 阻塞。"""

    def __init__(self, reader, writer, mapper, approval):
        self.reader = reader
        self.writer = writer
        self.mapper = mapper
        self.approval = approval
        self.session = None
        self.turn = None
        self.turn_request = None
        self.sequence = 0
        self.pending = {}
        self.approvals = set()
        self.terminal = asyncio.get_running_loop().create_future()
        self.started = asyncio.Event()
        self.listener = asyncio.create_task(self._listen())

    async def _send(self, **fields):
        self.writer.write(json.dumps(fields).encode() + b"\n")
        await self.writer.drain()

    async def _rpc(self, method, **params):
        if self.listener.done():
            raise ConnectionError
        self.sequence += 1
        key = self.sequence
        if method == "turn/start":
            self.turn_request = key
        future = self.pending[key] = asyncio.get_running_loop().create_future()
        try:
            await self._send(id=key, method=method, params=params)
            return await future
        finally:
            self.pending.pop(key, None)

    async def _approve(self, packet):
        params = packet["params"]
        allowed = False
        if self._matches(params) and not self.terminal.done():
            with suppress(Exception):
                allowed = await self.approval(params.get("itemId"), params.get("command") or params.get("reason"))
        decision = "accept" if allowed and not self.terminal.done() else "decline"
        await self._send(id=packet["id"], result={"decision": decision})

    def _matches(self, params):
        return self.turn and params.get("turnId") == self.turn and params.get("threadId") == self.session

    async def _listen(self):
        try:
            while raw := await self.reader.readline():
                packet = json.loads(raw)
                method = packet.get("method")
                params = packet.get("params") or {}
                if not method:
                    future = self.pending.get(packet.get("id"))
                    if future and not future.done():
                        if "error" in packet:
                            future.set_exception(RuntimeError("Codex RPC failed"))
                        else:
                            if packet["id"] == self.turn_request:
                                self.turn = packet["result"]["turn"]["id"]
                                self.started.set()
                            future.set_result(packet["result"])
                elif "id" in packet:
                    if method in {"item/commandExecution/requestApproval", "item/fileChange/requestApproval"}:
                        task = asyncio.create_task(self._approve(packet))
                        self.approvals.add(task)
                        task.add_done_callback(self.approvals.discard)
                    else:
                        await self._send(id=packet["id"], error={"code": -32601, "message": "unsupported"})
                elif method == "item/agentMessage/delta" and self._matches(params) and not self.terminal.done():
                    if not self.mapper.active_message:
                        self.mapper.active_message = (None, self.mapper.run_id)
                        self.mapper.emit(TextMessageStartEvent(message_id=self.mapper.run_id))
                    self.mapper.emit(TextMessageContentEvent(message_id=self.mapper.run_id, delta=params["delta"]))
                elif method == "turn/completed" and params.get("threadId") == self.session:
                    turn = params["turn"]
                    if self.turn and turn["id"] == self.turn and not self.terminal.done():
                        self.terminal.set_result(turn["status"])
        finally:
            for future in self.pending.values():
                if not future.done():
                    future.set_exception(ConnectionError())
            if not self.terminal.done():
                self.terminal.set_result("unknown")

    async def open(self, cwd, saved):
        await self._rpc("initialize", clientInfo={"name": "aidev", "version": "1"})
        await self._send(method="initialized", params={})
        options = dict(cwd=cwd, approvalPolicy="on-request", sandbox="read-only")
        if saved:
            result = await self._rpc("thread/resume", threadId=saved, **options)
        else:
            result = await self._rpc("thread/start", **options)
        self.session = result["thread"]["id"]
        if not self.session or (saved and self.session != saved):
            raise PermissionError
        return self.session

    async def prompt(self, text):
        await self._rpc("turn/start", threadId=self.session, input=[{"type": "text", "text": text}])
        status = await self.terminal
        if status == "interrupted":
            return "cancelled"
        if status != "completed":
            raise RuntimeError("Codex turn not completed")
        return "end_turn"

    async def cancel(self):
        await self.started.wait()
        if not self.terminal.done():
            await self._rpc("turn/interrupt", threadId=self.session, turnId=self.turn)

    async def close(self):
        tasks = [self.listener, *self.approvals]
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)


@dataclass(frozen=True)
class LocalProvider:
    command: tuple[str, ...]
    client: type = ACPClient
    cancel_delay: float = 0.0
