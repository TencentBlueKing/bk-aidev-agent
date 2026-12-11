# 异步 Chat 插件执行回答预览

在 Web 和 Worker 中安装包含本功能的 bk-plugin-framework、aidev-bkplugin 及 aidev-agent。模板可以继续使用旧版本依赖运行普通插件。发布支持预览的模板时，需同时更新 requirements.txt、pyproject.toml 和 uv.lock。

Web 和 Worker 使用同一个插件数据库，部署前通过 `manage.py migrate --no-input` 建立预览事件表。预览无需配置 `MESSAGE_REDIS_URL`。模板的 `MESSAGE_HANDLER_TYPE=rabbitmq` 可继续供原有 Chat 使用。插件检测到所需依赖后自动声明预览能力。标准运维通过 `BKAPP_ENABLE_NODE_EXECUTION_PREVIEW` 控制是否启用预览。只有声明该能力且调用方随 invoke 提供节点执行标识的异步 Chat 会发布预览。普通轮询继续使用会话状态和正式输出。

Worker 通过进程内有界队列提交预览，后台线程按 `trace_id` 和递增序号批量写入，并在同批内合并相邻同 `messageId` 的正文/思考增量，减少数据库写放大。队列满或写入失败时停止该次预览，正式执行继续。业务结束后，已打开的连接会短暂等待仍在队列中的最后一批事件。事件从首批写入起保留 1 小时，Worker 启动预览写入线程后分批清理过期事件，包括异常结束时留下的事件。

插件版本使用 `Meta.output_stream` 声明实时输出能力，并实现 `Plugin.stream_output()`。框架校验调用应用后，把流式请求交给该次执行对应的插件版本。标准运维页面仍通过标准运维自己的 `output_stream` 入口读取预览。

- 实时读取 `GET /bk_plugin/stream/{trace_id}`，接收 `ready`、`agui`（带 SSE `id:` 序号）、`end` 事件；支持通过 `after_sequence` 查询参数或 `Last-Event-ID` 请求头断点续传。部署后同步独立的 APIGW `stream` 资源，并确认标准运维调用应用有资源权限。
- 执行结束后读取 `GET /bk_plugin/openapi/agent/execution/{trace_id}/reasoning/`，透传多租户上下文并从本轮会话记录返回思考消息。正文仍由正式输出提供。

两条路由都要求调用应用与原 invoke 一致，且查询参数 `node_execution_id` 与执行记录一致。SSE 连接默认从第一条事件开始回放，携带有效游标时从游标之后续传（`ready.resumed=true`），游标过期或不存在时自动回退全量回放。空闲连接每秒最多查询一次预览事件，每两秒最多查询一次执行状态，轮询期间维护数据库连接健康并对瞬时 DB 异常做有限重试。每个 Web 进程最多处理 8 条预览长连接，超出时返回 `end(busy)`，调用方可限次重连。启用前验证 APIGW 和入口的 SSE 透传及并发容量。
