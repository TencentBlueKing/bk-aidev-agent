# aidev-agent-adapter

独立安装的协作智能体适配插件。首版直接读取 AIDev 平台指定智能体版本的配置，将 Prompt、MCP 和 Skill 写入 OpenClaw / Hermes 专用配置目录，并通过官方 ACP 客户端输出可续传的 AG-UI 事件。

本模块不依赖 Django，也不启动 Agent Channel Service。Runner 模式通过单条 Runner WSS 接入 Channel（支持 `session_multiplex` 单连接管控与多会话多路复用，同时向后兼容旧版独立 Session WSS）。独立调用方也可直接组合 `PlatformClient`、`ConfigSynchronizer`、`Adapter.submit()` 和 `Adapter.events()`。

## 安装与本地验证

在本插件目录执行：

```sh
make init
make test
make lint
make build
```

要求 Python 3.11+。运行环境另外安装 `openclaw` 或 `hermes`；依赖锁文件锁定 ACP / AG-UI 客户端版本。构建后的 wheel 可独立安装。

## 启动配置

配置文件由部署端写入实例私有目录，不提交实际配置或凭据。最小结构如下：

```json
{
  "endpoint": "https://aidev.example.com",
  "agent_code": "example-agent",
  "agent_app_code": "example-agent-app",
  "tenant_id": "example-tenant",
  "version": "1.0.0",
  "engine": "openclaw",
  "root": "/var/lib/aidev-adapter/example-instance",
  "include_prompt": true,
  "mcp_names": ["docs"],
  "skill_ids": [1],
  "skill_versions": {"1": "2.0"},
  "download_origins": ["https://artifacts.example.com"],
  "mcp_auth_origins": ["https://mcp.example.com"],
  "poll_seconds": 60,
  "prompt_timeout": 300
}
```

- 部署端注入 `AIDEV_ACCESS_TOKEN`；平台要求应用认证时额外注入 `AIDEV_APP_SECRET`。不使用命令行参数传递凭据。
- `endpoint` 是 AIDev OpenAPI 前缀之前的部署地址（可含网关路由前缀），客户端追加 `/openapi/aidev/resource/v1/`。
- `agent_app_code` 用于当前平台配置接口路径及 `bk_app_code`；`agent_code` 是实例注册关联标识，二者不隐式互换。
- `version` 必填，指定 Agent 配置版本，不自动追随最新 Agent 发布版本。`watch` 轮询同一指定版本；切换发布版本由部署端更新配置并创建新运行实例。
- `skill_versions` 可按 Skill ID 显式锁定版本；未设置时使用平台当次返回的 Skill 展示版本（可能是最新版本），不能据此宣称冻结了 Agent 历史绑定版本。详情响应与锁定版本不符则失败，不回退到最新版本。
- 省略 `mcp_names` / `skill_ids` 同步该智能体绑定的全部资源；空数组表示不启用该类资源。指定未绑定资源时失败。
- `engine` 支持 `openclaw`、`hermes`；`command` 可覆盖默认的 `openclaw acp` / `hermes acp` 参数列表，不经过 shell。
- `native_config` 提供部署端的引擎基础配置（例如模型设置），同步器覆盖所管理的 workspace / MCP 字段。`engine_env` 仅供显式的引擎启动环境；平台鉴权变量不会自动传入子进程。
- 不同平台地址、租户、智能体和引擎必须使用不同的 `root`。身份摘要覆盖平台地址、租户、智能体与引擎（不包含用户 `access_token`）；旧格式目录会拒绝复用，需新建实例目录，不能直接删除旧日志绕过检查。配置重载或回滚时支持原地轮换 `access_token` 并保留既有会话历史。目录必须为当前用户所有，不能经过符号链接。

## 使用

```sh
# 先从平台拉取配置；输出 revision、快照目录及引擎环境变量，不输出配置内容
uv run aidev-agent-adapter --config /path/to/private/config.json sync

# 定期更新配置；失败保留上次完整快照
uv run aidev-agent-adapter --config /path/to/private/config.json watch

# 从标准输入读取一次 Chat，输出逐行 JSON 事件信封
printf '你好' | uv run aidev-agent-adapter --config /path/to/private/config.json chat --thread-id thread-1 --run-id run-1

# 离线补发指定序号之后的事件；不请求平台、不启动引擎
uv run aidev-agent-adapter --config /path/to/private/config.json replay --run-id run-1 --after 3
```

`chat` 是单次验证入口，退出时关闭 ACP 子进程。常驻 Worker 应保留同一个 `Adapter` 对象处理多轮请求，并在退出时调用 `close()`。运行中的 Worker 用 `events(run_id, after)` 续传；CLI `replay` 使用独占日志锁，不能同时读取仍在运行的实例。

## 平台配置与落盘契约

| 来源 / 资源 | 处理方式 |
| --- | --- |
| `GET agent/{agent_app_code}/?version=...` | 校验返回身份和 `allowed_access=true`，使用当前平台的 Prompt / MCP / Skill 绑定结构 |
| `prompt_setting.content` | 接受 system / developer 角色的文本列表，按顺序合并；不把 user / assistant 历史消息静默提升为系统指令 |
| `mcp_server_config.mcpServers` | 保留选定服务器和 `selected_tools`；精确工具名映射为引擎白名单，拒绝会扩大范围的通配符 |
| `GET agents/skill/{id}/?version=...&agent_version=...` | 对比返回 Skill id / version。当前平台可能返回最新版本而非历史绑定版本；提供 `skill_versions` 才能明确要求固定版本，响应不一致均停止同步 |
| Skill ZIP 下载 | 仅访问 HTTPS 允许域，不携带平台认证，不跟随重定向；校验 MD5、下载及解压大小、路径和文件类型 |
| OpenClaw | `workspace/SOUL.md`、`workspace/skills/<code>/`、`openclaw.json` 的 `mcp.servers` 和默认 workspace |
| Hermes | `SOUL.md`、`skills/<code>/`、`config.yaml` 的 `mcp_servers`；以 `HERMES_HOME` 选择专用目录 |

每次同步先完整下载、校验、构建版本目录，再原子切换 `current`。新版本不会携带已经移除的 Skill / MCP；旧版本保留供正在运行的实例使用。已生成的受管文件被修改、增加、删除、替换为链接或改变权限时拒绝复用；引擎自行写入的 MEMORY 等非受管数据可保留。Skill 脚本仅保留所有者执行权限。快照及事件数据是私有文件，包含资源配置或对话内容，不能提交到 Git；部署端负责加密存储、磁盘配额和按实例生命周期清理。

MCP 首版只支持 HTTPS SSE / Streamable HTTP，不执行平台下发的本地命令。蓝鲸认证仅向 `mcp_auth_origins` 或平台同源地址注入用户 access token；不复制应用密钥。工具白名单是引擎配置约束，服务端仍须独立校验用户授权。

Skill 首版同步包文件，不安装包内依赖、不执行安装脚本，也不配置平台 Skill 的独立执行沙箱。依赖和运行环境由镜像提供；需要额外环境变量的 Skill 须经部署配置明确注入。

## 配置生效与引擎前提

OpenClaw 调试镜像通过 `pip install aidev-agent-adapter==0.2.50` 安装，并声明 `LABEL io.blueking.aidev.preview-protocol="2"` 与 `LABEL io.blueking.aidev.config-source="agent-info"`。Adapter 直接调用平台 `agent.info`（调试显式传 `version=draft`，正式会话传发布版本）获取 Prompt、模型、MCP 与 Skill 绑定，并按精确版本从只读 `/app/.storage/agent/skills/<skill_code>/<version>/` 读取 Skill 文件渲染到 `/app/agent/`。蓝鲸网关 MCP 的鉴权头在运行时从 `${AIDEV_ACCESS_TOKEN}` 取值。`0.2.32` 起，Runner 与 Channel 在注册握手阶段协商 `session_multiplex` 能力，默认在单条 Runner WSS 上按 `session_id` 多路复用管控帧与并发会话流（并向后兼容旧版 `session.open` 1+N 建连）。Channel 暂停接收新轮次，等已接收的工具调用回传终态后，通过 Runner WSS 发送 `config.reload`，Adapter 拉取新配置，确认引擎就绪后携带新凭据和重载回执重新注册。Channel 核对回执与最新保存的代次后恢复接流。

### 配置热更新

从 0.2.50 起，使用平台模型代理、本地固定目录和 Gateway 直连的 OpenClaw 常驻 Runner 优先复用同一个 Gateway。Adapter 在排空后更新文件和代理，再按下表确认生效。

| 资源 | 更新与确认方式 |
| --- | --- |
| Prompt | 替换或移除工作区的 `SOUL.md`，OpenClaw 在下一轮组装系统上下文时读取。 |
| 默认模型 | 更新模型代理路由、Provider 和默认模型。小鲸每轮指定的模型仍优先于默认模型。 |
| MCP | 重新生成本代的工具过滤规则与回环代理地址。只将代理改写完成的配置原子发布给 Gateway，避免引擎读取中间地址。 |
| Skill | 比对技能编码、版本和文件摘要。变更后调用 `skills.status` 并传 `refresh=true`，核对返回的工作区。关闭目录监听，避免双 UID 替换目录时因权限变化导致引擎退出。 |

Gateway 监听 Adapter 私有运行目录中的只读配置副本。原生配置有变化时，`config.get` 返回的 `configRevisionHash` 和 `appliedConfigHash` 必须一致且区别于上一代。确认成功后，`adapter.prepare` 的 `aidev.config.mode` 为 `hot_reload`。进程已退出、环境变化、RPC 不支持或在热重载预算内未能确认时，先停止旧进程，再走常规启动。新配置启动失败则恢复 Adapter 保存的上一份快照，沿用最新凭据。双 UID 下 OpenClaw 自行备份只读配置时可能提示 `last-known-good promotion failed`，回滚使用 Adapter 的独立快照。

OpenClaw 热重载默认共用 **60 秒**，从连接 Gateway 到断开连接，包含首次 `config.get`、等待配置生效和按需刷新 Skill。可在 Adapter 进程环境设置 `AIDEV_OPENCLAW_RELOAD_TIMEOUT_SECONDS=5` 恢复原预算。单位为秒，支持正的有限小数，未设置、非法、非正或非有限值均回退到 60 秒。各 RPC 与外层启动超时仍独立生效，增加热重载预算不会延长它们。若超时后需要重启，重载等待会占用外层剩余时间。

排查时先查看 `OpenClaw reload` 日志中的阶段、耗时及结果。配置未变或 Skill 未变时，相应步骤会标为跳过。轮询等待只记录阶段总耗时。跳过进程复用时检查进程状态、回滚标志和环境变化。

Hermes、OpenCode 和 Pi 从 `agent.info` 解析 Prompt、模型和 MCP，在 Adapter 私有目录 `<root>/runtime` 生成原生配置。Skill 按绑定版本从 `/app/.storage/agent/skills/<code>/<version>/` 复制，卷内不可见时仍按原逻辑下载同版本。Hermes 观测插件随 Adapter 提供。三者不使用 `/app/agent` 作为挂载点，也不依赖旧的 `current` 软链接。

排空后，Adapter 将受管文件复制到 `hermes-runtime`、`opencode-runtime` 或 `pi-runtime`，改写本地 MCP 代理地址。Hermes 和 Pi 的正式会话沿用用户卷上的运行目录。OpenCode 的配置留在容器内，正式会话数据保存在用户卷。配置加载失败时，Adapter 从本地检查点恢复上一版并重新生成运行副本，不再拉取草稿。Hermes 和 OpenCode 重建 ACP 连接，启用托管 Gateway 的 Hermes 会一同重启该子进程。Pi 重建 RPC 进程。三者均在新连接就绪后重新注册。

OpenClaw 使用本地固定目录 `/app/agent`，Adapter 在配置锁内根据 `agent.info` 直接更新目录中的受管文件。返回的 `code` 和 `app_code` 须与启动配置一致。`prompt` 优先取平台渲染后的 `collection_content`（只接受 system / developer 消息），缺失时取 inline 的 `content`，写入 `SOUL.md`；`model.llm_code` 设置默认模型；`mcps` 只渲染 `status=ready` 且有地址的条目，未全选时把 `selected_tools[].tool_name` 转为工具白名单；`skills` 按绑定版本从 agent 卷复制到 `skills/`。工具工作区为 `/app/workspace`。调试沙箱把引擎状态和每个会话的产物放在容器本地；释放后，平台仍保留已写入的对话记录。独立 CLI 的 `sync` / `watch` 负责生成快照，其调用方负责切换引擎。

OpenClaw 的 `openclaw acp` 是连接现有 Gateway 的桥接进程，并不启动 Gateway。部署方必须使用 `sync` 输出的 `OPENCLAW_CONFIG_PATH` 启动对应的专用 Gateway，并为 ACP bridge 配置相同的连接地址 / 鉴权。向 bridge 传递配置文件不能证明远端 Gateway 已使用该文件。Hermes Runner 支持上游 ACP 与受管 Gateway 子进程（`AIDEV_HERMES_MANAGED_GATEWAY=1`），配置按不可变快照同步到运行目录，并在正式持久卷模式下将 `HERMES_HOME` 落盘至 `/app/.storage/user/hermes-runtime` 且按清单替换受管 Skill。开启平台模型与 MCP 鉴权时，由 Adapter 的本地回环代理（Model Proxy / MCP Header Proxy）持有平台凭据，只接受活跃 ACP 会话的模型请求并把 W3C Trace 传给模型网关，同时将 MCP 鉴权头与引擎配置隔离。

参考：[OpenClaw ACP](https://docs.openclaw.ai/cli/acp)、[OpenClaw MCP](https://docs.openclaw.ai/tools/mcp)、[Hermes MCP](https://hermes-agent.nousresearch.com/docs/user-guide/features/mcp)、[ACP Python SDK](https://agentclientprotocol.github.io/python-sdk/quickstart/)。原生配置格式按这些公开契约实现，真实部署应固定引擎版本并联调验收。

## 链路追踪

Adapter 在进入每个阶段时创建该阶段的 Span，后续调用继承它：启动链路为 `adapter.prepare → adapter.config.sync → agent.info`，`agent.info` 把自身的 traceparent 注入平台请求；`runner.connect` 的 traceparent 随注册帧交给 Channel。配置了 `OTEL_EXPORTER_OTLP_ENDPOINT` 时直接导出；Runner 模式没有 OTLP 出口时，Adapter 在内存中缓存白名单内的阶段 Span，启动阶段随进度回调、注册后随 Runner 心跳交给 Channel，由 Channel 按原始 trace_id / span_id / parent_span_id 导出。转交只保留 `aidev.*` 与 HTTP 方法、状态码属性；Channel 未声明 `span_relay` 时不发送 `runner.spans` 帧。

OpenClaw 原生模型和工具 Span、Hermes 模型和工具事件均沿用 Channel 传入当前会话的 W3C Trace。没有显式设置进程级 OTLP 时，Adapter 仅在进程内解码已授权 Agent Info 的 `otel_info`（Base64 JSON，不是加密），沿用原生 SDK 的 `x-bk-token` 鉴权与默认 gRPC 协议。`BKAI_AGENT_OTEL_EXPORTER_TYPE=http` 可选择 HTTP/protobuf。凭据不进入引擎配置、子进程环境、快照或日志。模型/工具 Span 只保留白名单内的元数据；直报不可达时走 Channel 转交，沿用原始 ID，不阻塞业务请求。

## ACP → AG-UI 与重连

输出是适配器内部的事件信封，`event` 字段才是标准 AG-UI 事件；下游应解包后按 AG-UI 对外输出。这不是 Channel WSS 或 AG-UI HTTP/SSE 的完整实现。

```json
{
  "threadId": "thread-1",
  "runId": "run-1",
  "sequence": 1,
  "eventId": "run-1:1",
  "event": {"type": "RUN_STARTED", "threadId": "thread-1", "runId": "run-1"}
}
```

- 每个实例最多接受 `max_pending_runs` 个未完成请求（默认 32），过载拒绝新请求，已接收 run 的重连续传仍可进行。
- 同一 thread 的请求串行，不同 thread 可以并发执行。调试沙箱在原地重载后通过 Journal 中的 ACP session ID 恢复旧会话。
- 文本生成 START / CONTENT / END，在工具调用和 messageId 切换处结束文本段；工具后的无 messageId 文本开启新消息。工具 rawInput 按完整快照更新，在终态输出一次 ARGS，再输出 END / RESULT。计划、思考和非文本消息以 CUSTOM 保留。
- 正常 prompt 响应产生一次 RUN_FINISHED，保留 stopReason（包括 cancelled）；断连、超时、主动中止等产生 RUN_ERROR，执行结果标记未知，不把工具执行结果假定为失败或成功。
- 相同 run_id + thread_id + 输入 + 配置版本只执行一次；冲突复用拒绝。事件先持久化再交给消费者，按 sequence 补发，拒绝超出已持久化范围或非整数的游标。下游按 eventId 去重，不按文本内容去重。
- 下游消费者断开不取消 Chat；ACP 断开后隔离连接，不自动重放输入。进程重启后在同一事务中补齐未结束的文本 / 工具事件，再把未完成请求标记未知，可重放旧事件，但不自动恢复 ACP 会话上下文；继续已发送过 prompt 的旧 thread 会显式报错，需新建 thread；只在排队中被取消、未发送过 prompt 的 thread 可以继续。
- ACP 没有统一的源事件 replay id。此处保证的是适配器日志续传及同一日志内的请求去重，**不承诺外部工具副作用 exactly-once**。同一 ACP session 内的通知关联遵循协议的 prompt 生命周期，无法识别引擎违反协议而发出的跨轮迟到通知。
- 权限请求默认拒绝；不声明客户端文件 / 终端能力。后续 Channel 用户确认流程需要独立接入。

## 验证范围

测试用模拟 AIDev HTTP 接口和真实 stdio JSON-RPC 测试进程，覆盖配置同步、资源移除、失败回退、鉴权隔离、工具过滤、归档攻击、事件转换、断线续传、请求去重、取消和重启恢复。

未使用真实平台凭据，未运行 OpenClaw / Hermes 模型调用，也未验证 PaaS 实例与 Channel WSS 链路。部署验收须补充：真实网关路由与用户授权、固定引擎版本的配置加载、带依赖的 Skill、MCP 工具权限及外部副作用。

## OpenClaw 用户沙箱 demo

在插件目录使用 `examples/openclaw/Dockerfile` 构建镜像。镜像内同时安装社区稳定版 OpenClaw 2026.11.6 和 Agent Adapter。按租户、智能体和用户分配沙箱与私有存储。平台负责创建实例，宿主只提交请求。

将 `examples/openclaw/config.example.json` 中的平台地址、智能体、发布版本和模型入口替换为个人环境配置，挂载到沙箱内的 `/run/aidev/config.json`。凭据由部署端注入。设置 `openclaw_model_provider` 后，Adapter 从发布版本的 `prompt_setting.llm_code` 选择模型。沿用原生 MCP 配置路径。

一次 demo 从标准输入读取 Chat。沙箱入口先同步配置，再启动仅监听回环地址的 Gateway 和 ACP bridge。Adapter 将 ACP 更新转换为逐行 AG-UI JSON，并在结束时关闭进程。标准输出只包含事件；可续传的外层信封由 Adapter Journal 保存。此入口用于验证单轮请求；生产 Runner 模式下由通道接入端提供单条 Runner WSS 多路复用入口（并向后兼容旧版 Session WSS）。

## 沙箱内升级

从 0.2.48 开始，统一入口 `aidev-agent-adapter serve --runner` 支持冷启和会话间升级。先部署支持新协议的 Channel 和 Resource，再在 system 租户 settings 或环境变量中指定 `BKAI_AGENT_ADAPTER_VERSION`。已有镜像包含 Python 虚拟环境、pip、启动进度上报模块和单一 HTTPS 私有源时，Channel 可在冷启动时加载目标 wheel。0.2.47 等不支持升级指令的存量进程需先排空并重新冷启。优先使用镜像的 `AIDEV_ADAPTER_INDEX_URL`，兼容已有的 `PIP_EXTRA_INDEX_URL`。目标版本未配置时沿用现有版本。

后续仅修改 Adapter Python 代码时，发布精确版本的 wheel 后修改目标版本即可。安装使用临时私有目录，仅下载指定的 Adapter wheel，不解析额外依赖。独立进程核验版本和入口导入成功后，旧引擎与代理关闭，Runner 在同一沙箱内重新启动并注册。沙箱释放后安装目录随之清除。首次冷启需要能访问软件源。

回退时指定之前支持升级的具体版本，清空配置只停止强制对齐。引擎、底层依赖、镜像内预热缓存或 OpenClaw trace bridge 发生变化时仍需构建镜像。切换后若新进程无法启动，Channel 会阻止本轮入队，需要回退目标版本并替换故障沙箱。
