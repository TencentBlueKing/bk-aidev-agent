# chat-x Generative UI 后端输出协议

后端通过一条 `role: "assistant"` 的文本消息交付界面。`content` 是 Markdown 字符串，围栏外写业务结论，顶层 `generative_ui` 围栏内写一份完整的 json-render Vue 界面描述（spec），格式为 JSON。chat-x 识别围栏，按当前助手的组件目录校验 spec，再渲染对应的 Vue 组件。使用已有 Agent 文本流时，把这段 Markdown 作为普通回复输出即可。

## 最小可渲染消息

下面是 `content` 解码后的完整原文。使用 chat-x 基础目录即可看到“发布进度为 72%。”和一个进度条。

````markdown
发布进度为 72%。

```generative_ui
{"root":"progress","elements":{"progress":{"type":"bk.Progress","props":{"percent":72},"children":[]}}}
```
````

围栏标记单独占一行，名称为小写 `generative_ui`。每个块放在 Markdown 顶层，块内直接放 JSON 对象。一条回复可以包含多个块，每块独立校验、独立维护状态。列表、引用和外层代码示例中的围栏按普通 Markdown 展示。复制或引用消息时只保留围栏外的文字，因此把用户需要带走的数值、结论写在正文中。

## Spec 字段

| 字段 | 必填 | 后端填写规则 |
| --- | --- | --- |
| `root` | 是 | 根节点的字符串 ID，必须是 `elements` 的一个键。示例中为 `progress`。 |
| `elements` | 是 | 对象。键是本块内唯一的节点 ID，值是该节点的定义。 |
| `state` | 否 | 本块的初始状态对象。每个被引用的路径都需要在这里有初始值。 |
| `elements[id].type` | 是 | 当前助手目录中的组件名，大小写须一致，如 `bk.Progress`。 |
| `elements[id].props` | 是 | 组件属性对象，属性名与值遵守该组件的契约。没有属性时写 `{}`。 |
| `elements[id].children` | 是 | 默认插槽的子节点 ID 数组，按显示顺序填写。叶节点写 `[]`，只有支持默认插槽的组件可以挂子节点。 |
| `elements[id].slots` | 否 | 具名插槽名映射到子节点 ID 数组，名称需符合组件目录。默认插槽用 `children`。 |
| `elements[id].on` | 否 | 组件事件名映射到 `{"action":"动作名","params":{…}}`。事件与动作均由当前助手目录声明。 |

spec 顶层只接受 `root`、`elements` 和可选的 `state`。目录 ID 和版本随助手契约部署。所有 `children`、`slots` 引用须从 `root` 连成一棵树，每个节点恰好挂载一次。上限为 128 个节点、24 层（根为第 1 层）。运行时还检查 JSON 数据的大小和嵌套深度。[通用结构 Schema](./spec.schema.json)

## 流式发送与历史回放

**实时回复。** 沿用现有 AG-UI 文本事件。在同一条消息内发送非空的 `delta`，每个 `delta` 只含本次新增的文字。以下是进度条在 `text/event-stream` 响应中的一次正常输出。接入已有框架时，复用框架生成的运行事件与标识。每个 `data:` 后是一行 JSON，帧与帧之间留一个空行。

```text
data: {"type":"RUN_STARTED","threadId":"session-1","runId":"run-1"}

data: {"type":"TEXT_MESSAGE_START","messageId":"reply-1","role":"assistant"}

data: {"type":"TEXT_MESSAGE_CONTENT","messageId":"reply-1","delta":"发布进度为 72%。\n\n"}

data: {"type":"TEXT_MESSAGE_CONTENT","messageId":"reply-1","delta":"```generative_ui\n{\"root\":\"progress\",\"elements\":{\"progress\":{\"type\":\"bk.Progress\",\"props\":{\"percent\":72},\"children\":[]}}}"}

data: {"type":"TEXT_MESSAGE_CONTENT","messageId":"reply-1","delta":"\n```"}

data: {"type":"TEXT_MESSAGE_END","messageId":"reply-1"}

data: {"type":"RUN_FINISHED","threadId":"session-1","runId":"run-1","outcome":{"type":"success"}}

```

前端按 `messageId` 拼接增量。示例中的第三个 `delta` 补齐结束围栏后，界面即可挂载。若自行封装响应，先构造有真实换行的 Markdown 字符串，再用 JSON 库序列化事件，接收端解码后的 `content` 应与上面的原文逐字一致。

**历史回复。** 保存整条 Markdown 原文，包括换行和两行围栏。以下是同一条消息在历史接口中的记录示例。实时事件使用 `messageId`，历史接口使用 `message_id`。

```json
{
  "id": "record-1",
  "message_id": "reply-1",
  "role": "assistant",
  "status": "complete",
  "content": "发布进度为 72%。\n\n```generative_ui\n{\"root\":\"progress\",\"elements\":{\"progress\":{\"type\":\"bk.Progress\",\"props\":{\"percent\":72},\"children\":[]}}}\n```"
}
```

回放时 chat-x 从原文重新构建界面，表单回到 spec 中的初始值。挂载本身不会触发业务动作，分享视图只读。

## 带输入和按钮的消息

下面是监控助手中“按告警 ID 查看详情”的完整 spec，作为一个 `generative_ui` 块发送。示例依赖宿主已注册的 `monitor.openAlarm` 动作，参数为非空字符串 `alarmId`（最长 80）。只接入基础组件的助手可以先用前面的进度条联调。[监控助手的动作定义](../../playground/generative-ui/monitor-definition.mts)

```json
{
  "root": "panel",
  "state": { "alarmId": "ALM-2048" },
  "elements": {
    "panel": { "type": "bk.Container", "props": {}, "children": ["input", "open"] },
    "input": {
      "type": "bk.Input",
      "props": { "modelValue": { "$bindState": "/alarmId" } },
      "children": []
    },
    "open": {
      "type": "bk.Button",
      "props": { "theme": "primary" },
      "children": ["label"],
      "on": { "click": { "action": "monitor.openAlarm", "params": { "alarmId": { "$state": "/alarmId" } } } }
    },
    "label": { "type": "bk.OverflowTitle", "props": { "content": "查看详情" }, "children": [] }
  }
}
```

若用户把输入改成 `ALM-3000`，`$bindState` 将新值写回本块的 `state.alarmId`。点击按钮时，`$state` 读取当前值，宿主处理器收到 `{"alarmId":"ALM-3000"}`。清空输入后仍可编辑，点击时参数校验会拦下空字符串。打开详情、调用业务 API 等行为由宿主处理器实现。[完整交互示例](../../playground/generative-ui/alarm-spec.json)

状态引用使用以 `/` 起始的 JSON Pointer。它只能作为某个 `props` 或 `params` 直接字段的完整值。属性支持只读的 `$state`，需要双向绑定时，查组件目录的 `events` 是否有 `update:<属性名>`。例如 `bk.Input` 声明了 `update:modelValue`，输入时会把新值写回 `modelValue` 的 `$bindState` 路径。动作参数仅支持字面值或 `$state`。初始状态解引用后必须符合组件属性类型。动作由点击、选择、提交等用户交互触发。

## 后端使用哪份契约

与前端对齐当前助手的目录，由宿主调用 `exportAgentContract(catalog)` 导出三份文件，随 Agent 一起部署。组件或动作调整后，前后端一起更新这份契约。[导出脚本](../../playground/generative-ui/export-contract.mjs) · [宿主接入与导出步骤](../generative-ui.md)

| 业务助手导出的文件 | 后端用途 |
| --- | --- |
| `prompt.md` | 放入模型生成指令，提供本助手可用的组件、动作与输出示例。 |
| `catalog.json` | 按 `components[type]` 查属性、插槽和事件，按 `actions[action]` 查参数。目录的 `id`、`version` 可用于核对部署版本。 |
| `spec.schema.json` | 使用 Draft 2020-12 校验整份 spec 的结构、组件和动作。 |

包内的 [基础组件目录](../../generative-ui/catalog.json) 和 [组件属性 Schema](../../generative-ui/components.schema.json) 可用来查 BKUI 字面属性。业务助手导出的 Schema 反映该宿主实际开放的组件与动作。[业务目录文件格式](./catalog.schema.json)

**发送前校验。** Node 服务可以用 `validateUISpec(catalog, spec)`，将成功结果 `data` 序列化到围栏。Python 服务可以复用示例中的 `validate_output(spec, schema, catalog)`。它会在业务 Schema 校验之外检查树引用、状态路径、解引用后的属性类型及资源上限。如果生成失败，可以只发送围栏外已经确认的业务结论。[Python 校验及生成示例](../../playground/generative-ui/agent.py)

## 联调验收

| 操作或现象 | 预期结果或排查点 |
| --- | --- |
| 按顺序发送进度条示例 | 先看到业务文字。JSON 到齐但围栏未闭合时显示“正在生成界面”，闭合后显示 72% 进度条。 |
| 页面显示代码 | 检查 `role`、`content` 字符串、围栏名称和顶层位置。若页面显示字面量 `\n`，检查消息是否被重复序列化。 |
| 显示“界面内容不完整” | 检查停止时同一条消息是否收到独占一行的结束围栏。 |
| 显示“界面暂时无法显示” | 先解析块内 JSON，再用当前宿主目录校验组件、属性、动作、树引用及状态初值。单块失败时其余正文仍可读。 |
| 编辑后点击、刷新历史、打开分享 | 点击传递最新告警 ID。重新加载历史后显示初始 ID。分享页只读。复制消息时保留围栏外的结论。 |
