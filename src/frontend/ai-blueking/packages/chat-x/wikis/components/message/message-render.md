---
name: MessageRender 消息渲染器
slug: message-render
kind: component
domain: message
description: 按 message.role 分发到用户、助手、工具、推理、活动、中断等消息组件。
aiSummary: >
  按 message.role 分发到用户、助手、工具、推理、活动、中断等消息组件。
  源码位置：src/components/chat-message/message-render/message-render.vue。
relatedComponents:
  - slug: message-container
    relation: 在 MessageContainer 中按组调用以渲染每条消息
  - slug: assistant-message
    relation: role 为 assistant 时渲染 AI 回复与工具调用
  - slug: user-message
    relation: role 为 user 时渲染用户消息
  - slug: interrupt-message
    relation: role 为 interrupt 时渲染 InterruptMessageRender
sinceVersion: 0.0.20
---

<script lang="ts" setup>
  import { ref } from 'vue';
  import MessageRenderComp from '../../../src/components/chat-message/message-render/message-render.vue'

  const assistantMsg = {
    id: '1',
    messageId: 1,
    role: 'assistant',
    content: `## Vue 3 组合式 API

**组合式 API（Composition API）** 是 Vue 3 引入的一种新方式，让你可以用函数的形式组织组件逻辑。

核心优势：

- 更好的逻辑复用（自定义 Composable）
- 更清晰的代码组织
- 完整的 TypeScript 类型推断

\`\`\`typescript
import { ref, computed } from 'vue';

export function useCounter(initialValue = 0) {
  const count = ref(initialValue);
  const double = computed(() => count.value * 2);

  function increment() {
    count.value++;
  }

  return { count, double, increment };
}
\`\`\`
`,
    status: 'complete',
  };

  const assistantStreamingMsg = ref({
    id: '2',
    messageId: 2,
    role: 'assistant',
    content: '正在为你生成答案，请稍候...',
    status: 'streaming',
  });

  const assistantErrorMsg = {
    id: '3',
    messageId: 3,
    role: 'assistant',
    content: '抱歉，生成回答时发生了错误，请重试。',
    status: 'error',
  };

  const userMsg = {
    id: '4',
    messageId: 4,
    role: 'user',
    content: '你好，请帮我解释一下什么是 Vue 3 的组合式 API',
    status: 'complete',
  };

  const infoMsg = {
    id: '5',
    messageId: 5,
    role: 'info',
    content: '以下是新的对话',
    status: 'complete',
  };

  const reasoningMsg = {
    id: '6',
    messageId: 6,
    role: 'reasoning',
    content: [
      '用户询问的是 Vue 3 的组合式 API，这是一个前端框架的核心概念...',
      '需要从以下几个方面解释：1. 什么是组合式 API；2. 与选项式 API 的区别；3. 核心函数介绍',
      '补充代码示例会更清晰直观，选择 useCounter 作为示例...',
    ],
    status: 'complete',
    duration: 3200,
  };

  const toolMsg = {
    id: '7',
    messageId: 7,
    role: 'tool',
    content: JSON.stringify({
      result: 'success',
      data: {
        city: '北京',
        temperature: 22,
        humidity: 45,
        weather: '晴',
        wind: '东北风 3 级',
      },
    }, null, 2),
    status: 'complete',
    toolCallId: 'call_weather_001',
    duration: 1200,
  };

  const activityMsg = {
    id: '8',
    messageId: 8,
    role: 'activity',
    content: {
      content: '从知识库检索到 Vue 3 组合式 API 相关文档',
      referenceDocument: [
        { name: 'Vue 3 官方文档 - 组合式 API 简介', url: 'https://cn.vuejs.org/guide/extras/composition-api-faq.html', originFile: 'composition-api-faq.html' },
        { name: 'Vue 3 迁移指南', url: 'https://v3-migration.vuejs.org/zh/', originFile: 'migration.html' },
      ],
    },
    status: 'complete',
    activityType: 'knowledge_rag',
  };

  const loadingMsg = {
    id: '9',
    messageId: 9,
    role: 'loading',
    content: '',
    status: 'pending',
  };

  const handleAction = async (tool) => {
    console.log('消息操作:', tool.id, tool);
  };
</script>

# MessageRender 消息渲染器

## 源码事实

- **源码位置**：`src/components/chat-message/message-render/message-render.vue`
- **能力域**：消息系统
- **能力说明**：按 `message.role` 分发到用户、助手、工具、推理、活动、中断等消息组件。

> **导出说明**：`MessageRender` **已**从 `@blueking/chat-x` 包入口导出，消费方可直接 import。下文 `MessageRenderComp` 为文档站相对路径 demo，与包入口行为一致。

统一的消息渲染入口，通过 `message.role` 派发到对应子组件；由单个 `computed` 完成，无额外状态。

## 渲染架构

```
MessageRender
│
├── props.message.role
│     │
│     ├── 'user'       → UserMessage（转发 message + onAction / onInputConfirm /
│     │                               onShortcutConfirm / messageToolsStatus / tippyOptions）
│     │
│     ├── 'assistant'  → AssistantMessage（转发 message + default slot）
│     │                    └── default slot 默认回退到 ContentRender
│     │
│     ├── 'info'       → InfoMessage（转发 message + onForkSourceClick）
│     ├── 'reasoning'  → ReasoningMessage（转发 message）
│     ├── 'tool'       → ToolMessage（转发 message）
│     ├── 'activity'   → ActivityMessage（转发 message + onInterruptResume）
│     ├── 'loading'    → LoadingMessage（转发 message）
│     ├── 'interrupt'  → InterruptMessageRender（转发 message + onInterruptResume）
│     │
│     └── 其他 / 未知   → null（不渲染任何内容）
```

> **重要**：`onAction`、`onInputConfirm`、`onShortcutConfirm`、`messageToolsStatus`、`tippyOptions` 这五个 prop **只转发给 `UserMessage`**。`AssistantMessage` 的工具栏由 `MessageContainer` 的 `MessageTools` 组件管理，`MessageRender` 不负责传递。

## 基础用法

```vue
<template>
  <MessageRender
    :message="message"
    :on-action="handleAction"
  />
</template>

<script setup lang="ts">
  import { MessageRender, MessageRole, MessageStatus, type Message, type IToolBtn } from '@blueking/chat-x';

  const message = {
    id: '1',
    messageId: '1',
    role: MessageRole.Assistant,
    content: '你好！我是 AI 助手，有什么可以帮你的吗？',
    status: MessageStatus.Complete,
  };

  const handleAction = async (tool: IToolBtn) => {
    console.log('消息操作:', tool.id);
  };
</script>
```

**渲染效果**

<div class="demo">
  <MessageRenderComp :message="assistantMsg" :on-action="handleAction" />
</div>

## 各角色消息

### 用户消息（user）

`onAction`、`onInputConfirm`、`onShortcutConfirm`、`messageToolsStatus` 在此角色下生效。

```vue
<script setup lang="ts">
  import { MessageRole, MessageStatus, type Message, type IToolBtn, type TagSchema } from '@blueking/chat-x';

  const message = {
    id: '1',
    messageId: '1',
    role: MessageRole.User,
    content: '你好，请帮我解释一下什么是 Vue 3 的组合式 API',
    status: MessageStatus.Complete,
  };

  const handleAction = async (tool: IToolBtn) => {
    console.log('用户消息操作:', tool.id); // delete / copy 等
  };
  const handleInputConfirm = async (content: Message['content'], docSchema: TagSchema) => {
    console.log('编辑确认:', content);
  };
  const handleShortcutConfirm = async (formModel: Record<string, unknown>) => {
    console.log('快捷指令提交:', formModel);
  };
</script>
```

**渲染效果**

<div class="demo">
  <MessageRenderComp :message="userMsg" :on-action="handleAction" />
</div>

### AI 助手消息（assistant）

`message` 中的全部字段（含 `toolCalls`）直接透传给 `AssistantMessage`。

```vue
<script setup lang="ts">
  import { MessageRole, MessageStatus } from '@blueking/chat-x';

  const message = {
    id: '2',
    messageId: '2',
    role: MessageRole.Assistant,
    content: `## Vue 3 组合式 API\n\n**组合式 API** 是 Vue 3 引入的一种新方式...`,
    status: MessageStatus.Complete,
  };
</script>
```

**渲染效果**

<div class="demo">
  <MessageRenderComp :message="assistantMsg" :on-action="handleAction" />
</div>

### 信息消息（info）

`content` 为字符串或字符串数组，渲染居中虚线分隔条。`property.fork_info` 存在时渲染为分支会话的「从其他会话中继续」分隔线，点击回调 `onForkSourceClick(forkInfo)`（详见 [InfoMessage](/components/message/info-message#分支会话分叉点)）。

<div class="demo">
  <MessageRenderComp :message="infoMsg" />
</div>

### 推理消息（reasoning）

`content` 为字符串数组，`duration` 为推理耗时（毫秒）。

<div class="demo">
  <MessageRenderComp :message="reasoningMsg" />
</div>

### 工具调用结果（tool）

在 `MessageContainer` 中通常不独立渲染（被注入到 AssistantMessage），单独使用时如下：

<div class="demo">
  <MessageRenderComp :message="toolMsg" />
</div>

### 活动消息（activity）

<div class="demo">
  <MessageRenderComp :message="activityMsg" />
</div>

### 加载消息（loading）

由 `MessageContainer` 自动注入，无需手动使用。

<div class="demo">
  <MessageRenderComp :message="loadingMsg" />
</div>

## 消息状态

### 流式输出（streaming）

`status: 'streaming'` 时，默认回退的 `ContentRender` / `MarkdownContent` 会按流式规则补全未闭合语法；内容由外部逐步追加：

```vue
<script setup lang="ts">
  import { ref } from 'vue';
  import { MessageRole, MessageStatus, type Message } from '@blueking/chat-x';

  const message = ref<Message>({
    id: '1',
    messageId: '1',
    role: MessageRole.Assistant,
    content: '',
    status: MessageStatus.Streaming,
  });

  // 模拟流式输出：逐步追加内容
  const chunks = ['正在', '为你', '生成', '答案...'];
  let i = 0;
  const timer = setInterval(() => {
    if (i < chunks.length) {
      message.value.content += chunks[i++];
    } else {
      message.value.status = MessageStatus.Complete;
      clearInterval(timer);
    }
  }, 300);
</script>
```

**渲染效果**

<div class="demo">
  <MessageRenderComp :message="assistantStreamingMsg" />
</div>

### 错误状态（error）

```vue
<script setup lang="ts">
  import { MessageRole, MessageStatus } from '@blueking/chat-x';

  const message = {
    id: '1',
    messageId: '1',
    role: MessageRole.Assistant,
    content: '抱歉，生成回答时发生了错误，请重试。',
    status: MessageStatus.Error,
  };
</script>
```

**渲染效果**

<div class="demo">
  <MessageRenderComp :message="assistantErrorMsg" :on-action="handleAction" />
</div>

## 自定义内容渲染（default slot）

`default` slot **仅对 `role: 'assistant'` 生效**，用于替换默认的 `ContentRender`。

未提供 slot 时，内部回退为：

```ts
h(ContentRender, { content: message.content || '', status: message.status }, /* codeHeader */)
```

自定义 slot 时，运行时参数来自 `AssistantMessage` 的 `v-bind`，**仅保证 `{ content }`**。需要 `status` 时请从外层 `message.status` 读取（不要依赖 slot 内的 `status`）。

```vue
<template>
  <MessageRender :message="message">
    <template #default="{ content }">
      <MyMarkdownRenderer
        :content="content"
        :streaming="message.status === 'streaming'"
      />
    </template>
  </MessageRender>
</template>
```

| 参数      | 类型     | 说明                         |
| --------- | -------- | ---------------------------- |
| `content` | `string` | 消息内容（运行时保证）       |

## 与 MessageContainer / ChatContainer 配合

自定义 `ChatContainer` 的 `#message` 时，插槽参数包含 `message` / `messageToolsStatus` / `onInterruptResume` / `onForkSourceClick` 等。用户消息工具相关回调需由外层自行绑定透传，否则删除/编辑/复制会失效（AI 消息工具栏在 `MessageContainer` 内渲染，不受 `#message` 影响）：

```vue
<template>
  <ChatContainer
    :messages="messages"
    :message-status="messageStatus"
    :on-agent-action="handleAgentAction"
    :on-user-action="handleUserAction"
    :common-tippy-options="commonTippyOptions"
  >
    <template #message="{ message, messageToolsStatus, onInterruptResume, onForkSourceClick }">
      <MessageRender
        :message="message"
        :message-tools-status="messageToolsStatus"
        :on-action="handleUserAction"
        :on-input-confirm="(content, docSchema) => handleUserInputConfirm(message, content, docSchema)"
        :on-shortcut-confirm="formModel => handleUserShortcutConfirm(message, formModel)"
        :tippy-options="commonTippyOptions"
        :on-interrupt-resume="onInterruptResume"
        :on-fork-source-click="onForkSourceClick"
      >
        <template
          v-if="message.role === 'assistant'"
          #default="{ content }"
        >
          <MyCustomContent
            :content="content"
            :status="message.status"
          />
        </template>
        <template #codeHeader="{ language, token }">
          <MyCodeActions
            :language="language"
            :token="token"
          />
        </template>
      </MessageRender>
    </template>
  </ChatContainer>
</template>
```

## API

### Props

| 属性名             | 类型                                                                       | 默认值 | 说明                                              |
| ------------------ | -------------------------------------------------------------------------- | ------ | ------------------------------------------------- |
| message            | `Partial<Message>`                                                         | —      | **必填**，消息对象，`role` 字段决定渲染哪个子组件 |
| features | `MessageContainerFeatures` | — | 转发给 `UserMessage`，控制用户消息操作与历史编辑 |
| messageTools       | `IToolBtn[]`                                                               | —      | 自定义用户消息工具组；**仅转发给 `UserMessage`**  |
| messageToolsStatus | `MessageToolsStatus`                                                       | —      | 工具按钮状态；**仅转发给 `UserMessage`**          |
| onAction           | `(tool: IToolBtn) => Promise<string[] \| void> \| string[] \| void`        | —      | 工具操作回调；**仅转发给 `UserMessage`**          |
| onForkSourceClick  | `(forkInfo: MessageForkInfo) => Promise<void> \| void`                     | —      | 分支会话分叉点分隔线点击回调（支持返回 Promise 展示 loading）；**仅转发给 `InfoMessage`** |
| onInputConfirm     | `(content: UserMessage['content'], docSchema: TagSchema) => Promise<void>` | —      | 用户编辑确认回调；**仅转发给 `UserMessage`**      |
| onInterruptResume  | `(payload: InterruptResume, interrupt?: Interrupt) => Promise<void>`         | —      | 中断 / FlowAgent 节点操作回调；转发给 `InterruptMessageRender` 与 `ActivityMessage`（后者仅 `flow_agent` 子组件消费） |
| onShortcutConfirm  | `(formModel: Record<string, unknown>) => Promise<void>`                    | —      | 用户快捷指令提交回调；**仅转发给 `UserMessage`**  |
| tippyOptions       | `Partial<Omit<TippyOptions, 'getReferenceClientRect' \| 'triggerTarget'>>` | —      | 自定义 Tippy 配置；**仅转发给 `UserMessage`**     |

### Slots

| 插槽名           | 参数                                   | 说明                                                                                                    |
| ---------------- | -------------------------------------- | ------------------------------------------------------------------------------------------------------- |
| answeredQuestion | `{ item, index, status }`              | 自定义 UserQuestion 已回答回显，透传给 InterruptMessageRender → UserQuestionAnsweredCard 的 `#answer`   |
| codeHeader       | `{ language: string; token: Token[] }` | 代码块头部自定义操作区域，透传给 ContentRender → MarkdownContent → CodeContent；**仅对 assistant 生效** |
| default          | `{ content: string }`                  | 替换 AssistantMessage 内容区；**仅对 assistant 生效**；运行时仅保证 `content`（`status` 请读外层 message） |

## 消息类型映射

| `MessageRole` | 渲染组件           | prop 路由                                                                                               | 说明                  |
| ------------- | ------------------ | ------------------------------------------------------------------------------------------------------- | --------------------- |
| `user`        | `UserMessage`      | `message` + `onAction` + `onInputConfirm` + `onShortcutConfirm` + `messageTools` + `messageToolsStatus` + `tippyOptions` | 用户发送的消息        |
| `assistant`   | `AssistantMessage` | `message` + `default slot`                                                                              | AI 助手回复消息       |
| `info`        | `InfoMessage`      | `message` + `onForkSourceClick`                                                                         | 系统信息 / 会话分隔符 / 分支会话分叉点 |
| `reasoning`   | `ReasoningMessage` | `message`                                                                                               | AI 思考过程（可折叠） |
| `tool`        | `ToolMessage`      | `message`                                                                                               | 工具调用返回结果      |
| `activity` | `ActivityMessage` | `message` + `onInterruptResume` | [单轮初始化进度](./activity-message.md#单轮初始化进度)、知识检索、引用文档、FlowAgent 执行（节点重试 / 跳过）和普通任务步骤。显式目标由 [ChatContainer](/components/setup/goal-mode) 展示 |
| `loading`     | `LoadingMessage`   | `message` | 等待响应的加载占位 |
| `interrupt`   | `InterruptMessageRender` | `message` + `onInterruptResume`                                                                         | human-in-the-loop 中断 |
| 其他 / 未知   | —                  | —                                                                                                       | 返回 `null`，不渲染   |

## 类型定义

```typescript
import { MessageRole, MessageStatus, MessageToolsStatus, type Message, type IToolBtn } from '@blueking/chat-x';

// MessageRole / MessageStatus 完整枚举见 ../../types/constants
// MessageToolsStatus：Disabled | Hidden（仅转发给 UserMessage）
```

> `MessageRole` / `MessageStatus` 完整取值见 [常量枚举](../../types/constants)。

## 关联组件

- [MessageContainer](/components/setup/message-container) — 内部按组调用以渲染每条消息
- [AssistantMessage](/components/message/assistant-message) — assistant 角色派发目标
- [UserMessage](/components/message/user-message) — user 角色派发目标
- [InterruptMessage 中断消息](/components/agent/interrupt-message) — interrupt 角色派发目标
- [ToolApprovalCard 审批卡片](/components/agent/tool-approval-card) — AI Dev 审批中断子卡片
