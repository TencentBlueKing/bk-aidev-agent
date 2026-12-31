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
    relation: 等待首包或初始化时展示 Loading 消息组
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

> **导出说明**：`LoadingMessage` **未**从包入口导出。消费方经 `MessageRender`（`role: 'loading'`）或由 `MessageContainer` 自动注入。下文 `LoadingMessageComp` 为文档站内部示例。

加载等待状态组件：`AiLoading`（18px）+ 默认文案「请求中...」。可通过默认插槽自定义文案。

> **提示**：通常**不需要手动使用**，`MessageContainer` / `useMessageGroup` 会在满足条件时自动注入。

## 渲染效果

<div class="demo">
  <LoadingMessageComp />
</div>

## 基础用法

文档站内部示例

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

## 在 MessageContainer 中的自动注入

`useMessageGroup` 根据生成状态和最后一条消息决定加载行的内容。分享预览中隐藏加载行。

| 最后一条消息 | 展示效果 |
| --- | --- |
| `user` | 仅 `generating` 为 `true` 时添加普通占位，显示「请求中...」并贴底 |
| `activity` 且 `activityType` 为 `run.initialization` | [单轮初始化进度](./activity-message.md#单轮初始化进度)原地更新文案，保留用户的滚动位置 |
| 其他消息 | 移除加载行 |

**触发示例**：

```vue
<template>
  <MessageContainer
    :messages="messages"
    :message-groups="messageGroups"
    :message-status="messageStatus"
    :on-agent-action="handleAgentAction"
  />
</template>

<script setup lang="ts">
  import { computed, ref } from 'vue';
  import { type Message, MessageContainer, MessageRole, MessageStatus, useMessageGroup } from '@blueking/chat-x';

  const messageStatus = ref(MessageStatus.Pending);

  // 正在等待首包，且最后一条是 user 消息。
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
    generating: computed(() => messageStatus.value === MessageStatus.Pending),
    messages: computed(() => messages.value),
    selectedUserMessages: ref([]),
  });
  const handleAgentAction = async () => {};
</script>
```

## 注意事项

- **默认插槽**：可通过默认插槽自定义加载文案，未传入时显示内置的 "请求中..."
- **i18n 支持**：默认文案 "请求中..." 通过内置 `t()` 函数处理，英文环境自动显示 "Requesting..."
- **选择模式**：`MessageContainer` 开启 `enableSelection` 时，Loading 消息组不显示复选框
- **分享模式**：`renderMode === RenderMode.Share` 时不自动注入 Loading
- **自动生命周期**：普通占位随 `generating` 和消息列表变化自动插入或移除

## API

### Props

| 内部属性 | 默认值 | 说明 |
| --- | --- | --- |
| `autoScroll` | `true` | 挂载时贴底并恢复跟随。初始化进度设为 `false` |
| `stopLoading` | `false` | 暂停图标动画，保留当前文案 |

### Slots

| 插槽名  | 说明                                            |
| ------- | ----------------------------------------------- |
| default | 自定义加载文案，默认内容为 i18n 文案"请求中..." |

## 类型定义

```typescript
import { MessageRole, MessageStatus } from '@blueking/chat-x';

// MessageContainer 自动注入的 Loading 消息结构
type LoadingMessageData = {
  id: '__loading__';
  messageId: '';
  role: MessageRole.Loading; // 'loading'
  content: '';
  status: MessageStatus.Pending;
};

enum MessageRole {
  Loading = 'loading',
  // ...
}
```

## 使用场景

- **等待 AI 响应**：用户消息发出后、AI 首个 token 到达前的过渡状态，由 `MessageContainer` 自动管理
- **手动控制场景**：在自定义聊天布局中手动展示加载态（直接引入即可，无需任何配置）
- **自定义文案**：通过默认插槽传入自定义加载提示文案，满足不同业务场景的文案需求

## 关联组件

- [MessageContainer](/components/setup/message-container) — 自动注入加载组
- [MessageRender](/components/message/message-render) — loading 角色派发
- [AiLoading](/components/helper/ai-loading) — 内部动画组件
