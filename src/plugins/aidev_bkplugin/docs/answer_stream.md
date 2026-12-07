# 异步 Chat 插件执行回答预览

启用插件环境变量 `BKAPP_ENABLE_PLUGIN_ANSWER_STREAM=1`，并在 Web 和 Worker 中安装包含执行读取接口的 BPF、新版 aidev-bkplugin 及 aidev-agent。只有声明该能力且调用方随 invoke 提供节点执行标识的异步 Chat 会发布预览。普通轮询继续使用会话状态和正式输出。

- 实时读取 `GET /bk_plugin/openapi/answer_stream/<trace_id>/`，接收 `ready`、`agui`、`end` SSE 事件。
- 结束后读取 `GET /bk_plugin/openapi/answer_history/<trace_id>/`，从本轮会话记录返回思考消息。正文仍由正式输出提供。

两条路由都要求调用应用与原 invoke 一致，且查询参数 `node_execution_id` 与执行记录一致。实时回放有独立的队列键和读取游标。观看连接不参与执行、消息确认或清理。启用前验证 APIGW 和入口的 SSE 透传及并发容量。
