---
name: SteerPendingList 改道待插入列表
slug: steer-pending-list
kind: component
domain: input
description: 运行中已提交、尚未被后端吸收的 Agent Steering 指令列表，挂在输入框上方。
aiSummary: >
  展示 pendingSteers：每行方向图标 + 可选附件图标 + 单行截断文本，失败条目可选提供重试与移除。
  最多同时露出 5 行，超出滚动。空列表不渲染。
  源码位置：src/components/chat-input/steer-pending-list/steer-pending-list.vue。
relatedComponents:
  - slug: chat-container
    relation: 普通对话在输入框上方展示待采纳输入。目标模式使用消息末尾的气泡。
  - slug: chat-input
    relation: 列表贴在输入框上方，与输入区同宽
  - slug: file-icon
    relation: 附件条目用 FileIcon 展示类型
sinceVersion: 3.2.0
---

<script lang="ts" setup>
  import SteerPendingListComp from '../../../src/components/chat-input/steer-pending-list/steer-pending-list.vue'
  import { MessageContentType } from '../../../src/ag-ui/types'

  const demoItems = [
    { messageId: 's1', content: 'ToB 改成 ToC' },
    {
      messageId: 's2',
      content: [
        { type: MessageContentType.Binary, mimeType: 'image/png', filename: 'design.png' },
        { type: MessageContentType.Text, text: '按这张图改口径' },
      ],
    },
    { messageId: 's3', content: [{ type: MessageContentType.Binary, mimeType: 'application/pdf', filename: 'spec.pdf' }] },
  ];
</script>

# SteerPendingList 改道待插入列表

> **能力域**：输入交互 ｜ **源码**：`src/components/chat-input/steer-pending-list/steer-pending-list.vue`

运行中已提交、尚未被后端吸收的 Agent Steering 指令列表。普通对话下，[ChatContainer](/components/setup/chat-container) 在 `pendingSteers` 非空时将列表挂到输入框 `#interrupt` 槽。目标模式下，待采纳的输入在消息末尾显示为带等待图标的[用户气泡](/components/message/user-message#单条消息等待确认)。

等待插入的指令只读，由业务层在收到吸收回执后移除。失败条目提供 `retry` 时，以 BKUI 危险色 `#ea3636` 显示「发送失败」，并显示「重试」按钮。提供 `dismiss` 时还会显示「移除」。设置 `retryDisabled` 后，「重试」变灰且无法点击，「移除」仍可用。

在 ai-blueking 的 ChatBot 中，流程智能体（`agent_type=flow`）不显示此列表。生成中即使输入了内容，也只显示停止按钮。

## 核心能力

- **只读行**：方向图标 + 可选附件图标 + 单行文本（过长省略，`title` 展示全文）
- **附件回退**：`content` 为多段时拼文本；纯附件则展示文件名，图片用 `FileIcon` 的 png 类型
- **高度上限**：最多露出 5 行（`5 × 36px`），超出在列表内滚动
- **空态**：`items` 为空时不渲染任何 DOM

## 基础用法

```vue
<template>
  <SteerPendingList :items="pendingSteers" />
</template>

<script setup lang="ts">
  import { SteerPendingList, type SteerPendingItem } from '@blueking/chat-x';

  const pendingSteers: SteerPendingItem[] = [{ messageId: 's1', content: 'ToB 改成 ToC' }];
</script>
```

<div class="demo">
  <SteerPendingListComp :items="demoItems" />
</div>

配合 [ChatContainer](/components/setup/chat-container) 时只需传入 `pendingSteers`，不必再手写本组件：

```vue
<ChatContainer
  :pending-steers="pendingSteers"
  send-while-streaming
/>
```

## API

### Props

| 属性名 | 类型                 | 默认值 | 说明                                                                 |
| ------ | -------------------- | ------ | -------------------------------------------------------------------- |
| items  | `SteerPendingItem[]` | `[]`   | 待插入指令；`messageId` 作行 key，`content` 与用户消息 `content` 同形 |
| retryDisabled | `boolean` | `false` | 禁用失败条目的重试，不影响移除 |

### 类型

```typescript
interface SteerPendingItem {
  content: UserMessage['content']; // string 或 Text / Binary 内容段数组
  messageId: string;
  property?: Pick<NonNullable<UserMessage['property']>, 'goal_mode'>; // 目标模式下待采纳气泡的展示标记
  retry?: () => void | Promise<void>;
  dismiss?: () => void;
}
```
