---
name: 消息类型
slug: messages
category: type
description: '`@blueking/chat-x` 提供了完整的消息类型定义，用于构建 AI 对话消息。'
aiSummary: >
  文档说明 Message 联合类型、BaseMessage、MessageRole、MessageStatus、User/Assistant/Tool/Activity/Reasoning 等具体形态及 MessageContentType。
  业务构造 messages 数组供 ChatContainer/MessageContainer 渲染；Tool 消息经 useMessageGroup 注入 Assistant。可声明合并扩展 AIBluekingMessageMap。
relatedComponents:
  - slug: message-container
    relation: 列表渲染与工具栏
  - slug: message-render
    relation: 按 role 分发渲染
  - slug: chat-container
    relation: 数据源与交互入口
sinceVersion: 1.0.0
---

# 消息类型

> **分类**：type

`@blueking/chat-x` 提供了完整的消息类型定义，用于构建 AI 对话消息。

## 消息基础类型

### Message

所有消息类型的联合类型：

```typescript
type Message = MessageMap[MessageType];
```

### BaseMessage

消息基础接口：

```typescript
interface BaseMessage<T extends MessageType, C = string> {
  // 消息唯一 ID（客户端生成）
  id: number | string;

  // 消息 ID
  messageId: number | string;

  // 消息角色
  role: T;

  // 消息内容
  content: C;

  // 消息状态
  status: MessageStatus;

  // 可选：单条消息实例唯一标识（`useMessageGroup` 在缺失时会自动生成并写回）
  uid?: string;

  // 消息名称（可选）
  name?: string;

  // 可选：消息创建时间，ISO 字符串或毫秒时间戳，由消息层（chat-helper）写入
  // 用于 MessageTime 展示；缺省时不展示时间
  createdAt?: number | string;

  // 消息属性（可选）
  property?: {
    // 发送时输入框的富文本文档；content 仍是纯文本（不改后端契约），
    // 有这份文档时用户消息会把 @ 选中的资源原样还原成标签，编辑回填也不会丢标签
    docSchema?: TagSchema;
    // 新建或修改目标的用户气泡标记，独立于当前目标的执行状态
    goal_mode?: boolean;
    extra?: {
      // 引用内容
      cite:
        | string
        | {
            title: string;
            data: { key: string; value: string }[];
            type: 'structured';
          };
      // 快捷指令名称
      command: string;
      // 上下文支持 checkboxGroup 等表单值，读取动态字段前请先判断类型
      context: Record<string, unknown>[];
      // 快捷指令配置
      shortcut?: Shortcut;
      // 暂停标记：为 true 时该消息所在消息组不显示 MessageTools 工具栏
      pause?: boolean;
    };
  };
}
```

## 消息角色

```typescript
enum MessageRole {
  // 用户消息
  User = 'user',

  // AI 助手消息
  Assistant = 'assistant',

  // 系统消息
  System = 'system',

  // 开发者消息
  Developer = 'developer',

  // 引导消息
  Guide = 'guide',

  // 隐藏消息（不显示）
  Hidden = 'hidden',
  HiddenAssistant = 'hidden-assistant',
  HiddenGuide = 'hidden-guide',
  HiddenSystem = 'hidden-system',
  HiddenUser = 'hidden-user',

  // 信息消息
  Info = 'info',

  // human-in-the-loop 中断消息
  Interrupt = 'interrupt',

  // 加载中消息
  Loading = 'loading',

  // 暂停消息
  Pause = 'pause',

  // 占位消息
  Placeholder = 'placeholder',

  // 推理过程消息
  Reasoning = 'reasoning',

  // 模板消息
  TemplateAssistant = 'template-assistant',
  TemplateGuide = 'template-guide',
  TemplateHidden = 'template-hidden',
  TemplateSystem = 'template-system',
  TemplateUser = 'template-user',

  // 工具调用消息
  Tool = 'tool',

  // 活动消息（如引用文档）
  Activity = 'activity',
}
```

## 消息状态

```typescript
enum MessageStatus {
  // 已完成
  Complete = 'complete',

  // 已完成（与 Complete 同义，兼容协议/后端返回的 completed）
  Completed = 'completed',

  // 已禁用
  Disabled = 'disabled',

  // 错误
  Error = 'error',

  // 请求中
  Fetching = 'fetching',

  // 等待中
  Pending = 'pending',

  // 已停止
  Stop = 'stop',

  // 停止请求中
  StopLoading = 'stop-loading',

  // 流式输出中
  Streaming = 'streaming',

  // 成功
  Success = 'success',
}
```

完整取值与说明见 [常量枚举 · MessageStatus](./constants#messagestatus)。

## 具体消息类型

### UserMessage

用户消息：

```typescript
type UserMessage = BaseMessage<MessageRole.User, InputContent[] | string> & {
  // 单条输入等待确认时设为 true，正式回显后清除
  loading?: boolean;
};

// 示例
const userMessage: UserMessage = {
  id: '1',
  messageId: 1,
  role: MessageRole.User,
  content: '你好',
  status: MessageStatus.Complete,
};
```

### AssistantMessage

AI 助手消息：

```typescript
interface AssistantMessage extends BaseMessage<MessageRole.Assistant> {
  // 工具调用列表
  toolCalls?: ToolCall[];
}

// 工具调用
type ToolCall = {
  id: string;
  type: MessageContentType.Function;
  function: FunctionCall;
};

// 调用类型：不填等价于 function
type FunctionCallType = 'function' | 'mcp' | 'skill';

type FunctionCall = {
  name: string;
  arguments: string;
  description?: string;
  mcpName?: string;
  // 决定 ToolcallRender 头部前缀（调用工具 / 调用 MCP / 读取 Skill）
  function_type?: FunctionCallType;
};

// 示例
const assistantMessage: AssistantMessage = {
  id: '2',
  messageId: 2,
  role: MessageRole.Assistant,
  content: '你好！有什么可以帮助你的？',
  status: MessageStatus.Complete,
  toolCalls: [
    {
      id: 'call_1',
      type: MessageContentType.Function,
      function: {
        name: 'get_weather',
        arguments: '{"city": "北京"}',
      },
    },
  ],
};
```

### ReasoningMessage

推理过程消息：

```typescript
interface ReasoningMessage extends BaseMessage<MessageRole.Reasoning, string[]> {
  // 推理耗时（毫秒）
  duration?: number;
}

// 示例
const reasoningMessage: ReasoningMessage = {
  id: '3',
  messageId: 3,
  role: MessageRole.Reasoning,
  content: ['让我分析一下这个问题...', '首先，需要考虑以下几点：', '1. 技术可行性'],
  status: MessageStatus.Complete,
  duration: 3500,
};
```

### ToolMessage

工具调用结果消息：

```typescript
interface ToolMessage extends BaseMessage<MessageRole.Tool, string> {
  // 工具调用 ID（对应 AssistantMessage 中的 toolCalls[].id）
  toolCallId: string;

  // 执行耗时（毫秒）
  duration: number;

  // 错误信息
  error?: string;
}

// 示例
const toolMessage: ToolMessage = {
  id: '4',
  messageId: 4,
  role: MessageRole.Tool,
  content: '{"temperature": 25, "weather": "晴天"}',
  status: MessageStatus.Complete,
  toolCallId: 'call_1',
  duration: 1200,
};
```

### ActivityMessage

活动消息包括引用文档、知识检索、流程执行、单轮初始化进度和目标。接入[目标模式](/components/setup/goal-mode)时，使用 `isGoalActivity(message)` 将消息收窄为 `GoalActivityMessage` 后即可读取 `content.tasks`。用 `isGoalTaskGroup(message.content)` 可进一步判断是否为普通任务组。

```typescript
import { MessageContentType, MessageRole, MessageStatus, type ActivityMessage } from '@blueking/chat-x'

// 单轮初始化进度
const initialization: ActivityMessage = {
  id: 'init-1',
  messageId: 'init-1',
  role: MessageRole.Activity,
  activityType: MessageContentType.RunInitialization,
  status: MessageStatus.Streaming,
  content: {
    threadId: 's1', runId: 'r1',
    operation: 'cold_start', status: 'started', message: '正在启动沙箱…',
  },
}

// 示例 1：引用文档
const referenceMessage: ActivityMessage = {
  id: '5',
  messageId: 5,
  role: MessageRole.Activity,
  content: [
    { name: '参考文档 1', url: 'https://example.com/1', originFile: 'https://example.com/origin/1' },
    { name: '参考文档 2', url: 'https://example.com/2', originFile: 'https://example.com/origin/2' },
  ],
  status: MessageStatus.Complete,
  activityType: MessageContentType.ReferenceDocument,
};

// 示例 2：知识检索（knowledge_rag）
const knowledgeRagMessage: ActivityMessage = {
  id: '6',
  messageId: 6,
  role: MessageRole.Activity,
  content: {
    content: '开始召回知识\n重排召回结果中\n完成召回并分类\n',
    referenceDocument: [
      { name: '知识文档 1', url: 'https://example.com/doc1', originFile: 'https://example.com/origin/doc1' },
      { name: '知识文档 2', url: 'https://example.com/doc2', originFile: 'https://example.com/origin/doc2' },
    ],
  },
  status: MessageStatus.Complete,
  activityType: MessageContentType.KnowledgeRag,
};
```

**ActivityMessage 类型说明：**

| activityType      | content 类型                 | 说明                                     |
| ----------------- | ---------------------------- | ---------------------------------------- |
| `'reference_document'` | `ReferenceDocumentContent[]` | 引用文档列表                             |
| `'flow_agent'` | `BkFlowMessageContent` | 流程执行记录 |
| `'knowledge_rag'` | `KnowledgeRagMessageContent`        | 知识检索结果，包含检索过程内容和引用文档 |
| `'GOAL'` | `GoalContent` | 完整快照，必须包含 `revision` 和 `tasks`。正文非空时更新目标栏和进度，空字符串时在消息区展示普通任务步骤 |
| `'run.initialization'` | `RunInitializationMessageContent` | [单轮初始化进度](../components/message/activity-message.md#单轮初始化进度)，加载行展示 `message` |

**ReferenceDocumentContent 字段说明：**

| 字段         | 类型     | 说明             |
| ------------ | -------- | ---------------- |
| `name`       | `string` | 文档名称         |
| `url`        | `string` | 文档预览链接     |
| `originFile` | `string` | 文档原始文件链接 |

### InterruptMessage

human-in-the-loop 中断消息，对应 AG-UI `RUN_FINISHED` 事件的 `outcome` 对象结构。`content.outcome.type === 'interrupt'` 时，[InterruptMessageRender](../components/agent/interrupt-message) 从 `interrupts` 渲染审批卡片或把 `UserQuestion` 交给输入区；`type: 'success'` 表示 resume 后的成功结果，`UserQuestion` 会根据 `result` 回显回答内容。类型详见 [中断类型 Interrupt](./interrupt.md)。

```typescript
type RunFinishedOutcome = { interrupts: Interrupt[]; type: 'interrupt' } | { type: 'success' };

type InterruptMessage = BaseMessage<
  MessageRole.Interrupt,
  {
    message?: string;
    outcome?: RunFinishedOutcome;
    result?: BaseResume<InterruptReason>;
    runId?: string;
    threadId?: string;
  }
>;

const interruptMessage: InterruptMessage = {
  id: 'interrupt-message-1',
  messageId: 'interrupt-message-1',
  role: MessageRole.Interrupt,
  status: MessageStatus.Pending,
  content: {
    message: '算法方案评审单需要您关注',
    runId: 'run_ai_dev_tool_approval',
    threadId: 'thread_ai_dev_tool_approval',
    outcome: {
      type: 'interrupt',
      interrupts: [
        {
          id: 'interrupt_ai_dev_tool_approval',
          reason: InterruptReason.AIDevToolApproval,
          toolCallId: 'tool_call_review_ticket',
          message: '算法方案评审单需要您关注',
          metadata: {
            ticket: {
              approvers: ['张三', '李四'],
              sn: 'REV-2026-04-24-001',
              status: APPROVAL_STATUS.PENDING,
              submit_time: '2026-04-24 14:30:15',
              title: '算法方案评审单',
              url: 'https://example.com/review-tickets/REV-2026-04-24-001',
            },
          },
        },
      ],
    },
  },
};
```

### InfoMessage

信息消息。`property.fork_info` 存在时表示分支会话的分叉点提示，渲染为「从其他会话中继续」分隔线（见 [InfoMessage](/components/message/info-message#分支会话分叉点)）：

```typescript
interface InfoMessage extends BaseMessage<MessageRole.Info, string> {
  property?: BaseMessage<MessageRole.Info, string>['property'] & {
    /** 分支会话的分叉点提示；存在时渲染为「从其他会话中继续」分隔线 */
    fork_info?: MessageForkInfo;
  };
}

/** 分叉点信息，字段与后端 property.fork_info 保持一致 */
type MessageForkInfo = {
  last_copied_content_id?: number | string;
  source_content_id: number | string;
  source_session_code: string;
};

// 示例
const infoMessage: InfoMessage = {
  id: '6',
  messageId: 6,
  role: MessageRole.Info,
  content: '会话已开始',
  status: MessageStatus.Complete,
};

// 分支会话的分叉点提示
const forkInfoMessage: InfoMessage = {
  id: '2001',
  messageId: 2001,
  role: MessageRole.Info,
  content: '其他会话中继续',
  status: MessageStatus.Complete,
  property: {
    fork_info: { source_session_code: 'a1b2c3d4', source_content_id: 1052, last_copied_content_id: 1053 },
  },
};
```

### LoadingMessage

加载中消息，用于在等待 AI 响应时显示加载状态：

```typescript
type LoadingMessage = BaseMessage<MessageRole.Loading, string>;

// 示例
const loadingMessage: LoadingMessage = {
  id: 'loading',
  messageId: '',
  role: MessageRole.Loading,
  content: '',
  status: MessageStatus.Pending,
};
```

## 消息内容类型

```typescript
enum MessageContentType {
  // 二进制内容
  Binary = 'binary',

  // FlowAgent 流程执行
  FlowAgent = 'flow_agent',

  // 函数调用
  Function = 'function',

  // 目标和普通任务组的完整快照
  Goal = 'GOAL',

  // 键值对
  KeyValue = 'key_value',

  // 知识检索
  KnowledgeRag = 'knowledge_rag',

  // 其他
  Other = 'other',

  // 引用文档
  ReferenceDocument = 'reference_document',

  // 单轮初始化进度
  RunInitialization = 'run.initialization',

  // 文本
  Text = 'text',
}
```

## 类型扩展

支持通过声明合并扩展消息类型：

```typescript
// 在项目中扩展
declare global {
  interface AIBluekingMessageMap {
    'custom-role': CustomMessage;
  }
}

interface CustomMessage extends BaseMessage<'custom-role'> {
  customField: string;
}
```

## 使用示例

```vue
<template>
  <MessageContainer
    :messages="messages"
    :message-groups="messageGroups"
    :message-status="messageStatus"
    :on-agent-action="handleAgentAction"
    :on-user-action="handleUserAction"
  />
</template>

<script setup lang="ts">
  import { computed, ref, shallowRef } from 'vue';
  import { MessageContainer, MessageRole, MessageStatus, useMessageGroup, type Message } from '@blueking/chat-x';

  const messageStatus = ref<MessageStatus>(MessageStatus.Complete);

  const messages = ref<Message[]>([
    {
      id: '1',
      messageId: 1,
      role: MessageRole.User,
      content: '你好',
      status: MessageStatus.Complete,
    },
    {
      id: '2',
      messageId: 2,
      role: MessageRole.Reasoning,
      content: ['思考中...', '分析问题...'],
      status: MessageStatus.Complete,
      duration: 2000,
    },
    {
      id: '3',
      messageId: 3,
      role: MessageRole.Assistant,
      content: '你好！有什么可以帮助你的？',
      status: MessageStatus.Complete,
    },
  ]);

  const { messageGroups } = useMessageGroup({
    messages: computed(() => messages.value),
    selectedUserMessages: shallowRef<Message[]>(),
  });

  const handleAgentAction = async (tool: unknown) => {
    console.log('Agent action:', tool);
  };

  const handleUserAction = async (tool: unknown) => {
    console.log('User action:', tool);
  };
</script>
```

## 关联组件

- [MessageContainer](../components/setup/message-container) — 消息列表
- [MessageRender](../components/message/message-render) — 单条消息渲染
- [ChatContainer](../components/setup/chat-container) — 聊天容器
