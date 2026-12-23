---
name: LoadingMessage 加载消息
slug: loading-message
kind: component
domain: message
description: 消息列表中的加载占位，默认使用 AiLoading，也支持默认插槽覆盖。
aiSummary: >
  消息列表中的加载占位，默认使用 AiLoading，也支持默认插槽覆盖。
  源码位置：src/components/chat-message/loading-message/loading-message.vue。
relatedComponents:
  - slug: message-container
    relation: 渲染 useMessageGroup 追加的 Loading 消息组
  - slug: message-render
    relation: role 为 loading 时由 MessageRender 渲染
  - slug: ai-loading
    relation: 内部使用 AiLoading 基础组件
sinceVersion: 0.0.20
exportStatus: internal
---

<script lang="ts" setup>
  import LoadingMessageComp from '../../../src/components/chat-message/loading-message/loading-message.vue'
</script>

# LoadingMessage 加载中消息

## 源码事实

- **源码位置**：`src/components/chat-message/loading-message/loading-message.vue`
- **能力域**：消息系统
- **能力说明**：消息列表中的加载占位，默认使用 AiLoading，也支持默认插槽覆盖。

> `LoadingMessage` **未**从包入口导出。接入方可通过 `MessageRender` 渲染 `role: 'loading'` 的消息。下文 `LoadingMessageComp` 为文档站内部示例。

加载等待状态组件：`AiLoading`（18px）+ 默认文案「请求中...」。可通过默认插槽自定义文案。

> 使用 `ChatContainer` 时，组件已调用 `useMessageGroup` 生成等待占位。独立使用 `MessageContainer` 时需传入分组结果 `messageGroups`。

## 渲染效果

<div class="demo">
  <LoadingMessageComp />
</div>

## 基础用法

组件无 Props。文档站内部示例：

```vue
<template>
  <LoadingMessageComp />
</template>
```

消费方经 `MessageRender`：

```vue
<template>
  <MessageRender
    :message="{
      id: 'loading',
      messageId: '',
      role: MessageRole.Loading,
      content: '',
      status: MessageStatus.Pending,
    }"
  />
</template>

<script setup lang="ts">
  import { MessageRender, MessageRole, MessageStatus } from '@blueking/chat-x';
</script>
```

<div class="demo">
  <LoadingMessageComp />
</div>

## 自定义加载文案

通过默认插槽覆盖「请求中...」：

```vue
<template>
  <!-- 文档站内部示例 -->
  <LoadingMessageComp>正在思考中，请稍候...</LoadingMessageComp>
</template>
```

<div class="demo">
  <LoadingMessageComp>正在思考中，请稍候...</LoadingMessageComp>
</div>

## 动画说明

`LoadingMessage` 内部使用 `AiLoading` 组件（18px），由两层动画叠加：

| 图层       | 动画                                | 周期 |
| ---------- | ----------------------------------- | ---- |
| 旋转渐变环 | `rotate(0 → 360deg)`，线性          | 0.8s |
| 脉冲星形   | `scale(0.5 → 1 → 0.5)`，ease-in-out | 0.8s |

颜色均使用线性渐变：`#235DFA`（蓝）→ `#8A77EC`（紫）→ `#EB8CEC`（粉）。

## 自动追加 Loading 组

非分享模式下，`useMessageGroup` 在末条用户消息后自动追加 Loading 组。如果该消息仍在等待确认（`loading: true`），只显示[用户气泡内的等待图标](/components/message/user-message#单条消息等待确认)。

```typescript
// use-message-group.ts（简化）
const last = messages.at(-1);
const shouldAppendLoading =
  last?.role === MessageRole.User && !last.loading && renderMode !== RenderMode.Share;

if (shouldAppendLoading) {
  list.push({
    messages: [
      {
        role: MessageRole.Loading,
        content: '',
        status: MessageStatus.Pending,
        id: '__loading__',
        messageId: '',
      },
    ],
    type: MessageRole.Loading,
  });
}
```

- 下一条 AI 消息到来后，末尾不再是 user，Loading 组自动消失
- **分享预览**（`renderMode === RenderMode.Share`）**不会**注入 Loading，避免分享页出现「请求中」占位
- `ChatContainer` 还会按[目标状态和历史消息](/composables/use-message-group#goal-消息与等待占位)过滤多余的自动占位。`pendingSteers` 中的待采纳输入单独展示，不会触发分组

**触发示例**：

```vue
<template>
  <MessageContainer
    :messages="messages"
    :message-groups="messageGroups"
    :message-status="messageStatus"
  />
</template>

<script setup lang="ts">
  import { computed, ref } from 'vue';
  import { MessageContainer, MessageRole, MessageStatus, useMessageGroup, type Message } from '@blueking/chat-x';

  const messageStatus = ref(MessageStatus.Pending);

  const messages = ref<Message[]>([
    {
      id: '1',
      messageId: '1',
      role: MessageRole.User,
      content: '请帮我写一段 Vue 3 组合式 API 的示例代码',
      status: MessageStatus.Complete,
    },
  ]);

  const { messageGroups } = useMessageGroup({
    messages: computed(() => messages.value),
    selectedUserMessages: ref<Message[]>(),
  });
</script>
```

## 注意事项

- **无 Props**：`LoadingMessage` 组件内部没有 `defineProps`，`MessageRender` 向其传入 message 对象的字段均被忽略
- **默认插槽**：可通过默认插槽自定义加载文案，未传入时显示内置的 "请求中..."
- **i18n 支持**：默认文案 "请求中..." 通过内置 `t()` 函数处理，英文环境自动显示 "Requesting..."
- **选择模式**：`MessageContainer` 开启 `enableSelection` 时，Loading 消息组不显示复选框
- **分享模式**：`renderMode === RenderMode.Share` 时不自动注入 Loading
- **自动生命周期**：Loading 组随消息列表变化自动插入/移除，无需手动控制

## API

### Props

组件无 Props。

> `MessageRender` 渲染 `role: 'loading'` 消息时会传入 message 对象字段，但 `LoadingMessage` 内部无 `defineProps`，所有传入字段均被忽略。

### Slots

| 插槽名  | 说明                                            |
| ------- | ----------------------------------------------- |
| default | 自定义加载文案，默认内容为 i18n 文案"请求中..." |

## 类型定义

```typescript
import { MessageRole, MessageStatus } from '@blueking/chat-x';

// useMessageGroup 自动追加的 Loading 消息
type LoadingMessageData = {
  id: '__loading__';
  uid: string;
  messageId: '';
  role: MessageRole.Loading; // 'loading'
  content: '';
  status: MessageStatus.Pending;
};
```

## 使用场景

- 等待 AI 响应时，由 `useMessageGroup` 追加占位，`MessageContainer` 负责渲染
- 自定义聊天布局中，可向 `MessageRender` 传入 `role: 'loading'` 的消息
- **自定义文案**：通过默认插槽传入自定义加载提示文案，满足不同业务场景的文案需求

## 关联组件

- [MessageContainer](/components/setup/message-container) — 渲染加载组
- [MessageRender](/components/message/message-render) — loading 角色派发
- [AiLoading](/components/helper/ai-loading) — 内部动画组件
