---
name: SteerPendingList 改道待插入列表
slug: steer-pending-list
kind: component
domain: input
description: 在输入框上方展示已提交、待采纳的补充输入，支持重试和移除。
aiSummary: >
  通过 items 传入待采纳输入，支持文本和附件。条目可提供 retry 和 dismiss 回调。
  最多同时露出 5 行，超出滚动。空列表不渲染。
  源码位置：src/components/chat-input/steer-pending-list/steer-pending-list.vue。
relatedComponents:
  - slug: chat-container
    relation: 普通对话在输入框上方展示待采纳列表，有当前目标时改在消息区末尾展示气泡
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

将待采纳的补充输入传给 `items`。

条目提供 `retry` 时显示「发送失败」和「重试」，提供 `dismiss` 时显示「移除」。

每条输入显示一行文本，只有附件时显示文件名。列表超过 5 行时可滚动，空列表自动隐藏。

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

使用 [ChatContainer](/components/setup/chat-container) 时，将列表传给 `pendingSteers`。普通对话在输入框上方显示 `SteerPendingList`。有当前目标时，待采纳输入改为消息区末尾的用户气泡，同样支持重试和移除。收到正式消息后，将其写入 `messages` 并移除对应的待采纳项。

```vue
<ChatContainer
  v-model="input"
  :messages="messages"
  :pending-steers="pendingSteers"
/>
```

## API

### Props

| 属性名 | 类型                 | 默认值 | 说明                                                                 |
| ------ | -------------------- | ------ | -------------------------------------------------------------------- |
| items  | `SteerPendingItem[]` | `[]` | 待采纳的补充输入。每条使用唯一的 `messageId`，`content` 与用户消息同形 |
| retryDisabled | `boolean` | `false` | 禁用失败条目的重试按钮 |

### 类型

```typescript
interface SteerPendingItem {
  content: UserMessage['content']; // string 或 Text / Binary 内容段数组
  messageId: string;
  property?: Pick<NonNullable<UserMessage['property']>, 'goal_mode'>;
  retry?: () => void | Promise<void>;
  dismiss?: () => void;
}
```
