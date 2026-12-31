# 异步 Chat 插件执行回答预览

在 Web 和 Worker 中安装包含本功能的 bk-plugin-framework、aidev-bkplugin 及 aidev-agent。模板可以继续使用旧版本依赖运行普通插件。发布支持预览的模板时，需同时更新 requirements.txt、pyproject.toml 和 uv.lock。

Web 和 Worker 使用同一个插件数据库。预览无需配置 `MESSAGE_REDIS_URL`。模板的 `MESSAGE_HANDLER_TYPE=rabbitmq` 可继续供原有 Chat 使用。插件检测到所需依赖后自动声明预览能力。标准运维通过 `BKAPP_ENABLE_NODE_EXECUTION_PREVIEW` 控制是否启用预览。只有声明该能力且调用方随 invoke 提供节点执行标识的异步 Chat 会发布预览。

独立异步 Chat 在入队前按 BPF 的 `trace_id` 创建执行记录，是否预览不影响状态隔离。Worker 原子领取后复用会话生产者锁，同一会话已在生成时，新执行直接失败。排队和运行期间只查插件数据库，超时沿用 `BKAI_CHAT_QUEUE_TIMEOUT` 和 `BKAI_CHAT_WAIT_TIMEOUT`（默认 300 秒和 1800 秒）。超时后的迟到回写不能覆盖终态。执行记录由 Worker 分批清理，保留 30 天。Flow、resume 和升级前已投递的任务沿用会话轮询。

Worker 通过进程内有界队列提交预览，后台线程按 `trace_id` 和递增序号批量写入，并在同批内合并相邻同 `messageId` 的正文/思考增量，减少数据库写放大。队列满或写入失败时停止该次预览，正式执行继续。业务结束后，已打开的连接会短暂等待仍在队列中的最后一批事件。事件从首批写入起保留 1 小时，Worker 启动预览写入线程后分批清理过期事件，包括异常结束时留下的事件。

插件版本使用 `Meta.output_stream` 声明实时输出能力，并实现 `Plugin.stream_output()`。框架校验调用应用后，把流式请求交给该次执行对应的插件版本。标准运维页面仍通过标准运维自己的 `output_stream` 入口读取预览。

- 实时读取 `GET /bk_plugin/stream/{trace_id}`，接收 `ready`、`agui`（带 SSE `id:` 序号）、`end` 事件；支持通过 `after_sequence` 查询参数或 `Last-Event-ID` 请求头断点续传。部署后同步独立的 APIGW `stream` 资源，并确认标准运维调用应用有资源权限。
- 执行结束后读取 `GET /bk_plugin/openapi/agent/execution/{trace_id}/reasoning/`，透传多租户上下文并从本轮会话记录返回思考消息。正文仍由正式输出提供。

两条路由都要求调用应用与原 invoke 一致，且查询参数 `node_execution_id` 与执行记录一致。SSE 连接默认从第一条事件开始回放，携带有效游标时从游标之后续传（`ready.resumed=true`），游标过期或不存在时自动回退全量回放。空闲连接每秒最多查询一次预览事件，每两秒最多查询一次执行状态，轮询期间维护数据库连接健康并对瞬时 DB 异常做有限重试。每个 Web 进程最多处理 8 条预览长连接，超出时返回 `end(busy)`，调用方可限次重连。启用前验证 APIGW 和入口的 SSE 透传及并发容量。

预览在入队前仅保留 AG-UI 展示所需的事件类型、消息标识、角色和文本增量，读取旧记录时也会裁剪原始模型事件。游标、增量页和执行状态的读取各自最多重试三次，持续失败时结束预览，正式执行不依赖预览连接。

插件在启动时绑定调用租户。优先使用网关身份中的租户，只有已验证调用应用且身份未提供租户时才使用网关转发的租户头。两种来源分别校验。实时输出和历史思考要求租户与原执行一致，缺少租户绑定的旧记录不能通过带租户的请求读取。单租户无租户信息时按原调用应用和节点执行标识校验。

插件沿用原有会话轮次。执行结束后读取正文、异常详情和历史思考时，仅选取 `property.turn_id` 与本轮一致、`property.extra.plugin_execution_id` 与本次插件执行的 `trace_id` 一致的消息。投递和 Worker 异常由执行记录返回，轮询异常不会改写共享会话。

历史思考首次请求仍需读取会话。每个 Web 进程最多缓存 64 份筛选结果，按租户、执行、会话、轮次和用户隔离，30 秒过期。空结果和超过 65536 个字符的结果不缓存。

升级时先用新版 SDK 执行 `manage.py migrate --no-input`，确认 `0003_output_stream_event` 和 `0004_plugin_chat_execution` 已应用。先更新全部 Worker，再切换 Web，避免旧 Worker 消费新任务却无法更新执行状态。两侧使用同一批 SDK，最后核对插件详情是否声明 output_stream。
