# 异步 Chat 插件执行回答预览

在 Web 和 Worker 中安装包含本功能的 bk-plugin-framework、aidev-bkplugin 及 aidev-agent，再配置 `BKAPP_ENABLE_PLUGIN_EXECUTION_PREVIEW=1`。未设置新开关时沿用 `BKAPP_ENABLE_PLUGIN_ANSWER_STREAM`，滚动升级期间可继续使用旧开关。模板可以继续使用旧版本依赖运行普通插件。发布支持预览的模板时，需同时更新 requirements.txt、pyproject.toml 和 uv.lock。

Web 和 Worker 要配置同一个 `MESSAGE_REDIS_URL`，预览使用 Redis Streams 增量读取。模板的 `MESSAGE_HANDLER_TYPE=rabbitmq` 可继续供原有 Chat 使用。只有声明该能力且调用方随 invoke 提供节点执行标识的异步 Chat 会发布预览。普通轮询继续使用会话状态和正式输出。

Worker 通过进程内有界队列提交预览，后台线程写 Redis。队列满或写入失败时停止该次预览，正式执行继续。业务结束后，已打开的连接会短暂等待仍在队列中的最后一批事件。

插件版本使用 `Meta.output_stream` 声明实时输出能力，并实现 `Plugin.stream_output()`。框架校验调用应用后，把流式请求交给该次执行对应的插件版本。标准运维页面仍通过标准运维自己的 `output_stream` 入口读取预览。

- 实时读取 `GET /bk_plugin/stream/{trace_id}`，接收 `ready`、`agui`、`end` SSE 事件。部署后同步独立的 APIGW `stream` 资源，并确认标准运维调用应用有资源权限。
- 执行结束后读取 `GET /bk_plugin/openapi/agent/execution/{trace_id}/reasoning/`，从本轮会话记录返回思考消息。正文仍由正式输出提供。

两条路由都要求调用应用与原 invoke 一致，且查询参数 `node_execution_id` 与执行记录一致。实时回放有独立的队列键和读取游标。每个 Web 进程最多处理 8 条预览长连接，超出时返回 `end(busy)`，调用方可限次重连。启用前验证 APIGW 和入口的 SSE 透传及并发容量。
