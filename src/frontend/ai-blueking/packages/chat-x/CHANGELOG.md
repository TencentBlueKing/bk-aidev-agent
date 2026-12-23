# Changelog

## 2026-12-23 11:16:04

**Goal 目标模式（待发布）**

`ChatContainer` 支持在输入框上方展示目标和步骤进度，并通过 `onGoalAction` 交给接入方处理目标操作。普通对话无需新增目标配置，原有功能开关的迁移见下方 `features` 升级说明。完整示例见[目标模式接入指南](./wikis/components/setup/goal-mode.md)。

### Added

| 需要的能力 | 如何接入 |
| --- | --- |
| 显示目标栏 | 在 `messages` 中传入 `GoalActivityMessage` 完整快照，设置 `role: MessageRole.Activity`、`activityType: MessageContentType.Goal`（`'GOAL'`）。目标正文非空且有当前步骤时同时显示进度 |
| 开放目标操作 | 给 `ChatContainer` 传入 `onGoalAction`。默认输入框会提供「＋ → 目标」，无需配置 `menuSources`。省略回调仍能查看已有目标 |
| 标记用户气泡 | 仅对需要标记的消息设置 `property.goal_mode: true`。气泡标记独立于当前目标，目标结束后可保留 |
| 生成中补充或编辑 | 开启 `features.sessionSteer`。直接补充仍走 `onSendMessage`，修改目标全文走 `onGoalAction` 的 `edit` |
| 展示待采纳输入 | 将 `SteerPendingItem[]` 传给 `pendingSteers`。有当前目标时在消息末尾展示气泡，普通对话沿用输入框上方的 `SteerPendingList` |

**目标栏按消息顺序和 `content.goal_status` 更新。** `running`、`paused`、`failed` 保留目标栏。暂停且有待答问询或待处理审批时显示「待确认」。`completed` 或 `cancelled` 收起目标栏和当前目标标签。完整快照的 `goal_content === ''` 表示普通任务组，只在消息区展示步骤卡片。

**目标操作通过一个回调分发。** `OnGoalAction` 接收以下六种 `GoalAction`，支持同步或异步返回。

| `kind` | 携带字段 | 触发时机 |
| --- | --- | --- |
| `create` | `draft` | 选择新建并提交 |
| `switch` | `message`、`draft` | 已有目标时再次新建，提交并确认，只回调一次 |
| `edit` | `message`、`content` | 保存目标栏中的完整正文 |
| `pause` | `message` | 运行中的目标通过任一默认停止按钮暂停，受 `features.stopGeneration` 控制 |
| `delete` | `message` | 确认删除当前目标 |
| `exit` | `message`、`draft` | 关闭当前目标标签后提交下一条输入，提交前可撤销 |

返回 `false` 或抛错时保留草稿，正常返回 `true` 或 `void` 表示接受本次提交。接入方负责处理请求并回填 `messages` 和 `messageStatus`。编辑生效后替换当前目标，删除生效后移除当前目标或标为 `cancelled`，保留原有对话。组件不会根据回调返回值生成或删除目标消息。

### Changed

- `UserMessage` 新增顶层 `loading?: boolean`。开启后显示原有蓝色等待圆环、隐藏该条工具栏，末条用户消息不会再触发额外的助手加载占位。用 `pendingSteers` 展示时，传入 `retry` 会改为显示「发送失败」和「重试」。收到正式消息后由接入方移除待采纳项。
- 默认消息列表和定位器跳过仅含显式目标的分组。普通任务步骤卡在过程折叠后仍可见。助手过程栏支持「已暂停」「待确认」「失败」，仅有目标活动时不额外显示过程栏。
- `ChatContainer` 的 `#default` 新增 `goalCard` 和 `pendingSteers`。独立使用 `MessageContainer` 可传 `pendingSteers` 和 `steerRetryDisabled`。独立使用 `ChatInput` 可传 `goalComposer`，用 `#panel` 展示临时编辑区。

### 升级检查

- **恢复会话和处理目标操作**时统一使用 `GoalActivityMessage`。每条快照都需要正安全整数 `revision` 和数组 `tasks`。缺少任一字段时无法恢复目标栏。已有快照且 `tasks: []` 时可以显示目标栏，步数隐藏。
- **自定义菜单和渲染**时，补齐 `MenuItemType` 的 `'goal'` 与 `MessageContentType.Goal`。`ActivityMessage.content` 新增 `GoalContent`。读取 `tasks` 前用 `isGoalActivity` 判断，自定义分组可用 `isMessageListItem` 过滤显式目标。独立组装输入区时可复用 `useGoalMode` 和 `GoalBar`。
- **使用快捷指令**时，确保 `features.shortcuts` 已开启，按 `GoalDraft.entry` 区分 `input`、`form`、`shortcut`。普通表单仍走 `shortcutSubmit`。已选择新建、切换或准备退出时，可调用实例方法 `submitShortcut(shortcut)` 直接提交指令。`property.extra.context[]` 新增 `checkboxGroup`，动态字段值为 `unknown`，请先判断类型。
- **试用过早期 Goal 分支的项目**可移除对 `#pending` 和 `GoalPlanning` 的依赖，待采纳输入改用 `pendingSteers`。没有当前步骤时只显示目标栏。`GoalContent.reason` 仅保留 `removed`、`mode_cancelled`、`revised`。

在 `packages/chat-x` 运行 `pnpm dev`，用 [`/?demo=goal-stream`](./playground/goal/goal-stream.vue) 查看周报对话，用 [`/?demo=goal`](./playground/goal-demo.vue) 验证编辑、删除和消息回显。两个示例均使用本地数据。

## 2026-12-21 17:38:22

### Breaking Changes · ChatContainer 统一使用 features

**未发布，供 `ai-blueking` 对接。** 本次只改动 `@blueking/chat-x`。`ChatContainer` 用一个 `features` 属性管理 15 项常驻功能，移除了 4 个同义属性和 `IToolBtn.hidden`，没有兼容别名。平台 11 项能力中有 5 项映射到组件开关，其余 6 项由业务配置页或中断流程处理。

建议先按第 1、2 节替换旧配置，再用第 3 节合并平台能力。第 4、5 节列出插槽、回调和 SDK 各入口要改的位置，第 6 节提供扫描命令和联调验收场景。

> **升级前先核对两处行为。** 直接升级后，原来通过 `hidden: true` 隐藏的编辑、删除、重新生成和分享按钮可能重新出现。原来通过 `supportUpload`、`sendWhileStreaming` 开启的上传和生成中引导则会关闭。请把组件升级和调用方迁移放在同一次联调中验证。

#### 1. ChatBot 最小接入改动

在 [`chat-bot.vue`](../ai-blueking/src/components/chat-bot.vue) 的 `ChatContainer` 上移除 `:send-while-streaming`、`:support-upload`、`:enable-message-collapse`，改传 `:features="effectiveFeatures"`。保留原有的消息状态、工具文案、自定义按钮、数据源和事件绑定。以下只列出相关绑定，`effectiveFeatures` 的计算见第 3 节。

```vue
<ChatContainer
  v-model:render-mode="internalRenderMode"
  :model-value="userInput"
  :messages="messages"
  :message-status="messageStatus"
  :message-tools-status="messageToolsStatus"
  :features="effectiveFeatures"
  :message-tools="props.messageTools"
  :update-tools="props.updateTools"
  :on-send-message="handleSendMessage"
  :on-stop-sending="handleStopSending"
  @stop-streaming="handleStopStreaming"
/>
```

- `ai-blueking` 现有的 `enableSteer`、`enableModelSelect`、`enableMessageCollapse` 分别迁到 `features.sessionSteer`、`features.modelSelector`、`features.messageCollapse`。原有的 `effectiveSupportUpload` 对应 `features.fileUpload`。SDK 目前默认允许上传和引导，需在合并平台限制**之前**补上这两项默认值，并保留调用方显式传入的 `false`。
- [`use-chatbot-state.ts`](../ai-blueking/src/components/composables/use-chatbot-state.ts) 中的 `CLAW_HIDDEN_*` 和 `withClawHiddenTools` 依赖旧的 `hidden`。将限制移到计算 `effectiveFeatures` 的地方。原先只为隐藏工具而创建的 `effectiveUserMessageTools` 可以移除。若有自定义用户侧工具，仍通过 `userMessageTools` 传入。
- 标题栏的 `dropdownMenuConfig.showShare` 属于 SDK。若统一到 SDK 的 `features.sessionShare`，请在外层消费该扩展字段。`ChatFeatures` 没有 `sessionShare`，`messageShare` 仅控制消息工具栏的内置分享。

#### 2. 旧配置、默认值与作用范围

下表默认值适用于直接使用 `ChatContainer` 的普通聊天场景。省略 `features`、传入 `{}` 或省略某个键时都使用对应默认值。开关为 `true` 时仍受消息状态、渲染模式和数据是否就绪的限制。

| `features` 字段 | 默认值 | 旧入口或触发条件 | 生效范围 |
| --- | --- | --- | --- |
| `sessionSteer` | `false` | `sendWhileStreaming` | 生成中允许点击发送、按回车、提交快捷表单和重试失败的引导。引导请求由接入方发起。 |
| `stopGeneration` | `true` | 新增独立开关 | 输入框和消息区两个停止入口。关闭停止不会放开普通发送。 |
| `sessionFork` | `true` | `fork.hidden` 取反 | 创建分支。已有分叉点的来源链接仍可通过 `onForkSourceClick` 回跳。 |
| `messageCopy` | 两侧 `true` | `copy.hidden` 取反 | 用户和助手消息工具栏的复制按钮。 |
| `messageEdit` | `true` | `edit.hidden` 取反 | 用户消息编辑入口、文本提交和快捷表单提交。 |
| `messageDelete` | 两侧 `true` | `delete.hidden` 取反 | 独立控制两侧删除入口。实际删除范围由接入方的回调决定。 |
| `messageRebuild` | `true` | `rebuild.hidden` 取反 | 重新生成回复。 |
| `messageShare` | `true` | `share.hidden` 取反 | 内置消息分享。关闭时退出该按钮发起的多选，保留手动多选和收藏等自定义多选。 |
| `messageFeedback` | 两项 `true` | `like.hidden`、`unlike.hidden` 分别取反 | 赞、踩及对应原因提交。 |
| `fileUpload` | `false` | 组件布尔属性 `supportUpload` | 主输入和历史编辑的文件选择、拖放、粘贴。关闭时保留已有附件。接口数据里的 `supportUpload.vision` 保留。 |
| `modelSelector` | `true` | 原先依赖 `models` | 控制内置模型选择器和 `ChatInput` 的 `#model-selector`。模型数据与请求仍由接入方管理。 |
| `shortcuts` | `true` | 原先依赖 `shortcuts` 列表 | 快捷指令按钮、选中态、表单和对应历史消息编辑。`shortcuts` 属性仍传列表。 |
| `promptMenu` | `true` | `menuSources` 中的 `type: 'prompt'` | 输入模板候选。其他资源、已插入标签及历史回显保留。 |
| `messageCollapse` | `true` | `enableMessageCollapse` | 顶层过程折叠、状态栏和耗时。关闭后展开完整过程，消息内部折叠独立。 |
| `messageMinimap` | `true` | `enableMessageMinimap` | 内置消息列表左侧的定位器，默认至少 5 轮才显示。 |

**分项写法。** `messageCopy`、`messageDelete` 支持 `boolean | { user?: boolean; assistant?: boolean }`，`messageFeedback` 支持 `boolean | { like?: boolean; unlike?: boolean }`。传布尔值同时控制两个子项，省略的子项默认 `true`。下面的示例隐藏用户侧删除、踩和内置分享，保留助手侧删除、赞及自定义收藏。

```ts
import type { ChatFeatures, IToolBtn } from '@blueking/chat-x';

const features: ChatFeatures = {
  messageDelete: { user: false },
  messageFeedback: { unlike: false },
  messageShare: false,
};

const messageTools: IToolBtn[] = [
  { id: 'copy', description: '复制全文' },
  { id: 'save', name: '收藏', triggerSelection: true },
];
```

`userMessageTools` 对应用户侧，`messageTools` 和 `updateTools` 都属于助手侧。内置项按 `id` 合并后再按功能过滤，换到另一个工具组也遵守相同开关。自定义按钮需要隐藏时，从传入数组中省略该项。`mergeToolsById` 只负责合并。直接使用 `MessageTools` 或自绘工具栏时，可用 `isMessageToolEnabled(resolved, 'assistant', tool)` 过滤内置项，自定义 ID 由业务判断。

示例中点击收藏会进入多选。保留 `@confirm-share="handleConfirmShare"` 绑定，在 `handleConfirmShare(messages, source)` 里用 `source?.id === 'save'` 区分收藏和内置分享。

#### 3. 平台能力如何合并到 features

**接入方待实现。** `chat-x` 不读取 `agent/info`，也不解析 Dockerfile。当前 [`chat-helper` 的响应转换](../chat-helper/src/http/transform/agent.ts) 和 [智能体类型](../chat-helper/src/agent/type.ts) 还需要透传 `capabilities`。请保留明确的空表 `{}` 和字段缺失之间的区别。

| 平台能力键 | 接入方式 |
| --- | --- |
| `session_steer` | 与 `features.sessionSteer` 取交集，独立保留停止能力。 |
| `msg_edit` | 与 `features.messageEdit` 取交集。 |
| `msg_delete` | 为 `false` 时关闭两侧删除。为 `true` 时保留业务配置的分侧值。 |
| `msg_rebuild` | 与 `features.messageRebuild` 取交集。 |
| `session_fork` | 与 `features.sessionFork` 取交集。预览由接入方关闭创建入口，`RenderMode.Test` 由组件直接关闭。 |
| `tool_approval`、`tool_approval_run_as_approver` | 由审批配置页处理。以审批人身份执行还要求 `tool_approval` 开启。 |
| `memory_personal`、`agent_sub_link`、`prompt_collection` | 由业务配置页处理。个人记忆还需核对环境、用户权限和设置。角色提示词集合与输入模板 `promptMenu` 分开处理。 |
| `ask_user_question` | 根据实际收到的中断消息展示并恢复执行。保留已有提问和审批的操作路径。 |

下面的函数可放在 `ai-blueking` 内。示例使用平台布尔表，只有明确为 `true` 的能力才开放。智能体信息加载中、能力表缺失或仍为历史数组时，示例先关闭依赖平台的五项。若需兼容已确认的旧插件，请在接入层先按旧规则补齐有效表，例如旧版 Claw 关闭编辑、删除和重新生成。不要将空表当作旧插件，也不要将历史数组当作 Dockerfile 声明。

```ts
import { RenderMode, resolveChatFeatures } from '@blueking/chat-x';
import type { ChatFeatures, ResolvedChatFeatures } from '@blueking/chat-x';

type ChatKey = 'session_steer' | 'msg_edit' | 'msg_delete' | 'msg_rebuild' | 'session_fork';

type AgentForChat = {
  agentType?: string;
  capabilities?: Partial<Record<ChatKey, boolean>> | string[] | null;
};

export function buildChatFeatures(
  requested: ChatFeatures | undefined,
  agent: AgentForChat | null | undefined,
  mode: RenderMode,
  isPreview: boolean,
): ResolvedChatFeatures {
  const base = resolveChatFeatures({
    ...requested,
    // 保留 SDK 默认值，同时尊重调用方显式传入的 false。
    fileUpload: requested?.fileUpload ?? true,
    sessionSteer: requested?.sessionSteer ?? true,
  }, mode);

  const caps = agent?.capabilities;
  const allowed = (key: ChatKey) => {
    if (agent?.agentType === 'flow' && key !== 'msg_edit' && key !== 'msg_delete') return false;
    return caps != null && !Array.isArray(caps) && caps[key] === true;
  };

  return {
    ...base,
    sessionSteer: base.sessionSteer && allowed('session_steer'),
    sessionFork: base.sessionFork && !isPreview && allowed('session_fork'),
    messageEdit: base.messageEdit && allowed('msg_edit'),
    messageDelete: allowed('msg_delete') ? base.messageDelete : { user: false, assistant: false },
    messageRebuild: base.messageRebuild && allowed('msg_rebuild'),
  };
}
```

在 `ChatBot` 的 `useChatbotInit` 返回后，用已有的 `computed` 和 `chatHelper` 计算第 1 节的 `effectiveFeatures`。下例假设已给 `ChatBotProps` 增加 `features?: ChatFeatures`，并从业务场景取得响应式预览标记 `isPreview`。预览标记由接入方提供，无需给 `ChatContainer` 增加属性。

```ts
const effectiveFeatures = computed(() =>
  buildChatFeatures(
    props.features,
    (props.chatHelper ?? chatHelper.value)?.agent.info.value,
    internalRenderMode.value,
    isPreview.value,
  ),
);
```

发送、重试、工具回调和程序化方法也应读取同一份 `effectiveFeatures.value`。切换智能体时先清除旧权限，丢弃迟到的旧响应。

**注意分项对象的真假判断。** `resolveChatFeatures(features, renderMode?)` 会把复制、删除和反馈展开成布尔子项。即使传入 `messageDelete: false`，展开后的对象仍为真。判断删除权限请读 `effectiveFeatures.value.messageDelete.user` 或 `.assistant`，也可复用 `isMessageToolEnabled`。传给组件时建议一次性替换完整对象，避免覆盖其他子项。

#### 4. 组件、插槽和操作回调

`ChatContainer` 的 `#message` 和 `MessageContainer` 的默认插槽都提供 `MessageSlotProps`。模板里可直接使用 `<MessageRender v-bind="slotProps" />`。在 `chat-bot.vue` 中可直接替换原来的 `renderDefaultMessage`，沿用当前文件的 `slots` 和导入。

```ts
const renderDefaultMessage = (slotProps: MessageSlotProps): VNode =>
  h(MessageRender, { ...slotProps }, slots.codeHeader ? { codeHeader: slots.codeHeader } : undefined);
```

这样可以保留 `features`、用户工具配置、浮层选项和 `codeHeader` 插槽。`onAction`、`onInputConfirm` 和 `onShortcutConfirm` 已绑定当前消息，并会在执行时重新检查开关。用 SDK 原始回调覆盖它们会绕过这层检查。

- **独立组件。** 按[类型定义](./src/types/features.ts)，`ChatContainer` 使用完整的 `ChatFeatures`。`ChatInputFeatures` 只含 `sessionSteer`、`stopGeneration`、`fileUpload`、`modelSelector`、`shortcuts`、`promptMenu`。单独使用 `ChatInput` 时上传默认开启。`MessageContainerFeatures` 包含除 `sessionSteer`、`modelSelector`、`messageMinimap` 以外的字段。
- **自定义渲染。** `ChatContainer` 的 `#default` 提供解析后的 `features` 和 `handleAgentAction` 等回调。替换整块消息区时将它们传给自己的消息列表。完全自绘的 `#group`、工具栏或业务按钮要主动遵守当前开关。
- **历史编辑。** 自行调用 `useGlobalConfig` 时，将 `supportUpload` 改成 `features: ComputedRef<ChatFeatures>`。保留 `menuSources`、`menuItemSlot`、`onUpload`、`onDeleteFile`。编辑中关闭 `messageEdit` 时，草稿和取消按钮保留，发送与回车提交被阻止。
- **生成与中断。** 在 `Pending`、`Streaming`、`Fetching` 时，开启 `sessionSteer` 才能提交非空输入。`StopLoading` 和 `Disabled` 仍禁止发送。待审批或存在活动提问时，快捷表单提交和失败引导重试都被拦截。处理 `onSendMessage(content, docSchema, options)` 时保留第三个参数，优先处理其中的 `interrupt` 和 `payload`，避免将提问恢复误发成引导。
- **模式和临时状态。** `RenderMode.Test` 同时关闭 `fork` 和 `share`，覆盖旧版测试模式仍可创建分支的行为。`RenderMode.Share` 继续只读浏览，分叉点不可点击。自绘操作区要单独判断只读模式，`resolveChatFeatures` 不会把分享页的所有开关改成 `false`。`messageStatus` 和 `messageToolsStatus` 继续表达生成中、禁用或临时隐藏等状态。

#### 5. ai-blueking 对接清单

以下均为接入方工作，文件链接指向当前调用位置。

| 检查位置 | 需要同步的行为 |
| --- | --- |
| [浮窗入口](../ai-blueking/src/ai-blueking.vue)、[外层类型](../ai-blueking/src/types.ts)、[ChatBot 类型](../ai-blueking/src/components/types.ts)、[默认值](../ai-blueking/src/config/prop-defaults.ts) | 统一公开 `features`，移除同义开关及旧默认值。浮窗、内嵌、[Vue 2](../ai-blueking/src/vue2.ts) 和 [独立挂载](../ai-blueking/src/standalone-mount.ts) 传递相同配置，动态更新时保留当前会话和草稿。 |
| [消息发送](../ai-blueking/src/components/composables/use-message-sender.ts)、[快捷指令](../ai-blueking/src/components/composables/use-shortcuts.ts) | `onSendMessage` 仍是统一入口，先处理提问中断恢复。生成中允许引导才调用引导接口，禁止时保留输入，避免退回普通发送。点击、回车、重试、快捷指令直发和程序化发送应使用相同判断。排队请求及降级重发在实际发出前再次检查。 |
| [停止与消息工具](../ai-blueking/src/components/composables/use-tool-actions.ts)、[分支](../ai-blueking/src/components/composables/use-fork-session.ts) | 输入框走 `onStopSending`，消息区走 `@stop-streaming`。两者都由 `stopGeneration` 控制。工具回调按操作和消息侧检查，异步获取分叉点后、创建前再次检查 `sessionFork`。保留已有分支回跳。 |
| [模型初始化](../ai-blueking/src/bootstrap/agent-bootstrap.ts)、[useChatBootstrap](../ai-blueking/src/composables/use-chat-bootstrap.ts)、[浮窗初始化](../ai-blueking/src/composables/use-ai-blueking-init.ts)、[内嵌初始化](../ai-blueking/src/components/composables/use-chatbot-init.ts)、[模型管理](../ai-blueking/src/manager/business/model-selection-manager.ts) | 用同一 `modelSelector` 处理模型列表请求、外部 `models` 同步、建会话校验和默认思考档位。仅隐藏选择器无法阻止请求。重新开启时使用最新数据源，防止旧响应覆盖外部列表。 |
| [标题栏](../ai-blueking/src/components/ai-header/index.vue)、[划词入口](../ai-blueking/src/composables/use-ai-selection.ts) | 标题栏分享单独判断。手动 `enterShareMode()` 和带 `triggerSelection` 的自定义按钮不受 `messageShare` 控制。关闭快捷指令时也需处理划词弹窗、已选指令和直接发送，防止普通消息继续携带旧的 `extra.command`。 |
| [消息业务管理](../ai-blueking/src/manager/business/chat-business-manager.ts) | 现有两侧删除按轮处理。编辑和重新生成会并行发起删除与重发，`deleteMessages` 的范围包括目标提问及其后续消息。请单独联调禁止主动删除但允许编辑或重新生成的组合，核对服务端授权和历史记录。 |

#### 6. 迁移检查与联调验收

从 `packages/ai-blueking` 目录运行以下只读命令。第一条扫描 `chat-x` 旧属性的驼峰和短横线写法、工具项 `hidden` 及动态透传。第二条补查 SDK 自己的开关和派生状态。

```sh
node ../chat-x/scripts/check-features-migration.mjs src playground
rg -n 'enableSteer|enable-steer|enableModelSelect|enable-model-select|showShare|isSteerEnabled|effectiveSupportUpload|CLAW_HIDDEN_' src playground
```

[迁移脚本](./scripts/check-features-migration.mjs) 返回 `0` 表示没有候选项，`1` 表示需要人工核对，`2` 表示读取失败。文本匹配会命中注释、测试和二次封装。检查动态 `v-bind` 的数据来源，避免批量替换接口中的同名字段。

以 `upstream/develop` 的 `37eebd18` 为基线，第一条命令命中 36 处，其中 18 处在测试里，2 处在类型注释里，其余 16 处对应 7 个文件的 14 行代码。同一行的模板属性名和绑定值可能各计一次。更新用例时，把对旧属性和 `hidden` 的断言改为检查 `features`、实际可见性和回调次数。

联调前核对 [SDK 的依赖与 peerDependencies](../ai-blueking/package.json)。基线中 `dependencies` 使用 `workspace:*`，`peerDependencies` 指定 `3.2.0-beta.7`。请同时检查工作区和独立安装的解析结果，确保两种方式都能导入 `resolveChatFeatures` 和 `ChatFeatures` 类型。

| 场景 | 预期结果 |
| --- | --- |
| 平台信息尚未加载，随后返回 `{}` | 按第 3 节示例，五项平台操作始终关闭。复制、停止等其他开关独立生效。 |
| Flow 收到五项全为 `true` 的表 | 五项中最多开放编辑和删除，业务仍可进一步关闭。切换智能体后旧响应不会恢复权限。 |
| 生成中输入草稿，关闭引导后按回车 | 没有新请求，草稿保留。停止仍可用。再关闭停止，两个停止入口均消失，回车仍不能发送。 |
| 业务传 `messageDelete: { user: false }`，平台从允许改为禁止 | 先只显示助手侧删除，再同时隐藏两侧。其他实例不受影响。 |
| 编辑中撤销权限，或填写快捷表单时临时关闭指令 | 编辑草稿可取消且不可提交。重新开启相同快捷指令后恢复表单草稿，主动取消后再次打开为空或初始值。 |
| 切换测试、预览、分享模式，或使用自定义 `#message` | 核对创建分支、来源回跳、分享、收藏和编辑回调。默认渲染与自定义渲染遵守相同限制。 |
| 同时关闭上传、输入模板和模型选择 | 主输入与历史编辑不能新增附件，已有附件仍可查看。其他资源候选保留。重新开启模型选择后显示最新列表。 |

更多用法见 [ChatContainer 组件文档](./wikis/components/setup/chat-container.md#features) 和 [功能解析实现](./src/utils/chat-features.ts)。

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
