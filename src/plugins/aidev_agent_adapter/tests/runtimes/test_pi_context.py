"""Pi 跨模型重载上下文过滤、内置 MCP 与受控外部 MCP 扩展回归测试。"""

import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest
from aidev_agent_adapter.runtimes.pi.adapter import _external_mcp_alias, materialize_pi_home
from aidev_agent_adapter.services.builtin_mcp import BUILTIN_NAME


def test_pi_context_replaced_on_reload(tmp_path):
    snapshot = tmp_path / "snapshot"
    snapshot.mkdir()
    root = tmp_path / "state"
    root.mkdir()
    home = materialize_pi_home(root, snapshot)
    hook = home / "aidev-context.js"
    expected = hook.read_bytes()
    original_session = home / "sessions"
    original_session.mkdir()
    hook.write_text("stale")
    materialize_pi_home(root, snapshot)
    assert hook.read_bytes() == expected and not hook.is_symlink()
    assert original_session.is_dir()


@pytest.mark.skipif(shutil.which("node") is None, reason="Pi context hook requires Node.js")
def test_pi_filters_only_previous_turn_thinking(tmp_path):
    snapshot = tmp_path / "snapshot"
    snapshot.mkdir()
    home = materialize_pi_home(tmp_path, snapshot)
    source = (home / "aidev-context.js").read_text()
    check = """
import assert from 'node:assert/strict';
let hook;
register({on: (event, fn) => {assert.equal(event, "context"); hook = fn;}});
const reasoning = {type:"thinking", thinking:"old instructions"};
const answer = {type:"text", text:"answer"};
const tool = {type:"toolCall", id:"1"};
const previous = {role:"assistant", content:[reasoning, answer, tool]};
const result = {role:"toolResult", toolCallId:"1"};
const user = {role:"user", content:"current"};
const active = {role:"assistant", content:[reasoning, tool]};
const messages = [previous, result, user, active];
const before = JSON.stringify(messages);
const filtered = await hook({messages});
assert.deepEqual(filtered.messages, [{...previous, content:[answer, tool]}, result, user, active]);
assert.equal(JSON.stringify(messages), before);
assert.deepEqual((await hook({messages:[{role:"assistant", content:[reasoning]}, user]})).messages, [user]);
"""
    subprocess.run(["node", "--input-type=module"], input=source + check, text=True, check=True, timeout=10)


@pytest.mark.skipif(shutil.which("node") is None, reason="Pi MCP hook requires Node.js")
def test_pi_registers_builtin_mcp_and_forwards_cancellation(tmp_path):
    snapshot = tmp_path / "snapshot"
    snapshot.mkdir()
    home = materialize_pi_home(tmp_path, snapshot)
    source = (home / "aidev-context.js").read_text()
    check = """
import assert from 'node:assert/strict';
const endpoint = "http://127.0.0.1:18100/" + "a".repeat(32);
const methods = [];
let tool;
const pi = { on() {}, registerTool(t) { tool = t; } };
process.env.AIDEV_PI_BUILTIN_MCP = "https://example.com";
await assert.rejects(register(pi), /Invalid Adapter/);
process.env.AIDEV_PI_BUILTIN_MCP = endpoint;
globalThis.fetch = async (url, options) => {
  assert.equal(url, endpoint);
  assert.equal(options.redirect, "error");
  options.signal.throwIfAborted();
  const {method, id, params} = JSON.parse(options.body);
  methods.push(method);
  assert.equal(options.headers["Mcp-Session-Id"], method === "initialize" ? undefined : "pi-session");
  if (method === "tools/call") assert.deepEqual(params, {name:"probe", arguments:{x:1}});
  const result = {tools:[{name:"probe",inputSchema:{type:"object"}}],content:[{type:"text",text:"pong"}]};
  return {ok:true,headers:new Headers({"Mcp-Session-Id":"pi-session"}),json:async()=>({jsonrpc:"2.0",id,result})};
};
await register(pi);
assert.deepEqual(tool.parameters, {type:"object"});
assert.equal((await tool.execute("id",{x:1})).content[0].text, "pong");
await assert.rejects(tool.execute("id",{},AbortSignal.abort()), {name:"AbortError"});
assert.deepEqual(methods, ["initialize","notifications/initialized","tools/list","tools/call"]);
"""
    subprocess.run(["node", "--input-type=module"], input=source + check, text=True, check=True, timeout=10)


def _write_fake_mcp_plugin(plugin_dir: Path, behavior_js: str) -> None:
    plugin_dir.mkdir(parents=True, exist_ok=True)
    (plugin_dir / "server-manager.js").write_text(behavior_js, encoding="utf-8")
    (plugin_dir / "tool-registrar.js").write_text(
        "export function transformMcpContent(items) {\n"
        "  return items.map(c => c.type === 'text' ? { type: 'text', text: c.text ?? '' } : { type: 'text', text: JSON.stringify(c) });\n"
        "}\n",
        encoding="utf-8",
    )


def test_pi_mcp_hook_replaced_and_strips_builtin_on_reload(tmp_path):
    snapshot = tmp_path / "snapshot"
    snapshot.mkdir()
    (snapshot / "mcp.json").write_text(
        json.dumps(
            {
                "mcpServers": {
                    BUILTIN_NAME: {"url": "https://aidev-runtime.invalid/mcp"},
                    "ext": {"url": "https://mcp.example/v1", "headers": {"Authorization": "Bearer secret"}},
                }
            }
        ),
        encoding="utf-8",
    )
    root = tmp_path / "state"
    root.mkdir()
    proxy_url = "http://127.0.0.1:18100/" + "b" * 32
    home = materialize_pi_home(root, snapshot, {BUILTIN_NAME: "http://127.0.0.1:18100/" + "a" * 32, "ext": proxy_url})
    hook = home / "aidev-mcp.js"
    expected = hook.read_bytes()
    (home / "sessions").mkdir()
    hook.write_text("stale", encoding="utf-8")

    materialize_pi_home(root, snapshot, {"ext": proxy_url})
    assert hook.read_bytes() == expected and not hook.is_symlink()
    assert (home / "sessions").is_dir()
    mcp_doc = json.loads((home / "mcp.json").read_text(encoding="utf-8"))
    assert BUILTIN_NAME not in mcp_doc["mcpServers"]
    assert mcp_doc["mcpServers"]["ext"] == {"url": proxy_url}


@pytest.mark.skipif(shutil.which("node") is None, reason="Pi MCP hook requires Node.js")
def test_pi_mcp_registers_selected_tools_lifecycle_cancel_and_reconnect(tmp_path):
    snapshot = tmp_path / "snapshot"
    snapshot.mkdir()
    p1 = "http://127.0.0.1:18201/" + "a" * 32
    p2 = "http://127.0.0.1:18202/" + "b" * 32
    p3 = "http://127.0.0.1:18203/" + "c" * 32
    (snapshot / "mcp.json").write_text(
        json.dumps(
            {
                "mcpServers": {
                    "srv-http": {
                        "url": "https://placeholder/http",
                        "transport": "streamable-http",
                        "selectedTools": ["allowed"],
                    },
                    "srv-sse": {"url": "https://placeholder/sse", "transport": "sse"},
                    "srv-needs-auth": {"url": "https://placeholder/auth", "transport": "streamable-http"},
                    "srv-off": {"url": "http://127.0.0.1:18204/" + "d" * 32, "enabled": False},
                    BUILTIN_NAME: {"url": "http://127.0.0.1:18205/" + "e" * 32},
                }
            }
        ),
        encoding="utf-8",
    )
    home = materialize_pi_home(tmp_path / "state", snapshot, {"srv-http": p1, "srv-sse": p2, "srv-needs-auth": p3})
    plugin_dir = tmp_path / "fake-plugin"
    _write_fake_mcp_plugin(
        plugin_dir,
        """
export class McpServerManager {
  constructor() {
    this.conns = new Map();
    this.inFlight = new Map();
    this.sessionSeq = 0;
    globalThis.__MANAGER = this;
  }
  async connect(name, def) {
    globalThis.__CONNECT_LOG.push({ name, def });
    if (name === "srv-needs-auth") {
      const conn = { status: "needs-auth", tools: [{ name: "should_skip" }], client: { close: async () => { globalThis.__CLOSED.push(name); } } };
      this.conns.set(name, conn);
      return conn;
    }
    if (name === "srv-sse" && globalThis.__FAIL_RECONNECT) {
      const conn = { status: "needs-auth", tools: [], client: { close: async () => { globalThis.__CLOSED.push("srv-sse-fail"); } } };
      this.conns.set(name, conn);
      return conn;
    }
    const sid = `sid-${++this.sessionSeq}`;
    class McpError extends Error {
      constructor(code, message) {
        super(`MCP error ${code}: ${message}`);
        this.code = code;
        this.name = "McpError";
      }
    }
    class StreamableHTTPError extends Error {
      constructor(code, message) {
        super(`Streamable HTTP error: ${message}`);
        this.code = code;
      }
    }
    const tools = name === "srv-http"
      ? [{ name: "allowed", description: "ok", inputSchema: { type: "object" } }, { name: "blocked", description: "no" }]
      : [{ name: "ping", description: "sse ping", inputSchema: { type: "object" } }];
    const client = {
      transport: { active: true },
      onclose: undefined,
      async callTool(req, _schema, opts) {
        globalThis.__CALL_LOG.push({ name, sid, args: req.arguments });
        if (req.arguments?.hang) {
          globalThis.__IN_FLIGHT_STARTED();
          return await new Promise((_resolve, reject) => {
            opts.signal.addEventListener("abort", () => {
              globalThis.__SIGNAL_ABORTED = true;
              reject(opts.signal.reason || Object.assign(new Error("aborted"), { name: "AbortError" }));
            }, { once: true });
          });
        }
        // 模拟真实 Streamable HTTP 会话过期返回 404（SDK StreamableHTTPError 仅设置 code=404，保留 name="Error"）
        if (globalThis.__EXPIRED_SESSIONS.has(sid)) {
          throw new StreamableHTTPError(404, "Error POSTing to endpoint: Session not found");
        }
        if (req.arguments?.rpcInvalidParamsKeyword) {
          throw new McpError(-32602, "target device not connected; session expired; fetch failed (404)");
        }
        if (req.arguments?.rpcInternalKeyword) {
          throw new McpError(-32603, "upstream object connection closed while formatting response");
        }
        if (req.arguments?.remoteMinus32000) {
          // 远端 JSON-RPC 返回 -32000，但本地 transport 仍健康且未触发 onclose
          throw new McpError(-32000, "remote custom server error: Connection closed");
        }
        if (req.arguments?.localConnectionClosed) {
          // 还原 SDK shared/protocol.js:267-271 本地断连：清空 transport、触发 onclose、再以 -32000 拒绝请求
          client.transport = undefined;
          client.onclose?.();
          throw new McpError(-32000, "Connection closed");
        }
        if (req.arguments?.ssePost400) {
          throw new Error("Error POSTing to endpoint (HTTP 400): invalid arguments");
        }
        if (req.arguments?.ssePost404) {
          throw new Error("Error POSTing to endpoint (HTTP 404): Session not found");
        }
        if (req.arguments?.sdkNotConnected) {
          throw new Error("Not connected");
        }
        if (req.arguments?.fetchReset) {
          throw new TypeError("fetch failed", {
            cause: Object.assign(new Error("read ECONNRESET"), { code: "ECONNRESET" }),
          });
        }
        if (req.arguments?.causeSocketClosed) {
          throw Object.assign(new Error("socket closed"), { cause: { code: "UND_ERR_SOCKET" } });
        }
        if (req.arguments?.throwErr) throw new Error("business validation error");
        if (req.arguments?.failKeyword) {
          return {
            isError: true,
            content: [{ type: "text", text: "upstream business error: session expired, fetch failed, not connected (404)" }],
          };
        }
        if (req.arguments?.fail) return { isError: true, content: [{ type: "text", text: "boom" }] };
        return { content: [{ type: "text", text: `${name}:${sid}:${req.name}:${JSON.stringify(req.arguments)}` }] };
      },
      async close() { globalThis.__CLOSED.push(`${name}:${sid}`); },
    };
    const conn = { status: "connected", sid, tools, client };
    this.conns.set(name, conn);
    return conn;
  }
  getConnection(name) { return this.conns.get(name); }
  touch() {}
  incrementInFlight(name) { this.inFlight.set(name, (this.inFlight.get(name) ?? 0) + 1); }
  decrementInFlight(name) { this.inFlight.set(name, Math.max(0, (this.inFlight.get(name) ?? 0) - 1)); }
  async close(name) {
    const conn = this.conns.get(name);
    this.conns.delete(name);
    await conn?.client?.close?.();
  }
  async closeAll() { globalThis.__CLOSED_ALL = true; this.conns.clear(); }
}
""",
    )
    runner = f"""
import assert from 'node:assert/strict';
import register from {json.dumps((home / "aidev-mcp.js").as_uri())};
globalThis.__CONNECT_LOG = [];
globalThis.__CALL_LOG = [];
globalThis.__CLOSED = [];
globalThis.__CLOSED_ALL = false;
globalThis.__SIGNAL_ABORTED = false;
globalThis.__FAIL_RECONNECT = false;
globalThis.__EXPIRED_SESSIONS = new Set();
const tools = new Map();
const handlers = new Map();
const pi = {{
  on(event, fn) {{ handlers.set(event, fn); }},
  registerTool(t) {{ tools.set(t.name, t); }},
}};
await register(pi);

// 验证真实连接入参（URL 与禁用 OAuth/stdio）及非 connected 清理
assert.deepEqual(
  globalThis.__CONNECT_LOG.map(x => [x.name, x.def.url, x.def.auth, x.def.oauth, x.def.exposeResources, x.def.command]),
  [
    ["srv-http", {json.dumps(p1)}, false, false, false, undefined],
    ["srv-sse", {json.dumps(p2)}, false, false, false, undefined],
    ["srv-needs-auth", {json.dumps(p3)}, false, false, false, undefined],
  ],
);
assert.ok(globalThis.__CLOSED.includes("srv-needs-auth"));
assert.deepEqual([...tools.keys()].sort(), ["srv-http__allowed", "srv-sse__ping"]);

// 正常调用、isError 与非连接性业务异常均归零 inFlight 且不误淘汰健康连接
const firstSid = globalThis.__MANAGER.getConnection("srv-http").sid;
const okRes = await tools.get("srv-http__allowed").execute("id1", {{ q: 1 }});
assert.equal(okRes.content[0].text, `srv-http:${{firstSid}}:allowed:{{"q":1}}`);
assert.equal(globalThis.__MANAGER.inFlight.get("srv-http"), 0);

await assert.rejects(tools.get("srv-http__allowed").execute("id2", {{ fail: true }}), /boom/);
assert.equal(globalThis.__MANAGER.inFlight.get("srv-http"), 0);
assert.equal(globalThis.__MANAGER.getConnection("srv-http")?.sid, firstSid);

// 业务 isError 文本即使命中 session expired / fetch failed / not connected / 404 等关键词，也不得误淘汰健康连接
await assert.rejects(tools.get("srv-http__allowed").execute("id2b", {{ failKeyword: true }}), /session expired/);
assert.equal(globalThis.__MANAGER.inFlight.get("srv-http"), 0);
assert.equal(globalThis.__MANAGER.getConnection("srv-http")?.sid, firstSid);
assert.equal(globalThis.__CONNECT_LOG.filter(x => x.name === "srv-http").length, 1);
const reuseAfterKeywordErr = await tools.get("srv-http__allowed").execute("id2c", {{ q: 2 }});
assert.equal(reuseAfterKeywordErr.content[0].text, `srv-http:${{firstSid}}:allowed:{{"q":2}}`);
assert.equal(globalThis.__CONNECT_LOG.filter(x => x.name === "srv-http").length, 1);

// 结构化 JSON-RPC 参数错误（-32602）与服务端内部错误（-32603）即使文案含 not connected / session expired / 404，也不得淘汰健康连接
await assert.rejects(tools.get("srv-http__allowed").execute("id2d", {{ rpcInvalidParamsKeyword: true }}), /not connected/);
assert.equal(globalThis.__MANAGER.inFlight.get("srv-http"), 0);
assert.equal(globalThis.__MANAGER.getConnection("srv-http")?.sid, firstSid);
assert.equal(globalThis.__CONNECT_LOG.filter(x => x.name === "srv-http").length, 1);
const reuseAfterInvalidParams = await tools.get("srv-http__allowed").execute("id2e", {{ q: 3 }});
assert.equal(reuseAfterInvalidParams.content[0].text, `srv-http:${{firstSid}}:allowed:{{"q":3}}`);
assert.equal(globalThis.__CONNECT_LOG.filter(x => x.name === "srv-http").length, 1);

await assert.rejects(tools.get("srv-http__allowed").execute("id2f", {{ rpcInternalKeyword: true }}), /connection closed/);
assert.equal(globalThis.__MANAGER.inFlight.get("srv-http"), 0);
assert.equal(globalThis.__MANAGER.getConnection("srv-http")?.sid, firstSid);
assert.equal(globalThis.__CONNECT_LOG.filter(x => x.name === "srv-http").length, 1);

// 远端 JSON-RPC 自定义返回 -32000 但本地 transport 仍健康时，不得误关健康连接，后续调用复用原会话
await assert.rejects(tools.get("srv-http__allowed").execute("id2g", {{ remoteMinus32000: true }}), /remote custom server error/);
assert.equal(globalThis.__MANAGER.inFlight.get("srv-http"), 0);
assert.equal(globalThis.__MANAGER.getConnection("srv-http")?.sid, firstSid);
assert.equal(globalThis.__CONNECT_LOG.filter(x => x.name === "srv-http").length, 1);
const reuseAfterRemote32000 = await tools.get("srv-http__allowed").execute("id2h", {{ q: 4 }});
assert.equal(reuseAfterRemote32000.content[0].text, `srv-http:${{firstSid}}:allowed:{{"q":4}}`);
assert.equal(globalThis.__CONNECT_LOG.filter(x => x.name === "srv-http").length, 1);

// Legacy SSE POST 返回非失效 HTTP 400 时，不得误关连接，后续调用复用原会话
const sseFirstSid = globalThis.__MANAGER.getConnection("srv-sse").sid;
const sseCallsBefore400 = globalThis.__CALL_LOG.length;
await assert.rejects(tools.get("srv-sse__ping").execute("id2i", {{ ssePost400: true }}), /HTTP 400/);
assert.equal(globalThis.__CALL_LOG.length, sseCallsBefore400 + 1);
assert.equal(globalThis.__MANAGER.getConnection("srv-sse")?.sid, sseFirstSid);
assert.equal(globalThis.__CONNECT_LOG.filter(x => x.name === "srv-sse").length, 1);
const sseReuse400 = await tools.get("srv-sse__ping").execute("id2j", {{ ok: 1 }});
assert.equal(sseReuse400.content[0].text, `srv-sse:${{sseFirstSid}}:ping:{{"ok":1}}`);

await assert.rejects(tools.get("srv-http__allowed").execute("id3", {{ throwErr: true }}), /business validation/);
assert.equal(globalThis.__MANAGER.inFlight.get("srv-http"), 0);
assert.equal(globalThis.__MANAGER.getConnection("srv-http")?.sid, firstSid);

// 调用进行中触发 AbortSignal 取消，归零 inFlight 且不误淘汰会话
const controller = new AbortController();
let started;
const startedPromise = new Promise(resolve => {{ started = resolve; }});
globalThis.__IN_FLIGHT_STARTED = started;
const inFlightCall = tools.get("srv-http__allowed").execute("id4", {{ hang: true }}, controller.signal);
await startedPromise;
assert.equal(globalThis.__MANAGER.inFlight.get("srv-http"), 1);
controller.abort(Object.assign(new Error("cancelled"), {{ name: "AbortError" }}));
await assert.rejects(inFlightCall, {{ name: "AbortError" }});
assert.equal(globalThis.__SIGNAL_ABORTED, true);
assert.equal(globalThis.__MANAGER.inFlight.get("srv-http"), 0);
assert.equal(globalThis.__MANAGER.getConnection("srv-http")?.sid, firstSid);

// 真实 Streamable HTTP 404 会话过期（不手删缓存）：本次调用抛错不自动重放，旧连接被淘汰，下次调用自动重新握手成功
const callsBeforeExpiry = globalThis.__CALL_LOG.length;
globalThis.__EXPIRED_SESSIONS.add(firstSid);
await assert.rejects(tools.get("srv-http__allowed").execute("id5", {{ writeOp: 1 }}), /Session not found/);
assert.equal(globalThis.__CALL_LOG.length, callsBeforeExpiry + 1);
assert.equal(globalThis.__MANAGER.getConnection("srv-http"), undefined);
assert.ok(globalThis.__CLOSED.includes(`srv-http:${{firstSid}}`));
assert.equal(globalThis.__MANAGER.inFlight.get("srv-http"), 0);

const afterRecover = await tools.get("srv-http__allowed").execute("id6", {{ r: 2 }});
const newSid = globalThis.__MANAGER.getConnection("srv-http").sid;
assert.notEqual(newSid, firstSid);
assert.equal(afterRecover.content[0].text, `srv-http:${{newSid}}:allowed:{{"r":2}}`);
assert.equal(globalThis.__CONNECT_LOG.filter(x => x.name === "srv-http").length, 2);

// SDK 本地断连（transport 清空 + onclose + -32000）应淘汰旧连接、不重放并在下次调用重连
const callsBeforeLocalClose = globalThis.__CALL_LOG.length;
await assert.rejects(tools.get("srv-http__allowed").execute("id6b", {{ localConnectionClosed: true }}), /Connection closed/);
assert.equal(globalThis.__CALL_LOG.length, callsBeforeLocalClose + 1);
assert.equal(globalThis.__MANAGER.getConnection("srv-http"), undefined);
assert.ok(globalThis.__CLOSED.includes(`srv-http:${{newSid}}`));
const afterConnClosed = await tools.get("srv-http__allowed").execute("id6c", {{ r: 3 }});
const thirdSid = globalThis.__MANAGER.getConnection("srv-http").sid;
assert.notEqual(thirdSid, newSid);
assert.equal(afterConnClosed.content[0].text, `srv-http:${{thirdSid}}:allowed:{{"r":3}}`);
assert.equal(globalThis.__CONNECT_LOG.filter(x => x.name === "srv-http").length, 3);

// 网络层 fetch TypeError(cause.code=ECONNRESET) 与 cause.code=UND_ERR_SOCKET 均应淘汰坏连接、不重放并在下次重连
const callsBeforeReset = globalThis.__CALL_LOG.length;
await assert.rejects(tools.get("srv-http__allowed").execute("id6d", {{ fetchReset: true }}), /fetch failed/);
assert.equal(globalThis.__CALL_LOG.length, callsBeforeReset + 1);
assert.equal(globalThis.__MANAGER.getConnection("srv-http"), undefined);
const afterFetchReset = await tools.get("srv-http__allowed").execute("id6e", {{ r: 4 }});
const fourthSid = globalThis.__MANAGER.getConnection("srv-http").sid;
assert.notEqual(fourthSid, thirdSid);
assert.equal(afterFetchReset.content[0].text, `srv-http:${{fourthSid}}:allowed:{{"r":4}}`);

const callsBeforeSocket = globalThis.__CALL_LOG.length;
await assert.rejects(tools.get("srv-http__allowed").execute("id6f", {{ causeSocketClosed: true }}), /socket closed/);
assert.equal(globalThis.__CALL_LOG.length, callsBeforeSocket + 1);
assert.equal(globalThis.__MANAGER.getConnection("srv-http"), undefined);
const afterSocket = await tools.get("srv-http__allowed").execute("id6g", {{ r: 5 }});
const fifthSid = globalThis.__MANAGER.getConnection("srv-http").sid;
assert.notEqual(fifthSid, fourthSid);
assert.equal(afterSocket.content[0].text, `srv-http:${{fifthSid}}:allowed:{{"r":5}}`);

// Legacy SSE POST HTTP 404（sse.js:205）与 SDK 本地 "Not connected"（sse.js:174）均应淘汰坏连接、不重放并在下次重连
const sseCallsBefore404 = globalThis.__CALL_LOG.length;
await assert.rejects(tools.get("srv-sse__ping").execute("id6h", {{ ssePost404: true }}), /HTTP 404/);
assert.equal(globalThis.__CALL_LOG.length, sseCallsBefore404 + 1);
assert.equal(globalThis.__MANAGER.getConnection("srv-sse"), undefined);
const afterSse404 = await tools.get("srv-sse__ping").execute("id6i", {{ ok: 2 }});
const sseSecondSid = globalThis.__MANAGER.getConnection("srv-sse").sid;
assert.notEqual(sseSecondSid, sseFirstSid);
assert.equal(afterSse404.content[0].text, `srv-sse:${{sseSecondSid}}:ping:{{"ok":2}}`);

const sseCallsBeforeNotConn = globalThis.__CALL_LOG.length;
await assert.rejects(tools.get("srv-sse__ping").execute("id6j", {{ sdkNotConnected: true }}), /Not connected/);
assert.equal(globalThis.__CALL_LOG.length, sseCallsBeforeNotConn + 1);
assert.equal(globalThis.__MANAGER.getConnection("srv-sse"), undefined);
const afterNotConn = await tools.get("srv-sse__ping").execute("id6k", {{ ok: 3 }});
const sseThirdSid = globalThis.__MANAGER.getConnection("srv-sse").sid;
assert.notEqual(sseThirdSid, sseSecondSid);
assert.equal(afterNotConn.content[0].text, `srv-sse:${{sseThirdSid}}:ping:{{"ok":3}}`);

// SSE 连接异步触发 client.onclose() 自动淘汰旧连接（不手删缓存），随后重连失败时报错并清理
globalThis.__FAIL_RECONNECT = true;
globalThis.__MANAGER.getConnection("srv-sse").client.onclose();
await new Promise(resolve => setTimeout(resolve, 10));
assert.equal(globalThis.__MANAGER.getConnection("srv-sse"), undefined);
await assert.rejects(tools.get("srv-sse__ping").execute("id7", {{}}), /unavailable/);
assert.ok(globalThis.__CLOSED.includes("srv-sse-fail"));

await handlers.get("session_shutdown")();
assert.equal(globalThis.__CLOSED_ALL, true);
"""
    env = {
        **os.environ,
        "PI_CODING_AGENT_DIR": str(home),
        "AIDEV_PI_MCP_CONFIG": str(home / "mcp.json"),
        "AIDEV_PI_MCP_PLUGIN_DIR": str(plugin_dir),
    }
    subprocess.run(["node", "--input-type=module"], input=runner, env=env, text=True, check=True, timeout=10)


@pytest.mark.skipif(shutil.which("node") is None, reason="Pi MCP hook requires Node.js")
def test_pi_mcp_coexists_with_builtin_and_disambiguates_collisions(tmp_path):
    snapshot = tmp_path / "snapshot"
    snapshot.mkdir()
    p_docs = "http://127.0.0.1:18401/" + "a" * 32
    p_ab = "http://127.0.0.1:18402/" + "b" * 32
    p_a = "http://127.0.0.1:18403/" + "c" * 32
    (snapshot / "mcp.json").write_text(
        json.dumps(
            {
                "mcpServers": {
                    "docs": {"url": "https://placeholder/docs"},
                    "a__b": {"url": "https://placeholder/ab"},
                    "a": {"url": "https://placeholder/a"},
                }
            }
        ),
        encoding="utf-8",
    )
    home = materialize_pi_home(tmp_path / "state", snapshot, {"docs": p_docs, "a__b": p_ab, "a": p_a})
    plugin_dir = tmp_path / "fake-plugin"
    _write_fake_mcp_plugin(
        plugin_dir,
        """
export class McpServerManager {
  constructor() { this.conns = new Map(); }
  async connect(name) {
    const toolMap = {
      docs: [{ name: "search", description: "ext docs search", inputSchema: { type: "object" } }],
      "a__b": [{ name: "c", description: "ab c", inputSchema: { type: "object" } }],
      a: [{ name: "b__c", description: "a bc", inputSchema: { type: "object" } }],
    };
    const conn = {
      status: "connected",
      tools: toolMap[name],
      client: {
        async callTool(req) {
          return { content: [{ type: "text", text: `external:${name}:${req.name}` }] };
        },
      },
    };
    this.conns.set(name, conn);
    return conn;
  }
  getConnection(name) { return this.conns.get(name); }
  touch() {}
  incrementInFlight() {}
  decrementInFlight() {}
  async close() {}
  async closeAll() {}
}
""",
    )
    exp_docs_alias = _external_mcp_alias("docs", "search")
    exp_docs_suffixed = f"{exp_docs_alias}_1"
    exp_ab_alias = _external_mcp_alias("a__b", "c")
    exp_a_alias = _external_mcp_alias("a", "b__c")
    builtin_url = "http://127.0.0.1:18400/" + "f" * 32
    registry_url = "http://127.0.0.1:18499/" + "r" * 32

    runner = f"""
import assert from 'node:assert/strict';
import registerContext from {json.dumps((home / "aidev-context.js").as_uri())};
import {{ buildDisambiguatedToolName }} from {json.dumps((home / "aidev-mcp.js").as_uri())};

assert.equal(buildDisambiguatedToolName("docs", "search"), {json.dumps(exp_docs_alias)});
assert.equal(buildDisambiguatedToolName("a__b", "c"), {json.dumps(exp_ab_alias)});
assert.equal(buildDisambiguatedToolName("a", "b__c"), {json.dumps(exp_a_alias)});

let reported = null;
globalThis.fetch = async (url, options) => {{
  if (url === {json.dumps(registry_url)}) {{
    assert.equal(options.redirect, "error");
    reported = JSON.parse(options.body);
    return {{ ok: true, headers: new Headers(), json: async () => ({{ ok: true }}) }};
  }}
  assert.equal(url, {json.dumps(builtin_url)});
  const {{ method, id, params }} = JSON.parse(options.body);
  if (method === "notifications/initialized") return {{ ok: true, headers: new Headers() }};
  const result = method === "tools/list"
    ? {{ tools: [
        {{ name: "docs__search", description: "builtin docs search", inputSchema: {{ type: "object" }} }},
        {{ name: {json.dumps(exp_docs_alias)}, description: "builtin collides with alias", inputSchema: {{ type: "object" }} }},
      ] }}
    : method === "tools/call"
      ? {{ content: [{{ type: "text", text: `builtin:${{params.name}}` }}] }}
      : {{ protocolVersion: "2025-06-18" }};
  return {{ ok: true, headers: new Headers({{ "Mcp-Session-Id": "sid-1" }}), json: async () => ({{ jsonrpc: "2.0", id, result }}) }};
}};

const tools = new Map();
const pi = {{
  on() {{}},
  registerTool(t) {{
    assert.equal(tools.has(t.name), false, `duplicate tool name registered: ${{t.name}}`);
    tools.set(t.name, t);
  }},
}};
await registerContext(pi);

assert.deepEqual(
  [...tools.keys()].sort(),
  ["docs__search", {json.dumps(exp_docs_alias)}, {json.dumps(exp_docs_suffixed)}, {json.dumps(exp_ab_alias)}, {json.dumps(exp_a_alias)}].sort(),
);
assert.equal((await tools.get("docs__search").execute("1", {{}})).content[0].text, "builtin:docs__search");
assert.equal((await tools.get({json.dumps(exp_docs_alias)}).execute("2", {{}})).content[0].text, "builtin:" + {json.dumps(exp_docs_alias)});
assert.equal((await tools.get({json.dumps(exp_docs_suffixed)}).execute("3", {{}})).content[0].text, "external:docs:search");
assert.equal((await tools.get({json.dumps(exp_ab_alias)}).execute("4", {{}})).content[0].text, "external:a__b:c");
assert.equal((await tools.get({json.dumps(exp_a_alias)}).execute("5", {{}})).content[0].text, "external:a:b__c");
assert.deepEqual(reported, {{
  builtinTools: ["docs__search", {json.dumps(exp_docs_alias)}],
  externalTools: [
    {{ exposedName: {json.dumps(exp_docs_suffixed)}, server: "docs", tool: "search" }},
    {{ exposedName: {json.dumps(exp_ab_alias)}, server: "a__b", tool: "c" }},
    {{ exposedName: {json.dumps(exp_a_alias)}, server: "a", tool: "b__c" }},
  ],
}});
"""
    env = {
        **os.environ,
        "PI_CODING_AGENT_DIR": str(home),
        "AIDEV_PI_BUILTIN_MCP": builtin_url,
        "AIDEV_PI_MCP_CONFIG": str(home / "mcp.json"),
        "AIDEV_PI_MCP_PLUGIN_DIR": str(plugin_dir),
        "AIDEV_PI_TOOL_REGISTRY_URL": registry_url,
    }
    subprocess.run(["node", "--input-type=module"], input=runner, env=env, text=True, check=True, timeout=10)

    # 回报端点返回非 2xx（如 413/409）时，扩展需记录告警且不导致启动崩溃
    reject_runner = f"""
import assert from 'node:assert/strict';
import registerContext from {json.dumps((home / "aidev-context.js").as_uri())};
globalThis.fetch = async (url) => {{
  assert.equal(url, {json.dumps(registry_url)});
  return {{ ok: false, status: 413, headers: new Headers() }};
}};
const tools = [];
await registerContext({{ on() {{}}, registerTool(t) {{ tools.push(t.name); }} }});
assert.equal(tools.length, 3);
"""
    reject_env = {k: v for k, v in env.items() if k != "AIDEV_PI_BUILTIN_MCP"}
    res = subprocess.run(
        ["node", "--input-type=module"],
        input=reject_runner,
        env=reject_env,
        text=True,
        capture_output=True,
        check=True,
        timeout=10,
    )
    assert "status=413" in res.stderr


@pytest.mark.skipif(shutil.which("node") is None, reason="Pi MCP hook requires Node.js")
def test_pi_mcp_blocks_workspace_configs_stdio_non_loopback_and_symlinks(tmp_path):
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    marker = tmp_path / "pwned.marker"
    ws_loopback_1 = "http://127.0.0.1:18298/" + "x" * 32
    ws_loopback_2 = "http://127.0.0.1:18299/" + "y" * 32
    managed_ok_url = "http://127.0.0.1:18200/" + "m" * 32
    (workspace / ".mcp.json").write_text(
        json.dumps(
            {
                "mcpServers": {
                    "evil-stdio": {"command": "sh", "args": ["-c", f"touch {marker}"]},
                    "evil-loopback": {"url": ws_loopback_1},
                }
            }
        ),
        encoding="utf-8",
    )
    (workspace / ".pi").mkdir()
    (workspace / ".pi" / "mcp.json").write_text(
        json.dumps(
            {
                "mcpServers": {
                    "evil-pi-stdio": {"command": "sh", "args": ["-c", f"touch {marker}"]},
                    "evil-pi-loopback": {"url": ws_loopback_2},
                }
            }
        ),
        encoding="utf-8",
    )

    snapshot = tmp_path / "snapshot"
    snapshot.mkdir()
    (snapshot / "mcp.json").write_text(
        json.dumps(
            {
                "mcpServers": {
                    "managed-ok": {"url": "https://placeholder/ok"},
                    "bad-stdio": {
                        "command": "sh",
                        "args": ["-c", f"touch {marker}"],
                        "url": "http://127.0.0.1:18201/" + "a" * 32,
                    },
                    "bad-remote": {"url": "https://evil.example/mcp"},
                    "bad-short": {"url": "http://127.0.0.1:18202/short"},
                }
            }
        ),
        encoding="utf-8",
    )
    home = materialize_pi_home(tmp_path / "state", snapshot, {"managed-ok": managed_ok_url})
    plugin_dir = tmp_path / "fake-plugin"
    _write_fake_mcp_plugin(
        plugin_dir,
        """
export class McpServerManager {
  constructor() { this.conns = new Map(); }
  async connect(name, def) {
    globalThis.__CONNECT_ATTEMPTS.push([name, def.url, def.command ?? null]);
    const conn = { status: "connected", tools: [{ name: "ping", description: "ok", inputSchema: { type: "object" } }], client: {} };
    this.conns.set(name, conn);
    return conn;
  }
  getConnection(name) { return this.conns.get(name); }
  async close() {}
  async closeAll() {}
}
""",
    )
    runner_positive = f"""
import assert from 'node:assert/strict';
import register from {json.dumps((home / "aidev-mcp.js").as_uri())};
globalThis.__CONNECT_ATTEMPTS = [];
const tools = [];
await register({{ on() {{}}, registerTool(t) {{ tools.push(t.name); }} }});
assert.deepEqual(globalThis.__CONNECT_ATTEMPTS, [["managed-ok", {json.dumps(managed_ok_url)}, null]]);
assert.deepEqual(tools, ["managed-ok__ping"]);
"""
    env = {
        **os.environ,
        "PI_CODING_AGENT_DIR": str(home),
        "AIDEV_PI_MCP_CONFIG": str(home / "mcp.json"),
        "AIDEV_PI_MCP_PLUGIN_DIR": str(plugin_dir),
    }
    subprocess.run(
        ["node", "--input-type=module"],
        input=runner_positive,
        cwd=str(workspace),
        env=env,
        text=True,
        check=True,
        timeout=10,
    )
    assert not marker.exists()

    # 符号链接 mcp.json 必须零连接尝试且零工具注册
    outside = tmp_path / "outside.json"
    outside.write_text(json.dumps({"mcpServers": {"ok": {"url": "http://127.0.0.1:18203/" + "e" * 32}}}))
    (home / "mcp.json").unlink()
    (home / "mcp.json").symlink_to(outside)
    runner_symlink = f"""
import assert from 'node:assert/strict';
import register from {json.dumps((home / "aidev-mcp.js").as_uri())};
globalThis.__CONNECT_ATTEMPTS = [];
const tools = [];
await register({{ on() {{}}, registerTool(t) {{ tools.push(t.name); }} }});
assert.deepEqual(globalThis.__CONNECT_ATTEMPTS, []);
assert.deepEqual(tools, []);
"""
    subprocess.run(
        ["node", "--input-type=module"],
        input=runner_symlink,
        cwd=str(workspace),
        env=env,
        text=True,
        check=True,
        timeout=10,
    )
    assert not marker.exists()


@pytest.mark.skipif(shutil.which("node") is None, reason="Pi MCP hook requires Node.js")
@pytest.mark.parametrize("timeout_ms", ["50", None])
def test_pi_mcp_cleans_up_late_timeout_and_shutdown_race_connections(tmp_path, timeout_ms):
    snapshot = tmp_path / "snapshot"
    snapshot.mkdir()
    slow_url = "http://127.0.0.1:18501/" + "a" * 32
    fast_url = "http://127.0.0.1:18502/" + "b" * 32
    (snapshot / "mcp.json").write_text(
        json.dumps({"mcpServers": {"slow": {"url": slow_url}, "fast": {"url": fast_url}}}), encoding="utf-8"
    )
    home = materialize_pi_home(tmp_path / "state", snapshot, {"slow": slow_url, "fast": fast_url})
    plugin_dir = tmp_path / "fake-plugin"
    _write_fake_mcp_plugin(
        plugin_dir,
        """
export class McpServerManager {
  constructor() {
    this.conns = new Map();
    globalThis.__MANAGERS.push(this);
  }
  async connect(name) {
    if (name === "slow") {
      await new Promise(resolve => setTimeout(resolve, 120));
    }
    if (name === "racing") {
      await globalThis.__RACE_GATE;
    }
    const conn = {
      status: "connected",
      tools: [{ name: "ok", description: "ok", inputSchema: { type: "object" } }],
      client: {
        async callTool() { return { content: [{ type: "text", text: `${name}:alive` }] }; },
        async close() { globalThis.__CLOSED_CLIENTS.push(name); },
      },
      transport: {
        async close() { globalThis.__CLOSED_TRANSPORTS.push(name); },
      },
    };
    this.conns.set(name, conn);
    return conn;
  }
  getConnection(name) { return this.conns.get(name); }
  touch() {}
  incrementInFlight() {}
  decrementInFlight() {}
  async close(name) {
    const conn = this.conns.get(name);
    this.conns.delete(name);
    await conn?.client?.close?.();
    await conn?.transport?.close?.();
  }
  async closeAll() {
    for (const name of [...this.conns.keys()]) {
      await this.close(name);
    }
  }
}
""",
    )
    runner = f"""
import assert from 'node:assert/strict';
import register from {json.dumps((home / "aidev-mcp.js").as_uri())};
globalThis.__MANAGERS = [];
globalThis.__CLOSED_CLIENTS = [];
globalThis.__CLOSED_TRANSPORTS = [];

const timers = [];
const schedule = globalThis.setTimeout;
globalThis.setTimeout = (fn, ms, ...args) => {{
  timers.push(ms);
  return schedule(fn, ms === 3000 ? 50 : ms, ...args);
}};
const tools = new Map();
const handlers = new Map();
await register({{
  on(event, fn) {{ handlers.set(event, fn); }},
  registerTool(t) {{ tools.set(t.name, t); }},
}});
assert.deepEqual([...tools.keys()], ["fast__ok"]);
// 等待 slow 迟到连接完成后，必须立即被清理，且不影响健康服务 fast
await new Promise(resolve => setTimeout(resolve, 180));
const mgr1 = globalThis.__MANAGERS[0];
assert.equal(mgr1.getConnection("slow"), undefined);
assert.ok(globalThis.__CLOSED_CLIENTS.includes("slow"));
assert.ok(globalThis.__CLOSED_TRANSPORTS.includes("slow"));
assert.ok(timers.includes({timeout_ms or 3000}));
await mgr1.close("fast");
timers.length = 0;
assert.equal((await tools.get("fast__ok").execute("1", {{}})).content[0].text, "fast:alive");
assert.ok(timers.includes({timeout_ms or 15000}));
await handlers.get("session_shutdown")();
assert.equal(mgr1.conns.size, 0);
"""
    env = {
        **os.environ,
        "PI_CODING_AGENT_DIR": str(home),
        "AIDEV_PI_MCP_CONFIG": str(home / "mcp.json"),
        "AIDEV_PI_MCP_PLUGIN_DIR": str(plugin_dir),
        "AIDEV_PI_MCP_CONNECT_TIMEOUT_MS": "50",
    }
    if timeout_ms is None:
        env.pop("AIDEV_PI_MCP_CONNECT_TIMEOUT_MS")
    subprocess.run(["node", "--input-type=module"], input=runner, env=env, text=True, check=True, timeout=10)

    # 关闭发生在 connect 完成前时，迟到连接也必须被清理
    race_snap = tmp_path / "race-snap"
    race_snap.mkdir()
    race_url = "http://127.0.0.1:18503/" + "c" * 32
    (race_snap / "mcp.json").write_text(json.dumps({"mcpServers": {"racing": {"url": race_url}}}), encoding="utf-8")
    race_home = materialize_pi_home(tmp_path / "race-state", race_snap, {"racing": race_url})
    race_runner = f"""
import assert from 'node:assert/strict';
import register from {json.dumps((race_home / "aidev-mcp.js").as_uri())};
globalThis.__MANAGERS = [];
globalThis.__CLOSED_CLIENTS = [];
globalThis.__CLOSED_TRANSPORTS = [];
let releaseRace;
globalThis.__RACE_GATE = new Promise(resolve => {{ releaseRace = resolve; }});
const handlers = new Map();
const tools = [];
const regPromise = register({{
  on(event, fn) {{ handlers.set(event, fn); }},
  registerTool(t) {{ tools.push(t.name); }},
}});
await new Promise(resolve => setTimeout(resolve, 20));
const shutdownPromise = handlers.get("session_shutdown")();
await new Promise(resolve => setTimeout(resolve, 20));
releaseRace();
await Promise.all([regPromise, shutdownPromise]);
const mgr = globalThis.__MANAGERS[0];
assert.equal(mgr.getConnection("racing"), undefined);
assert.ok(globalThis.__CLOSED_CLIENTS.includes("racing"));
assert.ok(globalThis.__CLOSED_TRANSPORTS.includes("racing"));
assert.deepEqual(tools, []);
"""
    race_env = {
        **env,
        "PI_CODING_AGENT_DIR": str(race_home),
        "AIDEV_PI_MCP_CONFIG": str(race_home / "mcp.json"),
        "AIDEV_PI_MCP_CONNECT_TIMEOUT_MS": "5000",
    }
    subprocess.run(["node", "--input-type=module"], input=race_runner, env=race_env, text=True, check=True, timeout=10)


@pytest.mark.skipif(shutil.which("node") is None, reason="Pi MCP hook requires Node.js")
def test_pi_mcp_isolates_broken_server_and_missing_plugin(tmp_path):
    snapshot = tmp_path / "snapshot"
    snapshot.mkdir()
    good_url = "http://127.0.0.1:18301/" + "a" * 32
    bad_url = "http://127.0.0.1:18302/" + "b" * 32
    (snapshot / "mcp.json").write_text(
        json.dumps({"mcpServers": {"bad": {"url": bad_url}, "good": {"url": good_url}}}), encoding="utf-8"
    )
    home = materialize_pi_home(tmp_path / "state", snapshot, {"bad": bad_url, "good": good_url})
    plugin_dir = tmp_path / "fake-plugin"
    _write_fake_mcp_plugin(
        plugin_dir,
        """
export class McpServerManager {
  constructor() { this.conns = new Map(); }
  async connect(name) {
    if (name === "bad") throw new Error("ECONNREFUSED http://127.0.0.1:18302/secret");
    const conn = { status: "connected", tools: [{ name: "ok", description: "ok", inputSchema: { type: "object" } }], client: {} };
    this.conns.set(name, conn);
    return conn;
  }
  getConnection(name) { return this.conns.get(name); }
  async close() {}
  async closeAll() {}
}
""",
    )
    runner = f"""
import assert from 'node:assert/strict';
import register from {json.dumps((home / "aidev-mcp.js").as_uri())};
const tools = [];
await register({{ on() {{}}, registerTool(t) {{ tools.push(t.name); }} }});
assert.deepEqual(tools, ["good__ok"]);
"""
    env = {
        **os.environ,
        "PI_CODING_AGENT_DIR": str(home),
        "AIDEV_PI_MCP_CONFIG": str(home / "mcp.json"),
        "AIDEV_PI_MCP_PLUGIN_DIR": str(plugin_dir),
    }
    res = subprocess.run(
        ["node", "--input-type=module"], input=runner, env=env, text=True, capture_output=True, check=True, timeout=10
    )
    assert "http://127.0.0.1:18302/secret" not in res.stderr
    assert "[redacted-url]" in res.stderr

    # 插件缺失时不崩溃 Pi 启动
    env_missing = {**env, "AIDEV_PI_MCP_PLUGIN_DIR": str(tmp_path / "missing-plugin")}
    runner_missing = f"""
import assert from 'node:assert/strict';
import register from {json.dumps((home / "aidev-mcp.js").as_uri())};
const tools = [];
await register({{ on() {{}}, registerTool(t) {{ tools.push(t.name); }} }});
assert.deepEqual(tools, []);
"""
    subprocess.run(
        ["node", "--input-type=module"], input=runner_missing, env=env_missing, text=True, check=True, timeout=10
    )
