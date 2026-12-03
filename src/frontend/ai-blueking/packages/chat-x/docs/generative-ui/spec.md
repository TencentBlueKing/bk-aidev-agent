# Generative UI 消息格式

`role: "assistant"` 的 Markdown 正文可以包含多个顶层 `generative_ui` 围栏。每个围栏内是一份独立的 json-render Vue spec，ChatContainer 默认使用 chat-x 的基础组件目录。需要业务动作时，Agent 和宿主使用同一份扩展目录。将业务结论写在围栏外；复制和引用会移除界面块，保留其余正文。用户消息、引用、Markdown 示例中的代码按普通内容显示。

## Spec

| 字段 | 含义 |
| --- | --- |
| `root` | 根节点 ID。 |
| `elements` | ID 到节点的映射。每个节点有目录中的 `type`、`props` 和有序的 `children`；叶节点写 `children: []`。 |
| `state` | 可选的初始状态对象，每份 spec 使用独立状态。 |
| `elements[id].slots` | 可选，具名插槽映射到子节点 ID 数组。默认插槽通过 `children` 填充。 |
| `elements[id].on` | 可选，目录事件名映射到 `{ action, params }`。宿主负责执行动作。 |

`props` 中可以使用字面值或顶层状态引用。例如 `bk.Input` 的 `modelValue: { "$bindState": "/alarmId" }` 允许从输入框更新 `state.alarmId`。只读展示使用 `{ "$state": "/alarmId" }`。按钮的 `on.click.params.alarmId` 可以使用同一读引用，动作执行时读取最新值。发送时应在 `state` 初始化相应字段，路径和实际值均需要通过校验。[输入、提交与默认插槽的完整示例](../../playground/generative-ui/alarm-spec.json)

## 校验与回放

1. 按宿主目录检查组件、属性、可用插槽、允许的事件、动作及参数。前端和 Node 使用 `validateUISpec`，跨语言服务端可以使用该业务导出的 Draft 2020-12 Schema。
2. 从 `root` 沿 `children` 和具名插槽遍历，确保引用存在，且每个节点恰好挂载一次。上限为 128 个节点、24 层。JSON 数据本身还受嵌套深度、成员数和总字符量限制。
3. 初次加载时，所有引用都需要指向已初始化的状态字段，并按实际值校验组件属性。表单可以从空值开始。每次提交时按动作的参数 Schema 校验当前值，通过后才调用宿主处理器。
4. 流式消息保留同一条 `content`。原文中结束围栏到达后才挂载；单个界面无效或传输中断时，其他正文和界面可继续阅读。历史回放从消息原文恢复初始状态，挂载时不会触发业务动作。分享视图禁用交互。

业务动作由用户交互触发，例如点击、输入、选择、提交或主动上传文件后的完成通知。组件挂载和轮播计时器产生的原生事件仅用于组件自身展示。

通用结构可从 `@blueking/chat-x/generative-ui/spec.schema.json` 读取。校验助手允许使用的具体组件时，应使用 `exportAgentContract(catalog)` 返回的业务 Schema。业务目录导出格式见[业务目录 Schema](./catalog.schema.json)。[接入指南](../generative-ui.md)
