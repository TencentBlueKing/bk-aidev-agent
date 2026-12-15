# AIBlueking 组件

`AIBlueking` 是 AI 小鲸的顶层业务组件，在 `ChatBot` 基础上封装了完整的面板功能，包括浮窗面板、拖拽、缩放、会话管理（Header 历史下拉）、悬浮球等能力。适用于 SaaS 平台快速集成 AI 助手场景。

::: info 非 Vue 宿主
宿主无 Vue 时，请使用 v2.1.4-beta.8+ 的 [`mountAIBlueking`](/api/ai-blueking/standalone#mountaiblueking)（`@blueking/ai-blueking/standalone`），见 [Standalone 集成指南](/guide/integration-modes/standalone-bundle)。
:::

## 基本用法

```vue
<template>
  <AIBlueking
    ref="aiRef"
    url="/api/ai"
    enable-popup
    draggable
    :shortcuts="shortcuts"
    hello-text="你好，我是 AI 小鲸！"
  />
</template>

<script setup>
import { ref } from 'vue';
import { AIBlueking } from '@blueking/ai-blueking';

const aiRef = ref<InstanceType<typeof AIBlueking>>();

// 通过 ref 控制显示/隐藏
function openAI() {
  aiRef.value?.show();
}
</script>
```

## Props

### 基础配置

| 属性 | 类型 | 默认值 | 说明 |
| --- | --- | --- | --- |
| `url` | `string` | `''` | API 地址（独立模式必填） |
| `title` | `string` | `''` | 组件标题，显示在 Header 区域 |
| `renderMode` | `RenderMode` | `'chat'` | 渲染模式：`chat`（默认）、`share`（分享）、`test`（测试） |
| `requestOptions` | `MaybeRefOrGetter<IRequestOptions>` | `{}` | 请求配置（`headers` / `data` 支持对象、函数、`ref`、`computed`） |
| `extCls` | `string` | `''` | 额外 CSS 类名 |
| `placeholder` | `string` | — | 输入框占位文本；未传时按 Skill / Prompt / 资源动态生成（**≥ v2.2.4**） |
| `helloText` | `string` | `'你好，我是小鲸'` | 欢迎语 |
| `prompts` | `string[]` | `[]` | 预设提示词（`\` 触发）；内部映射为 `menuSources` |
| `resources` | `IHostResourceItem[]` | `[]` | 资源列表（`@` 触发）；内部映射为 `menuSources`。AIBlueking 不暴露 `skills` |

### 功能开关

| 属性 | 类型 | 默认值 | 说明 |
| --- | --- | --- | --- |
| `enablePopup` | `boolean` | `true` | 是否启用文本选中弹窗（AiSelection）。与 info `conversationSettings.enableWordSelectionPopup` 联动：宿主或智能体任一为 `false` 则关闭。shortcut 为空时弹窗回退「问问小鲸」 |
| `draggable` | `boolean` | `true` | 是否可拖拽 |
| `enableChatSession` | `boolean` | `true` | 是否展示历史/新建会话入口。与 info `conversationSettings.enableChatSession` 联动：任一为 `false` 则隐藏 Header 历史/新建会话 icon。不阻断建会话和初始化 |
| `enableModelSelect` | `boolean` | `true` | 是否启用模型选择（**≥ v2.2.2**）；为 `true` 时 bootstrap 拉取 `GET llms/`，列表非空才展示 ModelSelector |
| `models` | `ILlmItem[] \| IModelOption[]` | — | 外部模型列表（**≥ v2.2.2**）；有值时跳过内部拉取，优先使用 |
| `hideHeader` | `boolean` | `false` | 是否隐藏头部栏 |
| `hideNimbus` | `boolean` | `false` | 是否隐藏悬浮球 |
| `hideDefaultTrigger` | `boolean` | `false` | 是否隐藏默认触发器 |
| `disabledInput` | `boolean` | `false` | 是否禁用输入 |
| `errorToast` | `boolean` | `true` | 接口错误时是否自动弹出 Message 提示（**≥ v2.1.4-beta.25**）；设为 `false` 可自行通过 `sdk-error` 事件处理 |
| `ignoreErrors` | `Array<string \| RegExp>` | `[]` | 忽略的接口错误 URL 模式（**≥ v2.1.4-beta.25**）；字符串包含匹配或正则，匹配的接口错误不会弹出 toast |

::: tip 模型选择
默认开启。选中态跟随 `session.model` 并写回当前会话（≥ v2.2.2），发送时携带 `llm_code`。详见 [模型选择](/guide/core-features/model-selection)。
:::

### 容器配置

| 属性 | 类型 | 默认值 | 说明 |
| --- | --- | --- | --- |
| `teleportTo` | `string` | `'body'` | 渲染目标（CSS 选择器） |
| `defaultWidth` | `number` | `400` | 默认宽度（px） |
| `minWidth` | `number` | `400` | 主聊天区最小宽度，也是浮窗收起侧栏时的最小宽度（**≥ v3.1.1**）。侧栏打开后浮窗下限 = `minWidth` + 当前侧栏宽度；同时传了 `resizeProps.mainMin` 时以 `mainMin` 为准 |
| `defaultHeight` | `number` | — | 默认高度（px） |
| `defaultLeft` | `number` | — | 默认左偏移（px），不传则自动计算 |
| `defaultTop` | `number` | `0` | 默认上偏移（px） |
| `maxWidth` | `number \| string` | `1000` | 最大宽度 |
| `miniPadding` | `number` | `0` | 最小边距（px） |
| `defaultChatInputPosition` | `'bottom' \| undefined` | — | 默认聊天输入框位置 |

### Nimbus 配置

| 属性 | 类型 | 默认值 | 说明 |
| --- | --- | --- | --- |
| `nimbusSize` | `'large' \| 'normal' \| 'small' \| number` | `'normal'` | 悬浮球大小。预设对应 40 / 48 / 56px；数字为像素直径（钳制 28–120，非法值回退 `normal`） |
| `nimbusPosition` | `NimbusPosition` | — | 相对视口边缘定位。水平 `left` 优先于 `right`（缺省 `right: 16`）；垂直 `top` 优先于 `bottom`（缺省 `bottom: 40`）。偏移支持 px 数字 / `'24px'` / `'20%'` |
| `defaultMinimize` | `boolean` | `false` | 是否默认最小化 |

### 快捷方式配置

| 属性 | 类型 | 默认值 | 说明 |
| --- | --- | --- | --- |
| `shortcuts` | `IShortcut[]` | `[]` | 快捷指令列表 |
| `shortcutLimit` | `number` | `3` | 快捷指令显示上限（同时控制 AiSelection 最大展示数量） |
| `shortcutFilter` | `(shortcut: IShortcut, selectedText: string) => boolean` | — | 快捷操作过滤函数，用于动态筛选弹窗中显示的快捷指令 |

### 会话配置

| 属性 | 类型 | 默认值 | 说明 |
| --- | --- | --- | --- |
| `initialSessionCode` | `string` | `''` | 初始会话编码 |
| `autoSwitchToInitialSession` | `boolean` | `false` | 是否自动切换到初始会话 |
| `loadRecentSessionOnMount` | `boolean` | `true` | 挂载时是否加载最近会话 |

### Header 图标控制

| 属性 | 类型 | 默认值 | 说明 |
| --- | --- | --- | --- |
| `showHistoryIcon` | `boolean` | `true` | 是否显示历史记录图标 |
| `showNewChatIcon` | `boolean` | `true` | 是否显示新建会话图标 |
| `showCompressionIcon` | `boolean` | `true` | 是否显示压缩图标 |
| `showMoreIcon` | `boolean` | `true` | 是否显示更多图标 |
| `showAsideToggle` | `boolean` | `true` | 是否显示侧栏展开/收起按钮（在压缩图标左侧）。`hideHeader` 时 Header 整栏不渲染，开关一并消失。嵌入式 `ChatBot` 无此按钮，须业务自建，见 [业务 Header](/guide/integration-modes/chatbot-embedded#业务-header会话名称--侧栏开关) |
| `dropdownMenuConfig` | `DropdownMenuConfig` | `{ showRename: true, showAutoGenerate: true, showShare: true }` | 下拉菜单配置 |

### 高级配置

| 属性 | 类型 | 默认值 | 说明 |
| --- | --- | --- | --- |
| `beforeNimbusClick` | `() => boolean \| Promise<boolean \| void> \| void` | — | Nimbus 点击前钩子函数，返回 `false` 阻止默认 showPanel 行为 |
| `messageTools` | `IToolBtn[]` | — | 自定义 AI 消息主工具组，透传至 ChatBot。内置 `fork`（≥ v3.2.0）由内层 ChatBot 处理，不走 `agent-action`；隐藏 `{ id: 'fork', hidden: true }`。详见 [分支会话](/guide/core-features/session-management#分支会话) |
| `updateTools` | `IToolBtn[]` | — | 自定义 AI 消息反馈工具组，透传至 ChatBot |
| `resizeProps` | `{ disabled?, initialDivide?, max?, mainMin?, min? }` | — | ResizeLayout 配置（侧栏拖拽）。`mainMin` 是主聊天区最小宽度（**≥ v3.1.1**，默认取 `minWidth` / 400）；同时传了 `minWidth` 时以 `mainMin` 为准 |
| `size` | `'normal' \| 'small'` | `'small'` | 字号主题档位，透传至 ChatBot → ChatContainer（`small` 12px / `normal` 14px） |
| `timezone` | `string` | — | 消息时间展示所用的 IANA 时区名（如 `Asia/Shanghai`）（**≥ v2.2.3**），透传至 ChatBot → ChatContainer；未配置时按浏览器时区。详见 [消息时间展示](/guide/core-features/chat-interaction#消息时间展示) |
| `enableMessageCollapse` | `boolean` | `true` | 是否启用所有轮次消息的顶层折叠及过程状态栏，透传至内层 `ChatBot`。默认折叠；置 `false` 时完整展示每组消息并隐藏过程状态栏。详见 [消息折叠](/guide/core-features/chat-interaction#消息折叠) |
| `enableSteer` | `boolean` | `true` | 是否启用运行中 Agent Steering，透传至内层 `ChatBot`；置 `false` 或智能体 `agent_type` 为 `flow` 时保持生成中不可发送（仅显示停止按钮） |

### 侧栏自定义渲染 {#side-render-customization}

与 [ChatBot](/api/ai-blueking/chatbot#side-render-customization) 相同，透传至内层 `ChatBot`（**≥ v2.1.4-beta.7**）：`getSideRenderComponent`、`getSideTabRenderComponent`、`onCustomTabChange`。详见 [侧栏 Tab 自定义渲染](/guide/core-features/side-render-customization)。

| 属性 | 类型 | 默认值 | 说明 |
| --- | --- | --- | --- |
| `executionTabVisible` | `boolean` | `true` | 保留字段，透传至内层 `ChatBot`。chat-x 3.0.0 起不再生效，常驻默认 Tab 为「文件产物」。详见 [侧栏 Tab 自定义渲染](/guide/core-features/side-render-customization#execution-tab-visible) |

## Events

### 面板事件

| 事件名 | 参数 | 说明 |
| --- | --- | --- |
| `show` | — | 面板显示 |
| `close` | — | 面板关闭 |

### 消息事件

| 事件名 | 参数 | 说明 |
| --- | --- | --- |
| `send-message` | `(message: string)` | 用户发送消息 |
| `receive-start` | — | 流式响应开始 |
| `receive-text` | — | 流式接收文本 |
| `receive-end` | — | 流式响应结束 |
| `stop` | — | 用户停止生成 |

### 快捷方式事件

| 事件名 | 参数 | 说明 |
| --- | --- | --- |
| `shortcut-click` | `({ shortcut, source })` | 快捷指令点击，`source` 为 `'main'` 或 `'popup'` |

### 会话事件

| 事件名 | 参数 | 说明 |
| --- | --- | --- |
| `session-initialized` | `({ openingRemark, predefinedQuestions })` | 会话初始化完成 |
| `new-chat` | — | 新建会话 |
| `new-chat-created` | `({ sessionCode, sessionName?, createdAt? })` | 新会话创建完成 |
| `history-click` | `(event: Event)` | 历史记录点击 |
| `auto-generate-name` | — | 自动生成名称 |
| `rename` | `(newName: string, sessionCode: string)` | 会话重命名（手动改名，或首条消息后 AI 自动重命名成功）；`sessionCode` 标识被改名会话 |
| `share` | — | 分享 |
| `help-click` | — | 帮助点击 |

### 拖拽/缩放事件

| 事件名 | 参数 | 说明 |
| --- | --- | --- |
| `dragging` | `(position: PositionAndSize)` | 拖拽中 |
| `resizing` | `(position: PositionAndSize)` | 缩放中 |
| `drag-stop` | `(position: PositionAndSize)` | 拖拽结束 |
| `resize-stop` | `(position: PositionAndSize)` | 缩放结束 |

> `PositionAndSize` 类型：`{ x: number; y: number; width: number; height: number }`

### 消息选择事件

| 事件名 | 参数 | 说明 |
| --- | --- | --- |
| `transfer-messages` | `({ messageIds: string[] })` | 转移消息（用于跨面板传递） |
| `share-messages` | `({ messageIds: string[] })` | 分享消息 |
| `confirm-share` | `(messages: Message[], source?: IToolBtn)` | 确认分享/多选；自定义 `source` 不走内置分享 |
| `agent-action` | `(tool: IToolBtn, messages: Message[])` | 自定义消息工具点击（非内置 cite/rebuild/fork/delete/like/unlike） |

### 错误事件

| 事件名 | 参数 | 说明 |
| --- | --- | --- |
| `sdk-error` | `SdkErrorPayload` | SDK 层错误（**≥ v2.1.4-beta.25**：payload 新增 `source` 和 `action` 字段，详见 [SdkErrorPayload](/api/ai-blueking/types#sdkerrorpayload)） |

## Expose 方法

### 面板控制

| 方法 | 类型 | 说明 |
| --- | --- | --- |
| `show` | `(sessionCode?: string, options?: { isTemporary?: boolean }) => Promise<void>` | 显示面板；Promise 在 `sessionList` 就绪后 resolve（`loadRecentSessionOnMount` 时含当前会话初始化）。面板立即显示，可 `await` 后再读 `getChatHelper()?.session`。失败 reject 并触发 `sdk-error`（`apiName: 'init'`） |
| `hide` | `() => void` | 隐藏面板 |
| `handleShow` | `(sessionCode?: string) => Promise<void>` | 显示面板（内部方法，等同于 `show`） |
| `handleClose` | `() => void` | 关闭面板（内部方法，等同于 `hide`） |

::: warning 当前行为
`show(sessionCode, { isTemporary: true })` 的 `isTemporary` 目前**不会生效**，不会创建临时会话。需要临时会话时，先 `await show()`，再调用 `addNewSession({ name: '临时会话', isTemporary: true })`。
:::


### 消息操作

| 方法 | 类型 | 说明 |
| --- | --- | --- |
| `sendMessage` | `(message: string) => Promise<void>` | 编程式发送消息 |
| `stopGeneration` | `() => void` | 停止当前生成 |
| `setCiteText` | `(text: string) => void` | 设置引用文本 |
| `setInputContent` | `(value: string \| TagSchema) => void` | 整篇替换输入框，不发送、不清引用。与 ChatBot 相同。浮窗需先 `await show()`。自定义 `data.type` 见 [写入输入框标签](/demos/set-input-content) |
| `focusInput` | `() => void` | 聚焦输入框 |

### 快捷方式操作

| 方法 | 类型 | 说明 |
| --- | --- | --- |
| `selectShortcut` | `(shortcut: IShortcut, selectedText?: string) => void` | 选择快捷指令并显示表单，不会自动提交 |
| `sendShortcut` | `(shortcut: IShortcut, selectedText?: string) => Promise<void>` | 直接发送快捷指令（跳过表单） |

### 会话管理

| 方法 | 类型 | 说明 |
| --- | --- | --- |
| `addNewSession` | `(options?: CreateSessionOptions) => Promise<void>` | 新建会话 |
| `switchToSession` | `(sessionCode: string) => Promise<void>` | 切换到指定会话 |
| `updateSessionName` | `(sessionCode: string, newName: string) => Promise<void>` | 更新会话名称 |

### 容器控制

| 方法 | 类型 | 说明 |
| --- | --- | --- |
| `updatePosition` | `(x: number, y: number) => void` | 更新面板位置 |
| `updateSize` | `(w: number, h: number) => void` | 更新面板尺寸 |
| `updatePositionAndSize` | `(x: number, y: number, w: number, h: number) => void` | 同时更新位置和尺寸 |

::: warning 当前行为
`updatePosition` / `updateSize` / `updatePositionAndSize` 目前调用后面板**不会移动或改变尺寸**（组件内部状态未同步到拖拽容器）。如需控制位置与尺寸，请在挂载时通过 `default-left` / `default-top` / `default-width` / `default-height` 指定，示例见 [AIBlueking 浮窗 · 面板位置与尺寸](/demos/full-panel)。
:::


### Agent 信息（≥ v2.1.4-beta.14）

| 方法 | 类型 | 说明 |
| --- | --- | --- |
| `updateAgentInfo` | `() => Promise<IAgentInfo \| null>` | 主动刷新 agentInfo 并更新内部状态（如 shortcuts）；返回最新数据，失败返回 `null` |

### 错误上报（≥ v2.1.4-beta.25）

| 方法 | 类型 | 说明 |
| --- | --- | --- |
| `reportSdkError` | `(options: ReportSdkErrorOptions) => void` | 统一 SDK 错误出口；自动触发 `sdk-error` 事件并可选弹出 toast，同一 Error 实例去重避免重复上报。详见 [ReportSdkErrorOptions](/api/ai-blueking/types#reportsdkerroroptions) |

### 其他

| 方法 | 类型 | 说明 |
| --- | --- | --- |
| `getChatHelper` | `() => IChatHelper \| null` | 获取内部 chatHelper 实例 |

## Slots

| 插槽 | Scope | 说明 |
| --- | --- | --- |
| `welcome` | `{ openingRemark?, welcomeTitle? }` | 自定义空会话欢迎区（透传 ChatBot） |
| `message` | `ChatMessageSlotProps` | 自定义消息渲染。含 chat-x `MessageSlotProps`（工具栏回调已绑定当前消息）以及 `renderDefault()`。详见 [消息自定义渲染](/guide/core-features/custom-message-rendering) |
| `codeHeader` | `{ language, token }` | 自定义代码块头部；`token` 为该代码块的 markdown-it `Token[]`，代码原文取 `type === 'fence'` 项的 `content`。示例见 [消息自定义渲染](/demos/custom-message) |
| `headerLeft` | — | Header 标题区与右侧工具栏之间 |
| `headerActions` | — | Header 右侧工具栏自定义图标（历史/转人工之后、压缩/关闭之前）；与 `showHistoryIcon` 独立 |

## 浮窗面板

`AIBlueking` 以浮窗面板渲染，配合 `draggable` 可自由拖拽。文本选中弹窗由 `enablePopup` 控制（与 info `enableWordSelectionPopup` 联动），见 [内容引用 · AiSelection](/guide/core-features/content-referencing)。

```vue
<template>
  <AIBlueking
    ref="aiRef"
    url="/api/ai"
    enable-popup
    draggable
    :default-width="420"
    :default-height="600"
    :default-left="20"
    :default-top="20"
    teleport-to="body"
  />
</template>
```

### 浮窗相关 Props 说明

| 属性 | 说明 |
| --- | --- |
| `enablePopup` | 是否启用文本选中弹窗（AiSelection）；与 info `enableWordSelectionPopup` 联动 |
| `draggable` | 允许用户拖拽移动面板 |
| `teleportTo` | 将面板渲染到指定 DOM 节点下 |
| `defaultWidth` / `defaultHeight` | 面板初始尺寸 |
| `minWidth` | 主聊天区最小宽度，也是浮窗收起侧栏时的最小宽度（≥ v3.1.1，默认 400） |
| `defaultLeft` / `defaultTop` | 面板初始位置 |
| `miniPadding` | 面板距离视口边缘的最小距离 |
| `hideNimbus` | 隐藏悬浮球入口，需通过 `ref.show()` 控制显隐 |
| `nimbusSize` | 悬浮球大小：预设档位或像素直径（支持响应式更新） |
| `nimbusPosition` | 悬浮球相对视口边缘的位置（支持响应式更新；变更时重置竖向拖拽偏移，窗口 resize 保留偏移） |

## 会话管理

`enableChatSession` 默认 `true`，只控制 Header 的历史 / 新建会话入口（会话列表在历史下拉中，不是左侧侧边栏）。与 info `conversationSettings.enableChatSession` 联动：宿主或智能体任一为 `false` 则隐藏这些 icon。关掉后 `createSession`、`loadRecentSession` 和 `alwaysCreateNewSession` 仍会建立当前会话。

支持：

- 新建会话（会清空输入框引用内容）
- 切换会话
- 重命名会话
- 删除会话 / 批量删除

```vue
<template>
  <AIBlueking url="/api/ai" enable-chat-session />
</template>
```

## 与 ChatBot 的关系

`AIBlueking` 内部使用了 `ChatBot` 组件，并在其基础上增加了以下能力：

| 能力 | ChatBot | AIBlueking |
| --- | --- | --- |
| 核心聊天功能 | ✅ | ✅ |
| 浮窗面板 | ❌ | ✅ |
| 拖拽 / 缩放 | ❌ | ✅ |
| 悬浮球入口 | ❌ | ✅ |
| 会话管理侧边栏 | ❌（业务自建列表） | ✅（Header 历史下拉） |
| Header / 侧栏开关 | ❌（须业务 Header + `v-model:asideCollapsed`） | ✅（`AIHeader`，`showAsideToggle`） |
| Teleport 渲染 | ❌ | ✅ |
| 文本选中弹窗 | ❌ | ✅ |

如果你只需要嵌入一个聊天区域，推荐使用更轻量的 [ChatBot](./chatbot.md) 组件，并按 [业务 Header](/guide/integration-modes/chatbot-embedded#业务-header会话名称--侧栏开关) 自行补会话名与侧栏开关。
