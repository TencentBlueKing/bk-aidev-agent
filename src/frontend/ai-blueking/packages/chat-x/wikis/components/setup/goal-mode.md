---
name: ChatContainer 目标模式
slug: goal-mode
kind: component
domain: setup
description: 通过 GOAL 活动消息展示目标和步骤，使用 onGoalAction 接收用户操作。
aiSummary: >
  ChatContainer 根据 messages 在输入框上方展示目标和当前进度，悬浮查看步骤详情。onGoalAction 是操作入口，接收新建、切换、编辑、暂停、删除和退出意图。
  SSE 快照合并、会话和运行归属、请求与回执由使用方处理。目标气泡由 property.goal_mode 标记。
relatedComponents:
  - slug: chat-container
    relation: 承载目标栏、进度、编辑和确认交互
  - slug: activity-message
    relation: 仅为普通对话的任务组展示步骤卡片
  - slug: user-message
    relation: 根据目标标记渲染用户气泡
---

# 目标模式

把当前会话的 `messages` 传给 `ChatContainer`，输入框上方会展示目标和当前进度。悬浮或聚焦「第 N / M 步」可查看步骤详情。需要开放新建、修改等操作时，再传 `onGoalAction`。组件不接收会话指针、运行 ID、协议能力或命令回执。

## 接入示例

```vue
<template>
  <ChatContainer
    :key="sessionKey"
    v-model="input"
    :messages="messages"
    :message-status="messageStatus"
    :pending-steers="pendingSteers"
    :on-goal-action="canUseGoal ? handleGoalAction : undefined"
    :on-send-message="sendMessage"
    :on-interrupt-resume="resume"
    :on-stop-sending="stop"
    send-while-streaming
    @stop-streaming="stop"
  >
    <template #pending>
      <GoalPlanning v-if="planning" />
    </template>
  </ChatContainer>
</template>
```

示例中的 `sessionKey` 是 Vue 组件的 key。切换会话时更换 key，并切换各自的输入草稿和待处理消息，防止旧会话的编辑框、确认框或异步回调影响新会话。新建会话收到正式编码时，可以沿用这次输入的 key。

`canUseGoal`、`planning` 和所有请求方法都由使用方提供。接入 v3.1 时，使用方可以根据 `capabilities.goal_protocol === 3` 决定是否提供操作回调。仅展示历史消息可以直接使用 [MessageRender](/components/message/message-render)。

## 消息结构

目标和普通任务都使用 `MessageRole.Activity` 与 `MessageContentType.Goal`。下面是一个已进入第二步的目标。

```ts
import { MessageContentType, MessageRole, MessageStatus, type GoalActivityMessage } from '@blueking/chat-x'

const message: GoalActivityMessage = {
  id: 'm1',
  messageId: 'm1',
  role: MessageRole.Activity,
  activityType: MessageContentType.Goal,
  status: MessageStatus.Complete,
  content: {
    goal_id: 'g1',
    goal_version: 1,
    revision: 2,
    source_message_id: 'u1',
    goal_content: '整理本周发布记录并导出周报',
    goal_status: 'running',
    tasks: [
      { task_id: '1', subject: '汇总记录', description: '收集本周发布单', status: 'completed' },
      { task_id: '2', subject: '核对数据', description: '补齐灰度验证结果', status: 'running' },
      { task_id: '3', subject: '导出周报', description: '生成 Word 文档', status: 'pending' },
    ],
  },
}
```

- `goal_content` 非空时，活动只更新输入区的目标栏和进度，消息列表保留用户提问与助手回复。`goal_content` 为空字符串时，在消息区展示普通任务步骤卡，默认展开。
- 目标栏读取最近一条显式目标活动。普通补充、普通任务、回复和中断都不会覆盖它。删除或主动退出模式生效后，使用方回填 `cancelled`，目标栏收起，不再回退到旧版本。
- 目标状态取自 `content.goal_status`。外层 `status: 'complete'` 表示消息完整。暂停、失败或完成后仍能查看目标，完成只结束本次执行。暂停且有待处理的问询或审批时显示「待确认」。
- 步骤按 `tasks` 顺序渲染。当前步优先取 `running`，否则取最后一个 `paused`。尚未开始的 `pending` 不计作当前步。没有当前步时隐藏步数。
- 协议没有独立的「正在规划下一步」状态。空任务列表不会自动生成提示。使用方按实际状态通过 `#pending` 展示 `GoalPlanning`，默认插槽可替换提示文案。图标使用 `AiLoading`，文字使用标准正文色。分享和多选时隐藏。

## 操作回调

`onGoalAction` 接收一个 `GoalAction`。有目标时，`message` 是本次操作对应的原始活动消息。使用方可据此校验目标和版本。

| 用户操作 | 回调参数 | 触发时机 |
| --- | --- | --- |
| 新建 | `{ kind: 'create', draft }` | 选择「＋ → 目标」后提交 |
| 切换 | `{ kind: 'switch', message, draft }` | 已有目标时再次选择新建，发送并确认切换后只回调一次 |
| 修改 | `{ kind: 'edit', message, content }` | 保存编辑框中的完整正文 |
| 暂停 | `{ kind: 'pause', message }` | 目标执行中，点击「停止生成」或输入框右下角的停止按钮 |
| 删除 | `{ kind: 'delete', message }` | 用户确认删除 |
| 退出 | `{ kind: 'exit', message, draft }` | 关闭当前目标标签后发送下一条消息，发送前可撤销 |

`GoalDraft` 用 `entry` 区分三种输入。普通输入包含 `content`、`docSchema` 和可选的 `shortcut`。表单包含 `shortcut` 和 `formModel`。直接提交指令包含 `shortcut`。三种输入都会保留可用的模型、思考深度和引用信息。

回调可同步或异步返回。返回 `false` 或抛错时保留草稿，不转为普通发送。返回 `true` 或正常结束时收起对应的编辑态或清理本次提交的草稿。**回调结果不会改变目标卡**，使用方更新 `messages` 后界面才会显示新状态。

- 目标执行中直接输入补充仍用 `onSendMessage`。问询和审批沿用现有回调。
- 目标和无表单快捷指令可以同时选中。带输入项的指令沿用原表单标题，不显示目标入口或标签。先选择新建再打开表单，取消会恢复原选择，提交时一并传递表单值。普通表单仍触发 `shortcutSubmit`。
- 已选择新建时，可通过 `ChatContainer` 实例的 `submitShortcut(shortcut)` 直接提交指令。取消选择、取消编辑和取消确认都不会触发目标操作。

## 暂停与继续

接入 `onGoalAction` 后，目标处于 `running` 时，消息区的「停止生成」和输入框右下角的停止按钮都会触发 `{ kind: 'pause', message }`。两个入口共用提交锁，不弹删除确认框，暂停被拒绝也不会调用普通停止。普通对话中，输入区仍调用 `onStopSending`，消息区仍触发 `@stop-streaming`。

1. 使用方校验当前目标和执行 ID，向停止接口提交 `action: 'pause_goal'`。若返回 `202`，等待命令结果再更新消息。若返回 `409`，提示用户暂停失败并保留当前执行，避免调用普通停止或 `cancel_goal`。
2. 暂停生效后，使用方按原 `messageId` 回填 `goal_status: 'paused'` 的活动消息，并把 `messageStatus` 更新为 `MessageStatus.Complete`。目标栏和当前步骤会保留。
3. 用户继续时，使用方通过 `goal_action: 'continue'` 恢复执行，沿用原目标、版本和步骤，并用新的运行状态更新消息。删除目标需单独确认。

## 使用方如何更新消息

1. 每条 SSE 对话只有一个逻辑目标。使用方归并历史消息、实时快照和回执，以 `messageId` 更新同一张卡，处理版本、去重和乱序。修改后保留旧活动并追加新版本。组件按传入顺序定位最近的显式目标，不在消息区展示历史目标卡。
2. 恢复会话时，使用方校验当前目标、运行归属及中断状态。当前卡尚未补齐时可先使用 `chatLoading`。若历史里有旧的执行中记录，先核对真实状态再交给容器，避免误显示为当前目标。
3. 新建或修改目标的用户消息设置 `property.goal_mode: true`。普通补充和退出消息省略标记。该布尔值只控制用户气泡上的「目标」，不决定当前目标。
4. 待采纳输入由 `pendingSteers` 控制。编辑项也要设置 `property: { goal_mode: true }`。正式消息到达时，使用方按请求标识移除对应的待采纳项，保留同文的其他输入。
5. 切换时由使用方确认旧目标停止生效，再启动新目标。请求重试、失败提示、冲突处理和回执查询均在使用方完成。

## 本地示例

在 `packages/chat-x` 运行 `pnpm dev`，打开开发地址下的 `/?demo=goal-stream`。页面直接用 `Message[]` 回放一段发布周报对话，使用本地样例数据。组件接线见 `playground/goal/goal-stream.vue`，消息写入见 `playground/goal/message-stream.ts`。

1. 带 `property.goal_mode` 的用户消息发起目标。后续步骤更新同一条 `GOAL` 活动的 `content` 和 `revision`。
2. 两次工具调用分别读取发布单和灰度数据。`assistant.toolCalls[].id` 与 `tool.toolCallId` 对应。助手文本分段追加到同一条消息。执行中可以暂停和继续。
3. 第三步通过 `interrupt` 询问阅读对象，等待作答期间保留当前步骤。选择「研发团队」或「项目负责人」并点击「完成」后，在原中断消息回填结果，继续第四步。跳过时默认生成研发版。
4. 最后一条助手消息包含周报正文和 `property.artifacts`。点击 Markdown 文件可预览或下载，内容直接取自该消息。点击「重新演示」会清空本地对话并从第一条消息重新开始。

需要单独调试协议回执和异常场景时，访问 `/?demo=goal`。页面接线见 `playground/goal-demo.vue`，操作处理见 `playground/goal/consumer.ts`，报文和消息归并示例分别位于 `playground/goal/requests.ts` 和 `playground/goal/messages.ts`。这些示例不随组件库发布。
