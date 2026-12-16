// Pi 会把跨模型的 thinking 转成普通文本，导致旧系统指令被当作对话内容回放。
// 仅处理已结束轮次的模型输入，保留当前工具循环所需的签名和原始会话记录。
export default async function register(pi) {
  pi.on("context", ({ messages }) => {
    const lastUser = messages.findLastIndex(message => message.role === "user");
    if (lastUser < 1) return { messages };

    return {
      messages: messages.flatMap((message, index) => {
        if (index >= lastUser || message.role !== "assistant" || !Array.isArray(message.content)) {
          return [message];
        }
        const content = message.content.filter(block => block.type !== "thinking");
        return content.length ? [{ ...message, content }] : [];
      }),
    };
  });
  const endpoint = process.env.AIDEV_PI_BUILTIN_MCP;
  if (endpoint) await registerBuiltinTools(pi, endpoint);
}

// Pi 0.73 不消费 mcp.json。仅接入 Adapter 生成的内置 MCP 回环，不向引擎传平台凭据。
async function registerBuiltinTools(pi, url) {
  if (!/^http:\/\/127\.0\.0\.1:\d+\/[A-Za-z0-9_-]{32}$/.test(url)) {
    throw new Error("Invalid Adapter MCP endpoint");
  }
  let id = 0;
  const headers = { "Content-Type": "application/json", Accept: "application/json, text/event-stream" };
  async function rpc(method, params, signal) {
    const requestId = ++id;
    const timeout = AbortSignal.timeout(method === "tools/call" ? 65000 : 10000);
    const response = await fetch(url, {
      method: "POST",
      redirect: "error",
      signal: signal ? AbortSignal.any([timeout, signal]) : timeout,
      headers,
      body: JSON.stringify({ jsonrpc: "2.0", id: requestId, method, params }),
    });
    if (!response.ok) throw new Error("Adapter MCP request failed");
    if (method === "initialize") {
      const session = response.headers.get("Mcp-Session-Id");
      if (!session) throw new Error("Adapter MCP session missing");
      headers["Mcp-Session-Id"] = session;
    }
    const reply = await response.json();
    if (reply.id !== requestId || reply.error || !reply.result) throw new Error("Adapter MCP error");
    return reply.result;
  }

  await rpc("initialize", {
    protocolVersion: "2025-06-18", capabilities: {}, clientInfo: { name: "aidev-pi", version: "1" },
  });
  const ready = await fetch(url, {
    method: "POST", redirect: "error", signal: AbortSignal.timeout(5000),
    headers,
    body: JSON.stringify({ jsonrpc: "2.0", method: "notifications/initialized" }),
  });
  if (!ready.ok) throw new Error("Adapter MCP initialization failed");
  const { tools } = await rpc("tools/list", {});
  for (const { name, description, inputSchema } of tools) {
    pi.registerTool({
      name, label: name, description, parameters: inputSchema,
      async execute(_id, args, signal) {
        const result = await rpc("tools/call", { name, arguments: args }, signal);
        if (result.isError) throw new Error("Adapter MCP tool failed");
        return { content: result.content, details: {} };
      },
    });
  }
}
