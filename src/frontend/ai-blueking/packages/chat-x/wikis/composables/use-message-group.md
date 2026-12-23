---
name: useMessageGroup
slug: use-message-group
category: composable
description: >-
  核心消息分组逻辑，将原始 `Message[]` 数组转换为结构化的 `MessageGroup[]`。处理 Tool 消息合并、Loading
  自动注入、会话产物收集和消息多选/分享等逻辑。
aiSummary: >
  useMessageGroup 接收 messages、selectedUserMessages，通过 watchEffect 产出 messageGroups（User/Assistant/Tool 合并、普通占位使用 LOADING_MESSAGE_ID、末尾 run.initialization 保留原活动、pause 与分享勾选等）。
  并暴露 sessionArtifacts、isShareMode、全选与 onConfirmShare。
  ChatContainer 组装后传给 MessageContainer。
relatedComponents:
  - slug: chat-container
    relation: 调用并传入 MessageContainer
  - slug: message-container
    relation: 必填 messageGroups 数据源
sinceVersion: 1.0.0
---

# useMessageGroup 消息分组

> **分类**：composable

核心消息分组逻辑，将原始 `Message[]` 数组转换为结构化的 `MessageGroup[]`。处理 Tool 消息合并、Loading 自动注入、会话产物收集和消息多选/分享等逻辑。

## 函数签名

```typescript
function useMessageGroup(options: {
  messages: ComputedRef<Message[]>;
  renderMode?: MaybeRef<RenderMode>;
  selectedUserMessages: Ref<Message[] | undefined>;
}): {
  messageGroups: Ref<MessageGroup[]>;
  activeUserQuestionInterrupt: ComputedRef<UserQuestionInterrupt | undefined>;
  sessionArtifacts: ComputedRef<SessionArtifact[]>;
  pendingApprovalCount: ComputedRef<number>;
  pendingApprovalTipText: ComputedRef<string>;
  isShareMode: ShallowRef<boolean>;
  isAllSelected: ComputedRef<boolean>;
  onToggleShareAll: (isAllSelected: boolean) => void;
  onCancelShare: () => void;
  onConfirmShare: () => Message[];
};
```

## 分组规则

`watchEffect` 遍历 `messages` 数组，按以下规则分组：

缺少 `uid` 时，分组逻辑只给可扩展且非只读的消息补写 `uid`。只读快照沿用已有的 `id` 作为渲染键。

```
messages 原始数组（按顺序处理）
         │
    ┌────┴────┐────────────┐
    │         │            │
role=user  role=tool     其他 role
    │         │            │
 ① 将累积的    ② 通过          ③ 累积到
 assistant     toolCallId     assistantMessages
 消息推入       找到对应的      等待 user 消息
 list 作为      Assistant       触发分组
 一组，当前     消息，注入
 user 单独      toolMessage
 成组           后 continue

④ 遍历结束后将剩余 assistantMessages 推入 list
⑤ 非分享模式下，末条为 user 且未设置 loading: true 时追加普通 Loading 组
   run.initialization 不进入助手组，仅在末尾且非分享时单独归入 Loading 组
```

**分支会话分叉点：** 带 `property.fork_info` 的 `info` 消息按 ① 处理——先把累积的 assistant 消息推入 list，再单独成组，组 `type` 为 `MessageRole.Info`。这样「从其他会话中继续」分隔线排在上一轮回复的工具栏之后，也不进入该轮的复制 / 删除 / 反馈范围。普通 `info` 消息仍按 ③ 并入 assistant 组。

### Goal 消息与等待占位

`GOAL` 活动按原顺序归入助手组。默认消息列表只展示 `goal_content === ''` 的有效任务快照，显式目标由 `ChatContainer` 用于输入区的[目标栏](/components/setup/goal-mode)。接入方通过 `pendingSteers` 单独传入待采纳的补充，这些条目不参与分组。

`useMessageGroup` 自动追加的 Loading 消息使用固定 id `'__loading__'`。当容器仍在生成或当前显式目标为 `running` 时，`ChatContainer` 保留这个占位。其余情况下，符合以下任一条件时会移除末尾的自动占位。

- 当前显式目标已暂停、完成、失败或取消。
- 没有当前显式目标，`messageStatus === MessageStatus.Complete`，且末尾连续的用户消息中有一条带 `property.goal_mode === true`。

保留占位时，`ChatContainer` 向 `ChatInput` 和 `MessageContainer` 下传 `MessageStatus.Fetching`，停止请求期间优先使用 `MessageStatus.StopLoading`。单独使用 `useMessageGroup` 时，接入方自行处理上述目标状态。

### 单轮初始化进度

`run.initialization` 活动消息仅在列表末尾且非分享预览时进入 Loading 组。组内保留原始 `activity` 对象，方便自定义插槽读取 `content.message`，并跟随 `chat-helper` 原地更新。它没有占位 ID，不会强制输入框进入 `Fetching`。后续消息到达后，旧进度不进入助手组。

### Tool 消息处理

`role: 'tool'` 消息通过 `toolCallId` 匹配 AssistantMessage 的工具调用；匹配成功时注入 `toolCall.toolMessage`，不再独立渲染：

```typescript
const assistantToolMessage = messages.find(
  m => m.role === 'assistant' && m.toolCalls?.some(t => t.id === message.toolCallId),
) as AssistantMessage | undefined;
if (assistantToolMessage) {
  const toolCall = assistantToolMessage.toolCalls?.find(t => t.id === message.toolCallId);
  if (toolCall) {
    toolCall.toolMessage = message;
  }
  // error 时强制 assistant 为 Error；否则保留原 status，空值兜底 Complete
  assistantToolMessage.status = message.error
    ? MessageStatus.Error
    : assistantToolMessage.status || MessageStatus.Complete;
}
```

若找不到对应 `toolCall`（例如数据不一致），跳过注入，并将该 Tool 消息保留在当前 Assistant 组中，由 `MessageRender` 独立渲染。

### pause 字段

每个 Assistant 消息组计算 `pause` 属性：

```typescript
pause = assistantMessages.some(m => m.property?.extra?.pause) ?? false;
```

`pause` 为 `true` 时，`MessageContainer` 不渲染该组的 `MessageTools` 工具栏。

## sessionArtifacts 会话级文件产物

`sessionArtifacts` 收集当前会话具有 `outputId` 的助手产物与用户上传附件，供 `ChatContainer` 侧栏「文件产物」Tab 聚合预览。以 **`outputId`** 为会话内唯一键去重（同 `outputId` 视为同一文件），保留最后一次出现的文件信息，列表顺序与「最后一次出现」的相对顺序一致：

```typescript
const sessionArtifacts = computed(() => {
  // delete + set：同 key 覆盖内容，并把该项挪到 Map 末尾，保证「最后出现」顺序
  const byOutputId = new Map();
  for (const message of messages.value) {
    for (const file of getMessageArtifacts(message)) {
      if (byOutputId.has(file.outputId)) {
        byOutputId.delete(file.outputId);
      }
      byOutputId.set(file.outputId, file);
    }
  }
  return Array.from(byOutputId.values());
});
```

> `SessionArtifact` 即为 `AIFileInfo` 别名；文件名可能重复，不可作唯一键。

预览命中与取链见 [useArtifactPreview](./use-artifact-preview)；侧栏列表与分类型预览（`ArtifactPreviewHost`）见 [FileArtifactPanel](../components/message/file-artifact-panel)。

## 待回答问题

`activeUserQuestionInterrupt` 从消息列表末尾向前查找 `outcome.type === 'interrupt'` 且包含 `reason === InterruptReason.UserQuestion` 的中断，返回最新匹配消息中的首个用户问题；没有时返回 `undefined`。`ChatContainer` 消费它，在输入区上方展示问题卡片。

## 待审批统计

`useMessageGroup` 会统计消息列表中处于待审批状态的 AI Dev 审批中断：

```typescript
const pendingApprovalStatusSet = new Set([APPROVAL_STATUS.PENDING, APPROVAL_STATUS.DRAFT]);
```

当 `MessageRole.Interrupt` 消息的 `content.outcome.type === 'interrupt'`，且其中断项满足 `reason === InterruptReason.AIDevToolApproval`、`metadata.ticket.status` 为 `pending` 或 `draft` 时，计入 `pendingApprovalCount`。

`pendingApprovalTipText` 根据数量生成输入区提示文案：

```typescript
'当前会话有 {count} 个待审批单，如需继续，请先取消审批'
```

`ChatContainer` 会消费该返回值，向 `ChatInput` 传入 `sendDisabledTip` 并在输入区上方展示提示，从而阻止继续发送。

## 分享模式

`useMessageGroup` 提供完整的分享模式支持：

```typescript
const {
  isShareMode, // 是否处于分享模式
  isAllSelected, // 是否全选
  onToggleShareAll, // 切换全选
  onCancelShare, // 取消分享（清空选中 + 退出分享模式）
  onConfirmShare, // 确认分享（返回选中的消息）
} = useMessageGroup(options);
```

选中联动规则：

- 选中用户消息组 → 其后紧邻的 AI 回复组视觉联动选中
- 取消用户消息组 → 关联 AI 回复组同时取消

## 使用示例

```typescript
import { computed, ref as deepRef, shallowRef } from 'vue';
import { useMessageGroup, type Message } from '@blueking/chat-x';

const messages = computed(() => props.messages);
const selectedUserMessages = deepRef<Message[]>([]);

const {
  messageGroups,
  pendingApprovalCount,
  pendingApprovalTipText,
  isShareMode,
  isAllSelected,
  onToggleShareAll,
  onCancelShare,
  onConfirmShare,
} = useMessageGroup({
  messages,
  selectedUserMessages,
});
```

## 返回值说明

| 属性/方法名      | 类型                          | 说明                                                                        |
| ---------------- | ----------------------------- | --------------------------------------------------------------------------- |
| messageGroups    | `Ref<MessageGroup[]>`         | 完整消息分组列表                                                            |
| activeUserQuestionInterrupt | `ComputedRef<UserQuestionInterrupt \| undefined>` | 最新仍待回答的用户问题中断，供输入区问题卡片使用 |
| sessionArtifacts | `ComputedRef<SessionArtifact[]>` | 收集助手产物与具有 `outputId` 的上传附件，按 `outputId` 去重（保留最后一次） |
| pendingApprovalCount | `ComputedRef<number>`      | 当前消息中待审批 AI Dev 审批中断的数量                                      |
| pendingApprovalTipText | `ComputedRef<string>`    | 待审批阻塞发送提示文案；无待审批时为空字符串                                |
| isShareMode      | `ShallowRef<boolean>`         | 是否处于分享模式                                                            |
| isAllSelected    | `ComputedRef<boolean>`        | 所有用户消息组是否全部选中                                                  |
| onToggleShareAll | `(checked: boolean) => void`  | 切换全选                                                                    |
| onCancelShare    | `() => void`                  | 取消分享模式                                                                |
| onConfirmShare   | `() => Message[]`             | 确认分享，返回选中的消息数组                                                |

## 类型定义

```typescript
import type { Message, MessageRole } from '@blueking/chat-x';

interface MessageGroup {
  uid: string;
  type: MessageRole;
  messages: Message[];
  checked: boolean;
  isHover: boolean;
  pause?: boolean;
  startTime?: number;
}
```

## 关联组件

- [ChatContainer](../components/setup/chat-container) — 调用 useMessageGroup 并下传分组
- [MessageContainer](../components/setup/message-container) — 渲染 messageGroups
