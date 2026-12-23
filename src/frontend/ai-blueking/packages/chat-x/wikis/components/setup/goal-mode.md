---
name: ChatContainer 目标模式
slug: goal-mode
kind: component
domain: setup
description: 用 messages 展示目标和步骤，用 onGoalAction 接收目标操作，用 pendingSteers 展示待采纳输入。
aiSummary: >
  ChatContainer 从 messages 中选取当前显式 GOAL 活动，按 content.goal_status 决定目标栏的显示和收起。
  property.goal_mode 标记单条用户气泡，不决定当前目标。onGoalAction 接收 create、switch、edit、pause、delete 和 exit。
  普通补充走 onSendMessage。接入方更新 messages、messageStatus 和 pendingSteers，组件不发请求或合并快照。
relatedComponents:
  - slug: chat-container
    relation: 展示目标栏，管理编辑和确认交互
  - slug: chat-input
    relation: 提供内置目标菜单和输入标签
  - slug: activity-message
    relation: 在消息区展示普通任务步骤
  - slug: user-message
    relation: 展示目标标记和单条输入的等待状态
  - slug: message-container
    relation: 渲染待采纳气泡和助手过程栏
---

# 目标模式

[ChatContainer](/components/setup/chat-container) 根据 `messages` 展示当前目标，用户操作通过 `onGoalAction` 通知接入方。接入方决定如何保存、执行和同步数据。组件只管理输入选择、编辑草稿、确认框和回调等待状态。

| 希望实现的效果 | 传给组件的数据 |
| --- | --- |
| 用户气泡上方显示「目标」 | 给这条用户消息设置 `property.goal_mode: true` |
| 输入框上方显示当前目标 | 在 `messages` 中放入一条正文非空、状态为 `running`、`paused` 或 `failed` 的 `GoalActivityMessage` |
| 显示「第 N / M 步」 | 传入包含当前步骤的完整快照 `GoalActivityMessage` |
| 显示「＋ → 目标」并开放操作 | 给 `ChatContainer` 传入 `onGoalAction` 回调 |
| 生成中允许补充或改写 | 开启 `features.sessionSteer`，并接好普通发送和目标操作回调 |
| 显示等待采纳或发送失败的输入 | 由接入方维护 `pendingSteers` |

## 先展示一个目标

下面的 Vue 示例可直接查看一个已暂停的目标。用户气泡显示「目标」，输入框上方显示「已暂停」和「第 2 / 2 步」。示例用 `MessageStatus.Disabled` 禁用发送，便于单独验证展示。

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
    <ChatContainer v-model="input" :messages="messages" :message-status="MessageStatus.Disabled" />
  </div>
</template>
```

可以分别修改示例中的三个字段，观察各自的作用。

- 去掉 `user.property.goal_mode`，气泡上的标记消失，目标栏仍在。
- 把 `goal.content.goal_status` 改为 `'completed'`，目标栏和步数收起，历史气泡仍有标记。
- 在原示例中把 `goal.content.goal_content` 改为 `''`，消息列表会显示默认展开的「任务步骤」卡片。普通任务组不会激活目标模式，也不会替换已有的显式目标。

## 目标栏与步骤的判断规则

`message.status` 表示单条消息的状态，`ChatContainer.messageStatus` 控制本轮发送、停止等交互，`content.goal_status` 决定目标栏。示例中的消息可以已经完整送达，同时目标仍处于暂停状态。

组件从 `messages` 末尾向前找 `role: MessageRole.Activity`、`activityType: MessageContentType.Goal`（`'GOAL'`）的消息，跳过有效的普通任务组，再校验找到的候选消息。最后的候选无效、已完成或已取消时，组件不会回退到更早的目标。

| `content.goal_status` | 默认目标栏 | 编辑 | 删除 |
| --- | --- | --- | --- |
| `running` | 进行中的目标 | 可编辑 | 可删除 |
| `paused` | 目标，已暂停 | 可编辑 | 可删除 |
| `paused` 且有待答问询或待处理审批 | 进行中的目标，待确认 | 禁用 | 可删除 |
| `failed` | 目标，失败 | 禁用 | 可删除 |
| `completed`、`cancelled` 或没有当前目标 | 收起目标栏、进度和当前目标标签 | 无入口 | 无入口 |

表中操作以已传回调、输入区可用为前提。分享预览和多选时隐藏输入区，历史气泡上的标记仍可见。没有传回调时，目标栏和进度仍可展示，目标菜单、编辑和删除入口隐藏。

- `selectGoalProgress` 只在目标为 `running` 或 `paused` 时计算当前步。先找数组中第一项 `running`，没有时取最后一项 `paused`，序号从 1 开始，总数为 `tasks.length`。
- 任务数组为空或找不到当前步时，隐藏步数。组件不会把 `pending` 算作当前步，也不会据此展示规划提示。步骤全部完成也不会自动结束目标。
- 悬浮、聚焦或点击步数按钮可查看任务列表。展开时滚动到当前步骤，按 Esc 收起。运行中的目标在步数前显示转圈图标。

### 助手过程栏与耗时

开启 `features.messageCollapse` 时，最后一个可见的助手组在生成中显示「处理中」。生成结束后，同组最后一个显式目标可将「已完成」或「已停止」替换为「已暂停」「待确认」或「失败」。如果组内只有有效的目标活动和可选的中断消息，组件会隐藏过程栏、耗时及助手工具栏。

耗时从紧邻的上一组用户消息的首条 `createdAt` 算到本组可见消息中最晚的 `createdAt`。折叠的消息参与计算，隐藏的显式目标不参与。详见[助手过程状态栏](/components/setup/message-container#助手过程状态栏)。

## 消息结构与更新

目标消息统一使用 `GoalActivityMessage`。外层提供 `id`、`messageId`、`role: MessageRole.Activity`、`activityType: MessageContentType.Goal` 和 `status`。每次更新都在 `content` 中提供完整的 `GoalContent`。

| 字段 | 取值与用途 |
| --- | --- |
| `goal_id`、`source_message_id` | 目标和来源消息的标识，均为非空字符串 |
| `goal_version`、`revision` | 目标正文版本和该版本内的快照修订号，均为正安全整数 |
| `goal_content` | 有实际文字时表示显式目标，空字符串表示普通任务组。只有空白字符时无效 |
| `goal_status` | 使用上方状态表中的值，决定目标栏的展示 |
| `tasks` | 必填的 `GoalTask[]`。尚无任务时可以是 `[]`，此时没有步数 |
| `reason` | 可选，支持 `removed`、`mode_cancelled` 或 `revised` |
| `tasks[]` | 每项提供字符串 `task_id`、`subject`、`description` 和 `status`。步骤状态支持 `pending`、`running`、`paused`、`completed`、`failed`、`cancelled`、`skipped`。可选字段有 `active_form`、`owner`、`blocked_by` |

从 `Message[]` 中读取目标时，先用 `isGoalActivity(message)` 校验完整快照。它也会识别普通任务组，可再用 `isGoalTaskGroup(message.content)` 区分。

### 从会话恢复目标

切换会话时，用对应会话的消息替换 `messages`。如果已经有当前目标的完整快照，直接放入消息列表，即使缺少来源气泡也能展示目标栏和已有进度。只有历史用户消息时，保留原有的气泡标记，等完整快照到达后再展示目标栏。缺失 `revision` 或 `tasks` 的数据无法恢复目标。

同一目标更新进度时，`messageId` 可以变化。只要目标栏仍在、`goal_id` 和 `goal_version` 不变，编辑稿就会保留。目标栏收起或任一标识变化时，编辑器和确认框会关闭。切换确认期间当前目标的状态变化也会取消本次确认。

### 编辑、暂停和删除后如何更新

接入方负责按会话和执行归属合并数据。组件按照数组顺序取当前目标，不比较 `revision` 大小，也不根据 `reason` 自动换版。建议每个会话只向组件提供一条当前显式目标，普通任务组和历史用户消息分别保留。

| 操作生效后 | 接入方更新的数据 | 界面结果 |
| --- | --- | --- |
| 编辑 | 用确认后的正文、版本和步骤替换当前活动。要保留修改记录时，另加一条带 `property.goal_mode: true` 的用户消息 | 目标栏显示新正文。旧气泡保持原文 |
| 暂停 | 将目标状态更新为 `paused`，同步本轮 `messageStatus`。例如生成已结束时设为 `MessageStatus.Complete` | 保留目标栏，停止按钮随生成状态消失。当前步取决于新任务列表 |
| 删除或退出 | 移除当前显式目标，或更新为 `cancelled`。清理该目标的待采纳输入，保留历史对话 | 目标栏和当前目标标签收起。只删最后一条活动而留下旧版时，旧版可能再次出现 |
| 完成 | 将目标状态更新为 `completed`，保留交付内容 | 收起目标栏和步骤，后续可直接新建 |

下面的函数按 `goal_id` 和 `goal_version` 原位替换当前目标，保留用户气泡和普通任务组。调用前应确认更新属于当前会话，并已处理过期数据。

```ts
import { isGoalActivity, isGoalTaskGroup, type GoalActivityMessage, type Message } from '@blueking/chat-x'

function replaceGoal(messages: Message[], current: GoalActivityMessage, next: GoalActivityMessage | null): Message[] {
  return messages.flatMap<Message>(item => {
    if (!isGoalActivity(item) || isGoalTaskGroup(item.content)) return [item]
    if (item.content.goal_id !== current.content.goal_id ||
        item.content.goal_version !== current.content.goal_version) return [item]
    return next ? [next] : []
  })
}
```

编辑生效后，可用 `messages.value = replaceGoal(messages.value, action.message, updatedGoal)` 应用新快照。确认删除生效后，将第三个参数换成 `null` 即可移除目标。这里的 `action` 来自下方的操作回调。

## 开放目标操作

在已有的对话容器上绑定 `onGoalAction`。下面沿用接入方原有的输入、消息、发送、停止和中断处理。切换会话时可更换 Vue 的 `key` 来重置编辑器和确认框，同时切换业务侧草稿和待采纳输入。

```vue
<ChatContainer
  :key="sessionKey"
  v-model="input"
  :messages="messages"
  :message-status="messageStatus"
  :on-goal-action="handleGoalAction"
  :on-send-message="sendMessage"
  :on-stop-sending="stop"
  :on-interrupt-resume="resume"
  :pending-steers="pendingSteers"
  :features="{ sessionSteer: true }"
  @stop-streaming="stop"
/>
```

### 操作回调

`OnGoalAction` 接收一个 `GoalAction`，可返回 `boolean`、`void` 或对应的 Promise。除 `create` 外，`message` 都是当前目标的完整快照 `GoalActivityMessage`。`draft` 是本次提交的输入快照。

| 用户操作 | 回调对象 | 触发条件 |
| --- | --- | --- |
| 新建 | `{ kind: 'create', draft }` | 没有当前目标时选择「＋ → 目标」并提交 |
| 切换 | `{ kind: 'switch', message, draft }` | 已有目标时再次选择「＋ → 目标」，提交并确认。只触发一次 `switch` |
| 编辑 | `{ kind: 'edit', message, content }` | 保存目标栏里的修改，`content` 是修改后的完整字符串 |
| 暂停 | `{ kind: 'pause', message }` | 目标为 `running`，点击默认消息区或输入框的停止按钮 |
| 删除 | `{ kind: 'delete', message }` | 点击目标栏的删除按钮并确认。取消确认不会触发回调 |
| 退出 | `{ kind: 'exit', message, draft }` | 关闭已生效的目标标签，再提交下一条输入。发送前可撤销 |

**回调返回值只决定本次提交是否被接受。** 返回 `true` 或正常结束时，组件收起对应编辑态或清理仍与提交内容一致的输入。返回 `false` 或抛错时保留草稿，抛错还会提示操作失败。等待确认或回调期间会拦截重复操作。目标正文、状态和消息列表仍由接入方更新。

- 已有目标时直接发送补充走 `onSendMessage`。输入框中的目标标签表示当前选择，只有主动新建、切换或准备退出时才会将下一次发送交给 `onGoalAction`。关闭尚未提交的新建标签只取消本次选择。
- 目标编辑器载入整段正文。点击「保存」或按 Ctrl / Cmd + Enter 提交，按 Esc 取消。空白正文不能保存。修改历史用户气泡仍走 `onUserInputConfirm` 或 `onUserShortcutConfirm`。
- 普通停止沿用 `onStopSending` 或 `@stop-streaming`。目标暂停被拒绝或抛错时不会再触发普通停止。六种回调中不含「继续」或「重试」，需要这类操作时由接入方提供入口。
- `features.sessionSteer` 默认为 `false`。在 `Pending`、`Streaming`、`Fetching` 期间，需要开启它才能补充、编辑或提交切换。开启后，有内容时输入框显示发送按钮。暂停和删除不依赖这个开关。
- `features.stopGeneration` 默认开启。设为 `false` 时，输入框和消息区都会隐藏停止按钮，无法通过这两个入口暂停目标。
- `Disabled`、`StopLoading` 和操作处理中会限制目标操作。设置非空 `sendDisabledTip` 会阻止新建、切换、退出和编辑的提交。待答问询或待处理审批还会阻止暂停。问询卡片和审批沿用 `onInterruptResume`。用普通输入框回答问询时，`onSendMessage` 的第三个参数会携带 `interrupt` 和 `payload`。

### 输入草稿与快捷指令

| `GoalDraft.entry` | 主要字段 | 输入来源 |
| --- | --- | --- |
| `input` | `content`、`docSchema`、可选 `shortcut` | 输入框发送。纯文本为字符串，带附件时为 `InputContent[]` |
| `form` | `shortcut`、`formModel` | 提交带输入项的快捷指令 |
| `shortcut` | `shortcut` | 调用 `ChatContainer` 实例方法 `submitShortcut(shortcut)` |

`features.shortcuts` 默认开启。设为 `false` 时隐藏快捷指令栏和表单，禁止提交快捷指令，调用 `submitShortcut` 返回 `false`。重新开启后可继续填写原表单。

三类草稿都可携带 `model`、`reasoningEffort` 和 `cite`。普通表单提交触发 `shortcutSubmit`。先选择新建再打开表单时，目标标签暂时隐藏，取消表单会恢复选择。直接提交指令需要已有待提交的新建、切换或退出操作，且当前没有打开表单。只显示当前目标标签时调用会返回 `false`。

## 待采纳的用户消息

`pendingSteers` 只负责展示。接入方提交输入后将其加入数组，收到正式消息时移除对应条目并更新 `messages`。同一输入同时放进两个数组会重复显示。待采纳气泡和正式气泡各自读取 `property.goal_mode`。

```ts
import type { SteerPendingItem } from '@blueking/chat-x'

const pendingSteers: SteerPendingItem[] = [
  { messageId: 'p1', content: '请补充灰度数据' },
  { messageId: 'p2', content: '整理本周发布记录并导出 PDF', property: { goal_mode: true } },
]
```

- **有当前目标**时，默认消息区在助手加载占位之前展示待采纳气泡。没有占位时排在消息末尾。未传 `retry` 时显示蓝色等待圆环，传入 `retry` 时显示「发送失败」和「重试」。目标气泡不提供 `dismiss` 按钮。
- **没有当前目标**时，默认输入区使用 [SteerPendingList](/components/input/steer-pending-list)。仅选中新建标签不会改变展示位置。分享和多选时隐藏待采纳输入。
- **直接在消息列表中展示等待状态**时，可在单条 [UserMessage](/components/message/user-message#单条消息等待确认) 顶层设置 `loading: true`。气泡显示等待圆环并隐藏工具栏。`useMessageGroup` 不会在这条末尾用户消息后追加助手加载组。收到确认后清除 `loading`。

删除目标后，如果列表末尾只剩用户消息，请同步更新本轮的 `messageStatus`。当状态为 `MessageStatus.Complete` 且末尾连续的用户消息里有目标标记时，`ChatContainer` 会移除自动追加的助手占位。完整规则见[消息分组与等待占位](/composables/use-message-group#goal-消息与等待占位)。

## 自定义渲染

- `ChatContainer` 的 `#default` 提供已解析的 `features`、`goalCard` 和目标栏对应的 `pendingSteers`。替换默认消息区后，接入方负责待采纳气泡和停止操作。单独使用 [MessageContainer](/components/setup/message-container) 需要传入 `messages` 和 `messageGroups`，可用 `steerRetryDisabled` 禁用重试。
- 默认消息区过滤显式目标。自定义 `#group` 或在 `onAgentAction` 中处理原始消息组时，可用 `group.messages.filter(isMessageListItem)` 保留应显示的消息，包括普通任务组。
- [ChatInput](/components/input/chat-input) 可接收 `useGoalMode` 返回的 `composer` 作为 `goalComposer`。`goal` 是内置菜单项，无需加入 `menuSources`。使用 `#panel` 可暂时替换输入区，保留原草稿。
- 包入口还导出 `GoalBar`、`GoalProgress`、`GoalTaskList`、`GoalTag`、`GoalActivityContent` 和 `GoalIcon`。要单独展示用户气泡，使用 `MessageRender` 并传入 `UserMessage` 类型的消息。

## 本地验证

在 `packages/chat-x` 运行 `pnpm dev`，打开开发服务下的示例。两个页面都用本地数据模拟业务处理，示例中的接口参数、版本递增和执行恢复逻辑由 Playground 实现。

| 地址 | 可以验证的行为 |
| --- | --- |
| `/?demo=goal-stream` | 周报对话中暂停、继续、回答问询，观察完成后目标栏收起、历史气泡保留 |
| `/?demo=goal` | 使用完整快照恢复目标和进度。编辑目标后观察待采纳气泡，确认删除后检查历史消息 |
