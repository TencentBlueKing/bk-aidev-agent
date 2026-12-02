# chat-x Generative UI V1 协议

业务发布时，前端和 Agent 共享一个有标识和版本的**组件目录**。对话时，Agent 在 Assistant 的 Markdown 正文中发送**卡片**，引用该目录中的组件和动作。历史消息返回相同的角色和正文，宿主加载匹配的目录后即可还原卡片。

| 需要做什么 | 使用哪份契约 |
| --- | --- |
| 在业务发布时读取或检查 `catalog.json` | [目录描述 Schema](./catalog.v1.schema.json)，定义组件、属性、插槽、事件、示例和动作的声明格式 |
| 实现通用消息解析器，读取任意目录的 V1 卡片 | [通用卡片 Schema](./card.v1.schema.json)，定义公共外层、节点、引用数组和动作绑定的结构 |
| 检查 Agent 生成的卡片能否在某个业务中显示 | 该目录导出的 `card.schema.json`，再执行第 4 节的语义校验。[监控目录完整 Schema](../../playground/generative-ui/card.schema.json) · [对应的合法卡片](../../playground/generative-ui/alarm-card.json) |

通用的两份文件随 npm 包分发，可通过 `@blueking/chat-x/generative-ui/catalog.v1.schema.json` 和 `@blueking/chat-x/generative-ui/card.v1.schema.json` 读取。业务 Schema 和业务目录由 `exportAgentContract(catalog)` 同时生成。接入指南里的插槽示例使用独立目录 `monitor-panel@1.0.0`，其后台要使用该示例导出的 Schema。三份机器文件均采用 Draft 2020-12。[JSON Schema 校验规范](https://json-schema.org/draft/2020-12/json-schema-validation)

## 1. 消息传输

- 消息角色为 `assistant`，`content` 为 Markdown 字符串。每张卡片占一个顶层围栏，语言标记精确为 `generative_ui`。发送端可统一使用三个反引号，结束围栏独占一行。
- 一个围栏内只放一个完整 JSON 对象。卡片按正文出现顺序排列，中间可以穿插普通 Markdown。用户正文、引用、列表和其他代码示例中的围栏按普通 Markdown 展示。
- 流式内容追加到同一条 Assistant 消息。接收方以原文中真实的结束围栏为提交点，即便当前缓冲区已经是合法 JSON，也要等待闭合。存储的是解码后的完整 `content`，保留换行和反引号。

下面是 `monitor@1.0.0` 的一条完整 Assistant 正文。组件名和主题值来自该目录。

````markdown
支付网关触发延迟告警。

```generative_ui
{
  "protocolVersion": 1,
  "catalog": { "id": "monitor", "version": "1.0.0" },
  "fallbackText": "支付网关处于告警中。",
  "spec": {
    "root": "status",
    "elements": {
      "status": { "type": "bk.Tag", "props": { "label": "告警中", "theme": "warning" }, "children": [] }
    }
  }
}
```
````

## 2. 卡片字段

下表列出全部协议字段。协议对象只接受列出的键；`props` 和 `params` 的成员由业务 Schema 决定。所有节点 ID 只在本卡内有效，长度为 1–128。

| 字段 | 类型 / 必填 | 约定 |
| --- | --- | --- |
| `protocolVersion` | 数字，必填 | 固定为 `1`。 |
| `catalog` | 对象，必填 | `id` 和 `version` 均为必填字符串，逐字匹配当前宿主目录。版本由业务命名，例如 `"1"` 或 `"1.0.0"`。 |
| `fallbackText` | 字符串，必填 | 可独立阅读的摘要，含至少一个非空白字符，最多 2048。降级展示和消息复制使用此值。 |
| `spec` | 对象，必填 | 含必填的 `root` 和 `elements`。 |
| `spec.root` | 节点 ID，必填 | 指向根节点。 |
| `spec.elements` | ID → 节点，必填 | 1–128 个节点，键为节点 ID。展示顺序由引用数组决定。 |
| 节点的 `type`、`props` | 字符串、对象，均必填 | `type` 是目录组件名，`props` 必须通过该组件的属性 Schema，无属性时写 `{}`。 |
| 节点的 `children` | ID 数组，必填 | 按顺序填充默认插槽。叶节点写 `[]`，只有声明了 `default` 插槽的组件可以填入子节点。 |
| 节点的 `slots` | 插槽名 → ID 数组，可选 | 每个具名插槽按数组顺序填充，只接受组件已声明的具名插槽。 |
| 节点的 `on` | 事件名 → 绑定对象，可选 | 只接受组件已声明的事件，每个事件最多一个绑定。 |
| 绑定的 `action`、`params` | 字符串、对象，均必填 | `action` 必须已在目录注册，`params` 必须通过对应动作的参数 Schema，无参数时写 `{}`。 |

例如 Vue 组件的 `<slot />` 对应 `"children":["metric"]`，`<slot name="status" />` 对应 `"slots":{"status":["severity"]}`。用户点击时组件同步发出 `open`，绑定 `"on":{"open":{"action":"monitor.openAlarm","params":{"alarmId":"ALM-2048"}}}` 将该告警 ID 交给宿主。插槽可引用多个节点；每个节点在树中只挂载一次。[带插槽和事件的完整业务示例](../generative-ui.md#业务组件的插槽和事件)

## 3. 业务目录与版本

下表是导出的 `catalog.json`。目录含 `id`、`version`、`components` 和 `actions` 四个必填字段。后两者均是名称到声明的映射。可发布的卡片目录至少包含一个组件，纯展示目录的 `actions` 可写为 `{}`。

| 声明位置 | 字段 | 业务含义 |
| --- | --- | --- |
| 目录 | `id`、`version` | 均为含非空白字符的字符串。宿主检查卡片标识与当前注册的目录是否匹配，后台用同一对值选择已部署的契约。 |
| `components[组件名]` | `description`、`props`、`slots`、`events` | 依次为用途说明、属性对象的 JSON Schema、允许的插槽名数组和允许的事件名数组。导出文件总是列出这四项。默认插槽名为 `default`。 |
| `components[组件名].example` | 可选，对象 | 一组通过该组件 `props` 校验的示例值，仅用于提示模型。 |
| `actions[动作名]` | `description`、`params` | 动作的用途和参数对象的 JSON Schema，均必填。执行函数在宿主中注册。 |

目录中的 `props`、`params` 是 Schema 文档，允许包含 `$schema`、`$defs`、`$ref` 等关键字。卡片中的同名字段是业务数据，只接受 JSON 字面量。业务可在自己的目录中组合蓝鲸预设和自定义组件；导出的映射已展开继承关系。组件、属性、插槽、事件或动作契约变更时发布新的 `catalog.version`，卡片外层格式演进由 `protocolVersion` 单独标记。

发布目录时还需检查三项语义。每个 `example` 必须通过同条目的 `props` 校验；同一目录继承与自定义的组件名称不能重名，动作名称也不能重名；前端须为每个组件和动作绑定实现。`defineUICatalog` 会拒绝 Vue 接管的顶层属性名（例如 `onClick`、`ref`、`innerHTML`）和 json-render 内置的动作名。跨语言接入应使用可导出的声明式属性约束；默认值和数据转换由组件处理。[组件注册示例](../generative-ui.md#组件注册与宿主接入)

## 4. 发送前与渲染前的校验

1. **选目录并检查字段。** 按卡片中的目录标识和版本选择对应的业务 `card.schema.json`。它已同时包含公共字段和该目录的全部组件、插槽、事件及动作分支，可直接校验完整卡片。例如 `bk.Tag` 的 `label` 或 `monitor.openAlarm` 的 `alarmId` 缺失，都在这一步报错。
2. **检查引用。** 从 `spec.root` 开始，沿每个节点的 `children` 和全部具名 `slots` 遍历。遇到未知 ID、重复访问或深度超过 24 即失败，根的深度为 1。遍历结束时，已访问数量必须等于 `elements` 的键数。这涵盖根缺失、悬空引用、环、多父节点和游离节点。
3. **检查字面量与资源限制。** 卡片只接受 JSON 对象、数组、字符串、有限数值、布尔值和 `null`。所有对象键受通用卡片 Schema 的保留名规则约束，包括禁止以 `$` 开头的键。整张卡片的 JSON 嵌套深度最多 32（根为 0），最多 16,384 个值（对象和数组本身也计数），所有键名和字符串值合计最多 131,072 个 UTF-16 码元。JS 运行时也以 UTF-16 码元检查摘要和 ID 长度，其他语言处理扩展 Unicode 字符时应计入这一差异。

Node 可直接调用 `validateUICard(catalog, card)` 完成校验。成功时序列化返回的 `data` 并写入代码块；失败时可让模型修正或改用普通正文。Python 示例演示 Draft 2020-12 校验与树遍历；实现等价的跨语言校验器时还需覆盖上述运行时上限。[Python 参考实现](../../playground/generative-ui/agent.py)

可在 chat-x 包目录用随仓库提供的监控 Schema 校验示例卡片，并输出可发送的 Markdown：

```sh
uv run playground/generative-ui/agent.py markdown --contract-dir playground/generative-ui
```

## 5. 渲染、动作与历史

| 接收状态 | 用户可见行为 |
| --- | --- |
| 代码块仍在流式传输 | 显示生成提示，保持之前已完成的卡片可见。生成停止或结束时仍缺结束围栏，显示内容不完整提示。 |
| 围栏已闭合，目录匹配且校验成功 | 原位挂载卡片。用户在卡片上点击或用 Enter / 空格激活时，组件同步触发已声明的事件，再由宿主执行对应动作。 |
| JSON 无法解析、无宿主目录、版本不匹配或校验失败 | 该卡片原位降级。能读取 `fallbackText` 时展示摘要，否则展示通用提示；其他正文和卡片可继续阅读。 |
| 动作处理中或失败 | 执行期间阻止同一卡片重复触发。失败时卡片显示可重试提示。传给宿主的值来自绑定的 `params`；Vue 事件 payload 和作用域插槽参数由组件自身处理。 |
| 重新打开历史或进入分享视图 | 使用保存的 Assistant 原文再次解析。挂载时不执行动作，普通历史卡可以由用户主动操作；分享视图只读。 |
