// Adapter 托管的外部 MCP 桥接扩展：复用预装社区插件 pi-mcp-adapter@2.5.4 的传输与内容转换能力，
// 仅消费 Adapter 受管 mcp.json 中的 127.0.0.1 回环代理端点，彻底屏蔽工作区 .mcp.json 与 stdio。
import { createHash } from "node:crypto";
import fs from "node:fs";
import path from "node:path";
import { pathToFileURL } from "node:url";

const BUILTIN_SERVER_NAME = "aidev_runtime";
const DEFAULT_PLUGIN_DIR = "/usr/local/lib/node_modules/pi-mcp-adapter";
const SERVER_NAME_RE = /^[a-zA-Z0-9][a-zA-Z0-9_-]{0,127}$/;
const LOOPBACK_PROXY_URL_RE = /^http:\/\/127\.0\.0\.1:\d+\/[A-Za-z0-9_-]{32}$/;
const RESERVED_TOOL_NAMES = new Set(["read", "bash", "edit", "write", "grep", "find", "ls"]);
const MAX_CONFIG_BYTES = 2 * 1024 * 1024;
const MAX_TOOL_NAME_LENGTH = 128;
// 启动和切换会话都会重新发现工具。已注册工具重连仍保留原等待预算。
const DEFAULT_DISCOVERY_TIMEOUT_MS = 3000;
const DEFAULT_CONNECT_TIMEOUT_MS = 15000;
const DEFAULT_CALL_TIMEOUT_MS = 65000;
const SHUTDOWN_GRACE_MS = 2000;
const MAX_ERROR_LENGTH = 4096;
const MCP_CONNECTION_CLOSED_CODE = -32000;
const INVALIDATING_HTTP_CODES = new Set([404, 410, 502, 503, 504]);
const INVALIDATING_TRANSPORT_ERROR_CODES = new Set([
  "ECONNRESET",
  "ECONNREFUSED",
  "EPIPE",
  "UND_ERR_SOCKET",
  "UND_ERR_CLOSED",
  "UND_ERR_CONNECT_TIMEOUT",
]);
const SSE_POST_INVALIDATING_RE = /^Error POSTing to endpoint \(HTTP (404|410|502|503|504)\):/;

function parsePositiveInt(raw, fallback) {
  if (!raw) return fallback;
  const parsed = Number.parseInt(raw, 10);
  return Number.isFinite(parsed) && parsed > 0 ? parsed : fallback;
}

function resolveManagedConfigPath() {
  const explicit = process.env.AIDEV_PI_MCP_CONFIG?.trim();
  if (explicit) return path.resolve(explicit);
  const agentDir = process.env.PI_CODING_AGENT_DIR?.trim();
  if (agentDir) return path.resolve(agentDir, "mcp.json");
  return null;
}

function readManagedMcpConfig() {
  const configPath = resolveManagedConfigPath();
  if (!configPath) return null;
  let stat;
  try {
    stat = fs.lstatSync(configPath);
  } catch {
    return null;
  }
  if (!stat.isFile() || stat.isSymbolicLink() || stat.size > MAX_CONFIG_BYTES) {
    console.error("AIDev Pi external MCP: ignoring unsafe or oversized managed mcp.json");
    return null;
  }
  try {
    const parsed = JSON.parse(fs.readFileSync(configPath, "utf-8"));
    if (!parsed || typeof parsed !== "object" || Array.isArray(parsed)) return null;
    const servers = parsed.mcpServers;
    if (!servers || typeof servers !== "object" || Array.isArray(servers)) return null;
    return servers;
  } catch {
    console.error("AIDev Pi external MCP: failed to parse managed mcp.json");
    return null;
  }
}

function collectAllowedServers(rawServers) {
  const servers = [];
  for (const [name, entry] of Object.entries(rawServers)) {
    if (name === BUILTIN_SERVER_NAME) continue;
    if (!SERVER_NAME_RE.test(name)) {
      console.error("AIDev Pi external MCP: skipping server with invalid name");
      continue;
    }
    if (!entry || typeof entry !== "object" || Array.isArray(entry)) continue;
    if (entry.enabled === false) continue;
    if ("command" in entry || "args" in entry || "env" in entry) {
      console.error(`AIDev Pi external MCP: rejecting stdio configuration for "${name}"`);
      continue;
    }
    if (typeof entry.url !== "string" || !LOOPBACK_PROXY_URL_RE.test(entry.url)) {
      console.error(`AIDev Pi external MCP: rejecting non-loopback endpoint for "${name}"`);
      continue;
    }
    const rawSelected = Array.isArray(entry.selectedTools)
      ? entry.selectedTools
      : Array.isArray(entry.selected_tools)
        ? entry.selected_tools
        : null;
    let selectedTools = null;
    if (rawSelected !== null) {
      selectedTools = new Set(rawSelected.filter(item => typeof item === "string" && item.trim().length > 0));
      if (selectedTools.size === 0) continue;
    }
    servers.push({
      name,
      url: entry.url,
      transport: entry.transport === "sse" ? "sse" : "streamable-http",
      selectedTools,
    });
  }
  return servers;
}

function resolvePluginModule(pluginDir, stem) {
  for (const ext of [".ts", ".js", ".mjs"]) {
    const candidate = path.join(pluginDir, `${stem}${ext}`);
    if (fs.existsSync(candidate)) return candidate;
  }
  return null;
}

async function importPluginModule(modulePath) {
  try {
    return await import(modulePath);
  } catch {
    return await import(pathToFileURL(modulePath).href);
  }
}

async function loadMcpAdapterPlugin() {
  const pluginDir = process.env.AIDEV_PI_MCP_PLUGIN_DIR?.trim() || DEFAULT_PLUGIN_DIR;
  const serverManagerPath = resolvePluginModule(pluginDir, "server-manager");
  const toolRegistrarPath = resolvePluginModule(pluginDir, "tool-registrar");
  if (!serverManagerPath || !toolRegistrarPath) {
    throw new Error("pi-mcp-adapter modules not found");
  }
  const [serverManagerMod, toolRegistrarMod] = await Promise.all([
    importPluginModule(serverManagerPath),
    importPluginModule(toolRegistrarPath),
  ]);
  const { McpServerManager } = serverManagerMod;
  const { transformMcpContent } = toolRegistrarMod;
  if (typeof McpServerManager !== "function" || typeof transformMcpContent !== "function") {
    throw new Error("pi-mcp-adapter exports invalid");
  }
  return { McpServerManager, transformMcpContent };
}

function sanitizeErrorMessage(error, fallback) {
  const raw = error instanceof Error ? error.message : String(error || "");
  const cleaned = raw.replace(/https?:\/\/\S+/gi, "[redacted-url]").trim();
  if (!cleaned) return fallback;
  return cleaned.length > MAX_ERROR_LENGTH ? `${cleaned.slice(0, MAX_ERROR_LENGTH)}...` : cleaned;
}

function formatErrorText(content, fallback) {
  const text = content
    .filter(item => item && item.type === "text" && typeof item.text === "string")
    .map(item => item.text)
    .join("\n")
    .trim();
  if (!text) return fallback;
  return text.length > MAX_ERROR_LENGTH ? `${text.slice(0, MAX_ERROR_LENGTH)}...` : text;
}

// 与 Python 侧 PiAdapter._external_mcp_alias 保持完全一致的确定性去重命名，确保调用与 OTel 归因双端对齐。
export function buildDisambiguatedToolName(serverName, toolName) {
  const digest = createHash("sha256").update(`${serverName}\0${toolName}`).digest("hex").slice(0, 8);
  const candidate = `mcp_${digest}__${toolName}`;
  return candidate.length <= MAX_TOOL_NAME_LENGTH ? candidate : `mcp_${digest}`;
}

function allocateToolName(serverName, toolName, preferredCounts, registeredNames) {
  const preferred = `${serverName}__${toolName}`;
  if (
    preferred.length <= MAX_TOOL_NAME_LENGTH &&
    preferredCounts.get(preferred) === 1 &&
    !registeredNames.has(preferred)
  ) {
    registeredNames.add(preferred);
    return preferred;
  }
  const base = buildDisambiguatedToolName(serverName, toolName);
  let candidate = base;
  let suffix = 1;
  while (registeredNames.has(candidate)) {
    const tag = `_${suffix++}`;
    candidate = `${base.slice(0, MAX_TOOL_NAME_LENGTH - tag.length)}${tag}`;
  }
  registeredNames.add(candidate);
  return candidate;
}

function isMcpRpcError(error) {
  const name = typeof error.name === "string" ? error.name : "";
  const ctorName = typeof error.constructor?.name === "string" ? error.constructor.name : "";
  if (name === "McpError" || ctorName === "McpError" || name === "UrlElicitationRequiredError") {
    return true;
  }
  return typeof error.code === "number" && error.code <= -32000 && error.code >= -32768;
}

function isConnectionDetached(connection) {
  if (!connection || connection.__aidevClosed || connection.status !== "connected") {
    return true;
  }
  const client = connection.client;
  if (client && "transport" in client && !client.transport) {
    return true;
  }
  return false;
}

function isConnectionInvalidationError(error, signal, connection) {
  if (!error || signal?.aborted || error?.name === "AbortError") return false;
  // 结构化 JSON-RPC / McpError 绝不仅凭远端错误码或文案淘汰健康连接；
  // 即使是 -32000，也仅在本地 transport 已断开或 onclose 已触发时才确认断连并回收。
  if (isMcpRpcError(error)) {
    return error.code === MCP_CONNECTION_CLOSED_CODE && isConnectionDetached(connection);
  }
  const httpStatus = error.code ?? error.status ?? error.statusCode;
  if (INVALIDATING_HTTP_CODES.has(httpStatus)) {
    return true;
  }
  const causeCode = error.cause?.code;
  if (INVALIDATING_TRANSPORT_ERROR_CODES.has(error.code) || INVALIDATING_TRANSPORT_ERROR_CODES.has(causeCode)) {
    return true;
  }
  const name = typeof error.name === "string" ? error.name : "";
  const message = typeof error.message === "string" ? error.message : "";
  if (name === "TypeError" && message === "fetch failed") {
    return true;
  }
  // 仅匹配 MCP SDK 本地无连接（protocol.js:819 / sse.js:174）与 SSE POST HTTP 状态错（sse.js:205），不做宽泛关键词匹配。
  return message === "Not connected" || SSE_POST_INVALIDATING_RE.test(message);
}

async function closeConnectionObject(manager, serverName, connection) {
  if (typeof manager.getConnection === "function" && manager.getConnection(serverName) === connection) {
    await manager.close(serverName).catch(() => {});
    return;
  }
  if (connection?.client && typeof connection.client.close === "function") {
    await connection.client.close().catch(() => {});
  }
  if (connection?.transport && typeof connection.transport.close === "function") {
    await connection.transport.close().catch(() => {});
  }
}

function attachCloseEviction(manager, serverName, connection) {
  if (!connection?.client || connection.__aidevCloseBound) return;
  connection.__aidevCloseBound = true;
  const prevOnClose = connection.client.onclose;
  connection.client.onclose = () => {
    connection.__aidevClosed = true;
    prevOnClose?.();
    if (typeof manager.getConnection === "function" && manager.getConnection(serverName) === connection) {
      manager.close(serverName).catch(() => {});
    }
  };
}

export async function registerExternalMcp(pi, options = {}) {
  const rawServers = readManagedMcpConfig();
  if (!rawServers) return [];
  const servers = collectAllowedServers(rawServers);
  if (servers.length === 0) return [];

  let plugin;
  try {
    plugin = await loadMcpAdapterPlugin();
  } catch (error) {
    console.error(`AIDev Pi external MCP disabled: ${sanitizeErrorMessage(error, "plugin unavailable")}`);
    return [];
  }

  const { McpServerManager, transformMcpContent } = plugin;
  const configuredTimeout = process.env.AIDEV_PI_MCP_CONNECT_TIMEOUT_MS;
  const discoveryTimeoutMs = parsePositiveInt(configuredTimeout, DEFAULT_DISCOVERY_TIMEOUT_MS);
  const connectTimeoutMs = parsePositiveInt(configuredTimeout, DEFAULT_CONNECT_TIMEOUT_MS);
  const callTimeoutMs = parsePositiveInt(process.env.AIDEV_PI_MCP_CALL_TIMEOUT_MS, DEFAULT_CALL_TIMEOUT_MS);
  const manager = new McpServerManager();
  let shuttingDown = false;
  const inFlightConnects = new Set();

  async function connectWithTimeout(server, timeoutMs = connectTimeoutMs) {
    if (shuttingDown) {
      throw new Error("MCP extension is shutting down");
    }
    const definition = {
      url: server.url,
      auth: false,
      oauth: false,
      exposeResources: false,
    };
    let timedOut = false;
    let timer;
    const connectPromise = Promise.resolve().then(() => manager.connect(server.name, definition));
    const tracked = connectPromise.then(
      async connection => {
        if (timedOut || shuttingDown) {
          await closeConnectionObject(manager, server.name, connection);
          return null;
        }
        return connection;
      },
      () => null,
    );
    inFlightConnects.add(tracked);
    tracked.finally(() => {
      inFlightConnects.delete(tracked);
    });

    try {
      const connection = await Promise.race([
        connectPromise,
        new Promise((_, reject) => {
          timer = setTimeout(() => {
            timedOut = true;
            reject(new Error("connect timeout"));
          }, timeoutMs);
          timer.unref?.();
        }),
      ]);
      if (shuttingDown) {
        await closeConnectionObject(manager, server.name, connection);
        throw new Error("MCP extension is shutting down");
      }
      if (connection?.status === "connected") {
        attachCloseEviction(manager, server.name, connection);
      }
      return connection;
    } catch (error) {
      await manager.close(server.name).catch(() => {});
      throw error;
    } finally {
      if (timer) clearTimeout(timer);
    }
  }

  pi.on("session_shutdown", async () => {
    shuttingDown = true;
    await manager.closeAll().catch(() => {});
    if (inFlightConnects.size > 0) {
      let graceTimer;
      await Promise.race([
        Promise.allSettled([...inFlightConnects]),
        new Promise(resolve => {
          graceTimer = setTimeout(resolve, SHUTDOWN_GRACE_MS);
          graceTimer.unref?.();
        }),
      ]);
      if (graceTimer) clearTimeout(graceTimer);
      await manager.closeAll().catch(() => {});
    }
  });

  const settled = await Promise.allSettled(servers.map(server => connectWithTimeout(server, discoveryTimeoutMs)));
  const registeredNames =
    options.reservedNames instanceof Set ? options.reservedNames : new Set(RESERVED_TOOL_NAMES);
  for (const builtinName of RESERVED_TOOL_NAMES) {
    registeredNames.add(builtinName);
  }

  // 先聚合全部已连服务的候选工具，检测跨服务首选名冲突（如 a__b/c 与 a/b__c），避免静默丢弃或误归因。
  const candidates = [];
  const preferredCounts = new Map();

  for (let idx = 0; idx < servers.length; idx++) {
    const server = servers[idx];
    const outcome = settled[idx];
    if (outcome.status === "rejected") {
      console.error(
        `AIDev Pi external MCP "${server.name}" unavailable: ${sanitizeErrorMessage(outcome.reason, "connect failed")}`,
      );
      continue;
    }
    const connection = outcome.value;
    if (!connection || connection.status !== "connected") {
      await closeConnectionObject(manager, server.name, connection);
      console.error(`AIDev Pi external MCP "${server.name}" not connected`);
      continue;
    }

    const seenInServer = new Set();
    const tools = Array.isArray(connection.tools) ? connection.tools : [];
    for (const tool of tools) {
      if (!tool || typeof tool.name !== "string" || !tool.name.trim()) continue;
      if (seenInServer.has(tool.name)) continue;
      if (server.selectedTools && !server.selectedTools.has(tool.name)) continue;
      seenInServer.add(tool.name);
      const preferred = `${server.name}__${tool.name}`;
      preferredCounts.set(preferred, (preferredCounts.get(preferred) ?? 0) + 1);
      candidates.push({ server, tool });
    }
  }

  const registeredTools = [];
  for (const { server, tool } of candidates) {
    const exposedName = allocateToolName(server.name, tool.name, preferredCounts, registeredNames);
    registeredTools.push({ exposedName, server: server.name, tool: tool.name });
    const parameters =
      tool.inputSchema && typeof tool.inputSchema === "object" && !Array.isArray(tool.inputSchema)
        ? tool.inputSchema
        : { type: "object", properties: {} };

    pi.registerTool({
      name: exposedName,
      label: `${server.name}: ${tool.name}`,
      description: typeof tool.description === "string" ? tool.description : "",
      parameters,
      async execute(_id, args, signal) {
        signal?.throwIfAborted();
        let activeConn = manager.getConnection(server.name);
        if (!activeConn || isConnectionDetached(activeConn)) {
          if (activeConn) {
            await closeConnectionObject(manager, server.name, activeConn);
          }
          activeConn = await connectWithTimeout(server);
        }
        if (!activeConn || isConnectionDetached(activeConn)) {
          await closeConnectionObject(manager, server.name, activeConn);
          throw new Error(`External MCP server "${server.name}" is unavailable`);
        }
        const callArgs = args && typeof args === "object" && !Array.isArray(args) ? args : {};
        manager.touch(server.name);
        manager.incrementInFlight(server.name);
        let result;
        try {
          result = await activeConn.client.callTool(
            { name: tool.name, arguments: callArgs },
            undefined,
            { signal, timeout: callTimeoutMs },
          );
        } catch (error) {
          // 仅针对传输/协议层调用异常淘汰失效连接（如 Streamable HTTP 404/断连），业务 isError 不进入此分支，且不自动重放。
          if (isConnectionInvalidationError(error, signal, activeConn)) {
            await closeConnectionObject(manager, server.name, activeConn);
          }
          throw error;
        } finally {
          manager.decrementInFlight(server.name);
          manager.touch(server.name);
        }
        const transformed = transformMcpContent(Array.isArray(result?.content) ? result.content : []);
        if (result?.isError) {
          throw new Error(formatErrorText(transformed, "External MCP tool failed"));
        }
        return {
          content: transformed.length > 0 ? transformed : [{ type: "text", text: "" }],
          details: { server: server.name, tool: tool.name },
        };
      },
    });
  }
  return registeredTools;
}

export default async function register(pi) {
  await registerExternalMcp(pi);
}
