"""Pi 跨模型重载时，上一轮的私有推理不能变成可见的历史指令。"""

import shutil
import subprocess

import pytest
from aidev_agent_adapter.runtimes.pi.adapter import materialize_pi_home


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
