# Changelog

## 2026-12-23 11:16:04

**Goal 目标模式（待发布）**

`@blueking/chat-x` 新增目标栏、步骤进度、目标操作和待采纳输入的气泡展示。本次适配业务协议 v3.3，组件包版本以实际发布为准。

- **仅使用普通对话**可沿用原配置。自定义消息渲染、菜单和快捷指令的项目请检查下方的类型变化。
- **只展示已有目标**时，把当前会话的目标摘要或实时快照合入 `messages` 即可。组件可以只读展示目标栏，不需要操作回调。
- **开放目标操作**时，由接入方检查 `capabilities.goal_protocol === 3`，确认服务端支持 v3.3 后传入 `onGoalAction`。能力值只区分主版本。`chat-x` 负责展示和交互，接入方负责请求、解析 SSE、合并消息和处理回执。

### Added

#### 在现有 ChatContainer 中接入

沿用现有的普通发送、停止和中断回调。示例中的 `canUseGoal` 表示已通过上述能力检查。支持执行中补充、改写或切换目标时，设 `canSteer` 为 `true`。`sendWhileStreaming` 默认关闭，不影响暂停。

```vue
<ChatContainer
  :key="sessionKey"
  v-model="input"
  :messages="messages"
  :message-status="messageStatus"
  :on-goal-action="canUseGoal ? handleGoalAction : undefined"
  :send-while-streaming="canSteer"
  :pending-steers="pendingSteers"
  :on-send-message="sendMessage"
  :on-interrupt-resume="resume"
  :on-stop-sending="stop"
  @stop-streaming="stop"
/>
```

切换会话时更换 `sessionKey`，按会话隔离草稿、消息、待采纳输入和执行信息，避免旧流写入新会话。

| 界面 | 显示条件与更新方式 |
| --- | --- |
| 「＋ → 目标」与输入框标签 | 传入 `onGoalAction` 后显示内置入口，选择后可新建。无需在 `menuSources` 添加 `goal`。分享和多选时隐藏输入区 |
| 用户气泡上方的「目标」 | 仅在 `UserMessage.property.goal_mode === true` 时显示。新建和修改全文时保存并回显该标记，普通补充和退出时省略。目标结束后历史标记保留 |
| 输入框上方的目标栏 | 取 `messages` 中最后一条显式目标，读取 `content.goal_status`。`running` 显示「进行中的目标」，`paused` 显示「已暂停」，有未处理的问询或审批时显示「待确认」。`failed` 保留目标栏并显示「失败」。`completed` 或 `cancelled` 收起目标栏和当前目标标签，不回退到旧目标 |
| 「第 N / M 步」 | 仅在 `running` 或 `paused` 时，从 `tasks` 取第一个执行中步骤，否则取最后一个暂停步骤。悬浮或聚焦可查看详情。仅有摘要、任务为空或尚无当前步时隐藏步数，协议没有独立的规划状态 |
| 普通任务步骤卡 | 快照的 `goal_content === ''` 时，仅在消息区展开步骤，不替换当前目标。正文非空的显式目标不在消息区重复渲染 |

#### 接收六种 GoalAction

`onGoalAction` 的类型为 `OnGoalAction`，支持同步和异步返回。返回 `false` 或抛错会保留草稿，不触发普通发送。返回 `true` 或正常结束表示接受本次提交。**目标栏只随接入方回填的 `messages` 更新**。除 `create` 外，操作都携带当前 `message`，提交前请核对会话、执行、`goal_id` 和 `goal_version`。

| `action.kind` | 额外字段 | 接入方处理 |
| --- | --- | --- |
| `create` 新建 | `draft` | 先调用 `session_content/` 保存带 `property.goal_mode: true` 的用户消息，再调用 `chat_completion/`，在 `execute_kwargs` 中传 `goal_mode: 'enable'`、`persist_input: false` |
| `edit` 修改 | `message, content` | `content` 是完整正文。执行中调用 `chat_steer/`，顶层传 `goal_id`、`message_id`、`input`，在 `execute_kwargs` 中传 `goal_mode: 'enable'`、`persist_input: true`，无需另存。手动暂停后按新建流程保存并启动，执行参数补充 `goal_id`、`expected_goal_version`、`previous_run_id` |
| `pause` 暂停 | `message` | 执行中的两个停止按钮都触发此操作。调用 `session_content/stop/`，传 `action: 'pause_goal'`。确认生效后更新目标并将 `messageStatus` 设为 `MessageStatus.Complete`。暂停被拒绝时保留原执行，避免再发普通停止请求 |
| `delete` 删除 | `message` | 用户确认后调用 `session_content/stop/`，传 `action: 'cancel_goal'`。生效后移除临时目标，保留历史对话 |
| `switch` 切换 | `message, draft` | 确认后只回调一次 `switch`。先等旧目标的 `cancel_goal` 生效，再按 `create` 新建 |
| `exit` 退出 | `message, draft` | 关闭当前目标标签后可撤销，下一次发送才触发。传 `execute_kwargs.goal_mode: 'cancel'`。有活动执行时走 `chat_steer/`，否则先保存再启动 |

- 按 `GoalDraft.entry` 处理草稿。`input` 携带 `content`、`docSchema` 和可选的 `shortcut`。`form` 携带 `shortcut` 和 `formModel`。`shortcut` 由实例方法 `submitShortcut(shortcut)` 直接提交。三种入口都可携带 `model`、`reasoningEffort` 和 `cite`。普通表单仍触发 `shortcutSubmit`。
- 普通补充走 `onSendMessage`，省略 `execute_kwargs.goal_mode`，默认保留当前目标（`keep`）。暂停或失败后发送普通消息可重新激活原目标。问询或审批走原中断的 `resume`，处理前不能直接编辑或继续。
- 手动继续和失败重试由接入方提供入口。调用 `chat_completion/` 时在 `execute_kwargs` 传 `goal_action: 'continue'` 或 `'retry'` 及 `previous_run_id`，省略 `goal_mode`。这两项不触发 `onGoalAction`。重新执行时同步更新 `messageStatus` 为 `Pending` 或 `Streaming`。
- 上述请求都带 `session_code`。新建、改写、退出、继续和重试的执行请求在 `execute_kwargs` 中传 `stream: true`、`stream_mode: 'start'`。暂停、删除、继续和重试都需要 `goal_id`、`expected_goal_version`、`command_id`。停止接口另传 `run_id`，继续和重试的控制字段放在 `execute_kwargs` 内。
- HTTP 202 仅表示受理。结果未知时按原参数退避重试，控制操作复用 `command_id`，Steer 复用 `message_id`。已保存但启动失败时只重试启动。根据 `Content-Type` 区分 SSE 与 JSON 回执。
- 运行中编辑遇到 `STEER_RUN_ENDED` 时，等原流结束。只有确认仍是同一会话、目标版本和执行，且目标已暂停、没有待处理的中断时，才按暂停编辑流程补发。

#### 恢复会话和合并实时进度

摘要和快照都使用 `MessageRole.Activity` 和 `MessageContentType.Goal`（`'GOAL'`）。将下面的快照放入 `messages`，可看到「进行中的目标」和「第 1 / 2 步」。将 `goal_status` 改为 `'completed'` 即可验证目标栏收起。

```ts
import { MessageContentType, MessageRole, MessageStatus, type GoalActivityMessage } from '@blueking/chat-x'

const goal: GoalActivityMessage = {
  id: 'm1', messageId: 'm1', role: MessageRole.Activity,
  activityType: MessageContentType.Goal, status: MessageStatus.Complete,
  content: {
    goal_id: 'g1', goal_version: 1, revision: 1, source_message_id: 'u1',
    goal_content: '整理本周发布记录并标注风险', goal_status: 'running',
    tasks: [
      { task_id: 't1', subject: '汇总记录', description: '读取发布单', status: 'running' },
      { task_id: 't2', subject: '标注风险', description: '核对灰度数据', status: 'pending' },
    ],
  },
}
```

`message.status` 表示单条消息状态，`messageStatus` 控制本轮交互。**只有 `content.goal_status` 能确认目标是否完成**，不能根据步数或 `RUN_FINISHED` 收起目标栏。

1. **刷新或切换会话**时，从 `session_property.goal_info` 恢复 `GoalInfoMessage`。`content` 包含 `goal_id`、`goal_version`、`source_message_id`、`goal_content`、`goal_status`、`run_id`。使用本地唯一的 `id` 和 `messageId`，无需补造 `revision` 和 `tasks`。历史接口及 `MESSAGES_SNAPSHOT` 只同步对话，保留当前临时目标。
2. **接管已有执行**时用 `attach`。收到 `activityType: 'GOAL'`、`replace: true` 的 `ACTIVITY_SNAPSHOT` 后，核对会话和执行归属，用真实 `messageId` 和完整快照替换摘要。同一 `goal_id` 先比较 `goal_version`，同版按真实 `messageId` 仅接受更高的 `revision`。版本号与修订号都需为正安全整数。每次整表替换 `tasks`，保留已有任务的 `task_id`。
3. **换版、删除或退出**时，每个会话只保留一个当前显式目标。`revised` 只结束旧版。删除或退出生效后忽略旧目标的迟到快照，保留用户原文和交付内容。

### Changed

- **待采纳输入**沿用 `pendingSteers`。有目标时在消息末尾展示用户气泡，普通对话继续使用 `SteerPendingList`。`SteerPendingItem` 传入 `messageId`、`content`，修改目标时加 `property.goal_mode: true`。等待时沿用蓝色圆环，提供 `retry` 时显示「发送失败」和「重试」。
- **正式回显**时，用 `rawEvent.data.input_id` 匹配待采纳项的 `messageId`，从 `pendingSteers` 移除该项。按正式 `messageId` 将正文和 `rawEvent.data.message.property.goal_mode` 合入 `messages`。同一输入只放在一个列表中，避免重复显示。
- **单条用户消息**新增顶层 `UserMessage.loading?: boolean`。接入方直接在 `messages` 中展示等待确认的输入时，设为 `true` 可显示圆环并隐藏该条工具栏。末条用户消息等待确认时不再追加助手加载提示。正式回显后清除该字段。
- **助手过程栏**沿用 `enableMessageCollapse`，默认开启。仅有目标快照时隐藏。要展示耗时，请在用户提问和最终回复上提供 `createdAt`（毫秒时间戳或可解析的时间字符串），耗时包含等待用户确认的时间。

### 升级检查

- **自定义渲染与类型映射**需覆盖 `MenuItemType` 的 `'goal'` 和 `MessageContentType.Goal`。`ActivityMessage.content` 新增 `GoalInfo` 和 `GoalContent`。`property.extra.context[]` 支持 `checkboxGroup`，动态字段值从 `string` 放宽为 `unknown`，读取前先判断类型。
- **自定义消息区**可从 `ChatContainer` 的 `#default` 取得 `goalCard` 和 `pendingSteers`。自定义 `#group` 或 `onAgentAction` 仍会收到原始消息组，可用 `isMessageListItem` 过滤显式目标。独立使用 `MessageContainer` 时自行传入 `pendingSteers` 和 `steerRetryDisabled`。
- **自行组合组件**时，`ChatInput` 可通过 `useGoalMode` 返回的 `composer` 设置 `goalComposer`，用 `#panel` 展示编辑面板。包入口导出 `GoalBar`、`GoalProgress`、`GoalTaskList`、`GoalTag`、`GoalActivityContent`、`GoalIcon` 和 `selectGoalProgress`。
- **已接入早期 Goal 分支**的项目请移除 `#pending` 和 `GoalPlanning`，等待采纳的输入改用 `pendingSteers`，无需推断「正在规划下一步」。操作携带的 `message` 类型扩展为 `GoalMessage`，用 `isGoalMessage` 识别摘要和快照，读取 `tasks` 前先用 `isGoalActivity` 判断。`GoalContent.reason` 仅保留 `removed`、`mode_cancelled`、`revised`。

### 本地联调

在 `packages/chat-x` 运行 `pnpm dev`，访问开发服务下的两个示例。示例使用本地模拟数据，不随组件包发布。

- [周报对话](./playground/goal/goal-stream.vue) `/?demo=goal-stream` 可验证暂停与继续、问询恢复、步骤更新和完成收起。
- [协议示例](./playground/goal-demo.vue) `/?demo=goal` 可验证刷新恢复摘要、接管恢复步骤、同步历史、重复回执和保存成功后启动失败。

完整代码见[目标模式接入指南](./wikis/components/setup/goal-mode.md)、[操作类型](./src/types/goal.ts)、[消息类型](./src/ag-ui/types/goal.ts)、[请求构造](./playground/goal/requests.ts)、[回执处理](./playground/goal/consumer.ts)和[消息合并](./playground/goal/messages.ts)。

## 2026-11-17 11:30:00

修复提问吸附后「在对话中定位」被挡住，以及分享态分叉点仍可点击。

### Fixed

- 产物侧栏「在对话中定位」滚到回答时，若同一轮用户提问正在吸附，滚动位置扣掉提问高度，回答开头不再被挡住。目标不在消息列表内时仍退回 `scrollIntoView`。
- 分享态（`RenderMode.Share`）不把 `onForkSourceClick` 传给分叉点消息。未传入该回调时，分隔线没有 `role="button"` 和手型光标。

### Changed

- 吸附提问的底色由写死的 `#fff` 改为 `var(--ai-message-sticky-bg, #fff)`。默认仍是白色；宿主消息区背景不同时，在容器上覆盖该变量。

## 2026-11-13 12:10:00

AI 消息工具栏新增「新建分支会话」。分支会话在分叉点展示可点击的「从其他会话中继续」。回复超过一屏时，本轮用户提问在所在轮次内吸附置顶。创建分支、替换消息列表和切换会话由接入方在回调里完成。

### Added

- `CONST_MESSAGE_TOOLS` 在「重新生成」和「分享」之间新增 `{ id: 'fork', name: '新建分支会话', description: '新建分支会话' }`，图标为导出的 `ForkIcon`（`ToolIconsMap.fork`，类名 `ai-fork-icon`，16×16）。悬停助手组时与复制、重新生成一起出现。点击走已有 `onAgentAction(tool, messages)`：`tool.id === 'fork'`，第二个参数是**当前助手组**的消息（含该组内的 reasoning、tool 等），用来确定分叉点。`Test` 模式仍保留该项（此模式只去掉 `share`）。分享态不渲染整条工具栏。不需要时在 `messageTools` 传入 `{ id: 'fork', hidden: true }`。
- 分叉点是一条 `role: 'info'` 且 `property.fork_info` 有值的消息。导出类型 `MessageForkInfo`，字段与后端 `property.fork_info` 一致：
  - `source_session_code: string`：来源会话编码，切回时使用
  - `source_content_id: number | string`：点击「新建分支会话」时所在消息的 ID
  - `last_copied_content_id?: number | string`：新会话复制到的最后一条消息 ID
- 存在 `fork_info` 时，`InfoMessage` 忽略 `content`，渲染为「`ForkIcon` + 文案『从其他会话中继续』」。根节点追加 `is-fork`，可点击节点为 `role="button"`，支持点击和回车。文案走内置文案：`新建分支会话` / `New branch chat`，`从其他会话中继续` / `Continued from another chat`。
- `ChatContainer`、`MessageContainer` 新增 `onForkSourceClick(forkInfo, message)`。`message` 是这条分叉点 info 消息。接入方用 `forkInfo.source_session_code` 切回来源会话；来源会话已删除时进入哪条会话，由接入方决定。
- `ChatContainer` 的 `#default` 作用域带上同一个 `onForkSourceClick`。替换默认消息区时，把它传给自己的 `MessageContainer`。
- `#message`、`MessageRender`、`InfoMessage` 上的 `onForkSourceClick(forkInfo)` 只接收 `forkInfo`，当前消息已由容器绑定。自定义 `#message` 时把插槽参数传给 `MessageRender`（`<MessageRender v-bind="slotProps" />`），分隔线才会触发外层回调。`#group` 替换整组默认内容时，该组的内置工具栏（含 fork）需自行渲染。
- `useMessageGroup` 对带 `fork_info` 的 info 先结束当前助手组，再单独成组，组 `type` 为 `MessageRole.Info`。分隔线排在上一轮回复的工具栏之后，不进入该轮的复制、删除、反馈，也不显示过程状态栏和多选框。不带 `fork_info` 的 info 仍并入当前助手组。

消息与回调：

```ts
import {
  type IToolBtn,
  type InfoMessage,
  type Message,
  type MessageForkInfo,
  MessageRole,
  MessageStatus,
} from '@blueking/chat-x';

const forkPoint: InfoMessage = {
  id: 'fork-1',
  messageId: 'fork-1',
  role: MessageRole.Info,
  content: '',
  status: MessageStatus.Complete,
  property: {
    fork_info: {
      source_session_code: 'session-source',
      source_content_id: 'assistant-2',
      last_copied_content_id: 'assistant-2',
    },
  },
};

const handleAgentAction = async (tool: IToolBtn, groupMessages: Message[]) => {
  if (tool.id !== 'fork') return;
  const anchor = groupMessages.at(-1);
  // 以 anchor 为分叉点创建分支；成功后把当前 messages 换成新会话：
  // 复制到本轮为止的历史 + forkPoint，fork_info.source_session_code 写来源会话
};

const handleForkSourceClick = (forkInfo: MessageForkInfo, message: Message) => {
  // message 是这条分叉点 info
  // 按 forkInfo.source_session_code 切回来源会话；来源不存在时进入新会话
};
```

```vue
<ChatContainer
  :messages="messages"
  :on-agent-action="handleAgentAction"
  :on-fork-source-click="handleForkSourceClick"
/>
```

### Changed

- 聊天态下，用户提问组在所在问答轮次内吸附置顶。组节点追加 `is-sticky`（`position: sticky; top: 0; z-index: 1`，白底盖住正在滚过的回复）。轮次容器是 `.ai-message-turn`：每个用户消息组开启新一轮，其后的助手回复和分叉点 info 留在这一轮；滚到下一轮提问时，上一轮提问随该轮离开。无新增开关。分享态（`RenderMode.Share`）和多选态（`enableSelection`）不吸附。底部「停止生成 / 返回底部」保持 `z-index: 10`，位于吸附提问之上。
- 消息定位器改为在滚动容器内用 `[data-message-group-id]` 查找。消息组包在轮次容器里时仍能定位。目标组带 `is-sticky` 时，滚动位置取所在轮次容器的 `offsetTop`，吸附过程中提问自身的 `offsetTop` 会变。

## 2026-11-10 12:40:00

模型选择器下拉改为默认向下展开。

### Changed

- `ModelSelector`：下拉默认 `placement` 由 `top-end` 改为 `bottom-end`，在触发器下方展开、右边缘对齐；下方空间不足时自动翻转到上方。接入方通过 `tippyOptions.placement`（经 `ChatContainer` 时为 `commonTippyOptions.placement`）指定的方向仍优先生效。描述卡片定位不变。

## 2026-11-03 16:20:00

修复模型描述卡片出现在选项上方时，鼠标移入卡片就会消失、无法调节思考深度的问题。

### Fixed

- `ModelSelector`：描述卡片已展示时，划过其他选项不再立刻关闭。卡片出现在上方时鼠标必须经过中间项才能进入卡片，路过不会销毁当前卡片；停在新选项上约 300ms 后再切换。进入卡片会取消待切换。

## 2026-11-02 18:00:00

模型选择器支持配置思考深度，模型 hover 描述改为可交互的描述卡片。

### Added

- `ModelSelector`：模型 `property.reasoning.supported_efforts` 非空时，hover 描述卡片底部展示「思考深度」分段滑块，可点击、拖动或用 ← / → / Home / End 切换档位；档位文案悬停用原生 `title` 展示 `desc`。只有一个档位时显示为整条且不可操作，禁用模型的滑块不可操作。
- `ModelSelector` / `ChatInput` / `ChatContainer` 新增 `v-model:reasoning-effort`（`null | ReasoningEffort`）与 `reasoningEffortChange(model, effort)` 事件，组件只负责交互，由接入方写入会话。为空时按模型 `default_effort` 展示；切换模型时清空。在非当前模型的卡片上改档位，会先选中该模型再写入档位，下拉保持展开。
- 触发器与当前模型选项的名称后回显档位文案，档位为 `none` 时不显示。
- `ChatInput` 的 `#model-selector` 插槽参数新增 `reasoningEffort`。
- 导出类型 `IModelReasoning`、`IReasoningEffortOption`、`ReasoningEffort`；`IModelProperty` 新增 `reasoning?: IModelReasoning | null`。

### Changed

- 模型描述由深色气泡改为白底描述卡片：标题为模型名，描述最多 3 行，无描述显示 `--`；有描述或支持思考深度时展示。卡片可交互，鼠标移入不会关闭，离开选项和卡片约 100ms 后关闭；拖动滑块时移出卡片不关闭。

## 2026-10-28 11:42:07

调整助手消息组的折叠边界，并支持统一关闭顶层折叠、过程状态栏和耗时展示。

### Added

- `ChatContainer` / `MessageContainer` 新增 `enableMessageCollapse?: boolean`，默认 `true`。设为 `false` 时，所有轮次完整展示消息，并隐藏整个过程状态栏，包括折叠箭头、「已完成 / 处理中 / 失败 / 已停止 / 已禁用」及耗时；工具栏和消息内部的折叠行为保持不变。
- 开关支持动态切换，重新开启后恢复折叠、过程状态栏和耗时。普通对话与分享模式均遵循此配置。

### Changed

- 每轮独立计算折叠边界：终态默认保留最后一条 `assistant` 本身及其后全部消息，仅折叠此前的消息。
- 若本轮更早的位置出现 `flow_agent` 或第三方审批（`aidev:tool_approval`），则从首次出现的位置起保留全部消息，后续新增 `assistant` 不会重新隐藏这些消息。审批中断及已处理、已取消的审批结果回显均适用。
- 当前轮生成中或本轮没有 `assistant` 时全部展示；展示起点位于首位时不显示折叠箭头。点击展开 / 收起及再次生成结束后自动收起前序消息的行为保持不变。

## 2026-10-14 20:31:00

模型选项的描述改为 hover 气泡，并跟上外层 tippy 的挂载点、位置和层级。

### Added

- `ModelSelector`：`description` 去掉首尾空白后若仍有内容，选项 hover 约 300ms 后用 `ai-chat-box` 气泡展示纯文本。同一列表同时只保留一个气泡；鼠标离开、列表滚动、搜索替换列表或下拉收起时关闭。禁用项只要有描述，悬停同样展示。

### Changed

- 有描述时不再用原生 `title` 展示描述，名称上的 `title` 也会去掉。无描述或仅空白时，名称仍用原生 `title` 提示全名。
- 描述气泡复用 `tippyOptions` 的 `appendTo`、`placement`、`zIndex`。未传时分别是 `document.body`、`auto`、`EDITOR_MENU_Z_INDEX`（10001）。经 `ChatContainer` 使用时，这三项来自 `commonTippyOptions`（全屏会把 `appendTo` 改到全屏容器）。下拉本身仍整包接收 `tippyOptions`。

## 2026-10-14 12:06:15

助手回复增加过程状态栏。生成中显示「处理中」，终态显示已完成、失败、已停止或已禁用；多条消息时默认折叠，只留下最后一条。

### Added

- `MessageContainer` 为每一轮有内容的助手消息组展示过程状态栏。生成中（`streaming` / `stop-loading` / `fetching` / `pending`，且非分享态）最后一组显示「处理中」并带文字闪动，不显示耗时。终态按组内最后一条显示「失败 / 已停止 / 已禁用」，其余为「已完成」。
- 终态耗时从紧邻的上一条用户消息 `createdAt` 算到组内最晚的 `createdAt`。缺少端点或间隔为 0 时不显示；不足 1 秒显示 `<1s`。文案与时长之间是空格，形如「已完成，耗时 2m2s」。
- 终态且至少两条消息时可折叠，默认只渲染最后一条，点击状态栏展开或收起。

### Changed

- 折叠后，未展开的前序消息不进入 DOM，`#default` 也只收到当前可见消息。`#group` 会替换整组默认内容，过程状态栏不再自动出现。
- 分享态下过程状态栏按终态展示，不显示「处理中」。
- 工具调用进行中的文字闪动与过程状态栏「处理中」共用 `text-shimmer`，动效参数不变。

## 2026-09-23 15:32:02

下线侧栏内建「执行情况」Tab。对话流标题栏的执行统计保留。侧栏常驻默认 Tab 改由容器注入，`ChatContainer` 使用「文件产物」。

### Breaking Changes

- 下线侧栏内建「执行情况」Tab，不再导出 `ExecutionSummary`。`useCustomTabProvider` 必须传入 `defaultTab` 作为常驻默认 Tab，不再内建名为 `execution` 的 Tab；移除 `EXECUTION_TAB_NAME` 与 `executionTabVisible`。`ChatContainer` 以「文件产物」作为该默认 Tab（不可关闭，无产物时展示空态）。
- `CustomTab.icon` 由字符串改为 Vue 组件；新增 `loadOnSelect`，缺省 `true`。自持数据的 Tab（如文件产物）置 `false` 后，选中时不触发 `onTabChange`。
- `useMessageGroup` 移除入参 `keyword` 与返回值 `executionGroups`；`MessageGroup` 移除 `userMessageTitle`。
- `HighlightKeyword` 不再注入全局关键词，调用方需传入 `keyword`；未传时不高亮。

### Changed

- 侧栏 Tab 的图标与内容改由 Tab 自身的 `icon`、`data.component` 提供，容器不再按 `name === 'file-artifact'` 特判。`FileArtifactPanel` 从 `ARTIFACT_PREVIEW_TOKEN` 读取产物列表与命中态。
- 对话流 FlowAgent 标题栏「执行情况：成功 N / …」保留；失败节点的重试 / 跳过仍只出现在对话流，分享态只读。

## 2026-09-23 10:41:54

### Breaking Changes

- `FunctionCall.type` 重命名为 `function_type`，避免与 `ToolCall.type` 冲突。取值仍为 `'function' | 'mcp' | 'skill'`；不填时仍按 `mcpName` 兼容判定为 MCP。

## 2026-09-22 23:59:59

### Breaking Changes

- 用户消息的富文本文档从 `property.extra.docSchema` 移至 `property.docSchema`，与 `extra` 同级；发送、编辑回填及编辑确认后的持久化需使用新字段位置。

- + 号「添加」分组只保留内置「文件」项；移除「图片」项、`MenuItemType` 的 `'image'`，以及导出常量 `IMAGE_UPLOAD_ACCEPT`。图片与其它允许类型都通过「文件」入口（`accept` / `DEFAULT_UPLOAD_ACCEPT`）选择。

### Added

- **上传附件自动进入文档**：`ChatInput` 发送前把待发送附件补成一行 `artifact` 标签写进 `onSendMessage` 的 `docSchema`（`file` → `artifact`、文件名 → `label`、上传接口 `path` → `value`），业务方原样持久化即可，无需从 `content` 的 Binary 反推。编辑回填的文档已含该文件标签时按 `value` 去重，不重复追加。附件展示名仍取本地 `File.name`，选中即可见、不等上传返回。
- 新增工具函数 `toArtifactTagNode` / `appendArtifactTags` / `omitArtifactTags`，供附件与 `artifact` 标签互转。
- `ChatInput` / `ChatContainer` 新增 `deleteFile(file: Partial<UploadFile>)` 事件（模板监听 `@delete-file`）：取消输入框附件时携带 `id` 等文件信息，供业务方调用删除接口；UI 立即移除附件，不等待接口结果，成功或失败均不恢复附件。
- Playground 新增上传、删除及本地文件下载 mock，上传响应包含 `id` / `path`；补充已上传文件和无 `outputId` 的历史附件示例，支持验证引用、预览及菜单过滤行为。
- `ModelSelector` 新增 `show` 事件：下拉真正展开时触发。`ChatInput` 默认模型选择器会据此收起输入框菜单；自定义 `#model-selector` 时需自行处理。

### Changed

- `@` / `+` 的会话文件只收集具有 `outputId` 的条目，不再回退到 URL 或文件名；手动传入的 `artifact.id` 必须使用文件 `outputId`。
- 上传响应 `path` 映射为附件 `outputId`，上传成功后即可引用、预览；发送时保留该身份，待发送附件、用户消息附件与助手产物共用侧栏预览和下载流程。

- 单文件上传大小限制调整为严格小于 20 MB（`20 * 1024 * 1024` 字节），文件选择、拖拽、粘贴及 `FileUploadBtn` 共用此限制，大小提示同步更新。
- 输入框菜单改由内部 `InputMenu` 用 vue-tippy 挂到输入框上（默认 `appendTo` body，与框体等宽、上方 8px），不再使用绝对定位。

### Fixed

- 上传附件不再同时以文件卡片和 Mention 标签重复展示：`UserMessage` 回显与编辑回填前会剥掉 `value` 命中当前附件的 `artifact` 标签（`outputId` 与 `id` 都参与匹配，兼容只剩 `id` 的历史消息）。
- 修复仅含 `id` 的回填附件无法取消的问题，删除时优先按文件 `id` 匹配。
- 带 `outputId` 的图片附件在缩略图失效后仍可打开产物预览；取消或发送附件后，同步清理待发送文件的菜单与预览数据。
- 输入框菜单不再被外层容器 `overflow` 裁切或盖住。
- 展开模型选择器时同步收起输入框菜单。

## 0.0.52-beta.1 (2026-09-03 11:56:52)

输入区资源引用能力重构：`/` `@` `\` 与左下角 `+` 共用统一菜单；选中资源以 Mention 标签插入，发送后可还原、编辑可回填；会话产物支持从消息卡片 / 侧栏引用进输入框。

### Breaking Changes

- `ChatContainer` / `ChatInput` 的 `prompts`、`resources`、`skills` 合并为统一数据源 `menuSources: IInputMenuItem[]`，按 `type` 分发到不同触发方式：
  - `/` → `skill` / `mcp` / `tool`
  - `@` → `knowledgebase` / `doc` / `artifact`
  - `\` → `prompt`
  - `+` → 以上全部，并在支持上传时附带内置「文件」「图片」项
- 移除 `IAiSlashMenuItem` / `IAiSlashGroupItem` / `ISkillListItem`，改用 `IInputMenuItem`、`MenuItemType`、`MenuTrigger`
- 移除组件 `AiSlashEditor`、`AiSlashMenu`、`AiSkillList`、`AiPromptList`
- 消息工具栏默认不再提供「引用」（整段 cite）；改为按资源引用（Mention 标签）
- `onSendMessage` 第二参数为编辑器文档 `docSchema: TagSchema`，用于还原已选资源标签；`content` 仍是纯文本，不改后端契约

迁移示例：

```ts
import type { IInputMenuItem } from '@blueking/chat-x';

const menuSources = shallowRef<IInputMenuItem[]>([
  { id: 'skill-ops', name: '运维 Skill', type: 'skill' },
  { id: 'kb-ops', name: '运维知识库', type: 'knowledgebase' },
  { id: 'prompt-code', name: '写代码', type: 'prompt', content: '帮我写一段代码' },
]);
```

```vue
<ChatContainer
  :messages="messages"
  :menu-sources="menuSources"
  :on-send-message="handleSendMessage"
/>
```

### Added

- **统一资源菜单**：`InputMenuPanel` + `useInputMenu` + `useMenuTrigger`；分组默认展示 4 条，超出折叠为「更多 +N」；组内无数据时不渲染该分组
- **+ 号聚合菜单**：新增 `AddMenuBtn`，点击唤起全部资源分组；「添加」分组内置「文件」「图片」两项，共用同一套上传校验与 `onUpload`。「图片」打开系统选择器时临时使用 `IMAGE_UPLOAD_ACCEPT`
- **上传常量**：导出 `IMAGE_UPLOAD_ACCEPT`（与 `ALLOWED_UPLOAD_EXTENSIONS.image` 同源）；入队校验仍走 `accept` / `DEFAULT_UPLOAD_ACCEPT`
- **Mention 标签**：`MentionTag` / `MentionText`；选中后以「图标 + 蓝色名称」内联插入；有描述时 hover 气泡；会话产物标签可点击打开侧栏预览
- **发送还原 / 编辑回填**：用户消息 `property.extra.docSchema` 保存富文本文档；仅含 tag 时走结构化渲染，历史纯文本消息表现不变
- **会话产物引用**：消息区文件卡片、侧栏产物预览可一键把文件以标签插入输入框（只读 / 分享态隐藏入口）
- **自动收集会话产物**：`collectMessageArtifacts` 从助手 `artifacts` 与用户附件收集；业务未自行传入 `artifact` 时自动拼进 `@` 菜单
- **跨层插入**：`useInputMention` provide/inject，任意深度组件可 `insertMention`
- **用户消息折叠**：`CollapsibleContent`，正文最高 200px，超出展示「显示更多 / 收起」
- **ResourceIcon**：菜单项与标签共用类型默认图标（远程图失效回退内置图标；产物按文件后缀推导）；新增 `image` → `ImageUploadIcon`、`prompt` → `PromptIcon`
- npm 包发布 `skills/` 目录，供 Agent 消费 chat-x 组件文档

### Changed

- placeholder 按实际可用 `type` 按需展示 `/` `@` `\` 提示行，没有对应资源时不提示
- 已插入的标签不再出现在菜单中，避免重复选中
- 编辑用户消息时优先用 `docSchema` 回填，并在输入框挂载后聚焦到末尾
- `IModelOption.icon` 支持 URL 字符串或 Vue 组件
- 全屏外 tippy 默认 `appendTo: document.body`

### Removed

- 旧 slash 菜单实现及 `resourceTypeMap` 类型色板
- 默认消息工具中的 cite（复制 / 重新生成 / 分享、复制 / 编辑 / 删除 保留）
