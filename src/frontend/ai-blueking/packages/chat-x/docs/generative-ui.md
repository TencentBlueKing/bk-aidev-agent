# 在 chat-x 中接入 Generative UI

Agent 在 Assistant 正文中输出顶层 `generative_ui` Markdown 代码块。chat-x 校验其中的 JSON，并通过 json-render 的 Vue 3 渲染器挂载宿主注册的组件。后台可以沿用发送和持久化普通文本消息的流程。

实现其他语言的发送端或校验器时，请使用 [Generative UI V1 协议](./generative-ui/protocol-v1.md)。其中定义卡片和业务目录的字段、插槽与动作绑定、跨节点校验、流式处理和降级行为。

## 运行告警示例

在 chat-x 包目录运行 `pnpm dev`，打开 Playground 并选择 **Generative UI**，或打开 `#generative-ui` 锚点。

1. 点击 **重播文本流**，观察告警说明、卡片和后续文字依次到达。收到代码块的结束行前，页面显示“正在生成卡片”。
2. 点击 **查看详情** 打开当前告警，或点击 **继续分析** 发起新提问。本地示例 Agent 会返回一条预设回复。
3. 点击 **回放历史**，确认同一份消息原文可以还原卡片。勾选 **分享预览** 可验证卡片只读。

## 组件注册与宿主接入

业务目录声明组件和动作的名称、使用场景、参数、插槽、事件及示例。目录采用可导出为 JSON Schema 的 Zod 类型，展示默认值放在 Vue 组件中。下面的目录继承蓝鲸预设，附加一项监控组件和两个业务动作。完整声明见[监控目录](../playground/generative-ui/monitor-definition.mts)。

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

`openAlarmDetails` 和 `sendChatMessage` 对应业务已有的详情和消息发送入口。组件直接注册时接收声明的 props、slots，同名 Vue 事件可绑定目录动作。需要映射属性、插槽或事件时可以使用 `defineUIAdapter`。例如蓝鲸按钮将标签映射到默认插槽，点击时触发卡片声明的 `press`。预设包含 `bk.Card`、`bk.Alert`、`bk.Tag`、`bk.Table` 和 `bk.Button`。[业务组件示例](../playground/generative-ui/alarm-summary.vue)

直接使用 chat-x 时，把实例传给 `<ChatContainer :generative-ui="runtime" />`。通过 Vue 3 的 ChatBot 或 AIBlueking 渲染时，可以在其业务父组件的 `setup` 中提供实例，子树内的 ChatContainer 会继承最近的目录。若容器显式传入实例，则使用该实例。只读状态沿组件树传递，分享场景下无法执行业务动作。业务自定义消息插槽需保留 chat-x 的默认正文渲染，或显式使用其渲染组件。[宿主注册与分享预览](../playground/generative-ui/index.vue)

```ts
import { provideGenerativeUI } from '@blueking/chat-x/generative-ui/vue';

// 在承载 ChatBot 的父组件 setup 中调用。
provideGenerativeUI(() => runtime);
```

## 将契约部署给 Agent

发布业务助手时，在 Node 中使用前端同一份目录定义调用 `exportAgentContract(catalog, { exampleCard })`。也可以调用 `exportAgentContract(catalog)`，导出器会尝试从组件的 `example` 或允许的空属性生成示例。没有可生成的合法示例时，需提供一张 `exampleCard`。

在源码仓库可用 Node 22.18+ 执行下面的命令，导出 Playground 所用的监控目录。

```sh
pnpm exec vite build --config vite.config.ts
node playground/generative-ui/export-contract.mjs ./dist/monitor-agent
```

| 文件 | Agent 使用方式 |
| --- | --- |
| `prompt.md` | 加入系统提示词，教授组件选择、围栏格式和生成规则，并给出一条含正文和卡片的完整回复。 |
| `catalog.json` | 读取目录标识、组件和动作、用途、参数 Schema、事件和插槽。 |
| `card.schema.json` | 按 Draft 2020-12 校验卡片 JSON。 |

将这三份产物随**对应业务助手**部署，使用助手配置或已有业务上下文选取目录。组件、属性或动作契约变化时更新 `catalog.version`，同步发布新目录和前端实例。运行时若无法匹配目录或卡片校验失败，chat-x 将展示卡片的 `fallbackText`。

## Agent 回复与历史记录

以下是可以直接放入 `role: "assistant"` 消息的 Markdown 原文。围栏可出现多次，每个顶层代码块仅放一个卡片 JSON。业务数据来自真实工具输出或用户输入，缺少数据时可直接用正文说明。

````markdown
支付网关有一条延迟告警。

```generative_ui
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

建议检查最近一次发布后的上游请求耗时。
````

`root`、`children`、具名 `slots` 引用 `elements` 中的节点。卡片必须形成单根树，每个元素只挂载一次，最多 128 个节点、24 层。属性和动作参数使用 JSON 字面量。按钮可通过 `on.press` 绑定目录中已注册的动作。可运行的完整例子见[告警卡片](../playground/generative-ui/alarm-card.json)。

文本流逐段追加到同一条 Assistant 消息的 `content`。原文中的围栏真正闭合后，前端校验并挂载这张卡片。停止时未闭合的块显示简短提示，已完成的块仍然可读。用户消息、普通代码示例及嵌套围栏继续按 Markdown 显示。

历史记录保存完整的 `content` 字符串，包括说明文字、围栏和后续正文。打开历史消息只渲染卡片。用户点击按钮才会触发声明的动作。chat-x 的复制会将每张卡片替换为其 `fallbackText`；已有 ChatBot 的引用入口读取原始正文，引用中会保留代码块。宿主实现摘要引用时可调用 `getGenerativeMessageText(message)`，返回 `undefined` 时沿用原有引用逻辑。

若服务端先获取结构化卡片再拼装 Markdown，可用 `validateUICard(catalog, output)` 在 Node 中验证。成功后序列化 `result.data`，失败时可在服务端要求模型修正或返回普通文本。下面的 Python 示例从助手部署的目录读取契约，同样会检查 JSON Schema 和树引用。先执行上文的导出命令。

```sh
uv run playground/generative-ui/agent.py prompt
uv run playground/generative-ui/agent.py markdown
uv run playground/generative-ui/agent.py history
```

用 `--card model-output.json` 验证实际模型输出，用 `--contract-dir` 指定该助手的契约目录。`markdown` 输出 Assistant 文字，`history` 输出带有相同正文的历史记录。校验失败时脚本以非零状态退出。

## 业务组件的插槽和事件

下面是一套完整的告警面板示例。面板标题右侧显示状态标签，正文显示指标提示，点击“查看详情”会把告警 ID 交给宿主。示例使用独立的业务目录 `monitor-panel@1.0.0`，所有文件放在同一目录即可按步骤接入。

### 1. 用 Vue 定义插槽和事件

`AlarmPanel.vue` 决定每个插槽显示在哪里、哪个用户操作触发事件。

```vue
<script setup lang="ts">
defineProps<{ title: string }>()
const emit = defineEmits<{ open: [] }>()
</script>

<template>
  <article>
    <header>
      <h3>{{ title }}</h3>
      <slot name="status" />
    </header>
    <section><slot /></section>
    <button type="button" @click="emit('open')">查看详情</button>
  </article>
</template>
```

### 2. 用 Catalog 声明 Agent 可以使用的能力

`monitor-catalog.mts` 在浏览器与 Node 构建脚本之间共用。把每个插槽的用途写进描述，Agent 才知道状态和正文分别填在哪里。动作参数单独声明，导出时会随组件约束一起进入卡片 Schema。

```ts
import { bkuiCatalog } from '@blueking/chat-x/generative-ui/bkui/catalog'
import { defineUICatalog } from '@blueking/chat-x/generative-ui/catalog'
import { z } from 'zod'

export const catalog = defineUICatalog({
  id: 'monitor-panel',
  version: '1.0.0',
  extends: [bkuiCatalog],
  components: {
    'monitor.AlarmPanel': {
      description: '展示已查询到的告警。default 放指标说明，status 放状态标签，open 表示用户点击查看详情。',
      props: z.strictObject({ title: z.string().min(1) }),
      slots: ['default', 'status'],
      events: ['open'],
      example: { title: '支付网关延迟告警' },
    },
  },
  actions: {
    'monitor.openAlarm': {
      description: '查看指定告警的详情。alarmId 取自本次查询结果。',
      params: z.strictObject({ alarmId: z.string().min(1) }),
    },
  },
})
```

### 3. Agent 在 Assistant 正文中输出完整卡片

下面代码块里的 JSON 也用作后续步骤的 `card.json`。状态标签和指标提示各自定义一次，由面板按节点 ID 引用。

````markdown
支付网关的 P99 延迟已经超过阈值。

```generative_ui
{
  "protocolVersion": 1,
  "catalog": { "id": "monitor-panel", "version": "1.0.0" },
  "fallbackText": "支付网关 P99 延迟 870 ms，超过 500 ms 阈值。告警 ALM-2048。",
  "spec": {
    "root": "panel",
    "elements": {
      "panel": {
        "type": "monitor.AlarmPanel",
        "props": { "title": "支付网关延迟告警" },
        "children": ["metric"],
        "slots": { "status": ["severity"] },
        "on": {
          "open": { "action": "monitor.openAlarm", "params": { "alarmId": "ALM-2048" } }
        }
      },
      "metric": {
        "type": "bk.Alert",
        "props": { "title": "P99 延迟 870 ms，阈值 500 ms。", "theme": "warning" },
        "children": []
      },
      "severity": {
        "type": "bk.Tag",
        "props": { "label": "告警中", "theme": "warning" },
        "children": []
      }
    }
  }
}
```
````

### 4. 宿主注册组件并执行动作

下面的 `AlarmPreview.vue` 可以直接预览同一份 `card.json`。点击后会显示宿主实际收到的告警 ID。接入已有聊天页面时，将相同的 `runtime` 传给 `ChatContainer` 的 `generative-ui` 属性即可。

```vue
<script setup lang="ts">
import { ref } from 'vue'
import { bkuiRegistry } from '@blueking/chat-x/generative-ui/bkui/vue'
import { createGenerativeUI, GenerativeUIRenderer } from '@blueking/chat-x/generative-ui/vue'
import AlarmPanel from './AlarmPanel.vue'
import card from './card.json'
import { catalog } from './monitor-catalog.mts'

const selectedAlarmId = ref('')
const runtime = createGenerativeUI({
  catalog,
  presets: [bkuiRegistry],
  components: { 'monitor.AlarmPanel': AlarmPanel },
  actions: {
    'monitor.openAlarm': ({ alarmId }) => { selectedAlarmId.value = alarmId },
  },
})
</script>

<template>
  <GenerativeUIRenderer :card="card" :generative-ui="runtime" />
  <p v-if="selectedAlarmId">当前查看的告警：{{ selectedAlarmId }}</p>
</template>
```

### 5. 导出后台使用的契约

在包含上述文件的业务目录中，将下面的脚本保存为 `export-contract.mjs`，使用 Node 22.18+ 执行 `node export-contract.mjs`。显式传入整张样例卡，生成的提示词就会演示默认插槽、具名插槽和点击绑定。

```js
import { readFile, writeFile } from 'node:fs/promises'
import { exportAgentContract, validateUICard } from '@blueking/chat-x/generative-ui/catalog'
import { catalog } from './monitor-catalog.mts'

const file = name => new URL(name, import.meta.url)
const card = JSON.parse(await readFile(file('card.json'), 'utf8'))
const result = validateUICard(catalog, card)
if (!result.success) throw new Error(result.error)

const contract = exportAgentContract(catalog, { exampleCard: result.data })
await Promise.all([
  writeFile(file('catalog.json'), JSON.stringify(contract.catalog, null, 2)),
  writeFile(file('card.schema.json'), JSON.stringify(contract.schema, null, 2)),
  writeFile(file('prompt.md'), contract.prompt),
])
```

### V1 插槽与事件协议

| 能力 | Catalog 声明 | 卡片中的约定 |
| --- | --- | --- |
| 默认插槽 | `slots` 含 `'default'` | `children: ["metric"]`，数组顺序即展示顺序。每个节点都要写 `children`，没有子节点时填 `[]`。 |
| 具名插槽 | 如 `slots: ['default', 'status']` | `slots: { "status": ["severity"] }`。键取自组件声明，值为节点 ID 数组。默认插槽统一写在 `children`。 |
| 组件事件 | 如 `events: ['open']` | 在发出该事件的节点写 `on.open`。绑定可省略，每个事件最多绑定一个动作。 |
| 宿主动作 | 在 `actions` 声明动作名与参数 Schema，在运行时注册同名处理器 | 绑定格式为 `{ "action": "monitor.openAlarm", "params": { "alarmId": "ALM-2048" } }`。无参数动作也要填写 `"params": {}`。 |

默认和具名插槽引用的节点都必须存在于 `spec.elements`，每个节点在整棵树中只挂载一次。V1 的插槽内容是预先声明的节点树；若已有组件使用 `#cell="{ row }"` 这样的作用域插槽，可由业务 Vue 组件或适配器读取 `row` 并完成渲染。

事件名描述用户做了什么，动作名决定宿主执行什么。示例中的按钮在点击时同步调用 `emit('open')`，宿主收到卡片中写好的 `{ alarmId: 'ALM-2048' }`。V1 的动作参数只接受 JSON 字面量；Vue 事件 payload、`$event` 和模板表达式都不会成为动态参数。宿主动作可以异步执行，卡片分享视图为只读，历史回放只渲染已经保存的内容。
