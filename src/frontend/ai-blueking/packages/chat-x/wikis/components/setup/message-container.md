---
name: MessageContainer 消息列表容器
slug: message-container
kind: component
domain: setup
description: 负责按传入的 `messageGroups` 渲染、过程状态栏、滚动控制、工具栏和消息插槽透传。
aiSummary: >
  负责按传入的 `messageGroups` 渲染、滚动控制、工具栏和消息插槽透传。
  仅含有效 GOAL 活动或这些活动与中断的组不显示过程栏和助手工具栏。终态默认保留最后一条 assistant 或更早的 flow_agent / 普通任务步骤卡 / 第三方审批及后续可见消息。features.messageCollapse 为 false 时展开可见消息并隐藏过程栏和耗时，仍过滤显式目标。
  不渲染消息定位器。expose getScrollElement 与 locate，供定位器判断可视区并滚动。visibleMessageGroups 是当前实际渲染的分组，分享态不含 Loading，定位器使用同一规则、不回读这份 expose。
  源码位置：src/components/chat-message/message-container/message-container.vue。
relatedComponents:
  - slug: chat-container
    relation: 消息定位器由 ChatContainer 挂载；本组件提供滚动容器与 locate
  - slug: message-render
    relation: 按组渲染每条消息时委托 MessageRender
  - slug: chat-input
    relation: 常与 ChatInput 组合构成完整对话界面
  - slug: loading-message
    relation: 渲染 useMessageGroup 追加的 Loading 消息组
  - slug: interrupt-message
    relation: 透传 onInterruptResume；末条 interrupt 消息不触发组 hover
sinceVersion: 1.0.0
---

<script lang="ts" setup>
  import { computed, ref } from 'vue'
  import MessageContainerComp from '../../../src/components/chat-message/message-container/message-container.vue'
  import { useMessageGroup } from '../../../src/composables/use-message-group'

  const createGroups = (msgs) => {
    const selected = ref([]);
    const { messageGroups } = useMessageGroup({
      messages: computed(() => msgs.value),
      selectedUserMessages: selected,
    });
    return messageGroups;
  };

  const messagesBasic = ref([
    {
      id: '1',
      messageId: 1,
      role: 'user',
      content: '你好，请介绍一下 Vue 3',
      status: 'complete',
    },
    {
      id: '2',
      messageId: 2,
      role: 'assistant',
      content: 'Vue 3 是一个渐进式 JavaScript 框架。它引入了 **Composition API**、更好的 TypeScript 支持以及更高效的虚拟 DOM 实现。\n\n主要特性包括：\n- 组合式 API（`setup`、`ref`、`reactive`）\n- 更小的包体积\n- 更快的渲染性能\n- `<script setup>` 语法糖',
      status: 'complete',
    },
  ]);

  const messagesReasoning = ref([
    {
      id: '1',
      messageId: 1,
      role: 'user',
      content: '分析一下这段代码的问题',
      status: 'complete',
      createdAt: 1710000000000,
    },
    {
      id: '2',
      messageId: 2,
      role: 'reasoning',
      content: ['首先，我需要理解这段代码的意图...', '看起来这是一个数据处理函数...', '发现了几个潜在问题...'],
      status: 'complete',
      duration: 3500,
      createdAt: 1710000035000,
    },
    {
      id: '3',
      messageId: 3,
      role: 'assistant',
      content: '根据分析，这段代码存在以下问题：\n\n1. **变量命名不规范**\n2. **缺少错误处理**\n3. **存在潜在的性能问题**',
      status: 'complete',
      createdAt: 1710000122000,
    },
  ]);

  const messagesToolCall = ref([
    {
      id: '1',
      messageId: 1,
      role: 'user',
      content: '查询一下北京今天的天气',
      status: 'complete',
    },
    {
      id: '2',
      messageId: 2,
      role: 'assistant',
      content: '好的，我来帮你查询北京的天气。',
      status: 'complete',
      toolCalls: [
        {
          id: 'call_weather',
          type: 'function',
          function: {
            name: 'get_weather',
            arguments: '{"city": "北京"}',
            description: '查询天气信息',
          },
        },
      ],
    },
    {
      id: '3',
      messageId: 3,
      role: 'tool',
      content: '{"temperature": 25, "weather": "晴天", "humidity": 45}',
      status: 'complete',
      toolCallId: 'call_weather',
      duration: 1200,
    },
    {
      id: '4',
      messageId: 4,
      role: 'assistant',
      content: '北京今天天气**晴朗**，温度 **25°C**，湿度 **45%**，非常适合出行。',
      status: 'complete',
    },
  ]);

  const messagesActivity = ref([
    {
      id: '1',
      messageId: 1,
      role: 'user',
      content: 'Vue 3 的 Composition API 有哪些优势？',
      status: 'complete',
    },
    {
      id: '2',
      messageId: 2,
      role: 'activity',
      activityType: 'knowledge_rag',
      content: {
        content: '从知识库中检索到 Vue 3 Composition API 相关文档。',
        referenceDocument: [
          { name: 'Vue 3 官方指南', url: 'https://vuejs.org/guide', originFile: 'vue3-guide.md' },
          { name: 'Composition API FAQ', url: 'https://vuejs.org/api', originFile: 'composition-api.md' },
        ],
      },
      status: 'complete',
    },
    {
      id: '3',
      messageId: 3,
      role: 'assistant',
      content: 'Vue 3 的 Composition API 主要有以下优势：\n\n1. **更好的逻辑复用**：通过组合函数（Composables）实现跨组件逻辑复用\n2. **更灵活的代码组织**：按功能而非选项类型组织代码\n3. **更好的类型推断**：完整的 TypeScript 支持\n4. **更小的打包体积**：支持 Tree-shaking',
      status: 'complete',
    },
  ]);

  const messagesError = ref([
    {
      id: '1',
      messageId: 1,
      role: 'user',
      content: '帮我生成一份报告',
      status: 'complete',
    },
    {
      id: '2',
      messageId: 2,
      role: 'assistant',
      content: '请求失败，服务暂时不可用，请稍后重试。',
      status: 'error',
    },
  ]);

  const messagesStreaming = ref([]);
  const streamingStatus = ref('complete');
  const isStreamingRunning = ref(false);

  const streamingFullText = '好的，下面是一个 TypeScript 实现的 `debounce` 函数：\n\n```typescript\nfunction debounce<T extends (...args: any[]) => any>(\n  fn: T,\n  delay: number\n): (...args: Parameters<T>) => void {\n  let timer: ReturnType<typeof setTimeout>;\n  return (...args) => {\n    clearTimeout(timer);\n    timer = setTimeout(() => fn(...args), delay);\n  };\n}\n```\n\n**使用示例：**\n\n```typescript\nconst handleInput = debounce((value: string) => {\n  console.log(value);\n}, 300);\n```';

  const startStreaming = async () => {
    if (isStreamingRunning.value) return;
    isStreamingRunning.value = true;

    messagesStreaming.value = [
      { id: '1', messageId: 1, role: 'user', content: '用 TypeScript 写一个 debounce 函数', status: 'complete' },
      { id: '2', messageId: 2, role: 'assistant', content: '', status: 'pending' },
    ];
    streamingStatus.value = 'streaming';

    const msg = messagesStreaming.value[1];
    const chars = [...streamingFullText];
    for (let i = 0; i < chars.length; i++) {
      if (streamingStatus.value === 'stop') break;
      msg.content += chars[i];
      msg.status = 'streaming';
      if (i % 3 === 0) await new Promise(r => setTimeout(r, 20));
    }

    msg.status = streamingStatus.value === 'stop' ? 'stop' : 'complete';
    streamingStatus.value = msg.status;
    isStreamingRunning.value = false;
  };

  const handleStopStreamingDemo = () => {
    streamingStatus.value = 'stop';
  };

  const messagesMultiRound = ref([
    {
      id: '1',
      messageId: 1,
      role: 'user',
      content: '什么是 RESTful API？',
      status: 'complete',
    },
    {
      id: '2',
      messageId: 2,
      role: 'assistant',
      content: 'RESTful API 是一种基于 **REST**（Representational State Transfer）架构风格的 API 设计规范。它使用标准的 HTTP 方法来进行资源操作：\n\n- `GET`：获取资源\n- `POST`：创建资源\n- `PUT`：更新资源\n- `DELETE`：删除资源',
      status: 'complete',
    },
    {
      id: '3',
      messageId: 3,
      role: 'user',
      content: '能给一个实际的例子吗？',
      status: 'complete',
    },
    {
      id: '4',
      messageId: 4,
      role: 'assistant',
      content: '当然，以用户管理为例：\n\n| 操作 | 方法 | 路径 |\n|------|------|------|\n| 获取用户列表 | GET | `/api/users` |\n| 创建用户 | POST | `/api/users` |\n| 获取单个用户 | GET | `/api/users/:id` |\n| 更新用户 | PUT | `/api/users/:id` |\n| 删除用户 | DELETE | `/api/users/:id` |',
      status: 'complete',
    },
  ]);

  const messagesLoading = ref([
    {
      id: '1',
      messageId: 1,
      role: 'user',
      content: '请帮我分析一下这段日志',
      status: 'complete',
    },
  ]);

  const messagesProcess = ref([
    {
      id: 'process-user',
      messageId: 'process-user',
      role: 'user',
      content: '帮我查一下发布单',
      status: 'complete',
      createdAt: 1710000000000,
    },
    {
      id: 'process-reasoning',
      messageId: 'process-reasoning',
      role: 'reasoning',
      content: ['先定位发布单，再核对变更项。'],
      status: 'complete',
      createdAt: 1710000060000,
    },
    {
      id: 'process-assistant',
      messageId: 'process-assistant',
      role: 'assistant',
      content: '发布单已核对，本次变更包含 2 个服务。',
      status: 'complete',
      createdAt: 1710000122000,
    },
  ]);

  const groupsBasic = createGroups(messagesBasic);
  const groupsReasoning = createGroups(messagesReasoning);
  const groupsProcess = createGroups(messagesProcess);
  const groupsToolCall = createGroups(messagesToolCall);
  const groupsActivity = createGroups(messagesActivity);
  const groupsError = createGroups(messagesError);
  const groupsStreaming = createGroups(messagesStreaming);
  const groupsMultiRound = createGroups(messagesMultiRound);
  const groupsLoading = createGroups(messagesLoading);

  const handleAgentAction = async (tool, messages) => {
    console.log('AI 消息操作:', tool.id);
    if (tool.id === 'like' || tool.id === 'unlike') {
      return ['回答准确', '信息全面', '表达清晰'];
    }
  };

  const handleUserAction = async (tool, message) => {
    console.log('用户消息操作:', tool.id);
  };

  const handleAgentFeedback = (tool, messages, reasonList, otherReason) => {
    console.log('反馈:', tool.id, reasonList, otherReason);
  };

  const handleStopStreaming = () => {
    console.log('停止流式输出');
  };
</script>

# MessageContainer 消息容器
## 源码事实

- **源码位置**：`src/components/chat-message/message-container/message-container.vue`
- **能力域**：对话搭建
- **能力说明**：负责按传入的 `messageGroups` 渲染、滚动控制、工具栏和消息插槽透传。



> **能力域**：对话搭建

独立使用 `MessageContainer` 时，同时传入原始消息 `messages` 和 [useMessageGroup](/composables/use-message-group) 生成的 `messageGroups`。使用 `ChatContainer` 时，由它完成分组并传入。

- `useMessageGroup` 负责分组和 Tool 消息关联。非分享模式下，末条为未设置 `loading: true` 的用户消息时，追加助手的「请求中」占位。
- 末条用户消息设置 `loading: true` 时，只在气泡内显示等待图标。非分享模式下，末条为 `run.initialization` 时，加载行显示单轮初始化进度。
- 助手组默认显示[过程状态栏](#助手过程状态栏)。仅含有效 `GOAL` 活动或这些活动与中断的组不显示过程栏和助手工具栏。
- **滚动管理**：开启 `features.stopGeneration` 且 `messageStatus` 为 `streaming` / `stop-loading` / `fetching` / `pending` 时显示「停止生成」，离开底部时显示「返回底部」；`renderMode` 为 `Share` 时不显示「停止生成」，过程状态栏也按终态展示。挂载时通过 `jumpToBottom()` 瞬时贴底，避免切换会话时从顶部平滑滚到底部的动画
- **多选模式**：支持按消息组勾选，用户消息与 AI 回复联动选中

## 基础用法

```vue
<template>
  <MessageContainer
    :messages="messages"
    :message-groups="messageGroups"
    :message-status="MessageStatus.Complete"
    :on-agent-action="handleAgentAction"
    :on-agent-feedback="handleAgentFeedback"
    :on-user-action="handleUserAction"
    @stop-streaming="handleStopStreaming"
  />
</template>

<script setup lang="ts">
  import { computed, ref } from 'vue';
  import { MessageContainer, MessageRole, MessageStatus, useMessageGroup, type Message, type IToolBtn } from '@blueking/chat-x';

  const messages = ref<Message[]>([
    {
      id: '1',
      messageId: '1',
      role: MessageRole.User,
      content: '你好，请介绍一下 Vue 3',
      status: MessageStatus.Complete,
    },
    {
      id: '2',
      messageId: '2',
      role: MessageRole.Assistant,
      content: 'Vue 3 是一个渐进式 JavaScript 框架...',
      status: MessageStatus.Complete,
    },
  ]);

  const selectedUserMessages = ref<Message[]>([]);
  const { messageGroups } = useMessageGroup({
    messages: computed(() => messages.value),
    selectedUserMessages,
  });

  const handleAgentAction = async (tool: IToolBtn, messages: Message[]) => {
    // copy 操作由 MessageContainer 内部处理，此处无需额外实现
    if (tool.id === 'like' || tool.id === 'unlike') {
      return ['回答准确', '信息全面', '表达清晰']; // 返回反馈原因列表
    }
  };
  const handleAgentFeedback = (tool: IToolBtn, messages: Message[], reasonList: string[], otherReason: string) => {
    console.log('反馈:', tool.id, reasonList, otherReason);
  };
  const handleUserAction = async (tool: IToolBtn, message: Message) => {
    console.log('用户消息操作:', tool.id, message);
  };
  const handleStopStreaming = () => {
    console.log('停止流式输出');
  };
</script>
```

**渲染效果**

<div class="demo">
  <div style="height: 300px; border: 1px solid #eaebf0; border-radius: 8px; overflow: hidden;">
    <MessageContainerComp
      :messages="messagesBasic"
      :message-groups="groupsBasic"
      message-status="complete"
      :on-agent-action="handleAgentAction"
      :on-agent-feedback="handleAgentFeedback"
      :on-user-action="handleUserAction"
      @stop-streaming="handleStopStreaming"
    />
  </div>
</div>

## 消息分组机制

`useMessageGroup` 通过 `watchEffect` 监听 `messages`，按以下规则生成 `MessageGroup[]`。

```
┌─────────────────────────────────────────────────────────────┐
│  messages 原始数组（按顺序处理）                              │
└──────────────────────────────┬──────────────────────────────┘
                               │
              ┌────────────────┴────────────────┐
              │                                 │
        role === 'user'               role === 'tool'
              │                                 │
  ① 先把已累积的 assistantMessages    ② 通过 toolCallId 找到对应的
     推入 list 作为一组                  AssistantMessage，将 tool
  ② 当前 user 消息单独成一组           消息注入 toolCall.toolMessage，
                                        然后 continue（不单独渲染）
                               │
                   其他 role（assistant / reasoning /
                     activity / info / loading 等）
                               │
                    ③ 累积到 assistantMessages
                       等待 user 消息触发分组

    ④ 遍历结束后，将剩余 assistantMessages 推入 list
       每个 assistant 组计算 pause 字段：
       pause = assistantMessages.some(m => m.property?.extra?.pause)
    ⑤ 非分享模式下，末条为 user 且没有 loading: true 时追加 Loading 组
       run.initialization 不进入助手组，仅在末尾且非分享时单独归入 Loading 组
```

**关键细节**：

- 每个消息组外层 DOM 的 `id` 为 **`MessageGroup.uid`**（由 `useMessageGroup` 生成），供侧栏自定义 Tab 的「在对话中定位」等场景滚动锚定
- `role: 'tool'` 消息匹配到工具调用时，注入对应 AssistantMessage 的 `toolCall.toolMessage` 字段；未匹配时保留在 Assistant 组内并独立渲染
- 若 `toolMessage.error` 存在，AssistantMessage 的 `status` 会被强制设为 `MessageStatus.Error`
- 当消息组**最后一条**消息的 `role === 'interrupt'` 时，`mouseenter` **不会**设置 `isHover`，避免 AI 工具栏在审批卡片上误显
- 助手组底部的 `MessageTools` 在悬停或工具操作加载中显示。分享、多选、组内 `pause` 为真、工具栏设为 `Hidden`，或组内只有有效 `GOAL` 活动和可选的中断时，不渲染该工具栏。
- 默认列表仅展示 `goal_content === ''` 的有效 `GOAL` 任务快照。显式目标由 `ChatContainer` 在输入区展示。仅含显式目标或无效 `GOAL` 内容的组同时从列表和定位器中过滤，混合组保留原始 `group.messages`。
- AI 消息组的时间通过 `MessageTools` 的 `#append` 插槽渲染在工具图标右侧，取值为组内**最后一条**带 `createdAt` 的消息（即本轮回答完成时间）；组内 `reasoning` / `activity` 等子消息不单独展示时间，全组都没有 `createdAt` 时不展示
- `renderMode === RenderMode.Test` 时，工具栏会过滤掉「分享」和「创建分支」按钮
- `renderMode === RenderMode.Share` 时，`message-group-messages` 自动添加 `message-group-enabled-selection` 类名（与 `enableSelection: true` 一致的多选视觉效果）
- Loading 消息组的 `type` 是 `MessageRole.Loading`，不显示工具栏和多选 Checkbox
- 带 `property.fork_info` 的 `info` 消息（分支会话的分叉点提示）与 user 消息一样，先结束当前 assistant 组再**单独成组**（`type: MessageRole.Info`），渲染为「从其他会话中继续」分隔线，位于上一轮回复的工具栏之后；该组不显示工具栏和多选 Checkbox，也不进入 AI 组的复制 / 删除 / 反馈范围。普通 `info` 消息仍并入 assistant 组

## DOM 定位标识

为方便业务方通过 `document.querySelector` 定位消息（埋点、自动化测试、外部滚动锚定等），渲染结构上固定输出两层标识：

| 层级     | 选择器                                | 值                                                  |
| -------- | ------------------------------------- | --------------------------------------------------- |
| 问答轮次 | `.ai-message-turn`                    | 无属性；每个 user 消息组开启一轮，包住本轮的提问组与回答组（开头没有提问的组也包在一轮内） |
| 消息组   | `.message-group[data-message-group-id]` | `MessageGroup.uid`（与外层 `id` 同值）              |
| 单条消息 | `.ai-message-item[data-message-id]`   | `message.id`，缺失时回退 `message.uid`；两者都无则不输出该属性 |

```js
// 定位某条消息
document.querySelector('[data-message-id="123"]');
// 定位某个消息组下的全部消息
document.querySelectorAll('[data-message-group-id="xxx"] [data-message-id]');
```

> 消息组不再是 `.ai-message-container` 的直接子节点，`.ai-message-container > .message-group` 这类直接子选择器需改为后代选择器。

`.ai-message-item` 是 `MessageContainer` 统一包裹的容器，`#default` 插槽自定义渲染的消息同样被它包裹，因此无论用默认 `MessageRender` 还是自定义渲染，标识都一致存在。

启用顶层折叠时，终态默认折叠本轮[展示起点](#助手过程状态栏)之前的消息。被折叠的消息不进入 DOM，展开后恢复对应的 `[data-message-id]`。将 `features.messageCollapse` 设为 `false` 后，仍不会显示已过滤的显式目标。

## 提问吸附置顶

AI 回复超出一屏时，本轮的用户提问组吸附在消息区顶部（`.message-group.is-sticky`：`position: sticky; top: 0`，背景 `var(--ai-message-sticky-bg, #fff)` 遮住滚过的内容，层级低于底部的「停止生成 / 返回底部」按钮）。吸附范围以所在的 `.ai-message-turn` 为边界：滚到下一轮时，上一轮提问随内容离开，由下一轮提问接替吸附。

- 分享态（`renderMode === RenderMode.Share`）与多选态（`enableSelection`）不吸附，方便完整浏览和勾选
- 轮次 wrapper 不设定位，消息组的 `offsetParent` 仍是滚动容器；`locate(uid)` 定位到吸附中的提问组时，改用所在轮次 wrapper 的 `offsetTop`
- 吸附背景默认白色。宿主消息区不是白色时，在容器上覆盖 `--ai-message-sticky-bg`
- 提问气泡投影仅在真正贴顶时出现：滚动判定贴顶后加 `.is-stuck`，样式为 `.is-sticky.is-stuck .ai-user-message-content { box-shadow: 0 2px 6px 0 #c6d0e0 }`；正常流式位置与整组吸附条都不加投影

## 等待响应（Loading 自动注入）

非分享模式下，末条消息为 `role: 'user'` 且未设置 `loading: true` 时，`useMessageGroup` 追加 Loading 组。`ChatContainer` 会按[目标状态和历史消息](/composables/use-message-group#goal-消息与等待占位)过滤多余的自动占位。分享时 `MessageContainer` 隐藏 Loading 组。

在 [Goal 模式](/components/setup/goal-mode)下，接入方通过 `pendingSteers` 传入待采纳的补充，无需将它们重复放进 `messages`。默认在列表末尾、助手占位之前显示等待中的用户气泡。条目提供 `retry` 时显示「发送失败」和「重试」。分享和多选时隐藏这些气泡。

<div class="demo">
  <p style="margin: 0 0 4px; font-size: 12px; color: #979ba5;">用户消息已确认，等待助手回复</p>
  <div style="height: 200px; border: 1px solid #eaebf0; border-radius: 8px; overflow: hidden;">
    <MessageContainerComp
      :messages="messagesLoading"
      :message-groups="groupsLoading"
      message-status="pending"
      :on-agent-action="handleAgentAction"
      :on-agent-feedback="handleAgentFeedback"
      :on-user-action="handleUserAction"
      @stop-streaming="handleStopStreaming"
    />
  </div>
</div>

收到 [单轮初始化进度](../message/activity-message.md#单轮初始化进度) 时，加载行直接显示服务端的 `content.message`。建议同步传入会话级 `messageStatus`。断线后若会话已结束，组件会移除仍处于流式状态的旧进度，保留已返回的成功或失败文案。

## 流式输出与停止生成

当 `messageStatus` 为 `streaming`、`stop-loading`、`fetching` 或 `pending` 时，底部固定区域默认显示「停止生成」按钮（`stop-loading` 时按钮展示为正在停止），点击后触发 `@stop-streaming` 事件。关闭 `features.stopGeneration` 会隐藏此按钮，不影响生成状态。上述状态也会让**最后一组**助手过程状态栏显示「处理中」。`renderMode` 为 `Share` 时不显示「停止生成」，过程状态栏按终态展示。

点击下方按钮体验完整的流式输出过程：

<div class="demo">
  <div style="margin-bottom: 8px; display: flex; align-items: center; gap: 12px;">
    <button
      @click="startStreaming"
      :disabled="isStreamingRunning"
      style="padding: 4px 16px; border: 1px solid #3a84ff; border-radius: 4px; background: #3a84ff; color: #fff; cursor: pointer; font-size: 12px; line-height: 24px;"
      :style="{ opacity: isStreamingRunning ? 0.6 : 1, cursor: isStreamingRunning ? 'not-allowed' : 'pointer' }"
    >
      {{ isStreamingRunning ? '输出中...' : '开始流式输出' }}
    </button>
    <span style="font-size: 12px; color: #979ba5;">
      messageStatus = "{{ streamingStatus }}"
    </span>
  </div>
  <div style="height: 320px; border: 1px solid #eaebf0; border-radius: 8px; overflow: hidden;">
    <MessageContainerComp
      :messages="messagesStreaming"
      :message-groups="groupsStreaming"
      :message-status="streamingStatus"
      :on-agent-action="handleAgentAction"
      :on-agent-feedback="handleAgentFeedback"
      :on-user-action="handleUserAction"
      @stop-streaming="handleStopStreamingDemo"
    />
  </div>
</div>

下面用本地数据模拟流式输出。点击「开始演示」后，可以在接收回复期间停止生成。

```vue
<template>
  <button :disabled="messageStatus === MessageStatus.Streaming" @click="sendMessage('本周有哪些发布风险？')">
    开始演示
  </button>
  <MessageContainer
    :messages="messages"
    :message-groups="messageGroups"
    :message-status="messageStatus"
    :on-agent-action="handleAgentAction"
    :on-agent-feedback="handleAgentFeedback"
    :on-user-action="handleUserAction"
    @stop-streaming="handleStopStreaming"
  />
</template>

<script setup lang="ts">
  import { computed, reactive, ref } from 'vue';
  import { MessageContainer, MessageRole, MessageStatus, useMessageGroup, type Message, type IToolBtn } from '@blueking/chat-x';

  const messageStatus = ref<MessageStatus>(MessageStatus.Complete);
  const messages = ref<Message[]>([]);
  const { messageGroups } = useMessageGroup({
    messages: computed(() => messages.value),
    selectedUserMessages: ref<Message[]>(),
  });

  async function* fetchStream() {
    for (const chunk of ['本周发布了 3 个版本。', '其中 2 个已全量。', '异步导出仍需关注灰度数据。']) {
      await new Promise(resolve => setTimeout(resolve, 800));
      yield chunk;
    }
  }

  const sendMessage = async (userInput: string) => {
    // 1. 推入用户消息
    messages.value.push({
      id: Date.now().toString(),
      messageId: Date.now().toString(),
      role: MessageRole.User,
      content: userInput,
      status: MessageStatus.Complete,
    });

    // 2. 推入空 assistant 消息（触发 Loading 消失）
    const assistantMsg = reactive({
      id: (Date.now() + 1).toString(),
      messageId: (Date.now() + 1).toString(),
      role: MessageRole.Assistant as const,
      content: '',
      status: MessageStatus.Pending,
    });
    messages.value.push(assistantMsg);
    messageStatus.value = MessageStatus.Streaming;

    // 3. 逐步追加流式内容
    for await (const chunk of fetchStream()) {
      if (assistantMsg.status === MessageStatus.Stop) return;
      assistantMsg.content += chunk;
      assistantMsg.status = MessageStatus.Streaming;
    }

    // 4. 标记完成
    assistantMsg.status = MessageStatus.Complete;
    messageStatus.value = MessageStatus.Complete;
  };

  const handleStopStreaming = () => {
    messageStatus.value = MessageStatus.Stop;
    const last = messages.value.at(-1);
    if (last) last.status = MessageStatus.Stop;
  };

  const handleAgentAction = async (tool: IToolBtn, messages: Message[]) => {
    if (tool.id === 'like' || tool.id === 'unlike') {
      return ['回答准确', '信息全面'];
    }
  };
  const handleAgentFeedback = (tool: IToolBtn, messages: Message[], reasonList: string[], otherReason: string) => {
    console.log('反馈:', tool.id, reasonList);
  };
  const handleUserAction = async (tool: IToolBtn, message: Message) => {};
</script>
```

## 错误状态

AI 回复状态为 `error` 时，消息以错误样式展示。助手组过程状态栏显示「失败」；下面只有一条助手消息，因此没有折叠箭头：

<div class="demo">
  <p style="margin: 0 0 4px; font-size: 12px; color: #979ba5;">assistant status = "error"</p>
  <div style="height: 200px; border: 1px solid #eaebf0; border-radius: 8px; overflow: hidden;">
    <MessageContainerComp
      :messages="messagesError"
      :message-groups="groupsError"
      message-status="complete"
      :on-agent-action="handleAgentAction"
      :on-agent-feedback="handleAgentFeedback"
      :on-user-action="handleUserAction"
      @stop-streaming="handleStopStreaming"
    />
  </div>
</div>

## 助手过程状态栏

启用 `features.messageCollapse` 时，非空助手组默认在消息上方显示过程状态栏（内部组件 `MessageProcessList` / `MessageProcessHeader`）。若组内至少有一条有效 `GOAL` 活动（含普通任务步骤卡），其余消息也都是有效 `GOAL` 活动或中断，则不显示过程栏、耗时和助手工具栏。

`features.messageCollapse` 默认为 `true`。设为 `false` 时，展开所有可见消息并隐藏过程栏，消息过滤、工具栏及消息自身的折叠行为不变。重新开启时恢复状态栏、耗时和折叠规则。

终态文案取组内最后一条可见的非 `GOAL` 消息的 `status`。即使任务快照最后到达，它的消息状态也不决定本轮结果。

| 条件 | 文案 | 消息是否折叠 |
| ---- | ---- | ------------ |
| 非分享模式下，容器仍在生成且当前为最后一个可见组 | 「处理中」，文字渐变闪动，不显示耗时 | 否，展示组内全部可见消息 |
| 最后一条 `status` 为 `error` | 「失败」 | 按本轮展示起点折叠前序消息，见下方规则 |
| 最后一条 `status` 为 `stop` | 「已停止」 | 同上 |
| 最后一条 `status` 为 `disabled` | 「已禁用」 | 同上 |
| 其余终态 | 「已完成」 | 同上 |

若同一助手组内最后一个[显式目标](/components/setup/goal-mode)的 `goal_status` 为 `paused` 或 `failed`，过程栏会将上表中的「已完成」或「已停止」替换为「已暂停」或「失败」。暂停时，若该组仍有待处理的问询或审批，显示「待确认」。普通任务步骤卡不改变状态文案。

`messageStatus` 为 `streaming`、`stop-loading`、`fetching` 或 `pending` 时均视为生成中，与 `features.stopGeneration` 无关。分享态即使容器仍在生成，也按终态展示。更早的助手组在生成中仍按各自终态折叠。

每个助手组在过滤隐藏消息后独立计算终态的**展示起点**，保留起点及之后的可见消息。

- 没有 `assistant` 时全部展示。
- 默认从本轮最后一条 `assistant` 开始展示。
- 若更早的位置出现 `flow_agent`、普通任务步骤卡或第三方审批，则从三者中最早出现的位置开始保留。后续新增 `assistant` 不会将该位置重新折叠。
- `flow_agent` 按 `role === 'activity'` 且 `activityType === 'flow_agent'` 识别。
- 第三方审批按 `role === 'interrupt'` 且审批类型为 `aidev:tool_approval` 识别，同时覆盖 `outcome.type === 'interrupt'` 的 `interrupts` 和 `outcome.type === 'success'` 的 `result`，已处理或取消的审批回显也保留。其他活动和用户提问中断不影响边界。

耗时只在终态、且能同时取到两端时显示，格式为 `，耗时 2m2s`：

- 起点：紧邻的上一组若是用户消息，取其第一条 `createdAt`
- 终点取本组过滤显式目标等隐藏消息后最晚的 `createdAt`，包括折叠起来的消息
- 缺少任一端、或间隔为 0 时不显示；不足 1 秒显示 `<1s`；其余先舍去毫秒再格式化
- 生成中不显示耗时，也不用当前时间刷新

可折叠时点击状态栏展开或收起。从生成中进入终态会自动收回展示起点之前的消息。若没有 `assistant`，或展示起点位于首位，则全部展示且没有折叠箭头。

提供 `#group` 会替换整组默认内容，过程状态栏不再出现。`#default` 仍包在状态栏里面，折叠时只把当前可见消息传给插槽。

```vue
<template>
  <MessageContainer
    :messages="messages"
    :message-groups="messageGroups"
    :message-status="MessageStatus.Complete"
  />
</template>

<script setup lang="ts">
  import { computed, ref } from 'vue';
  import { MessageContainer, MessageRole, MessageStatus, useMessageGroup, type Message } from '@blueking/chat-x';

  const messages = ref<Message[]>([
    {
      id: 'process-user',
      messageId: 'process-user',
      role: MessageRole.User,
      content: '帮我查一下发布单',
      status: MessageStatus.Complete,
      createdAt: 1710000000000,
    },
    {
      id: 'process-reasoning',
      messageId: 'process-reasoning',
      role: MessageRole.Reasoning,
      content: ['先定位发布单，再核对变更项。'],
      status: MessageStatus.Complete,
      createdAt: 1710000060000,
    },
    {
      id: 'process-assistant',
      messageId: 'process-assistant',
      role: MessageRole.Assistant,
      content: '发布单已核对，本次变更包含 2 个服务。',
      status: MessageStatus.Complete,
      createdAt: 1710000122000,
    },
  ]);
  const { messageGroups } = useMessageGroup({
    messages: computed(() => messages.value),
    selectedUserMessages: ref<Message[]>(),
  });
</script>
```

下面示例终态可折叠，默认保留最后一条 `assistant`（此例也是最后一条消息），状态栏为「已完成，耗时 2m2s」。点击状态栏可看到前面的 reasoning。

<div class="demo">
  <div style="height: 280px; border: 1px solid #eaebf0; border-radius: 8px; overflow: hidden;">
    <MessageContainerComp
      :messages="messagesProcess"
      :message-groups="groupsProcess"
      message-status="complete"
      :on-agent-action="handleAgentAction"
      :on-agent-feedback="handleAgentFeedback"
      :on-user-action="handleUserAction"
      @stop-streaming="handleStopStreaming"
    />
  </div>
</div>

## 推理过程消息

`role: 'reasoning'` 消息会被归入当前 AI 消息组，消息自身带有折叠/展开和思考耗时（`duration`）。整组还会套上[过程状态栏](#助手过程状态栏)：下面的示例终态默认只渲染最后一条 assistant，点击「已完成，耗时 2m2s」后才能看到 reasoning。

```vue
<script setup lang="ts">
  const messages = ref<Message[]>([
    {
      id: '1',
      messageId: '1',
      role: MessageRole.User,
      content: '分析一下这段代码的问题',
      status: MessageStatus.Complete,
      createdAt: 1710000000000,
    },
    {
      id: '2',
      messageId: '2',
      role: MessageRole.Reasoning,
      content: ['首先，我需要理解代码意图...', '看起来是数据处理函数...', '发现几个潜在问题...'],
      status: MessageStatus.Complete,
      duration: 3500,
      createdAt: 1710000035000,
    },
    {
      id: '3',
      messageId: '3',
      role: MessageRole.Assistant,
      content: '根据分析，存在以下问题：\n\n1. 变量命名不规范...',
      status: MessageStatus.Complete,
      createdAt: 1710000122000,
    },
  ]);
</script>
```

**渲染效果**

<div class="demo">
  <div style="height: 380px; border: 1px solid #eaebf0; border-radius: 8px; overflow: hidden;">
    <MessageContainerComp
      :messages="messagesReasoning"
      :message-groups="groupsReasoning"
      message-status="complete"
      :on-agent-action="handleAgentAction"
      :on-agent-feedback="handleAgentFeedback"
      :on-user-action="handleUserAction"
      @stop-streaming="handleStopStreaming"
    />
  </div>
</div>

## 工具调用消息

`role: 'tool'` 消息通过 `toolCallId` 与对应 AssistantMessage 关联，被注入到 `toolCall.toolMessage` 后不再独立渲染：

```vue
<script setup lang="ts">
  const messages = ref<Message[]>([
    { id: '1', messageId: '1', role: MessageRole.User, content: '查询北京天气', status: MessageStatus.Complete },
    {
      id: '2',
      messageId: '2',
      role: MessageRole.Assistant,
      content: '好的，我来帮你查询。',
      status: MessageStatus.Complete,
      toolCalls: [
        {
          id: 'call_weather',
          type: 'function',
          function: { name: 'get_weather', arguments: '{"city": "北京"}', description: '查询天气信息' },
        },
      ],
    },
    // role: 'tool' 消息通过 toolCallId 关联到上方 assistant 消息
    {
      id: '3',
      messageId: '3',
      role: MessageRole.Tool,
      content: '{"temperature":25,"weather":"晴天"}',
      status: MessageStatus.Complete,
      toolCallId: 'call_weather',
      duration: 1200,
    },
    {
      id: '4',
      messageId: '4',
      role: MessageRole.Assistant,
      content: '北京今天 **晴朗**，温度 **25°C**。',
      status: MessageStatus.Complete,
    },
  ]);
</script>
```

**渲染效果**

<div class="demo">
  <div style="height: 360px; border: 1px solid #eaebf0; border-radius: 8px; overflow: hidden;">
    <MessageContainerComp
      :messages="messagesToolCall"
      :message-groups="groupsToolCall"
      message-status="complete"
      :on-agent-action="handleAgentAction"
      :on-agent-feedback="handleAgentFeedback"
      :on-user-action="handleUserAction"
      @stop-streaming="handleStopStreaming"
    />
  </div>
</div>

## Activity 知识检索消息

知识检索等 `role: 'activity'` 消息归入助手组。以下示例展示知识检索结果与助手回复。

<div class="demo">
  <div style="height: 380px; border: 1px solid #eaebf0; border-radius: 8px; overflow: hidden;">
    <MessageContainerComp
      :messages="messagesActivity"
      :message-groups="groupsActivity"
      message-status="complete"
      :on-agent-action="handleAgentAction"
      :on-agent-feedback="handleAgentFeedback"
      :on-user-action="handleUserAction"
      @stop-streaming="handleStopStreaming"
    />
  </div>
</div>

## 多轮对话

连续多轮问答，组件按角色自动分组，每个 AI 组独立显示工具栏：

<div class="demo">
  <div style="height: 480px; border: 1px solid #eaebf0; border-radius: 8px; overflow: hidden;">
    <MessageContainerComp
      :messages="messagesMultiRound"
      :message-groups="groupsMultiRound"
      message-status="complete"
      :on-agent-action="handleAgentAction"
      :on-agent-feedback="handleAgentFeedback"
      :on-user-action="handleUserAction"
      @stop-streaming="handleStopStreaming"
    />
  </div>
</div>

## 消息定位器

`features.messageMinimap` 仅在顶层容器生效。定位器由 [ChatContainer](/components/setup/chat-container#消息定位器) 挂在主栏左侧。

单独使用 `MessageContainer` 时不会出现定位器。需要接入时，用 expose：`getScrollElement()` 交出滚动容器，`locate(uid)` 只滚动到对应消息组并暂停自动贴底。`visibleMessageGroups` 是当前实际渲染的分组，分享态不含 Loading。详见 [Expose](#expose)。

## 自定义消息工具栏

`messageTools`（左侧）与 `updateTools`（右侧反馈区）用于在**内置工具的基础上做增量定制**，无需重写整份列表。二者分别与内置 `CONST_MESSAGE_TOOLS`、`CONST_UPDATE_TOOLS` 按 `id` 合并，规则如下：

- **覆盖**：`id` 命中内置项时，做字段级浅合并（仅覆盖传入的字段，其余保留），不新增条目
- **追加**：`id` 为内置列表中不存在的新值时，追加到该组末尾（如自定义「保存」「收藏」按钮）
- 按操作 ID 设置 `features`，例如 `messageShare: false` 或 `sessionFork: false`。自定义工具可按条件加入数组。
- **自定义图标**：通过 `icon`（组件/VNode）为自定义按钮提供图标，优先级高于内置 `ToolIconsMap`
- 不传 `messageTools` / `updateTools` 时，各自使用内置默认列表

```vue
<template>
  <MessageContainer
    :messages="messages"
    :message-groups="messageGroups"
    message-status="complete"
    :features="{ messageShare: false }"
    :message-tools="customMessageTools"
    :update-tools="customUpdateTools"
    :on-agent-action="handleAgentAction"
    @stop-streaming="handleStopStreaming"
  />
</template>

<script setup lang="ts">
  import { MessageContainer, DownloadIcon, type IToolBtn, type Message } from '@blueking/chat-x';

  const customMessageTools: IToolBtn[] = [
    { id: 'save', name: '保存', description: '保存该回答', icon: DownloadIcon }, // 追加新按钮
    { id: 'copy', description: '复制全文' }, // 覆盖内置 copy 的 description
  ];
  const customUpdateTools: IToolBtn[] = [
    { id: 'collect', name: '收藏', description: '收藏到我的空间', icon: DownloadIcon },
  ];

  const handleAgentAction = async (tool: IToolBtn, messages: Message[]) => {
    if (tool.id === 'save') {
      // 处理保存
    }
  };
</script>
```

> `RenderMode.Test` 下关闭消息分享和创建分支。合并工具组后仍会过滤 `share` 和 `fork`，已有分支的来源链接保留。

## 工具栏状态控制

通过 `messageToolsStatus` 控制消息工具栏的显示状态。常见用法：流式输出期间禁用工具栏（复制按钮不受 `Disabled` 影响，历史消息与生成中的消息都可复制已输出内容）：

```vue
<script setup lang="ts">
  import { computed, ref } from 'vue';
  import { MessageContainer, MessageStatus, MessageToolsStatus } from '@blueking/chat-x';

  const messageStatus = ref(MessageStatus.Complete);

  // 流式输出期间禁用工具栏，完成后恢复
  const messageToolsStatus = computed(() =>
    messageStatus.value === MessageStatus.Streaming ? MessageToolsStatus.Disabled : undefined,
  );
</script>
```

**三种状态对比**

<div class="demo" style="display: flex; gap: 16px;">
  <div style="flex: 1;">
    <p style="margin: 0 0 4px; font-size: 12px; color: #979ba5;">undefined（默认，正常可用）</p>
    <div style="height: 200px; border: 1px solid #eaebf0; border-radius: 8px; overflow: hidden;">
      <MessageContainerComp
        :messages="messagesBasic"
        :message-groups="groupsBasic"
        message-status="complete"
        :on-agent-action="handleAgentAction"
        :on-agent-feedback="handleAgentFeedback"
        :on-user-action="handleUserAction"
        @stop-streaming="handleStopStreaming"
      />
    </div>
  </div>
  <div style="flex: 1;">
    <p style="margin: 0 0 4px; font-size: 12px; color: #979ba5;">"disabled"（按钮不可点击）</p>
    <div style="height: 200px; border: 1px solid #eaebf0; border-radius: 8px; overflow: hidden;">
      <MessageContainerComp
        :messages="messagesBasic"
        :message-groups="groupsBasic"
        message-status="complete"
        message-tools-status="disabled"
        :on-agent-action="handleAgentAction"
        :on-agent-feedback="handleAgentFeedback"
        :on-user-action="handleUserAction"
        @stop-streaming="handleStopStreaming"
      />
    </div>
  </div>
  <div style="flex: 1;">
    <p style="margin: 0 0 4px; font-size: 12px; color: #979ba5;">"hidden"（工具栏完全隐藏）</p>
    <div style="height: 200px; border: 1px solid #eaebf0; border-radius: 8px; overflow: hidden;">
      <MessageContainerComp
        :messages="messagesBasic"
        :message-groups="groupsBasic"
        message-status="complete"
        message-tools-status="hidden"
        :on-agent-action="handleAgentAction"
        :on-agent-feedback="handleAgentFeedback"
        :on-user-action="handleUserAction"
        @stop-streaming="handleStopStreaming"
      />
    </div>
  </div>
</div>

| 状态值      | 说明                           |
| ----------- | ------------------------------ |
| `undefined` | 默认，工具栏正常可用           |
| `disabled`  | 工具栏显示但所有按钮不可点击   |
| `hidden`    | 工具栏（`MessageTools`）不渲染 |

> **注意**：`messageToolsStatus` 同时透传给 `MessageRender`，控制用户消息中编辑、删除等按钮的状态。

## 消息多选

启用 `enableSelection` 后，每个消息组前显示 Checkbox，选中状态联动关联：

```vue
<template>
  <MessageContainer
    v-model:selected-user-messages="selectedUserMessages"
    :messages="messages"
    :message-groups="messageGroups"
    :message-status="messageStatus"
    :enable-selection="true"
    :on-agent-action="handleAgentAction"
    :on-user-action="handleUserAction"
    @stop-streaming="handleStopStreaming"
  />
  <div v-if="selectedUserMessages.length > 0">
    已选择 {{ selectedUserMessages.length }} 条消息
    <button @click="selectedUserMessages = []">清空选择</button>
  </div>
</template>
```

**多选特性**：

- `v-model:selected-user-messages` 仅包含选中的用户消息
- 选中用户消息组 → 其后紧邻的 AI 回复组视觉联动选中
- 选中 AI 回复组 → 其前紧邻的用户消息组联动选中
- 取消任一关联组 → 另一组同时取消
- 选中时消息组背景色变为 `#f5f7fa`
- 多选模式下用户消息工具栏自动隐藏
- Loading 消息组不显示 Checkbox

**渲染效果**（点击 Checkbox 体验多选）

<div class="demo">
  <div style="height: 480px; border: 1px solid #eaebf0; border-radius: 8px; overflow: hidden;">
    <MessageContainerComp
      :messages="messagesMultiRound"
      :message-groups="groupsMultiRound"
      message-status="complete"
      :enable-selection="true"
      :on-agent-action="handleAgentAction"
      :on-agent-feedback="handleAgentFeedback"
      :on-user-action="handleUserAction"
      @stop-streaming="handleStopStreaming"
    />
  </div>
</div>

## 自定义消息组渲染

使用 `#group` 插槽可替换单个消息组的默认内容（Checkbox、过程状态栏、消息列表、`MessageTools`）。外层 `.message-group` 容器（含 `id`、hover 状态、选中背景色）仍由 `MessageContainer` 管理。

> `#group` 接收原始组内消息。自定义混合组时需自行过滤显式目标，接管末尾 Loading 组时还需自行展示待采纳的补充。只替换单条消息可用 `#default`，保留默认过滤和折叠规则。

```vue
<template>
  <MessageContainer
    :messages="messages"
    :message-groups="messageGroups"
    message-status="complete"
    :on-agent-action="handleAgentAction"
    @stop-streaming="handleStopStreaming"
  >
    <template #group="{ group }">
      <div class="custom-group">
        <span class="custom-group-label">{{ group.type }}</span>
        <div
          v-for="message in group.messages"
          :key="message.id"
          class="custom-group-message"
        >
          {{ typeof message.content === 'string' ? message.content : JSON.stringify(message.content) }}
        </div>
      </div>
    </template>
  </MessageContainer>
</template>
```

**渲染效果**（简化自定义组布局，不含默认 Checkbox 与工具栏）

<div class="demo">
  <div style="height: 300px; border: 1px solid #eaebf0; border-radius: 8px; overflow: hidden;">
    <MessageContainerComp
      :messages="messagesBasic"
      :message-groups="groupsBasic"
      message-status="complete"
      :on-agent-action="handleAgentAction"
      :on-agent-feedback="handleAgentFeedback"
      :on-user-action="handleUserAction"
      @stop-streaming="handleStopStreaming"
    >
      <template #group="{ group }">
        <div style="display: flex; flex-direction: column; gap: 8px; width: 100%;">
          <span style="font-size: 12px; color: #979ba5;">{{ group.type }}</span>
          <div
            v-for="message in group.messages"
            :key="message.id"
            style="padding: 8px 12px; background: #f5f7fa; border-radius: 4px; font-size: 13px;"
          >
            {{ typeof message.content === 'string' ? message.content.slice(0, 80) + (message.content.length > 80 ? '…' : '') : JSON.stringify(message.content) }}
          </div>
        </div>
      </template>
    </MessageContainerComp>
  </div>
</div>

## 自定义消息渲染

使用默认插槽替换单条消息的渲染，插槽参数包含 `message`、`messageToolsStatus`、`onInterruptResume` 和 `onForkSourceClick`（已绑定当前消息）等。终态折叠时只把当前可见消息传给该插槽：

```vue
<template>
  <MessageContainer
    :messages="messages"
    :message-groups="messageGroups"
    :message-status="messageStatus"
    :on-agent-action="handleAgentAction"
    :on-user-action="handleUserAction"
    @stop-streaming="handleStopStreaming"
  >
    <template #default="{ message, messageToolsStatus, onInterruptResume }">
      <MyCustomMessage
        :message="message"
        :message-tools-status="messageToolsStatus"
        :on-interrupt-resume="onInterruptResume"
      />
    </template>
  </MessageContainer>
</template>
```

> 使用默认插槽后，`MessageContainer` 仍按传入的 `messageGroups` 管理组容器、过程状态栏和工具栏。

## 自定义工具栏 Tooltip 配置

通过 `messageToolsTippyOptions` 可以自定义消息工具栏中按钮 tooltip 的 Tippy 配置，透传给所有 `ToolBtn`。典型用法是修改 `appendTo` 避免 tooltip 被父容器 `overflow: hidden` 遮挡：

```vue
<template>
  <!-- tooltip 挂载到触发元素的父节点，避免被滚动容器裁剪 -->
  <MessageContainer
    :messages="messages"
    :message-groups="messageGroups"
    :message-tools-tippy-options="{ appendTo: 'parent' }"
    :on-agent-action="handleAgentAction"
    @stop-streaming="handleStopStreaming"
  />
</template>
```

> **注意**：`content`、`getReferenceClientRect`、`triggerTarget` 三个字段被排除，不可通过此 prop 覆盖。

## 用户消息编辑与快捷指令

通过 `onUserInputConfirm` 和 `onUserShortcutConfirm` 处理用户消息的编辑确认和快捷指令表单提交：

```vue
<template>
  <MessageContainer
    :messages="messages"
    :message-groups="messageGroups"
    :message-status="messageStatus"
    :on-agent-action="handleAgentAction"
    :on-user-action="handleUserAction"
    :on-user-input-confirm="handleUserInputConfirm"
    :on-user-shortcut-confirm="handleUserShortcutConfirm"
    @stop-streaming="handleStopStreaming"
  />
</template>

<script setup lang="ts">
  import { MessageContainer, type Message, type TagSchema } from '@blueking/chat-x';

  // 用户点击编辑并确认时触发
  const handleUserInputConfirm = async (message: Message, content: UserMessage['content'], docSchema: TagSchema) => {
    // message: 原始消息对象
    // content: 编辑后的内容（字符串或富文本结构）
    // docSchema: 引用文档结构
    console.log('用户编辑确认:', message.id, content);
  };

  // 用户提交快捷指令表单时触发
  const handleUserShortcutConfirm = async (message: Message, formModel: Record<string, unknown>) => {
    console.log('快捷指令提交:', message.id, formModel);
  };
</script>
```

## copy 操作内置处理

助手侧开启 `features.messageCopy` 时，点击 `copy` 会按组内顺序复制内容，跳过 `reasoning` 和已过滤的 `GOAL` 活动。普通任务步骤卡转为带序号和状态的步骤摘要，例如 `1. 检查发布单 (已完成)`。折叠不影响复制范围。

复制后仍会调用 `onAgentAction` 并传入原始组内消息，接入方无需重复写入剪贴板。

## 滚动控制

底部固定区域（`position: sticky; bottom: 12px`）根据条件显示两个按钮：

| 按钮         | 显示条件                                                                                       | 点击行为               |
| ------------ | ---------------------------------------------------------------------------------------------- | ---------------------- |
| 「停止生成」 | 开启 `features.stopGeneration`，`messageStatus` 为 `streaming`、`pending`、`fetching` 或 `stop-loading`（停止中 loading 态），且 `renderMode` 不为 `Share` | 触发 `@stop-streaming` |
| 「返回底部」 | `debouncedShowScrollBottomBtn`（距底部 > 100px，且防抖 300ms 后才显示/隐藏）                     | 平滑滚动到消息列表底部（显式 `toScrollBottom('smooth')`） |

> **防抖说明**：「返回底部」按钮的显隐使用 300ms 防抖，避免快速滚动时按钮频繁闪烁。隐藏时立即生效（无防抖），显示时延迟 300ms。

> **首屏 / 切换会话贴底**：`MessageContainer` 挂载时若已有消息组，会立即调用 `jumpToBottom()`，并在下一帧再补一次，避免历史消息渲染过程中出现「从顶部滚到底部」的动画。流式输出场景下的小幅跟随仍由 markdown 挂载触发的 `toScrollBottom()`（距底较近时走 smooth）完成。
## API

### Props

| 属性名                   | 类型                                                                                         | 默认值  | 说明                                                                                                                                     |
| ------------------------ | -------------------------------------------------------------------------------------------- | ------- | ---------------------------------------------------------------------------------------------------------------------------------------- |
| messages                 | `Message[]`                                                                                  | —       | **必填**，消息列表                                                                                                                       |
| messageGroups            | `MessageGroup[]`                                                                             | —       | **必填**。本组件不分组；由调用方用 `useMessageGroup` 算好后传入。`ChatContainer` 会代为计算。 |
| features | `MessageContainerFeatures` | `{}` | [消息工具、过程折叠和历史编辑功能](./chat-container#features)。 |
| messageStatus            | `MessageStatus`                                                                              | —       | 当前整体消息状态。为 `streaming` / `stop-loading` / `fetching` / `pending` 时默认显示「停止生成」，并让最后一组助手过程状态显示「处理中」。`ChatContainer` 会结合末尾 Loading 占位推导 `fetching` 等再传入 |
| messageTools             | `IToolBtn[]`                                                                                 | —       | 助手侧主工具组。按 `id` 与 `CONST_MESSAGE_TOOLS` 合并后，由 `features` 控制内置项显隐，详见[自定义消息工具栏](#自定义消息工具栏) |
| updateTools              | `IToolBtn[]`                                                                                 | —       | AI 消息右侧反馈工具（点赞/踩/删除等）的自定义配置；按 `id` 与内置 `CONST_UPDATE_TOOLS` 合并，规则同上                                     |
| userMessageTools         | `IToolBtn[]`                                                                                 | —       | 自定义用户消息工具组，透传给 `MessageRender` → `UserMessage`；按 id 与 `CONST_USER_MESSAGE_TOOLS` 合并，内置项显隐由 `features` 控制     |
| messageToolsStatus       | `MessageToolsStatus`                                                                         | —       | 工具栏状态，透传给 `MessageTools` 和 `MessageRender`                                                                                     |
| messageToolsTippyOptions | `AITippyProps`                                                                               | —       | 透传给 `MessageTools` 和 `MessageRender`（进而透传给 `UserMessage` 的工具栏）的 Tippy 配置，用于自定义 tooltip 挂载点、位置等（如 `appendTo`、`placement`、`zIndex`） |
| enableSelection          | `boolean`                                                                                    | `false` | 是否启用多选模式                                                                                                                         |
| pendingSteers | `SteerPendingItem[]` | — | 在消息末尾、助手加载占位之前显示待采纳的用户气泡。分享和多选时隐藏 |
| steerRetryDisabled | `boolean` | `false` | 禁用发送失败条目的重试按钮。使用 ChatContainer 时由输入框发送状态决定 |
| onAgentAction            | `(tool: IToolBtn, messages: Message[]) => Promise<string[] \| void> \| string[] \| void`     | —       | AI 消息工具操作回调；`copy` 操作由内部处理，`like/unlike` 应返回反馈原因字符串数组；非本地按钮返回未决 Promise 时自动展示 loading 并保持该组工具栏可见 |
| onAgentFeedback          | `(tool: IToolBtn, messages: Message[], reasonList: string[], otherReason: string) => void`   | —       | AI 消息反馈提交回调（点赞/踩选完原因后触发）                                                                                             |
| onUserAction             | `(tool: IToolBtn, message: Message) => Promise<string[] \| void> \| string[] \| void`        | —       | 用户消息工具操作回调；返回未决 Promise 时对应按钮自动展示 loading                                                                        |
| onUserInputConfirm       | `(message: Message, content: UserMessage['content'], docSchema: TagSchema) => Promise<void>` | —       | 用户编辑消息确认回调                                                                                                                     |
| onUserShortcutConfirm    | `(message: Message, formModel: Record<string, unknown>) => Promise<void>`                    | —       | 用户快捷指令表单提交回调                                                                                                                 |
| onInterruptResume        | `OnInterruptResume`                                                                          | —       | AG-UI human-in-the-loop 中断响应回调，透传给 `MessageRender` → `InterruptMessageRender`                                                  |
| onForkSourceClick        | `(forkInfo: MessageForkInfo, message: Message) => Promise<void> \| void`                     | —       | 点击分支会话「从其他会话中继续」分隔线的回调，经 `MessageRender` → `InfoMessage` 触发；`message` 为该条分叉点提示消息，返回未决 Promise 期间分隔线展示 loading 并防连点。业务方据 `forkInfo.source_session_code` 切回来源会话。分享态不向消息透传，未传入时分隔线不可点击 |
| renderMode               | `RenderMode`                                                                                 | —       | 渲染模式。`Share` 模式下启用多选样式，隐藏工具栏与「停止生成」，过程状态栏按终态展示；`Test` 模式下过滤掉「分享」和「创建分支」按钮；不传或 `Chat` 为默认行为 |

### v-model

| 属性名               | 类型        | 说明                                               |
| -------------------- | ----------- | -------------------------------------------------- |
| selectedUserMessages | `Message[]` | 当前选中的用户消息列表（双向绑定，仅包含用户消息） |

### Events

| 事件名        | 参数 | 说明                       |
| ------------- | ---- | -------------------------- |
| stopStreaming | —    | 点击「停止生成」按钮时触发 |

### Expose

| 方法               | 类型                          | 说明                                                                                                                                 |
| ------------------ | ----------------------------- | ------------------------------------------------------------------------------------------------------------------------------------ |
| getScrollElement     | `() => HTMLElement \| null`   | 消息列表的滚动容器。`ChatContainer` 把它交给消息定位器，作为可视区判断的 root                                                       |
| locate               | `(uid: string) => void`       | 在滚动容器内按 `data-message-group-id` 找到目标（吸附中的提问组取所在轮次 wrapper 的位置），只滚动消息列表（不用 `scrollIntoView`，避免带动 window），并暂停自动贴底。找不到目标时不滚动 |
| visibleMessageGroups | `MessageGroup[]`              | 与定位器使用相同的分组过滤规则。排除仅含显式目标或无效 `GOAL` 内容的组，分享时还会排除 Loading 组。混合组保留原始消息 |

### Slots

| 插槽名           | 参数                                                                                                        | 说明                                                                                     |
| ---------------- | ----------------------------------------------------------------------------------------------------------- | ---------------------------------------------------------------------------------------- |
| answeredQuestion | `{ item, index, status }`                                                                                   | 自定义 UserQuestion 已回答回显，透传给 MessageRender → InterruptMessageRender            |
| codeHeader       | `{ language: string; token: Token[] }`                                                                      | 代码块头部，透传给默认 MessageRender                                                      |
| default          | `MessageSlotProps`：`{ message, features, messageTools, messageToolsStatus, tippyOptions, onAction, onForkSourceClick, onInputConfirm, onShortcutConfirm, onInterruptResume }` | 自定义单条消息渲染；字段与 MessageRender props 对齐，可 `<MessageRender v-bind="slotProps" />`，回调已绑定当前消息。终态折叠时只传入当前可见消息；消息分组外层容器与 `#group` 未覆盖时的过程状态栏、工具栏仍由容器管理 |
| group            | `{ group: MessageGroup }`                                                                                   | 自定义单个消息组内容，替换默认 Checkbox、过程状态栏、消息列表与 `MessageTools`；外层组容器仍由组件管理 |

## 类型定义

```typescript
import { MessageRole, MessageStatus, MessageToolsStatus, type Message, type MessageGroup, type IToolBtn } from '@blueking/chat-x';

// 消息组（必须传入 useMessageGroup 的结果）
interface MessageGroup {
  checked: boolean;
  isHover: boolean;
  messages: Message[];
  pause?: boolean;
  startTime?: number;
  type: MessageRole;
  uid: string;
}

// onAgentAction 回调类型
// messages 为当前消息组全部消息（可含 reasoning / activity 等）
// 返回 string[] 时用作 like/unlike 的反馈原因列表
type AgentActionCallback = (tool: IToolBtn, messages: Message[]) => Promise<string[] | void>;

// onAgentFeedback 回调类型
type AgentFeedbackCallback = (tool: IToolBtn, messages: Message[], reasonList: string[], otherReason: string) => void;

// onUserAction 回调类型
type UserActionCallback = (tool: IToolBtn, message: Message) => Promise<string[] | void>;

// 工具栏状态
enum MessageToolsStatus {
  Disabled = 'disabled',
  Hidden = 'hidden',
}

// 消息角色 / 消息状态完整枚举见常量文档，勿在此维护副本
// MessageRole、MessageStatus → ../../types/constants
```

> `MessageRole` / `MessageStatus` 完整取值见 [常量枚举](../../types/constants)。

## 关联组件

- [ChatContainer](/components/setup/chat-container#消息定位器) — 消息定位器的挂载方；本组件提供 `getScrollElement` 与 `locate`
- [MessageRender](/components/message/message-render) — 按组渲染每条消息时委托使用
- [MessageTime](/components/feedback/message-time) — AI 消息组工具栏右侧的时间
- [InterruptMessage 中断消息](/components/agent/interrupt-message) — `role: 'interrupt'` 的渲染与 `onInterruptResume` 透传
- [ChatInput](/components/input/chat-input) — 常与输入区组合构成完整对话界面
- [LoadingMessage](/components/message/loading-message) — 等待助手回复时显示的加载组
