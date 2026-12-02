# 在 chat-x 中接入 Generative UI

Agent 输出描述卡片的 JSON。chat-x 先按宿主提供的目录校验，再使用 json-render 的 Vue 3 Renderer 挂载对应的本地组件。消息中可以同时包含说明文字、卡片和总结。下面的监控示例演示了蓝鲸组件、普通 Vue 业务组件和两个宿主动作。

## 运行告警示例

在 chat-x 包目录运行 `pnpm --filter @blueking/chat-helper build`、`pnpm dev`，打开开发服务器并选择 **Generative UI**，也可以直接访问页面的 `#generative-ui` 锚点。

1. 切换 **Markdown** 或 **AG-UI Snapshot**，两种方式都使用同一份 [告警卡片](../playground/generative-ui/alarm-card.json)。`bk.Card` 展示标题，`monitor.AlarmSummary` 展示业务数据，`bk.Button` 触发操作。
2. 点击 **查看详情** 打开当前告警。点击 **继续分析** 发起一次新提问。示例中的本地 Agent 返回预设回复。
3. 点击 **回放历史**，页面将当前消息序列化为历史记录，再通过 chat-helper 的 `MESSAGES_SNAPSHOT` 恢复。勾选 **分享预览** 可以阅读卡片并验证操作已禁用。

## 注册组件和动作

目录分为两部分。可在 Node 中加载的契约声明组件名、用途、props、插槽、事件、动作参数及示例。Vue 注册表负责将声明的名字绑定到组件和本地函数。宿主每个聊天实例均可使用自己的注册表。

```ts
import { defineUICatalog } from '@blueking/chat-x/generative-ui/catalog';
import { bkuiCatalog } from '@blueking/chat-x/generative-ui/bkui/catalog';
import { createGenerativeUI } from '@blueking/chat-x/generative-ui/vue';
import { bkuiRegistry } from '@blueking/chat-x/generative-ui/bkui/vue';
import { monitorDefinition } from './monitor-definition.mts';
import AlarmSummary from './alarm-summary.vue';

const catalog = defineUICatalog({ ...monitorDefinition, extends: [bkuiCatalog] });
const runtime = createGenerativeUI({
  catalog,
  presets: [bkuiRegistry],
  components: { 'monitor.AlarmSummary': AlarmSummary },
  actions: {
    'monitor.openAlarm': ({ alarmId }) => openAlarmDetails(alarmId),
    'monitor.analyzeAlarm': ({ alarmId }) => sendChatMessage('分析告警 ' + alarmId + ' 的原因'),
  },
});
```

将 `:generative-ui="runtime"` 传给现有的 `ChatContainer`、`ChatBot` 或 `AIBlueking`。`openAlarmDetails` 与 `sendChatMessage` 是宿主的详情入口和发送入口。业务鉴权仍由这些入口及服务端完成。宿主选择需要展示的参数，模型只表达动作名与参数。

业务组件的 `props` 用 Zod 对象声明，并为模型提供 `description` 和 `example`。例如 `monitor.AlarmSummary` 的 `service`、`metric`、`observed`、`threshold` 均为非空字符串。采用可导出 JSON Schema 的类型；展示默认值放在 Vue 组件中。直接注册的 Vue 组件接收声明的 props 和 slots，其 emit 名需与目录中 `events` 对应。需要把 `press` 映射为原生 `click`、或将 prop 转换为插槽内容时，可使用 `defineUIAdapter`。当前蓝鲸预设覆盖 `bk.Card`、`bk.Alert`、`bk.Tag`、`bk.Table`、`bk.Button`。完整代码见[目录声明](../playground/generative-ui/monitor-definition.mts)、[Vue 组件](../playground/generative-ui/alarm-summary.vue)和[宿主注册](../playground/generative-ui/index.vue)。

## 让 Agent 识别当前目录

在发布前用同一份定义执行 `exportAgentContract(catalog, { transport, exampleCard })`。省略 `exampleCard` 时，导出器从已注册组件的 `example` 或可用的空属性生成示例；若均不可用，导出时会提示补充示例。示例脚本读取同一张告警卡片并校验，可在 Node 22.18+ 运行。在仓库中先构建 chat-x 的发布入口。

```sh
pnpm exec vite build --config vite.config.ts
node playground/generative-ui/export-contract.mjs markdown ./dist/monitor-agent/markdown
node playground/generative-ui/export-contract.mjs ag-ui ./dist/monitor-agent/ag-ui
```

每个目录包含以下三个文件。将产物随业务 Agent 一起发布，在服务端按目录 ID 和版本读取。

| 文件 | 用法 |
| --- | --- |
| `catalog.json` | 发现组件、props、slots、events、actions 和示例。可供 Python 或其他语言读取。 |
| `card.schema.json` | 以 Draft 2020-12 JSON Schema 验证卡片的数据形状。支持此格式的模型服务可用于结构化输出。 |
| `prompt.md` | 加入 Agent 的系统指令，包含当前目录、目标传输形式、树引用规则及完整卡片示例。 |

Node Agent 可在发出卡片前调用 `validateUICard(catalog, output)`。成功时使用 `result.data`，失败时将 `result.error` 作为修正反馈，或直接返回业务文字。其他语言除 JSON Schema 校验外，还要检查 `root` 及子节点引用、环、重复挂载、孤立节点和树大小。前端接收后会再校验一遍。

使用 chat-helper 的宿主在新发起的一轮请求中发送目录标识：

```json
{ "execute_kwargs": { "generative_ui": { "catalog_id": "monitor", "catalog_version": "1.0.0" } } }
```

这是 `chat_completion` 请求的局部示例。业务后端需要在入口的 `ExecuteKwargs` 中声明并读取 `generative_ui`，选择允许的预部署契约，然后把对应指令交给模型。接管现有流沿用该轮目录。未提供或无法匹配目录时，Agent 应答复可阅读的文字。直接使用 `ChatContainer :messages` 的业务自行在请求中携带目录标识。

## 卡片格式

以下是只有一个标签的完整可用卡片。上面的告警 fixture 则包含布局、自定义组件和两个动作。

```json
{
  "protocolVersion": 1,
  "catalog": { "id": "monitor", "version": "1.0.0" },
  "fallbackText": "支付网关有一条延迟告警。",
  "spec": {
    "root": "status",
    "elements": {
      "status": { "type": "bk.Tag", "props": { "label": "告警中", "theme": "warning" }, "children": [] }
    }
  }
}
```

`root` 与 `children` 中的字符串均为 `elements` 的键。默认插槽子节点放入 `children`，具名插槽使用 `slots: { 插槽名: [元素ID] }`。整张卡片形成单根树，每个元素只挂载一次。v1 接受 JSON 字面量，限制为最多 128 个节点、24 层。每个节点只使用目录声明的 props、插槽、事件和动作。例如按钮的事件绑定为：

```json
{ "on": { "press": { "action": "monitor.openAlarm", "params": { "alarmId": "ALM-2048" } } } }
```

`fallbackText` 应描述卡片承载的真实信息。组件缺失、版本不匹配或校验失败时，页面展示这段文字。复制与引用使用同一段摘要。

## Agent 输出与历史存储

**Markdown** 适用于已经会发送助手文本的 Agent。将完整 envelope 编码为一个顶层 `chat-x-ui` 围栏，可前后搭配普通正文。下面的 Node 函数可以直接用于生成消息内容。

```js
function assistantMarkdown(card) {
  return ['发现一条告警。', '', '```chat-x-ui', JSON.stringify(card), '```', '', '可以继续分析。'].join('\n');
}
```

流式场景使用现有文本事件追加内容。前端读到真正的闭合围栏后挂载卡片。围栏未闭合时显示生成提示，停止后显示不完整提示。普通代码示例、引用内的围栏和用户消息继续按原有方式渲染。历史保存整条原始助手文本。

**AG-UI** 适用于可发送结构化事件的 Agent。发送 `ACTIVITY_SNAPSHOT`，设置 `activityType: "generative_ui"`、`messageId` 和 `content: card`。同一张卡片使用稳定的 ID，后续使用相同 ID 和 `replace: true` 更新整份快照。已有卡片收到 `replace: false` 时保留原值。v1 每次发送完整 envelope。

以下 Python 示例与 Playground 使用同一份卡片。先运行前面的契约导出命令，再用 uv 加载脚本声明的 jsonschema 依赖。如果当前 Python 环境已安装 jsonschema 4.18+，也可以用 `python3` 替换 `uv run`。

```sh
uv run playground/generative-ui/snapshot.py sse
uv run playground/generative-ui/snapshot.py history
```

业务 Agent 可传入实际请求和结构化模型输出文件。`--contract-dir` 可以指定多次，服务端只从这些预部署目录中选择与请求目录标识精确匹配的版本。第一步读取该目录的提示词用于模型调用，第二步使用同一目录的 schema 校验模型产物，检查单根树之后再发出标准 SSE 事件。校验失败会返回非零退出码和错误位置。

```sh
uv run playground/generative-ui/snapshot.py prompt --request request.json --contract-dir ./dist/monitor-agent/ag-ui
uv run playground/generative-ui/snapshot.py sse --request request.json --contract-dir ./dist/monitor-agent/ag-ui --card model-output.json --message-id alarm-view-2
```

业务 Agent 应在消息账本中保存 `role: "activity"`、`activity_type: "generative_ui"`、稳定的 `message_id`、终态 `status` 和原样的 `content`。在流终止、重新连接、刷新、分支或分享时，从持久化的最终内容恢复卡片。chat-helper 将 `MESSAGES_SNAPSHOT` 视为权威全量，服务端必须把卡片包含在该轮的全量历史中。重新挂载卡片本身不会执行动作，分享视图为只读。

版本由业务方管理。`protocolVersion` 描述 envelope，`catalog.id/version` 精确标识可用业务组件及动作。当 props、动作参数或组件集合发生不兼容变化时发布新版本，并同步部署契约与宿主。仍需支持旧版本的宿主可按会话选择对应的 runtime，其他情况保留已持久化的摘要。
