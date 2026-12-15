---
name: RecommendedQuestions 推荐问题
slug: recommended-questions
kind: component
domain: feedback
description: 展示最多三个推荐问题，选择后通过 select 事件返回问题文本。
aiSummary: >
  RecommendedQuestions 接收 questions 字符串数组，过滤空白后按顺序展示前三项。
  选择后触发 select，由使用方决定如何处理。ChatContainer 可通过 getRecommendedQuestions 自动获取推荐并发送选中的问题。
  源码位置：src/components/ai-questions/recommended-questions.vue。
relatedComponents:
  - slug: chat-container
    relation: 在最后一轮回答结束后获取推荐并处理发送
  - slug: message-container
    relation: 通过 afterLastTurn 插槽在最后一轮下方展示推荐
---

<script setup lang="ts">
  import { ref } from 'vue';
  import RecommendedChatDemo from '../../../playground/recommended-questions-demo.vue';
  import RecommendedQuestionsDemo from '../../../src/components/ai-questions/recommended-questions.vue';

  const questions = ['最近 7 天有哪些故障？', '查看当前空间的故障列表', '哪些告警还没有恢复？'];
  const selected = ref('');
</script>

# RecommendedQuestions 推荐问题

启用「问题推荐」后，最后一轮 AI 回答下方最多显示 3 个问题。用户点击其中一个即可发起追问。

在 [ChatContainer](/components/setup/chat-container#推荐问题) 中，传入 `getRecommendedQuestions` 和 `onSendMessage`，并用 `messageStatus` 标记整轮生成状态。已有问题列表时，也可以[独立使用](#独立使用)组件，自行处理用户选择。

## 体验连续追问

下方示例使用模拟数据。点击「发送示例」，等回复完成后选中一条推荐。新问题会立即发送，上一组推荐随之收起。

<div class="demo">
  <div class="vp-raw">
    <RecommendedChatDemo style="max-width: 100%; height: 540px; margin: 0 auto;" />
  </div>
</div>

| 模拟场景 | 可以观察到的行为 |
| --- | --- |
| 正常回答 | 接口返回四条候选，列表只展示前三条。 |
| 回答失败 | 回答显示失败后仍会获取推荐，可点击问题再次提问。 |
| 推荐为空、推荐请求失败 | 已有回答保持可见，推荐区域不占空间，也没有报错提示。 |
| 推荐延迟 5 秒 | 等待期间可以继续输入。点击「新会话」后，迟到的推荐不会出现在新会话中。 |

## 独立使用

点击整条问题，或聚焦后按 Enter 或空格键，即可选中。长文本单行省略，悬停可查看全文。组件只触发 `select`，下例将选中的完整问题显示在列表下方。

<div class="demo">
  <RecommendedQuestionsDemo :questions="questions" @select="selected = $event" />
  <p aria-live="polite">{{ selected || '请选择一个问题' }}</p>
</div>

```vue
<script setup lang="ts">
  import { ref } from 'vue';
  import { RecommendedQuestions } from '@blueking/chat-x';

  const questions = ['最近 7 天有哪些故障？', '查看当前空间的故障列表', '哪些告警还没有恢复？'];
  const selected = ref('');
</script>

<template>
  <RecommendedQuestions :questions="questions" @select="selected = $event" />
  <p aria-live="polite">{{ selected }}</p>
</template>
```

## API

### Props

| 属性 | 类型 | 说明 |
| ---- | ---- | ---- |
| questions | `string[]` | 过滤空白问题，按原顺序展示前三项。没有有效问题时不占空间。 |

### Events

| 事件 | 参数 | 说明 |
| ---- | ---- | ---- |
| select | `question: string` | 返回选中的完整问题文本。调用方负责更新列表、填入草稿或发送消息。 |
