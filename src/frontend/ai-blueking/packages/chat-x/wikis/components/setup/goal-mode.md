---
name: ChatContainer 目标模式
slug: goal-mode
kind: component
domain: setup
description: 在 ChatContainer 中展示目标和步骤，处理目标操作并恢复会话进度。
aiSummary: >
  ChatContainer 根据 messages 中最新的 GoalActivityMessage 和 content.goal_status 展示目标栏，按 tasks 计算当前步骤。
  传入 onGoalAction 后可新建、切换、编辑、暂停、删除和退出目标。操作生效后由接入方更新 messages。
  在用户消息上设置 property.goal_mode 为 true 可显示「目标」标记。
relatedComponents:
  - slug: chat-container
    relation: 接收目标快照和操作回调
  - slug: chat-input
    relation: 提供目标菜单和输入标签
  - slug: activity-message
    relation: 展示任务步骤
  - slug: user-message
    relation: 展示目标标记
---

# 目标模式

[ChatContainer](/components/setup/chat-container) 在输入框上方展示当前目标和步骤进度。接入时，将目标快照 `GoalActivityMessage` 放进 `messages`。需要用户操作目标时，再绑定 `onGoalAction`。

## 先展示一个目标

下面的示例展示一个暂停在第 2 步的目标。`user.property.goal_mode` 控制用户气泡上方的「目标」标记，`goal.content` 决定目标栏的正文、状态和进度。

```vue
<script setup lang="ts">
import { shallowRef } from 'vue'
import {
  ChatContainer, MessageContentType, MessageRole, MessageStatus,
  type GoalActivityMessage, type Message, type TagSchema, type UserMessage,
} from '@blueking/chat-x'

const input = shallowRef<string | TagSchema>('')
const text = '整理本周发布记录并标注风险'
const user: UserMessage = {
  id: 'u1', messageId: 'u1', role: MessageRole.User,
  status: MessageStatus.Complete, content: text,
  property: { goal_mode: true },
}
const goal: GoalActivityMessage = {
  id: 'm1', messageId: 'm1', role: MessageRole.Activity,
  activityType: MessageContentType.Goal, status: MessageStatus.Complete,
  content: {
    goal_id: 'g1', goal_version: 1, source_message_id: 'u1',
    goal_content: text, goal_status: 'paused', revision: 2,
    tasks: [
      { task_id: 't1', subject: '汇总记录', description: '读取发布单', status: 'completed' },
      { task_id: 't2', subject: '标注风险', description: '核对灰度数据', status: 'paused' },
    ],
  },
}
const messages = shallowRef<Message[]>([user, goal])
</script>

<template>
  <div style="height: 480px">
    <ChatContainer v-model="input" :messages="messages" :message-status="MessageStatus.Complete" />
  </div>
</template>
```

## 目标栏与步骤的判断规则

组件从 `messages` 末尾向前查找 `goal` 活动，跳过 `goal_content === ''` 的普通任务组。遇到不完整的快照或已经结束的目标时停止查找，避免重新显示旧目标。

| `content.goal_status` | 目标栏 | 可用操作（已绑定 `onGoalAction`） |
| --- | --- | --- |
| `running` | 进行中的目标 | 编辑、暂停、切换、退出、删除 |
| `paused` | 目标 · 已暂停 | 编辑、切换、退出、删除 |
| `paused` 且有待答问询或待处理审批 | 进行中的目标 · 待确认 | 删除 |
| `failed` | 目标 · 失败 | 切换、退出、删除 |
| `completed`、`cancelled` 或没有当前目标 | 收起目标栏和步骤 | 新建 |

**步数**只在 `running` 或 `paused` 时显示。按 `tasks` 的顺序，优先取第一项 `running`，其次取最后一项 `paused`。序号从 1 开始，总数为 `tasks.length`。找不到当前步时隐藏步数。全部步骤完成后，接入方将 `goal_status` 更新为 `completed` 即可收起目标栏。

## 开放目标操作

给 `ChatContainer` 传入 `:on-goal-action="handleGoalAction"` 后，输入框提供「＋ → 目标」入口，目标栏提供编辑和删除按钮。

### 操作回调

`handleGoalAction` 的类型为 `OnGoalAction`。按 `action.kind` 处理请求，生效后更新 `messages`。`message` 是操作时的目标快照，`draft` 是本次提交的输入。

| 操作与触发时机 | 收到的 `GoalAction` | 操作生效后 |
| --- | --- | --- |
| **新建** · 没有当前目标时选择「＋ → 目标」并发送 | `{ kind: 'create', draft }` | 加入新目标快照 |
| **切换** · 已有目标时再次选择「＋ → 目标」，发送并确认 | `{ kind: 'switch', message, draft }` | 用新目标替换原目标。确认后只触发一次 `switch` |
| **编辑** · 点击铅笔，修改后保存 | `{ kind: 'edit', message, content }` | 用服务端确认的正文、版本和步骤替换原快照。`content` 是编辑后的全文 |
| **暂停** · 运行中点击消息区或输入框的停止按钮 | `{ kind: 'pause', message }` | 将目标标为 `paused`，同步步骤状态 |
| **删除** · 点击删除并确认 | `{ kind: 'delete', message }` | 将目标标为 `cancelled`，保留历史对话 |
| **退出** · 关闭当前目标标签，再发送下一条输入 | `{ kind: 'exit', message, draft }` | 将目标标为 `cancelled`，并处理这次提交的 `draft` |

已有目标时，直接发送补充内容仍调用 `onSendMessage`，提交普通快捷指令表单仍触发 `shortcutSubmit`。只有用户主动选择新建、切换或准备退出目标时，下一次输入或表单提交才交给 `onGoalAction`。切换目标还需用户确认。

关闭尚未提交的新建标签只会取消本次选择。关闭当前目标标签后，在下一次发送前可以撤销退出。

**回调返回值**决定是否接受本次提交。返回 `true` 或 `void` 时，组件收起编辑器或清除本次提交的草稿。返回 `false` 或抛错时保留草稿。等待确认或异步回调完成期间，组件会禁用重复操作。

**流式执行期间可以编辑目标。** 如果操作会启动 SSE，建议在服务端受理请求后就结束回调，随后用 `messages` 同步进度。回调未返回时，编辑按钮保持禁用。

- `messageStatus` 为 `Disabled` 或 `StopLoading` 时，所有目标操作禁用。
- 有待答问询或待处理审批时，只能删除当前目标。
- 非空的 `sendDisabledTip` 会阻止新建、切换、退出和编辑。

### 输入草稿与快捷指令

新建、切换和退出都携带 `GoalDraft`。根据 `draft.entry` 读取对应字段，三种输入都可携带 `model`、`reasoningEffort` 和 `cite`。

| `entry` | 输入来源 | 草稿字段 |
| --- | --- | --- |
| `input` | 输入框发送 | `content`、`docSchema`、可选的 `shortcut` |
| `form` | 提交快捷指令表单 | `shortcut`、`formModel` |
| `shortcut` | 调用 `ChatContainer` 实例的 `submitShortcut(shortcut)` | `shortcut` |

直发快捷指令时，输入框需处于准备新建、切换或退出目标的状态，且没有打开的指令表单。

## 消息结构与更新

每次更新都提供完整的 `GoalActivityMessage`。消息的 `role` 为 `MessageRole.Activity`，`activityType` 为 `MessageContentType.Goal`（`'goal'`）。`content` 的类型为 `GoalContent`。

| 字段 | 约定 |
| --- | --- |
| `goal_id`、`source_message_id` | 目标 ID 和来源消息 ID，均为非空字符串 |
| `goal_version`、`revision` | 正文版本和该版本内的快照修订号，均为正安全整数。更新进度时递增 `revision` |
| `goal_content` | 目标正文，至少包含一个非空白字符。空字符串用于在消息区展示[普通任务组](/components/message/activity-message) |
| `goal_status` | 目标状态，取值见上方状态表 |
| `tasks` | 必填的 `GoalTask[]`。暂时没有步骤时传 `[]` |
| `reason` | 可选，取值为 `removed`、`mode_cancelled` 或 `revised` |

每个步骤包含字符串 `task_id`、`subject`、`description` 和步骤状态 `status`。步骤状态支持 `pending`、`running`、`paused`、`completed`、`failed`、`cancelled`、`skipped`。可选字段为 `active_form`、`owner` 和 `blocked_by`。

### 从会话恢复目标

切换会话时，用该会话的历史消息和最新目标快照替换 `messages`。可以用会话 ID 作为 `ChatContainer` 的 `key`，重置编辑稿和确认框。组件按数组顺序读取快照，接入方应先按会话、版本和 `revision` 过滤过期更新。

### 编辑、暂停和删除后如何更新

同一目标更新进度时，保持 `goal_id` 和 `goal_version` 不变，组件会保留正在编辑的草稿。修改正文后更新 `goal_version`，新快照会关闭旧版的编辑器和确认框。

暂停后，若本轮生成已结束，将 `ChatContainer` 的 `messageStatus` 设为 `MessageStatus.Complete`。此时停止按钮消失，`goal_status: 'paused'` 的目标仍显示在输入框上方。

删除或退出时，如果直接移除目标快照，需一并清理该目标的历史版本，避免旧目标重新出现。

## 自定义渲染

- 替换 `ChatContainer` 的默认消息区时，从 `#default` 读取当前目标 `goalCard`。自定义消息分组时，用 `group.messages.filter(isMessageListItem)` 过滤已由目标栏展示的消息。
- 自行组装输入区时，将 `useGoalMode` 返回的 `composer` 传给 [ChatInput](/components/input/chat-input) 的 `goalComposer`。在 `#panel` 中渲染编辑器，绑定 `editText`、`saveEdit` 和 `cancelEdit`。

## 本地验证

在 `packages/chat-x` 运行 `pnpm dev`，打开以下示例。

- `/?demo=goal-stream` · 第 2 步编辑周报目标，第 3 步回答问询，观察完成后目标栏收起。
- `/?demo=goal` · 验证会话恢复、编辑后的目标正文和删除后的历史消息。
