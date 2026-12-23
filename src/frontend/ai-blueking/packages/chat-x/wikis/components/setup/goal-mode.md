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

把当前会话的 `messages` 传给 `ChatContainer`，输入框上方会展示目标和当前进度。悬浮或聚焦「第 N / M 步」可查看步骤详情。需要开放新建、修改等操作时，再传 `onGoalAction`。接入方负责会话和执行状态、能力检查、网络请求与回执处理。所有展示数据都通过消息传入。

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
  />
</template>
```

示例中的 `sessionKey` 是 Vue 组件的 key。切换会话时更换 key，并切换各自的输入草稿和待处理消息，防止旧会话的编辑框、确认框或异步回调影响新会话。新建会话收到正式编码时，可以沿用这次输入的 key。

`canUseGoal` 和请求方法由使用方提供。接入 v3.3 时，只有后端声明 `capabilities.goal_protocol === 3` 才提供操作回调。该值表示主版本，不能区分 3.1 与 3.3。仅展示历史消息可以直接使用 [MessageRender](/components/message/message-render)。

## 从会话恢复目标

v3.3 将目标摘要、聊天记录和实时步骤分开。刷新或切换会话时，并行读取会话详情和聊天历史。历史接口和流首尾的 `MESSAGES_SNAPSHOT` 都不含 `GOAL`。

| 数据 | 来源 | 用途 |
| --- | --- | --- |
| 当前目标 | 会话详情的 `session_property.goal_info` | 恢复目标全文、整体状态和执行归属，不需要查找来源气泡 |
| 对话 | 历史消息和 `MESSAGES_SNAPSHOT` | 展示用户原文、每次生效的修改、回复和中断 |
| 任务进度 | `ACTIVITY_SNAPSHOT`，`activityType: 'GOAL'` | 只在页面内更新任务列表和进度，不能写入历史 |

把六字段摘要作为一条本地活动传入 `messages`。`id`、`messageId` 在页面内唯一即可，不能作为后端卡片 ID。下面演示只有摘要、还没收到步骤的情况。

```ts
import {
  type GoalInfo, type GoalInfoMessage, type Message,
  MessageContentType, MessageRole, MessageStatus,
} from '@blueking/chat-x'

function restore(sessionCode: string, history: Message[], info?: GoalInfo | null): Message[] {
  if (!info || info.goal_status === 'completed' || info.goal_status === 'cancelled') return history
  const id = `summary:${sessionCode}:${info.goal_id}:${info.goal_version}`
  const summary: GoalInfoMessage = {
    id,
    messageId: id,
    role: MessageRole.Activity,
    activityType: MessageContentType.Goal,
    status: MessageStatus.Complete,
    content: info,
  }
  return [...history, summary]
}

const messages = restore('s1', [], {
  goal_id: 'g1',
  goal_version: 1,
  goal_content: '整理本周发布记录并导出周报',
  goal_status: 'running',
  source_message_id: 'u1',
  run_id: 'r1',
})
```

只有摘要时不显示步骤，也不需要构造 `revision` 和 `tasks`。已有运行可通过 `attach` 接管。收到匹配的全量快照后，用下方的实时活动替换摘要。同一目标、同一版本从本地 ID 换成真实卡片 ID 时，正在编辑的草稿和待确认操作会保留。无流时只显示能确认的状态，无需为查看进度启动新执行。

## 实时消息结构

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
- 使用方每次只提供一个当前显式目标。普通补充、普通任务、回复和中断不会将它替换。删除或退出生效后，清理临时活动，保留所有历史气泡。
- 整体状态取自 `content.goal_status`。外层 `status: 'complete'` 表示消息完整。`running`、`paused`、`failed` 保留目标栏。`paused` 且有待处理问询或审批时显示「待确认」。`completed` 自动收起目标栏和选中标签，保留摘要及交付内容，之后可直接新建。
- 步骤按 `tasks` 顺序渲染。当前步优先取 `running`，否则取最后一个 `paused`。尚未开始的 `pending` 不计作当前步。没有当前步时隐藏步数。
- v3.3 没有独立的规划状态。只有目标摘要、`tasks` 为空或所有步骤都尚未开始时，保留目标栏，省略步骤进度和规划提示。

### 待采纳的用户消息

目标执行中提交的补充和修改放入 `pendingSteers`。组件复用 [UserMessage](/components/message/user-message) 渲染气泡，等待采纳时显示 loading，提供 `retry` 时显示「发送失败」和「重试」。目标修改需带 `property.goal_mode: true`，普通补充省略该标记。

收到正式回显后，按 `rawEvent.data.input_id` 移除对应的待采纳项，并将正式用户消息合入 `messages`。同一条输入只需放在一处，避免重复展示。

## 本轮状态和耗时

目标模式沿用[助手过程状态栏](/components/setup/message-container#助手过程状态栏)。`enableMessageCollapse` 默认开启，设为 `false` 会同时隐藏状态和耗时。只有目标快照时不显示过程栏。有助手回复后，生成中显示「处理中」，暂停时显示「已暂停」，等待问询或审批时显示「待确认」。完成后，点击带箭头的状态栏可展开之前的工具调用和问询。

请在用户提问和助手回复上提供 `createdAt`，支持毫秒时间戳或可解析的时间字符串。生成结束后，耗时从提问时间算到本轮消息列表中最晚的时间，包含等待用户回复的时间。流式交付时，使用方可在最终回复落库后回填这条消息的时间。缺少起止时间或时长为零时只显示状态。

## 操作回调

`onGoalAction` 接收一个 `GoalAction`。有目标时，`message` 是当前的 `GoalMessage`，可以是 `GoalInfoMessage` 或 `GoalActivityMessage`。用 `goal_id`、`goal_version` 校验操作对象。需要访问步骤时先调用 `isGoalActivity(message)` 确认存在完整快照。`isGoalMessage(message)` 同时支持摘要和快照。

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

## 编辑、暂停与继续

| 场景 | 使用方处理 |
| --- | --- |
| 运行时编辑 | 向 `chat_steer/` 提交完整正文，顶层带 `goal_id`、`message_id`，`execute_kwargs` 内传 `goal_mode: 'enable'` 和 `persist_input: true`。由服务端新增用户消息，前端不重复保存 |
| 手动暂停后编辑 | 没有待处理的问询或审批时允许编辑。先用 `session_content/` 保存带 `property.goal_mode: true` 的新全文，再按下例启动新执行。相同正文不换版 |
| 补充或普通发送 | 走 `onSendMessage`。暂停或失败后，任意普通新消息均使用默认 `keep` 激活原目标。已完成时走普通对话，无需按文案判断 |
| 审批或问询 | 沿用 `resume` 和原中断消息，禁止跳过中断直接继续或编辑 |
| 手动继续、重试 | 暂停用 `goal_action: 'continue'`，失败用 `retry`。`attach`、`resume`、继续和重试都省略 `goal_mode`。重复请求可能返回 HTTP 200 JSON 回执，按 Content-Type 区分 SSE 和 JSON |
| 两处停止按钮 | 运行中触发相同的 `pause` 回调，向 `session_content/stop/` 提交 `action: 'pause_goal'`。暂停被拒绝时保留原执行，不触发普通停止。普通对话仍使用 `onStopSending` 和 `@stop-streaming` |
| 删除、退出和切换 | 删除时先确认，再提交 `cancel_goal`。退出随下一条用户输入传 `goal_mode: 'cancel'`。切换时等待原目标删除生效，再新建 |

暂停编辑的第二次请求发往 `chat_completion/`。三个绑定字段来自编辑时的目标摘要。

```json
{
  "session_code": "s1",
  "execute_kwargs": {
    "stream": true,
    "stream_mode": "start",
    "persist_input": false,
    "goal_mode": "enable",
    "goal_id": "g1",
    "expected_goal_version": 1,
    "previous_run_id": "r1"
  }
}
```

若编辑时旧流刚好结束，只有 `STEER_RUN_ENDED` 可进入有序补发。等待流结束后再核对会话、目标版本、执行归属和中断。已完成、删除或切换会话时不补发。

## 使用方如何更新消息

1. 按会话隔离摘要和临时活动。`MESSAGES_SNAPSHOT` 只同步对话，不覆盖当前临时卡。显式目标换版替换原活动，保留用户原文。`revised` 只结束旧版，删除或退出后忽略该目标的迟到帧。
2. 校验流所属的会话和执行。同一个 `goal_id` 先比较 `goal_version`，同版用真实 `messageId` 定位，只应用更高的 `revision`，整表替换 `tasks`。沿用任务保留 `task_id`。只有 `goal_status` 能确认目标完成，不能靠已完成步数或 `RUN_FINISHED` 推断。
3. 新建或修改的用户消息设置 `property.goal_mode: true`。普通补充和退出消息省略标记。该标识不决定当前目标。按真实用户消息 ID 合并正文与标记。
4. `202` 仅表示已受理。结果未知时保留原键、原参数，按退避策略回原接口确认。编辑复用 `message_id`，其他控制复用 `command_id`。停止回执不含 `activity`。先编辑后暂停时，暂停可能作用于同一次执行中的新版目标。不要通过会话详情查询命令。
5. 暂停确认后设置 `messageStatus` 为 `MessageStatus.Complete`。有对应暂停快照时可保留步骤，否则只显示摘要。后续发送时同步更新 `messageStatus`，例如 `Pending` 或 `Streaming`。

## 本地示例

在 `packages/chat-x` 运行 `pnpm dev`，打开开发地址下的 `/?demo=goal-stream`。页面直接用 `Message[]` 回放一段发布周报对话，使用本地样例数据。组件接线见 `playground/goal/goal-stream.vue`，消息写入见 `playground/goal/message-stream.ts`。

1. 带 `property.goal_mode` 的用户消息发起目标。后续步骤更新同一条 `GOAL` 活动的 `content` 和 `revision`。
2. 两次工具调用分别读取发布单和灰度数据。`assistant.toolCalls[].id` 与 `tool.toolCallId` 对应。助手文本分段追加到同一条消息。手动暂停后，点击示例页头的「继续执行」恢复。
3. 第三步通过 `interrupt` 询问阅读对象，等待作答期间保留当前步骤。选择「研发团队」或「项目负责人」并点击「完成」后，在原中断消息回填结果，继续第四步。跳过时默认生成研发版。
4. 最后一条助手消息包含周报正文和 `property.artifacts`。点击 Markdown 文件可预览或下载，内容直接取自该消息。点击「重新演示」会清空本地对话并从第一条消息重新开始。

需要单独调试协议回执和异常场景时，访问 `/?demo=goal`。点击「刷新会话」只保留历史与当前摘要，再点击「接管当前执行」恢复步骤。「同步消息历史」演示历史更新不会清掉实时进度。可模拟 202、409、503、旧流结束和保存后启动失败。页面接线见 `playground/goal-demo.vue`，操作处理见 `playground/goal/consumer.ts`，报文和消息归并示例分别位于 `playground/goal/requests.ts` 和 `playground/goal/messages.ts`。这些示例不随组件库发布。
