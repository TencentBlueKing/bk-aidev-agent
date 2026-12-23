// Pi 会把跨模型的 thinking 转成普通文本，导致旧系统指令被当作对话内容回放。
// 仅处理已结束轮次的模型输入，保留当前工具循环所需的签名和原始会话记录。
const RESERVED_TOOL_NAMES = ["read", "bash", "edit", "write", "grep", "find", "ls"];
const LOOPBACK_ENDPOINT_RE = /^http:\/\/127\.0\.0\.1:\d+\/[A-Za-z0-9_-]{32}$/;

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
  const registeredNames = new Set(RESERVED_TOOL_NAMES);
  const builtinTools = [];
  const endpoint = process.env.AIDEV_PI_BUILTIN_MCP;
  if (endpoint) await registerBuiltinTools(pi, endpoint, registeredNames, builtinTools);
  let externalTools = [];
  if (process.env.AIDEV_PI_MCP_CONFIG) {
    externalTools = await registerManagedExternalMcp(pi, registeredNames);
  }
  const registryUrl = process.env.AIDEV_PI_TOOL_REGISTRY_URL;
  if (registryUrl) {
    await reportRegisteredTools(registryUrl, builtinTools, externalTools);
  }
}

// Pi 0.73 不消费 mcp.json。仅接入 Adapter 生成的内置 MCP 回环，不向引擎传平台凭据。
async function registerBuiltinTools(pi, url, registeredNames, builtinTools) {
  if (!LOOPBACK_ENDPOINT_RE.test(url)) {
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
    registeredNames.add(name);
    builtinTools.push(name);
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

// 在同一扩展内串联外部 MCP 桥接模块，共享已注册工具名集合，避免跨扩展重名触发 Pi 启动退出。
async function registerManagedExternalMcp(pi, registeredNames) {
  const [{ default: fs }, { default: path }, { pathToFileURL }] = await Promise.all([
    import("node:fs"),
    import("node:path"),
    import("node:url"),
  ]);
  const configPath = path.resolve(process.env.AIDEV_PI_MCP_CONFIG.trim());
  const hookPath = path.join(path.dirname(configPath), "aidev-mcp.js");
  let stat;
  try {
    stat = fs.lstatSync(hookPath);
  } catch {
    return [];
  }
  if (!stat.isFile() || stat.isSymbolicLink()) {
    console.error("AIDev Pi external MCP: ignoring unsafe aidev-mcp.js");
    return [];
  }
  let mod;
  try {
    mod = await import(hookPath);
  } catch {
    mod = await import(pathToFileURL(hookPath).href);
  }
  if (typeof mod.registerExternalMcp === "function") {
    const registered = await mod.registerExternalMcp(pi, { reservedNames: registeredNames });
    return Array.isArray(registered) ? registered : [];
  }
  return [];
}

// 启动与会话重建握手期一次性回报实际注册的工具名称归属，供 Adapter 按可信绑定校验并精确打标 OTel Span。
async function reportRegisteredTools(url, builtinTools, externalTools) {
  if (!LOOPBACK_ENDPOINT_RE.test(url)) return;
  try {
    const response = await fetch(url, {
      method: "POST",
      redirect: "error",
      signal: AbortSignal.timeout(5000),
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ builtinTools, externalTools }),
    });
    if (!response.ok) {
      console.error(`AIDev Pi tool registry report rejected (status=${response.status})`);
    }
  } catch {
    console.error("AIDev Pi tool registry report failed");
  }
}
