---
name: ChatContainer 聊天容器
slug: chat-container
kind: component
domain: setup
description: 完整对话容器，组合消息列表、输入区、模型选择、快捷指令、文件产物预览、分享选择和自定义 Tab。
aiSummary: >
  完整对话容器，组合消息列表、输入区、模型选择、快捷指令、文件产物预览、分享选择和自定义 Tab。
  从 messages 中的 GOAL 活动读取当前目标。onGoalAction 提供操作入口，pendingSteers 用于展示待采纳输入。
  通过 features 控制引导、停止、消息工具、输入、折叠和定位器。透传 models / selectedModel；支持 welcomeTitle 与 #welcome。
  侧栏展开/折叠由外部 v-model:asideCollapsed 严格受控（传入后以外部值为准，内部展开动作仅发 update 事件），不再依赖执行数据或文件产物有无；无数据时侧栏照常展开并展示空态。
  侧栏固定从右侧展开（无 placement prop），且不再内置折叠按钮。
  「文件产物」Tab 常驻挂载。
  features.messageMinimap（默认 true）把内部消息定位器挂在主栏左侧；提问超过 4 条且未替换默认消息槽时展示，hover 预览问答，点击只滚动消息列表。
  源码位置：src/components/chat-container/chat-container.vue。
relatedComponents:
  - slug: message-container
    relation: 默认消息列表；expose getScrollElement 与 locate，供定位器判断可视区并滚动
  - slug: use-message-minimap
    relation: 消息定位器的轮次划分与可视区计算
  - slug: chat-input
    relation: 对话输入与快捷指令入口
  - slug: steer-pending-list
    relation: 普通对话在输入框上方展示待采纳输入
  - slug: goal-mode
    relation: 渲染 GOAL 活动并通过 onGoalAction 传递用户操作
  - slug: model-selector
    relation: 透传 models / selectedModel，在输入区展示模型选择器
  - slug: shortcut-render
    relation: 快捷指令表单浮层
  - slug: file-artifact-panel
    relation: 侧栏默认文件产物面板
  - slug: selection-footer
    relation: 多选分享底部操作栏
sinceVersion: 1.0.0
---

<script lang="ts" setup>
  import { ref } from 'vue'
  import ChatContainerComp from '../../../src/components/chat-container/chat-container.vue'
  import { APPROVAL_STATUS, InterruptReason, MessageRole, MessageStatus } from '../../../src/ag-ui/types/constants'

  const inputBasic = ref('');
  const inputModel = ref('');
  const selectedModelId = ref('GPT-4');
  const models = [
    { id: 1, llm_name: 'GPT-4', property: { support_thinking: true } },
    { id: 2, llm_name: 'Claude 3', property: { support_thinking_quick: true } },
    { id: 3, llm_name: 'DeepSeek', property: { support_vision: true } },
  ];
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
      content: '当然，以用户管理为例：\n\n```typescript\nimport { ref, onMounted } from \'vue\';\n\nconst users = ref([]);\n\nonMounted(async () => {\n  users.value = await fetchUsers();\n});\n```\n\n使用 `ref` 创建响应式状态，`onMounted` 中发起请求，模板自动更新。',
      status: 'complete',
    },
  ]);

  const inputEmpty = ref('');

  const inputToolCall = ref('');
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

  const chatLoading = ref(true);
  const inputLoading = ref('');

  const inputStreaming = ref('');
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

  const inputShare = ref('');
  const inputSizeNormal = ref('');
  const inputSizeSmall = ref('');
  const inputApproval = ref('');
  const messagesApproval = ref([
    {
      id: 'approval-user',
      messageId: 'approval-user',
      role: MessageRole.User,
      content: '请提交算法方案评审',
      status: MessageStatus.Complete,
    },
    {
      id: 'approval-interrupt',
      messageId: 'approval-interrupt',
      role: MessageRole.Interrupt,
      status: MessageStatus.Pending,
      content: {
        message: '算法方案评审单需要您关注',
        outcome: {
          type: 'interrupt',
          interrupts: [
            {
              id: 'interrupt_approval_demo',
              reason: InterruptReason.AIDevToolApproval,
              toolCallId: 'tool_call_approval_demo',
              metadata: {
                ticket: {
                  approvers: ['张三', '李四'],
                  sn: 'REV-2026-05-26-001',
                  status: APPROVAL_STATUS.PENDING,
                  submit_time: '2026-05-26 16:00:00',
                  title: '算法方案评审单',
                  url: 'https://example.com/review-tickets/REV-2026-05-26-001',
                },
              },
            },
          ],
        },
      },
    },
  ]);

  const inputMinimap = ref('');
  const minimapTopics = ['服务发布流程', '灰度策略', '回滚方案', '监控告警', '容量评估', '变更复盘'];
  const messagesMinimap = ref(
    minimapTopics.flatMap((topic, index) => [
      {
        id: `minimap-user-${index}`,
        messageId: `minimap-user-${index}`,
        role: 'user',
        content: `请介绍一下${topic}`,
        status: 'complete',
      },
      {
        id: `minimap-assistant-${index}`,
        messageId: `minimap-assistant-${index}`,
        role: 'assistant',
        content: `**${topic}**主要包含以下要点：\n\n1. 明确目标与范围\n2. 制定执行步骤并评审\n3. 执行后检查结果并沉淀经验\n\n如需细化，可以继续追问具体环节。`,
        status: 'complete',
      },
    ]),
  );

  const handleSendMessage = async (content, docSchema) => {
    console.log('发送消息:', content);
  };
  const handleStopSending = async () => {
    console.log('停止发送');
  };
  const handleAgentAction = async (tool, messages) => {
    if (tool.id === 'like' || tool.id === 'unlike') {
      return ['回答准确', '信息全面', '表达清晰'];
    }
  };
  const handleAgentFeedback = (tool, messages, reasonList, otherReason) => {
    console.log('反馈:', tool.id, reasonList, otherReason);
  };
  const handleUserAction = async (tool, message) => {
    console.log('用户操作:', tool.id);
  };
  const handleStopStreaming = () => {
    console.log('停止流式输出');
  };
  const handleConfirmShare = (selectedMessages) => {
    console.log('分享消息:', selectedMessages);
  };
  const handleInterruptResume = async (payload, interrupt) => {
    console.log('处理中断:', payload, interrupt.id);
  };
  const handleModelChange = (model) => {
    console.log('切换模型:', model);
  };
</script>

# ChatContainer 聊天容器

> **能力域**：对话搭建 ｜ **源码**：`src/components/chat-container/chat-container.vue`

顶层聊天容器，整合 `MessageContainer`（消息列表）、`ChatInput`（输入框）、侧栏自定义 Tab（默认「文件产物」）、`ShortcutRender`（快捷指令表单）和 `SelectionFooter`（多选操作栏），提供完整 AI 对话界面布局。

## 功能开关 {#features}

通过 `features` 配置当前实例的常驻功能，支持运行时更新。省略整个对象、传入空对象或只写部分键，其他项都使用组件默认值。

```vue
<script setup lang="ts">
  import { ref } from 'vue';
  import { ChatContainer, type ChatFeatures, type Message, type TagSchema } from '@blueking/chat-x';

  // 消息列表和发送请求由接入方提供。
  defineProps<{
    messages: Message[];
    send: InstanceType<typeof ChatContainer>['$props']['onSendMessage'];
  }>();
  const input = ref<string | TagSchema>('');
  const features = ref<ChatFeatures>({
    sessionSteer: true,
    sessionFork: false,
    messageDelete: { user: false, assistant: true },
    messageFeedback: { unlike: false },
    messageMinimap: false,
  });
</script>

<template>
  <ChatContainer v-model="input" :features="features" :messages="messages" :on-send-message="send" />
</template>
```

| `ChatFeatures` 字段 | 容器默认值 | 控制范围 |
| --- | --- | --- |
| `sessionSteer` | `false` | 生成中追加指令。宿主负责提交引导请求。 |
| `stopGeneration` | `true` | 输入框和消息区的停止按钮，包括运行中目标的暂停入口。关闭不代表允许发送。 |
| `sessionFork` | `true` | 创建分支。测试模式关闭创建入口，已有分支的来源链接保留。 |
| `messageCopy` | `true` | 消息复制，可按 `user` 和 `assistant` 分开配置。 |
| `messageEdit` | `true` | 编辑用户消息。编辑中撤销时保留草稿和取消按钮，禁止提交。 |
| `messageDelete` | `true` | 删除入口，可按 `user` 和 `assistant` 分开配置。两侧入口都可能删除整轮消息。 |
| `messageRebuild` | `true` | 重新生成回复。 |
| `messageShare` | `true` | 内置消息分享。测试模式隐藏该按钮，收藏等自定义多选仍可使用。 |
| `messageFeedback` | `true` | 赞和踩，可按 `like` 和 `unlike` 分开配置。 |
| `fileUpload` | `false` | 新增附件，覆盖文件选择、拖放、粘贴和历史编辑。已有附件仍可查看。 |
| `modelSelector` | `true` | 模型选择器和对应插槽。内置选择器需要 `models`。 |
| `shortcuts` | `true` | 快捷指令栏、表单和指令提交。临时关闭保留表单草稿，取消时清空。`shortcuts` 属性继续提供指令列表。 |
| `promptMenu` | `true` | 输入菜单中 `type: 'prompt'` 的候选项，保留其他资源和历史标签。 |
| `messageCollapse` | `true` | 顶层过程折叠和状态栏。 |
| `messageMinimap` | `true` | 内置消息区左侧的消息定位器。 |

`messageDelete: false` 同时关闭两侧。`messageDelete: { user: false }` 保留 AI 侧入口。分项省略时按 `true` 处理，复制和反馈遵循相同规则。`#default`、`#message` 插槽可读取已解析的 `features` 和已绑定的操作回调。自绘工具栏可用 [`resolveChatFeatures`](/utils/#resolve-chat-features) 补齐默认值和调试模式限制，再用 [`isMessageToolEnabled`](/utils/#is-message-tool-enabled) 按消息侧过滤内置按钮。

独立使用 `ChatInput` 时传 `ChatInputFeatures`，上传默认开启。独立使用 `MessageContainer` 时传 `MessageContainerFeatures`。`messageStatus`、`messageToolsStatus` 和 `renderMode` 仍处理临时状态。功能开关不授予服务端权限。

### 平台能力与组件开关

`chat-x` 只读取接入方传入的 `features`。接入方根据平台返回的能力、当前场景和业务限制计算最终值，平台权限变化时更新对应字段。

| 平台键 | 对应的 `features` 字段 | 组件行为 |
| --- | --- | --- |
| `session_steer` | `sessionSteer` | 控制生成中提交和重试。停止按钮由 `stopGeneration` 单独控制。 |
| `msg_edit` | `messageEdit` | 控制用户消息编辑入口和提交。 |
| `msg_delete` | `messageDelete` | 不允许删除时传 `false` 关闭两侧入口。 |
| `msg_rebuild` | `messageRebuild` | 控制重新生成回复的入口。 |
| `session_fork` | `sessionFork` | 测试模式会关闭创建入口。预览时请传 `false`。 |

审批配置、审批人身份、个人记忆、关联子智能体和角色提示词集合由接入方处理。`promptMenu` 仅控制输入模板。已有提问和审批按中断消息展示，保留回答及恢复执行的路径。

### 旧版迁移 {#features-migration}

**破坏性变更。** 旧属性已移除。只升级包而未迁移调用方时，原来隐藏的删除或分享按钮可能重新出现。升级 `chat-x` 时请同步迁移接入代码。

| 旧入口 | 改为 |
| --- | --- |
| `sendWhileStreaming` | `features.sessionSteer` |
| 组件布尔属性 `supportUpload` | `features.fileUpload`。保留接口和快捷指令中的同名数据对象。 |
| `enableMessageCollapse`、`enableMessageMinimap` | `features.messageCollapse`、`features.messageMinimap` |
| `edit`、`rebuild`、`fork`、`share` 工具上的 `hidden` | 取反后分别设置 `messageEdit`、`messageRebuild`、`sessionFork`、`messageShare` |
| `copy`、`delete`、`like`、`unlike` 工具上的 `hidden` | 取反后设置 `messageCopy`、`messageDelete`、`messageFeedback` 的对应子项 |
| 自定义工具上的 `hidden` | 按条件加入工具数组。`messageTools`、`userMessageTools`、`updateTools` 仍可设置文案、图标和加载状态。 |
| `useGlobalConfig({ supportUpload })` | `useGlobalConfig({ features })`，其中 `features` 是计算属性。 |

在接入项目根目录执行只读检查，参数为待扫描的目录或文件。脚本使用文本匹配，会提示旧属性、工具项及需核对的动态绑定。动态计算的键和二次封装还需检查调用来源。

```sh
node node_modules/@blueking/chat-x/scripts/check-features-migration.mjs src
```

## 核心能力

- **分栏布局**：基于 `ResizeLayout`，侧栏固定从右侧展开且无内置折叠按钮；未传 `asideCollapsed` 时内部管理展开态，传入后严格受控，通过 `v-model:asideCollapsed` 回写。无文件时也可展开，由面板展示空态
- **顶部分割线**：容器自身不再绘制 `border-top`。侧栏展开时的顶栏分割线由业务 Header（如 AI 小鲸 `ai-header`）在 `asideCollapsed === false` 时绘制，以保证贯穿全宽
- **消息分组**：内置 `useMessageGroup`，自动分组、Tool 合并、Loading 注入
- **输入区状态推导**优先保留 `MessageStatus.StopLoading`。其余情况下，分组中有普通占位 `LOADING_MESSAGE_ID`（`'__loading__'`）时使用 `MessageStatus.Fetching`，否则沿用外部 `messageStatus`。用户气泡的 `loading` 和[单轮初始化进度](/components/message/activity-message#单轮初始化进度)都不会触发该占位。
- **待审批发送阻塞**：存在 `AIDevToolApproval` 且为 `pending` / `draft` 时，输入区上方提示，并通过 `ChatInput.sendDisabledTip` 禁止发送
- **待采纳输入**由 `pendingSteers` 提供。有当前目标时，默认消息区在末尾展示气泡。普通对话在输入框上方展示 [SteerPendingList](/components/input/steer-pending-list)。开启 `features.sessionSteer` 后，可在生成中发送补充。待审批、待答问询、`Disabled`、`StopLoading` 或生成中未开启 `features.sessionSteer` 时，重试按钮禁用。详见[待采纳的用户消息](/components/setup/goal-mode#待采纳的用户消息)。
- **附件草稿同步**：内部 `ChatInput` 的 `@upload-files-change` 原样转发为 `uploadFilesChange`，业务可跟踪待发送附件列表（加入、删除都会发出快照）
- **用户问题中断**：待回答 `UserQuestion` 时挂载 `UserQuestionCard`；结构化作答走 `onInterruptResume`，输入框直接发送走 `onSendMessage`（第三参数带 skip `payload` 与 `interrupt`），且不自动清空输入框
- **文件产物 / 侧栏全屏 / 自定义 Tab**：默认侧栏聚合文件列表与预览；节点详情可通过动态 Tab 打开并定位到对话，Tab 栏支持全屏
- **模型选择**：透传 `models`、`v-model:selectedModel` 与 `@modelChange` 至 `ChatInput`，传入 `models` 后在发送按钮左侧展示 [ModelSelector](/components/input/model-selector)
- **输入框菜单**：`menuSources` 透传至 `ChatInput`，并自动把消息里的会话产物补进 `artifact` 分组；同时经 `useGlobalConfig` 下发给消息编辑态的内嵌输入框
- **资源引用注入**：通过 `useInputMentionProvider` 开放 `insertMention`，让消息区文件卡片与侧栏产物面板可把文件「@ 进输入框」
- **分享模式 / 渲染模式**：内置多选分享；`renderMode` 经 Provider 下传。`Share` 态开放侧栏只读查看，隐藏底部输入与「重试 / 跳过」等交互
- **字号主题**：`size` 为 `small`（默认 12px）/ `normal`（14px）；根节点 `data-ai-size`，浮层同步 `document.body.dataset.aiSize`
- **消息时间时区**：`timezone` 经 `useGlobalConfig` 下传给 `MessageTime`，统一整个会话的时间展示时区；未配置时按浏览器时区
- **空状态欢迎页**：无消息时展示 Banner、`welcomeTitle`（默认「你好，我是小鲸」）与 `openingRemark`

`features.messageCollapse` 默认为 `true`，控制所有轮次消息组的顶层折叠及过程状态栏。设为 `false` 后展开组内可见消息，仍过滤显式目标，并隐藏整个过程状态栏，包括折叠箭头、状态文案（如「已完成」「处理中」）和耗时；工具栏及消息内部的折叠行为保持不变。动态重新开启时恢复折叠、状态栏和耗时。分享模式同样遵循此配置。

```vue
<ChatContainer :messages="messages" :features="{ messageCollapse: false }" />
```

`features.messageMinimap` 默认为 `true`，由容器自己挂载[消息定位器](#消息定位器)，不再透传给 `MessageContainer`。设为 `false` 关闭。

```vue
<ChatContainer :messages="messages" :features="{ messageMinimap: false }" />
```

## 组件结构

```
ai-chat-container（:data-ai-size="size"）
├── Loading（chatLoading 时）
└── ResizeLayout
    ├── aside（侧边栏，固定右侧）
    │   └── .ai-full-screen-wrapper（全屏目标容器，ref=fullScreenRef）
    │   │   ├── Tab 标签页
    │   │   │   ├── 文件产物（默认 Tab）
    │   │   │   ├── 自定义 Tab × N（可关闭；标签可由 getSideTabRenderComponent 自定义）
    │   │   │   └── #setting → 全屏/退出全屏 ToolBtn
    │   │   ├── FileArtifactPanel（文件产物 Tab 内容）
    │   │   └── 自定义 Tab 组件（getSideRenderComponent 优先，否则 data.component；可注入 #locateButton）
    └── main（主内容区）
        ├── MessageMinimap（features.messageMinimap 且内置 MessageContainer 已挂载；贴左缘，不占位）
        ├── #default（有消息时；未自定义时为 MessageContainer，#group / #message 可再自定义组内内容）
        ├── 欢迎页（无消息时 .ai-welcome-content）
        │   └── #welcome（默认：Banner + welcomeTitle + openingRemark；自定义则整块替换）
        ├── SelectionFooter（分享模式）
        ├── ShortcutRender（有快捷指令时）
        └── ChatInput（透传 models / selectedModel / menuSources；interrupt 槽展示 UserQuestionCard / InputInfoAlert）
```

## 消息定位器

`features.messageMinimap` 仅作用于 `ChatContainer`，默认 `true`。内部组件 `MessageMinimap` 不从包入口导出，挂在主栏上，不占布局。单独使用 `MessageContainer` 时不会出现定位器。

- **出现条件**：开关打开、已有消息，且默认消息槽里的 `MessageContainer` 已经挂上（能拿到它的滚动容器）。提问超过 4 条才画出刻度。用 `#default` 换掉默认消息列表后没有内置滚动容器，定位器不会出现。
- **位置**：绝对定位贴主栏左缘，垂直范围跟消息可视区对齐，不把输入框算进去。
- **当前位置**：未 hover 时，落在可视区的问答对应刻度高亮。
- **hover 预览**：鼠标移入时刻度按鱼眼效果展开，并在右侧浮层展示提问（单行）与回答摘要（最多两行）。回答只取 assistant 的文本，代码块、图片及工具调用不参与。最长刻度压到消息正文时，hover 会遮住被压住的左侧消息；只碰到左侧空白或消息容器的左内边距时不盖。hover 期间不显示可视区高亮。
- **点击定位**：点击刻度后调用 `MessageContainer` 的 `locate`，只滚动消息列表到对应提问，并暂停流式输出时的自动贴底。
- **滚轮**：滚轮留在定位器内，消息列表不跟随滚动。刻度超出定位器高度（最高为消息可视区的 2/3）时，只滚动定位器自己的列表，两端渐隐。
- **分享模式**：定位器与消息列表共用同一过滤规则。分享态会去掉 Loading 组，加载占位不会算进轮次。

```vue
<template>
  <ChatContainer :messages="messages" :features="{ messageMinimap: true }" />
</template>
<script setup lang="ts">
  import { ref } from 'vue';
  import { ChatContainer, type Message } from '@blueking/chat-x';

  const topics = ['服务发布流程', '灰度策略', '回滚方案', '监控告警', '容量评估', '变更复盘'];
  const messages = ref<Message[]>(
    topics.flatMap((topic, index) => [
      { id: `user-${index}`, messageId: `user-${index}`, role: 'user', content: `请介绍一下${topic}`, status: 'complete' },
      { id: `assistant-${index}`, messageId: `assistant-${index}`, role: 'assistant', content: `**${topic}**主要包含以下要点……`, status: 'complete' },
    ]) as Message[],
  );
</script>
```

<div class="demo">
  <div style="height: 480px; border: 1px solid #eaebf0; border-radius: 8px; overflow: hidden;">
    <ChatContainerComp
      v-model="inputMinimap"
      :messages="messagesMinimap"
      message-status="complete"
    />
  </div>
</div>

## 基础用法

```vue
<template>
  <ChatContainer
    v-model="inputValue"
    :messages="messages"
    :message-status="messageStatus"
    :on-send-message="handleSendMessage"
    :on-stop-sending="handleStopSending"
    :on-agent-action="handleAgentAction"
    :on-agent-feedback="handleAgentFeedback"
    :on-user-action="handleUserAction"
    @stop-streaming="handleStopStreaming"
  />
</template>

<script setup lang="ts">
  import { ref } from 'vue';
  import { ChatContainer, MessageStatus, type Message, type IToolBtn, type TagSchema } from '@blueking/chat-x';

  const inputValue = ref('');
  const messageStatus = ref(MessageStatus.Complete);
  const messages = ref<Message[]>([]);

  const handleSendMessage = async (content: string, docSchema: TagSchema) => {
    messageStatus.value = MessageStatus.Streaming;
    // ... 发送 AI 请求
    messageStatus.value = MessageStatus.Complete;
  };
  const handleStopSending = async () => {
    messageStatus.value = MessageStatus.Stop;
  };
  const handleAgentAction = async (tool: IToolBtn, messages: Message[]) => {
    if (tool.id === 'like' || tool.id === 'unlike') {
      return ['回答准确', '信息全面', '表达清晰'];
    }
  };
  const handleAgentFeedback = (tool: IToolBtn, messages: Message[], reasonList: string[], otherReason: string) => {
    console.log('反馈:', tool.id, reasonList, otherReason);
  };
  const handleUserAction = async (tool: IToolBtn, message: Message) => {
    console.log('用户操作:', tool.id);
  };
  const handleStopStreaming = () => {
    messageStatus.value = MessageStatus.Stop;
  };
</script>
```

**渲染效果**

<div class="demo">
  <div style="height: 480px; border: 1px solid #eaebf0; border-radius: 8px; overflow: hidden;">
    <ChatContainerComp
      v-model="inputBasic"
      :messages="messagesBasic"
      message-status="complete"
      :on-send-message="handleSendMessage"
      :on-stop-sending="handleStopSending"
      :on-agent-action="handleAgentAction"
      :on-agent-feedback="handleAgentFeedback"
      :on-user-action="handleUserAction"
      @stop-streaming="handleStopStreaming"
    />
  </div>
</div>

## 字号主题

通过 `size` 切换两档字号主题。未传时默认为 `small`（12px 基准字号）；设为 `normal` 时使用 14px 基准字号，并联动行高、间距与图标尺寸。

```vue
<template>
  <ChatContainer
    v-model="inputValue"
    :messages="messages"
    message-status="complete"
    size="normal"
    :on-send-message="handleSendMessage"
  />
</template>
```

**渲染效果**（左右对比 `size="small"` 与 `size="normal"`）

<div class="demo" style="display: flex; gap: 16px;">
  <div style="flex: 1;">
    <p style="margin: 0 0 4px; font-size: 12px; color: #979ba5;">size = "small"（默认）</p>
    <div style="height: 400px; border: 1px solid #eaebf0; border-radius: 8px; overflow: hidden;">
      <ChatContainerComp
        v-model="inputSizeSmall"
        :messages="messagesBasic"
        message-status="complete"
        size="small"
        :on-send-message="handleSendMessage"
        :on-stop-sending="handleStopSending"
        :on-agent-action="handleAgentAction"
        :on-agent-feedback="handleAgentFeedback"
        :on-user-action="handleUserAction"
        @stop-streaming="handleStopStreaming"
      />
    </div>
  </div>
  <div style="flex: 1;">
    <p style="margin: 0 0 4px; font-size: 12px; color: #979ba5;">size = "normal"</p>
    <div style="height: 400px; border: 1px solid #eaebf0; border-radius: 8px; overflow: hidden;">
      <ChatContainerComp
        v-model="inputSizeNormal"
        :messages="messagesBasic"
        message-status="complete"
        size="normal"
        :on-send-message="handleSendMessage"
        :on-stop-sending="handleStopSending"
        :on-agent-action="handleAgentAction"
        :on-agent-feedback="handleAgentFeedback"
        :on-user-action="handleUserAction"
        @stop-streaming="handleStopStreaming"
      />
    </div>
  </div>
</div>

> CSS 变量与档位取值详见 [主题配置 — 字号主题](../../theme/theme#字号主题)。

## 侧边栏

侧边栏默认包含「文件产物」Tab（`order: -1`、不可关闭、`loadOnSelect: false`）。Tab 标签内 `.ai-side-tab-icon` 固定 16×16px，避免被 flex 压缩。节点详情、有效证据等由对话流按需 `addCustomTab`，Tab 自带 `icon` 与 `data.component`。

侧栏内容由当前选中 Tab 的 `data.component`（或业务 `getSideRenderComponent`）渲染，容器不再按 Tab name 特判。文件产物 Tab 自持数据，面板通过 `ARTIFACT_PREVIEW_TOKEN` 注入产物列表。

**展示条件**：侧栏是否渲染只取决于折叠态与是否存在可见 Tab —— `asideCollapsed === false` 且 `displayTabs` 非空即展开，与是否有文件产物无关。无文件产物时 `FileArtifactPanel` 展示整块空态。`renderMode === Share` 分享态同样按折叠态展示侧栏（开放只读查看节点详情/证据/文件产物），仅底部输入区保持隐藏。

**展开 / 折叠由外部判断（严格受控）**：只要传入了 `asideCollapsed`，折叠态就**一律以外部值为准**。容器内部的展开动作（点击文件卡片预览、`addCustomTab` 打开节点详情等）只发出 `update:asideCollapsed` 请求，外部不改值就不会展开 —— 所以务必用 `v-model:asideCollapsed` 绑定，只写 `:aside-collapsed` 会让这些内部入口失效。完全不传该 prop 时退化为组件内部状态（默认折叠），内部入口照常生效。容器不会因为数据变空而自动收起或重置自定义 Tab。

```vue
<template>
  <!-- 业务方自行提供展开/收起入口；可复用包内 CollapsedAsideIcon -->
  <button @click="asideCollapsed = !asideCollapsed">
    {{ asideCollapsed ? '展开侧栏' : '收起侧栏' }}
  </button>
  <ChatContainer
    v-model="inputValue"
    v-model:aside-collapsed="asideCollapsed"
    :messages="messages"
    :message-status="messageStatus"
    :on-send-message="handleSendMessage"
    :on-agent-action="handleAgentAction"
    @stop-streaming="handleStopStreaming"
    @collapse-change="handleCollapseChange"
  />
</template>

<script setup lang="ts">
  import { shallowRef } from 'vue';
  // import { CollapsedAsideIcon } from '@blueking/chat-x';

  const asideCollapsed = shallowRef(true);

  const handleCollapseChange = (isCollapse: boolean, resizeAsideWidth: number) => {
    console.log('侧边栏折叠:', isCollapse, '宽度:', resizeAsideWidth);
  };
</script>
```

**渲染效果**（工具调用在消息中展示；侧栏默认收起，可由业务控制展开）

<div class="demo">
  <div style="height: 480px; border: 1px solid #eaebf0; border-radius: 8px; overflow: hidden;">
    <ChatContainerComp
      v-model="inputToolCall"
      :messages="messagesToolCall"
      message-status="complete"
      :on-send-message="handleSendMessage"
      :on-stop-sending="handleStopSending"
      :on-agent-action="handleAgentAction"
      :on-agent-feedback="handleAgentFeedback"
      :on-user-action="handleUserAction"
      @stop-streaming="handleStopStreaming"
    />
  </div>
</div>

侧边栏固定从**右侧**展开（内部 `ResizeLayout` 的 `placement` 恒为 `right`），不再支持左侧布局，也不再内置折叠按钮 —— 展开 / 收起入口由业务方自行提供，通过 `v-model:asideCollapsed` 驱动。

**展开 / 收起动画**：侧栏宽度做 `0.3s cubic-bezier(0.4, 0, 0.2, 1)` 过渡，内容同步淡入淡出；动画期间内容锁定展开态宽度（CSS 变量 `--resize-aside-width`）由外层裁切，避免被压缩重排。拖拽调宽时过渡自动关闭，保证跟手。

## 侧栏全屏

当侧栏 Tab 区域可见时，Tab 栏右侧（`#setting` 插槽）内置全屏切换按钮：

- 点击 **全屏** 图标：调用 `useFullScreen(fullScreenRef).enter()`，将 `.ai-full-screen-wrapper` 进入浏览器原生全屏
- 点击 **退出全屏** 图标：调用 `exit()` 退出；用户按 ESC 退出时 `isFullScreen` 也会自动同步
- 全屏状态下，侧栏内 `v-overflow-tips` 的 `appendTo` 会指向全屏容器，避免 tooltip 挂载到 `document.body` 后被全屏层遮挡
- 全屏状态下，toast 容器同样被覆盖为全屏容器，后代经 [`useToast`](/composables/use-toast) 弹出的提示（如「复制成功」）挂进全屏层；退出全屏后恢复为上层 `useToastContainerProvider` 注入的容器，无注入时回到 `document.body`

该能力由内部 `useFullScreen` composable 提供，详见 [useFullScreen](../../composables/use-full-screen.md)。

## 自定义 Tab

通过 `ref` 获取组件实例后，使用 `addCustomTab` / `removeCustomTab` 动态管理侧边栏 Tab。自定义 Tab 的生命周期由调用方掌控，容器不会因执行数据变空而自动清理（仅组件卸载时 `resetCustomTab`）。

### Tab 排序与显隐

`CustomTab` 支持 `order` / `visible` / `closable` 三个可选字段，用于控制 Tab 栏的排序与显隐：

| 字段 | 默认值 | 说明 |
| ---- | ------ | ---- |
| `order` | `100` | 排序权重，升序，越小越靠前。「文件产物」为 `-1`；FlowAgent「有效证据」为 `10`，节点详情走默认 `100` |
| `visible` | `true` | 是否在 Tab 栏展示。`false` 时从栏内隐藏，但仍可被 `addCustomTab` / `selectCustomTab` 程序化选中；若被隐藏的 Tab 当前正被选中，则自动切到首个可见 Tab、内容不再渲染 |
| `closable` | `true` | 是否展示默认关闭按钮；「文件产物」配置为 `false` |

- 排序为稳定排序，`order` 相同的 Tab 保持插入先后顺序。
- 侧栏不再内建「执行情况」Tab；常驻默认 Tab 为「文件产物」。
- 同名（同 `name`）`addCustomTab` 会**合并更新**已有 Tab，可用于运行时调整 `order` / `visible` / `label`。

### 侧栏渲染扩展

应用层可通过以下 Props 覆盖默认 Tab 标签与侧栏内容区的渲染逻辑（例如 FlowAgent 节点详情使用业务自定义组件）：

| Prop | 说明 |
| ---- | ---- |
| `getSideTabRenderComponent` | `(h, tab, { removeCustomTab }) => VNode \| undefined`。返回自定义 Tab 标签 VNode；未返回时使用默认图标 + `tab.label` + 关闭按钮 |
| `getSideRenderComponent` | `(h, props) => VNode \| undefined`。返回侧栏内容区组件 VNode；未返回时使用 `selectedTab.data.component` |

侧栏内容区实现上会以 **`selectedTab.name` 作为外层 `key`**，切换 Tab 时重建子树，避免插槽与局部状态残留；当前 Tab 的 `:is` 由内部 **`computed`** 根据 `getSideRenderComponent(h, selectedTab.data.props)` 与 `data.component` 解析，保证 Tab 切换或 `onCustomTabChange` 异步更新 props 后内容类型与数据一致。

```vue
<template>
  <ChatContainer
    :get-side-tab-render-component="renderSideTab"
    :get-side-render-component="renderSidePanel"
    ...
  />
</template>

<script setup lang="ts">
  import { h } from 'vue';
  import type { CustomTab } from '@blueking/chat-x';

  const renderSideTab = (createElement, tab, { removeCustomTab }) => {
    if (tab.name.startsWith('custom-')) {
      return createElement('span', {}, tab.label);
    }
    return undefined; // 走默认 Tab 标签
  };

  const renderSidePanel = (createElement, props) => {
    if (props?.has_confidence) {
      return createElement(MyConfidencePanel, props);
    }
    return undefined; // 走 tab.data.component
  };
</script>
```

### 内置「文件产物」Tab

容器默认内置一个常驻固定 Tab —— **「文件产物」**（`name: 'file-artifact'`），用于聚合预览当前会话具有 `outputId` 的助手产物、用户消息附件及输入框中上传成功的待发送附件（按 `outputId` 去重）：

- **常驻挂载 / 默认选中**：容器通过 `useCustomTabProvider({ defaultTab: FILE_ARTIFACT_TAB })` 初始化该 Tab（不展开侧栏）；`order: -1` 排在 Tab 栏首位。不随产物有无增删，无产物时由面板展示整块空态
- **默认图标**：`ArtifactTabIcon`，16×16 线性折角文档，`fill` 走 `currentColor` 以继承 Tab 选中/默认色
- **主动打开**：点击 AI 回复中的文件卡片（[ArtifactFileCard](/components/message/assistant-message)）时，容器通过 `useArtifactPreviewProvider` 以 `outputId` 命中该文件，再 `addCustomTab` 展开侧栏并选中「文件产物」
- **排序 / 关闭**：`order: -1` 排在缺省权重 `100` 的自定义 Tab 之前，`closable: false` 隐藏默认关闭按钮
- **命中态维护**：产物列表为空时清空命中；命中项已不在列表时回落到第一个 `outputId`
- **内容**：`loadOnSelect: false`，由 `data.component` 中的 [FileArtifactPanel](/components/message/file-artifact-panel) 消费 Provider，无需 `onCustomTabChange`。预览委托内部 `ArtifactPreviewHost`：代码 / Markdown / HTML / 文本拉取 `download_url` 正文，图片使用 `preview_url` 展示，其余二进制文件用 `preview_url` iframe（一般为后台转好的 PDF）
- **状态管理**：命中、切换与 URL 解析由 [useArtifactPreview](/composables/use-artifact-preview) 提供（每次重新取链，不缓存结果；同文件进行中的请求去重）；正文加载与分类型渲染由 Host 内部完成
- **未传 `onArtifactClick`**：下载按钮隐藏，预览区展示无数据

详见 [FileArtifactPanel 文件产物预览](/components/message/file-artifact-panel) 与 [useArtifactPreview 文件产物预览](/composables/use-artifact-preview)。

#### 接入示例

```vue
<template>
  <ChatContainer
    v-model="input"
    :messages="messages"
    :on-artifact-click="onArtifactClick"
    :on-send-message="handleSend"
  />
</template>

<script setup lang="ts">
  import { ref, shallowRef } from 'vue'
  import {
    ChatContainer,
    MessageRole,
    MessageStatus,
    type AIFileInfo,
    type Message,
  } from '@blueking/chat-x'

  const input = ref('')
  const messages = shallowRef<Message[]>([
    {
      id: 'u1',
      messageId: 'u1',
      role: MessageRole.User,
      status: MessageStatus.Complete,
      content: '整理本周评审材料',
    },
    {
      id: 'a1',
      messageId: 'a1',
      uid: 'assistant-uid-1',
      role: MessageRole.Assistant,
      status: MessageStatus.Complete,
      content: '已生成评审材料，点击卡片可在侧栏预览：',
      property: {
        artifacts: [
          { name: '周报.html', outputId: 'a-html', size: 10240, type: 'html' },
          { name: '说明.md', outputId: 'a-md', size: 8192, type: 'md' },
          { name: '配置.json', outputId: 'a-json', size: 2048, type: 'json' },
          { name: '立项.pdf', outputId: 'a-pdf', size: 204800, type: 'pdf' },
        ] satisfies AIFileInfo[],
      },
    },
  ])

  /** 文本类预览依赖 download_url；iframe 类依赖 preview_url */
  const onArtifactClick = async (file: AIFileInfo) => {
    const res = await api.getArtifactUrls(file.outputId)
    return {
      download_url: res.download_url,
      preview_url: res.preview_url,
    }
  }

  const handleSend = async () => {
    /* ... */
  }
</script>
```

### 自定义 Tab 与「在对话中定位」

`addCustomTab` 的 `data` 可携带 **`messageUid`**（与对应活动消息的 `message.uid` 一致）。`ChatContainer` 在侧栏用 `<component :is="sideRenderComponent">`（内部计算属性，见上文「侧栏渲染扩展」）渲染自定义 Tab 时，会向子组件提供 **`locateButton` 插槽**：默认渲染「在对话中定位」按钮，点击后调用内部 `handleLocateMessageGroup(messageUid)`，优先在消息列表内滚到 `document.getElementById(messageUid)`；若不存在该节点，则在当前 `messageGroups` 中查找包含 `message.uid === messageUid` 的消息组，并滚到该组的容器（`MessageGroup.uid` 作为组级 `id`）。目标与同一轮吸附提问同屏时，滚动位置扣掉提问高度，避免回答开头被挡住。目标不在消息列表内时退回 `scrollIntoView`。

子组件若需展示该按钮，请在模板中声明 `<slot name="locateButton" />`（例如 FlowAgent 节点详情标题栏）。`FlowAgentContent` 等会在打开节点详情 Tab 时将 `messageUid` 写入 `data`，与 `ActivityMessage` 下传给内容区的 `message-uid` 对齐。

```vue
<template>
  <ChatContainer
    ref="chatContainerRef"
    v-model="inputValue"
    :messages="messages"
    :message-status="messageStatus"
    :on-custom-tab-change="handleCustomTabChange"
    :on-send-message="handleSendMessage"
    @stop-streaming="handleStopStreaming"
  />
</template>

<script setup lang="ts">
  import { useTemplateRef } from 'vue';
  import { ChatContainer, type CustomTab } from '@blueking/chat-x';

  const chatContainerRef = useTemplateRef<InstanceType<typeof ChatContainer>>('chatContainerRef');

  // 添加自定义 Tab（如 FlowAgent 节点详情）
  const addNodeDetailTab = (nodeId: string, nodeName: string, messageUid?: string) => {
    chatContainerRef.value?.addCustomTab({
      name: `node-${nodeId}`,
      label: nodeName,
      data: {
        component: MyNodeDetail, // 自定义组件（模板内需 <slot name="locateButton" /> 以展示侧栏「在对话中定位」）
        props: { loading: true, data: {} },
        messageUid, // 与活动消息 message.uid 一致时可省略；用于主对话定位
      },
    });
  };

  // Tab 切换时加载数据
  const handleCustomTabChange = async (tab: CustomTab) => {
    const data = await fetchTabData(tab.name);
    return data;
  };
</script>
```

## 开场白

无消息时展示欢迎页：`welcomeTitle` 控制标题（未传时默认「你好，我是小鲸」），`openingRemark` 为开场白（支持 Markdown）：

```vue
<template>
  <ChatContainer
    v-model="inputValue"
    :messages="[]"
    :message-status="messageStatus"
    welcome-title="你好，我是小鲸"
    opening-remark="你好！我是 AI 小鲸 🐳，可以帮你：\n\n- 编写和优化代码\n- 解答技术问题\n- 分析和调试错误"
    :on-send-message="handleSendMessage"
  />
</template>
```

### 自定义欢迎内容

通过 `#welcome` 可整块替换默认欢迎区，插槽参数为 `{ openingRemark, welcomeTitle }`：

```vue
<template>
  <ChatContainer
    v-model="inputValue"
    :messages="[]"
    :message-status="messageStatus"
    welcome-title="欢迎使用 AI 助手"
    opening-remark="选择一个快捷入口开始对话"
    :on-send-message="handleSendMessage"
  >
    <template #welcome="{ openingRemark, welcomeTitle }">
      <div class="my-welcome">
        <h3>{{ welcomeTitle }}</h3>
        <p>{{ openingRemark }}</p>
        <div class="quick-actions">
          <button @click="handleQuickAction('code')">写代码</button>
          <button @click="handleQuickAction('debug')">调试</button>
          <button @click="handleQuickAction('explain')">解释</button>
        </div>
      </div>
    </template>
  </ChatContainer>
</template>
```

> **注意**：使用 `#welcome` 后将**整块替换**默认欢迎区（Banner、标题与开场白的 `ContentRender`），需自行编排完整欢迎页。

**渲染效果**

<div class="demo">
  <div style="height: 400px; border: 1px solid #eaebf0; border-radius: 8px; overflow: hidden;">
    <ChatContainerComp
      v-model="inputEmpty"
      :messages="[]"
      message-status="complete"
      welcome-title="你好，我是小鲸"
      opening-remark="你好！我是 AI 小鲸，可以帮你：\n\n- 编写和优化代码\n- 解答技术问题\n- 分析和调试错误"
      :on-send-message="handleSendMessage"
    />
  </div>
</div>

## 加载状态

`chatLoading` 为 `true` 时，整个容器显示 Loading 遮罩，适用于初始化加载场景（如拉取历史消息）：

```vue
<template>
  <ChatContainer
    v-model="inputValue"
    :messages="[]"
    :chat-loading="true"
  />
</template>
```

**渲染效果**

<div class="demo">
  <div style="display: flex; gap: 16px;">
    <div style="flex: 1;">
      <p style="margin: 0 0 4px; font-size: 12px; color: #979ba5;">chatLoading = true</p>
      <div style="height: 300px; border: 1px solid #eaebf0; border-radius: 8px; overflow: hidden;">
        <ChatContainerComp
          v-model="inputLoading"
          :messages="[]"
          :chat-loading="true"
        />
      </div>
    </div>
    <div style="flex: 1;">
      <p style="margin: 0 0 4px; font-size: 12px; color: #979ba5;">chatLoading = false（正常状态）</p>
      <div style="height: 300px; border: 1px solid #eaebf0; border-radius: 8px; overflow: hidden;">
        <ChatContainerComp
          v-model="inputLoading"
          :messages="[]"
          :chat-loading="false"
          opening-remark="加载完成，可以开始对话了"
          :on-send-message="handleSendMessage"
        />
      </div>
    </div>
  </div>
</div>

## 流式输出

`messageStatus` 为 `streaming` 时，底部固定区域显示「停止生成」。普通对话点击后触发 `@stop-streaming`。接入目标模式且目标执行中时，点击后触发 `onGoalAction` 的 `pause` 操作。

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
  <div style="height: 480px; border: 1px solid #eaebf0; border-radius: 8px; overflow: hidden;">
    <ChatContainerComp
      v-model="inputStreaming"
      :messages="messagesStreaming"
      :message-status="streamingStatus"
      :on-send-message="handleSendMessage"
      :on-stop-sending="handleStopSending"
      :on-agent-action="handleAgentAction"
      :on-agent-feedback="handleAgentFeedback"
      :on-user-action="handleUserAction"
      @stop-streaming="handleStopStreamingDemo"
    />
  </div>
</div>

## 目标模式

在 `messages` 中传入 `GoalActivityMessage` 完整快照，其中 `content.revision` 和 `content.tasks` 必填。目标栏看最后一条显式目标的 `content.goal_status`，暂停和失败时保留，完成或取消时收起。完整快照的 `goal_content === ''` 时只在消息区展示普通任务卡。历史用户消息的 `property.goal_mode` 可以保留气泡标记，无法单独恢复目标栏。

传入 `onGoalAction` 后，默认输入区提供目标入口、编辑和删除操作。已有目标时直接输入补充仍走 `onSendMessage`。目标运行中，`features.stopGeneration` 开启时两个默认停止按钮都走 `pause`，即使暂停被拒绝也不会再调用普通停止回调。操作生效后由接入方更新 `messages` 和 `messageStatus`，详见[目标模式接入指南](/components/setup/goal-mode)。

## 待审批阻塞发送

当会话中存在待审批的 AI Dev 工具审批中断时，`ChatContainer` 会在输入框上方展示提示，并禁用发送按钮。用户需要在审批卡片中点击「取消审批」或等待状态变化后，才能继续发送新消息。

```vue
<template>
  <ChatContainer
    v-model="inputValue"
    :messages="messages"
    message-status="complete"
    :on-interrupt-resume="handleInterruptResume"
    :on-send-message="handleSendMessage"
    :on-stop-sending="handleStopSending"
  />
</template>
```

**渲染效果**（待审批单存在时，输入区上方展示提示，发送按钮置灰）

<div class="demo">
  <div style="height: 480px; border: 1px solid #eaebf0; border-radius: 8px; overflow: hidden;">
    <ChatContainerComp
      v-model="inputApproval"
      :messages="messagesApproval"
      message-status="complete"
      :on-interrupt-resume="handleInterruptResume"
      :on-send-message="handleSendMessage"
      :on-stop-sending="handleStopSending"
    />
  </div>
</div>

## 用户问题中断

当会话中最近一条待处理 interrupt 包含 `InterruptReason.UserQuestion` 时，`ChatContainer` 会在 `ChatInput` 上方显示 [UserQuestionCard](/components/agent/user-question-card)（一次一题，标题栏可切换题目）。

- **结构化作答**：用户在卡片内逐题选择（单选可自动跳下一题），点击「完成」或「跳过」后通过 `onInterruptResume(payload, interrupt)` 回传 `UserQuestionResume`。
- **输入框发送**：用户也可在输入框直接点击发送；容器会调用 `onSendMessage(content, docSchema, options)`，其中 `options.interrupt` 为当前激活的 UserQuestion，`options.payload` 为 `buildSkipResumePayload` 生成的 skip resume（`status: 'cancelled'`，`answers: []`）。此时**不会自动清空**输入框，由业务侧在 `onSendMessage` 内决定如何处理 `content` 与中断恢复。

```vue
<template>
  <ChatContainer
    v-model="inputValue"
    :messages="messages"
    message-status="complete"
    :on-interrupt-resume="handleInterruptResume"
    :on-send-message="handleSendMessage"
  />
</template>

<script setup lang="ts">
  import {
    type OnInterruptResume,
    type UserMessage,
    type TagSchema,
    type Interrupt,
    type InterruptResume,
  } from '@blueking/chat-x';

  const handleInterruptResume: OnInterruptResume = async (payload, interrupt) => {
    // UserQuestionCard 完成 / 跳过时 payload 为 UserQuestionResume
    await resumeAgent({ interruptId: interrupt.id, resume: payload });
  };

  const handleSendMessage = async (
    content: UserMessage['content'],
    docSchema: TagSchema,
    options?: { interrupt?: Interrupt; payload?: InterruptResume },
  ) => {
    if (options?.interrupt && options?.payload) {
      // 存在 UserQuestion 时发送：附带 skip resume，content 仍为输入框文本
      await resumeAgent({ interruptId: options.interrupt.id, resume: options.payload });
      // 业务侧自行决定是否将 content 作为新用户消息继续发送
      return;
    }
    await sendMessage(content, docSchema);
  };
</script>
```

## 自定义消息组渲染

通过 `#group` 插槽可替换单个消息组的默认内容，透传至内部 `MessageContainer`。外层消息组容器（`id`、hover、选中背景）仍由 `MessageContainer` 管理。

> **注意**：提供 `#group` 后需自行编排组内全部 UI（Checkbox、消息列表、`MessageTools`）；若只需替换单条消息，请使用 `#message` 插槽。详见 [MessageContainer 自定义消息组渲染](/components/setup/message-container#自定义消息组渲染)。

```vue
<ChatContainer
  v-model="inputValue"
  :messages="messages"
  message-status="complete"
  :on-send-message="handleSendMessage"
>
  <template #group="{ group }">
    <MyCustomGroup :group="group" />
  </template>
</ChatContainer>
```

### 自定义题目渲染

通过 `#interruptQuestion` slot 可覆盖输入区上方 `UserQuestionCard` 的默认选择题渲染，参数与 [UserQuestionCard](/components/agent/user-question-card) 的 `#question` 一致：

```vue
<ChatContainer
  v-model="inputValue"
  :messages="messages"
  :on-interrupt-resume="handleInterruptResume"
  :on-send-message="handleSendMessage"
>
  <template #interruptQuestion="{ question, qIndex, answer, setAnswer, confirm }">
    <MyCustomForm
      :model="question"
      @change="setAnswer"
      @submit="confirm"
    />
  </template>
</ChatContainer>
```

## 分享模式

点击消息工具栏的「分享」按钮后进入分享模式，并默认勾选当前轮次；底部出现 `SelectionFooter` 操作栏：

```vue
<template>
  <ChatContainer
    v-model="inputValue"
    :messages="messages"
    :message-status="messageStatus"
    :on-send-message="handleSendMessage"
    :on-agent-action="handleAgentAction"
    @confirm-share="handleConfirmShare"
    @stop-streaming="handleStopStreaming"
  />
</template>

<script setup lang="ts">
  import { type IToolBtn, type Message } from '@blueking/chat-x';

  // 第二参数 source 为触发多选态的按钮对象，可据此区分 share / save 等不同确认场景
  const handleConfirmShare = (selectedMessages: Message[], source?: IToolBtn) => {
    if (source?.id === 'save') {
      console.log('保存选中的消息:', selectedMessages);
      return;
    }
    console.log('分享消息:', selectedMessages);
  };
</script>
```

### 自定义按钮触发多选（triggerSelection）

在助手侧的 `messageTools` 或 `updateTools` 中追加「保存」「收藏到空间」等按钮，并设置 `triggerSelection: true`，即可复用内置分享的多选流程。用户勾选消息并在 `SelectionFooter` 确认后，组件触发 `confirmShare`。用户侧的 `userMessageTools` 通过 `onUserAction` 处理点击。合并规则见 [MessageContainer · 自定义消息工具栏](/components/setup/message-container#自定义消息工具栏)。

```vue
<template>
  <ChatContainer
    v-model="inputValue"
    :messages="messages"
    message-status="complete"
    :message-tools="customMessageTools"
    :on-agent-action="handleAgentAction"
    @confirm-share="handleConfirmShare"
  />
</template>

<script setup lang="ts">
  import { DownloadIcon, type IToolBtn, type Message } from '@blueking/chat-x';

  const customMessageTools: IToolBtn[] = [
    // 追加「保存」按钮，点击进入多选态；确认走 confirmShare
    { id: 'save', name: '保存', description: '保存该回答', icon: DownloadIcon, triggerSelection: true },
  ];

  const handleConfirmShare = (selectedMessages: Message[], source?: IToolBtn) => {
    if (source?.id === 'save') {
      // 处理「保存」批量确认
    }
  };
</script>
```

> `triggerSelection` 的按钮不会调用 `onAgentAction`，而是直接进入多选态；未标记该字段（且非 `share`）的按钮仍走 `onAgentAction`。

**渲染效果**（点击 AI 回复工具栏中的「分享」按钮进入多选模式）

<div class="demo">
  <div style="height: 480px; border: 1px solid #eaebf0; border-radius: 8px; overflow: hidden;">
    <ChatContainerComp
      v-model="inputShare"
      :messages="messagesBasic"
      message-status="complete"
      :on-send-message="handleSendMessage"
      :on-stop-sending="handleStopSending"
      :on-agent-action="handleAgentAction"
      :on-agent-feedback="handleAgentFeedback"
      :on-user-action="handleUserAction"
      @confirm-share="handleConfirmShare"
      @stop-streaming="handleStopStreaming"
    />
  </div>
</div>

**分享流程**：

1. 用户点击助手消息工具栏中的「分享」按钮或带 `triggerSelection: true` 的自定义按钮
2. 进入多选模式，并默认勾选当前轮次（用户问题 + 对应回复）；`enterShareMode()` 进入时不预选
3. 底部 `SelectionFooter` 提供全选、取消、确认操作
4. 确认后触发 `confirmShare` 事件，携带选中的消息列表与触发按钮对象（`source`）

## 输入框菜单与资源引用

`menuSources` 继承自 [ChatInput](/components/input/chat-input)，一份数组按 `type` 分发到 `/`、`@`、`\` 与左下角 + 号。容器在此之上做了三件事：

**1. 会话产物自动收集**：`menuSources` 中没有 `artifact` 条目时，容器用 [`collectMessageArtifacts`](/utils/#会话产物收集) 从 `messages` 里收集产物补进去——来源是具有 `outputId` 的助手消息 `property.artifacts` 与用户消息二进制附件，不再回退到 URL 或文件名。上传响应的 `path` 由输入框映射为 `outputId`，尚未发送的成功附件也会追加到菜单。手动传入的 `artifact.id` 必须是对应文件的 `outputId`。业务方自己传了 `artifact` 条目时以传入的为准，容器不再自动补。没有产物时 `@` / + 号菜单不会出现「会话产物」分组。

**2. 资源引用入口**：容器通过 [useInputMention](/composables/use-input-mention) 提供 `insertMention`，消息区的文件卡片与侧栏产物面板因此能直接把文件「@ 进输入框」，无需逐层透传输入框实例。没有输入框的场景（`Share` 只读态）自动不显示引用按钮。

**3. 编辑态菜单与上传**通过 [useGlobalConfig](/composables/use-global-config) 复用主输入框的 `menuSources`、`onUpload` 和 `onDeleteFile`。历史编辑和主输入共用 `features.fileUpload` 与 `features.promptMenu`，开启上传时才显示内置「文件」项。

```vue
<template>
  <ChatContainer
    v-model="inputValue"
    :menu-sources="menuSources"
    :messages="messages"
    :message-status="messageStatus"
    :on-send-message="handleSendMessage"
  />
</template>

<script setup lang="ts">
  import { ref } from 'vue';
  import { ChatContainer, type IInputMenuItem } from '@blueking/chat-x';

  // 只需提供智能体能力与知识库；会话产物由容器从 messages 自动收集
  const menuSources = ref<IInputMenuItem[]>([
    { id: 'translate', type: 'skill', name: '翻译', description: '把选中的文本翻译成目标语言' },
    { id: 'database-server', type: 'mcp', name: 'database-server' },
    { id: 'kb-api', type: 'knowledgebase', name: 'API 接口文档' },
    { id: 'prompt-article', type: 'prompt', name: '写文章', content: '帮我写一篇关于 {topic} 的文章' },
  ]);
</script>
```

> 用户消息要把 `@` 选中的资源以标签形态回显，需要业务侧把 `onSendMessage` 的 `docSchema` 存进 `message.property.docSchema`，详见 [MentionText](/components/rendering/mention-text)。

## 模型选择

`ChatContainer` 将 `models`、`v-model:selected-model` 与 `@model-change` 透传至内部 [ChatInput](/components/input/chat-input)。传入 `models` 后，发送按钮左侧展示 [ModelSelector](/components/input/model-selector)；选中值为模型的 `llm_name`，发送时可读取当前 `selectedModel`。模型支持思考深度时，`v-model:reasoning-effort` 与 `@reasoning-effort-change` 同样透传，用法见 [ModelSelector 思考深度](/components/input/model-selector#思考深度)。

```vue
<template>
  <ChatContainer
    v-model="inputValue"
    v-model:selected-model="selectedModel"
    :messages="messages"
    message-status="complete"
    :models="models"
    :on-send-message="handleSendMessage"
    @model-change="handleModelChange"
  />
</template>

<script setup lang="ts">
  import { ref } from 'vue';
  import { ChatContainer, type IModelOption, type Message, type TagSchema } from '@blueking/chat-x';

  const inputValue = ref('');
  // 选中值为 llm_name
  const selectedModel = ref('GPT-4');
  const messages = ref<Message[]>([]);
  const models: IModelOption[] = [
    { id: 1, llm_name: 'GPT-4', property: { support_thinking: true } },
    { id: 2, llm_name: 'Claude 3', property: { support_thinking_quick: true } },
    { id: 3, llm_name: 'DeepSeek', property: { support_vision: true } },
  ];

  const handleSendMessage = async (content: string, docSchema: TagSchema) => {
    // 发送时可读取 selectedModel.value
  };
  const handleModelChange = (model: IModelOption) => {
    console.log('切换模型:', model);
  };
</script>
```

**渲染效果**（输入区发送按钮左侧可切换模型）

<div class="demo">
  <div style="height: 480px; border: 1px solid #eaebf0; border-radius: 8px; overflow: hidden;">
    <ChatContainerComp
      v-model="inputModel"
      v-model:selected-model="selectedModelId"
      :messages="messagesBasic"
      message-status="complete"
      :models="models"
      :on-send-message="handleSendMessage"
      :on-stop-sending="handleStopSending"
      :on-agent-action="handleAgentAction"
      :on-agent-feedback="handleAgentFeedback"
      :on-user-action="handleUserAction"
      @model-change="handleModelChange"
      @stop-streaming="handleStopStreaming"
    />
  </div>
</div>

## 快捷指令

接入方通过 `v-model:selected-shortcut` 管理快捷指令，并响应选择和移除事件。普通表单提交触发 `shortcutSubmit`。有待提交的新建、切换或退出操作时，表单数据交给 `onGoalAction` 的 `draft`。

```vue
<template>
  <ChatContainer
    v-model="inputValue"
    v-model:selected-shortcut="selectedShortcut"
    :messages="messages"
    :message-status="messageStatus"
    :shortcuts="shortcuts"
    :on-send-message="handleSendMessage"
    @select-shortcut="selectedShortcut = $event"
    @delete-shortcut="selectedShortcut = null"
    @shortcut-close="handleShortcutClose"
    @shortcut-submit="handleShortcutSubmit"
    @stop-streaming="handleStopStreaming"
  />
</template>

<script setup lang="ts">
  import { ref } from 'vue';
  import { type Shortcut } from '@blueking/chat-x';

  const selectedShortcut = ref<Shortcut | null>(null);

  const handleShortcutClose = () => {
    selectedShortcut.value = null;
  };
  const handleShortcutSubmit = (formModel: Record<string, unknown>) => {
    console.log('快捷指令提交:', formModel);
  };
</script>
```

## API

### Props

`ChatContainer` 从 `ChatInputProps` 继承除 `features`、`goalComposer` 外的属性，从 `MessageContainerProps` 继承除 `features`、`enableSelection`、`messageGroups`、`messageToolsTippyOptions`、`pendingSteers`、`steerRetryDisabled` 外的属性。容器统一解析 `features`，根据当前模式决定 `pendingSteers` 的展示位置，并在内部计算是否禁用重试。下表列出容器自身的属性。

| 属性名                    | 类型                                                                                     | 默认值    | 说明                                                                                                                                 |
| ------------------------- | ---------------------------------------------------------------------------------------- | --------- | ------------------------------------------------------------------------------------------------------------------------------------ |
| onGoalAction | `OnGoalAction` | — | 接收新建、切换、修改、暂停、删除、退出操作。返回 false 或抛错时保留草稿，目标状态由 messages 更新 |
| chatLoading               | `boolean`                                                                                | —         | 整体加载状态，`true` 时显示 Loading 遮罩                                                                                             |
| features | `ChatFeatures` | `{}` | [功能开关与迁移表](#features)，支持运行时更新和分侧配置。 |
| commonTippyOptions        | `AITippyProps`                                                                           | —         | 通用 Tippy 配置，注入到所有使用 `v-overflow-tips` 的子组件。原样透传，仅全屏态强制把 `appendTo` 改为全屏容器；未传 `appendTo` 时不注入该字段，各浮层沿用自身默认挂载点 |
| getSideRenderComponent    | `(h, props?) => VNode \| undefined`                                                      | —         | 自定义侧栏内容区渲染；未返回时使用 `selectedTab.data.component`                                                                      |
| getSideTabRenderComponent | `(h, tab, { removeCustomTab }) => VNode \| undefined`                                    | —         | 自定义侧栏 Tab 标签渲染；未返回时使用默认图标 + 文案 + 关闭按钮                                                                      |
| models                    | `IModelOption[]`                                                                         | —         | 可选模型列表（继承自 ChatInput）；传入后在发送按钮左侧展示 ModelSelector                                                             |
| openingRemark             | `string`                                                                                 | —         | 开场白，无消息时显示，支持 Markdown                                                                                                  |
| pendingSteers | `SteerPendingItem[]` | — | 使用方维护的待采纳输入。有当前目标时在消息末尾展示气泡，普通对话在输入框上方渲染 [SteerPendingList](/components/input/steer-pending-list) |
| resizeProps               | `{ disabled?: boolean; initialDivide?: number \| string; max?: number; mainMin?: number; min?: number }` | —         | `min` / `max` / `initialDivide` / `disabled` 透传给内部 `ResizeLayout`，并与默认 `collapsible: false`、`immediate: true`、`min: 400` 合并；`placement` 固定为 `right`，不可覆盖。`mainMin` 是主聊天区最小宽度，默认 `400`，不会传给 `ResizeLayout`。容器宽度已知时，侧栏 `max` 再被收成不超过「容器宽度 − mainMin」（且不小于侧栏 `min`）。**数字型** `initialDivide` 还会作为内部侧栏宽度初值（驱动 `--resize-main-width`，并在展开时作为 `collapseChange` 的 `width`）；百分比等字符串则回退为 `400` |
| size                      | `'normal' \| 'small'`                                                                    | `'small'` | 字号主题：`small` 12px / `normal` 14px；根节点设置 `data-ai-size` 并注入 `useGlobalConfig`                                           |
| timezone                  | `string`                                                                                 | —         | 消息时间展示所用的 IANA 时区名（如 `Asia/Shanghai`）；经 `useGlobalConfig` 注入，未配置时按浏览器时区展示，详见 [MessageTime](/components/feedback/message-time) |
| welcomeTitle              | `string`                                                                                 | —         | 欢迎页标题；未传时默认展示「你好，我是小鲸」                                                                                         |
| onCustomTabChange         | `(tab: CustomTab) => Promise<any>`                                                       | —         | 自定义 Tab 切换回调，返回值作为 Tab 组件 props                                                                                       |
| onArtifactClick           | `(file: AIFileInfo) => Promise<{ download_url?: string; preview_url?: string }>`          | —         | 异步获取下载 / 预览链接（每次调用重新获取，无缓存；同文件并发去重）。文本类预览依赖 `download_url`，iframe 类依赖 `preview_url`；未传则隐藏下载、预览无数据 |

> 分支会话：AI 消息工具栏内置「新建分支会话」（`tool.id === 'fork'`，经 `onAgentAction` 通知业务方调用接口并切换会话，返回未决 `Promise` 期间按钮自动展示 loading 并保持工具栏可见）；分支会话中的「从其他会话中继续」分隔线点击经继承自 MessageContainer 的 `onForkSourceClick(forkInfo, message)` 回调（支持返回 `Promise` 自动展示分隔线 loading），容器透传给默认 `MessageContainer`，自定义 `#default` 时也在作用域里提供。

> 其余 Props（如 `messages`、`messageStatus`、`onSendMessage`、`menuSources`、`shortcuts`、`userMessageTools` 等）继承自 [ChatInput](/components/input/chat-input) 与 [MessageContainer](/components/setup/message-container)。容器为 `menuSources` 补齐[会话产物](#输入框菜单与资源引用)后再下发。
>
> `userMessageTools` 按 `id` 覆盖用户侧按钮的文案、图标、加载状态等字段，或追加自定义按钮。用户侧复制、编辑、删除入口分别由 `features.messageCopy`、`features.messageEdit`、`features.messageDelete` 控制。例如 `:features="{ messageEdit: false, messageDelete: { user: false } }"` 关闭编辑和用户侧删除，保留助手侧删除。

### v-model

| 属性名           | 类型                  | 说明                                                                                                                                              |
| ---------------- | --------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------- |
| modelValue       | `string \| TagSchema` | 输入框内容，支持纯文本或标签结构                                                                                                                  |
| selectedShortcut | `Shortcut \| null`    | 当前选中的快捷指令                                                                                                                                |
| cite             | `string`              | 引用内容                                                                                                                                          |
| renderMode       | `RenderMode`          | 渲染模式（默认 `Chat`）。`Share` 开放侧栏只读查看并隐藏底部输入与交互操作；`Test` 隐藏分享和创建分支按钮                                                    |
| selectedModel    | `string`              | 当前选中模型的 `llm_name`，透传至 ChatInput 的 ModelSelector                                                                                      |
| reasoningEffort  | `null \| ReasoningEffort` | 当前模型的思考深度档位，透传至 ChatInput 的 ModelSelector；为空时按模型默认档位展示，切换模型时清空                                           |
| asideCollapsed   | `boolean`             | 侧栏折叠态，**严格受控**：传入后一律以外部值为准，内部展开动作（文件预览、`addCustomTab`）只发 `update:asideCollapsed`，外部不改则不展开；不传时由组件内部自持（默认折叠）  |

### Events

| 事件名         | 参数                                   | 说明                                 |
| -------------- | -------------------------------------- | ------------------------------------ |
| stopStreaming  | —                                      | 普通对话中点击「停止生成」。执行中的目标由 `onGoalAction` 接收 `pause` 操作 |
| shortcutClose  | —                                      | 关闭快捷指令表单                     |
| shortcutSubmit | `(formModel: Record<string, unknown>)` | 提交快捷指令表单                     |
| confirmShare   | `(messages: Message[], source?: IToolBtn)` | 确认分享/多选，携带选中的消息与触发按钮对象（`source`，用于区分 share/save 等场景） |
| collapseChange | `(isCollapse: boolean, width: number)` | 侧边栏折叠/展开，以及拖拽分隔条时抛出。`width` 为当前侧栏宽度，便于外层容器按真实宽度抬高下限 |
| update:asideCollapsed | `(collapsed: boolean)`          | 折叠态变更请求（`v-model:asideCollapsed`）；受控时是否真的展开取决于外部是否更新该值 |
| selectShortcut | `(shortcut: Shortcut)`                 | 选择快捷指令（继承自 ChatInput）     |
| deleteShortcut | —                                      | 删除已选快捷指令（继承自 ChatInput） |
| deleteFile     | `(file: Partial<UploadFile>)`          | 取消输入框附件（继承自 ChatInput）；业务方根据 `file.id` 调用删除接口，UI 立即移除，不等待结果 |
| uploadFilesChange | `(files: Partial<UploadFile>[])`    | 待发送附件列表变化（继承自 ChatInput）；加入或移除后发出当前快照 |
| modelChange    | `(model: IModelOption)`                | 切换模型（继承自 ChatInput）         |
| reasoningEffortChange | `(model: IModelOption, effort: ReasoningEffort)` | 调整思考深度（继承自 ChatInput）     |

### Slots

| 插槽名            | 参数                                                                                         | 说明                                                                                                     |
| ----------------- | -------------------------------------------------------------------------------------------- | -------------------------------------------------------------------------------------------------------- |
| menu-item | `{ item: IInputMenuItem; active: boolean }` | 自定义主输入框和消息编辑态的菜单行内容，示例见 [ChatInput](/components/input/chat-input#自定义菜单项内容) |
| codeHeader        | `{ language: string; token: Token[] }`                                                       | 代码块头部自定义操作区域，经 MessageContainer 透传给默认 MessageRender                                   |
| default           | `{ messages, goalCard, pendingSteers, features, messageStatus, messageGroups, selectedUserMessages, messageToolsStatus, isShareMode, commonTippyOptions, handleAgentAction, onAgentFeedback, onForkSourceClick, onInterruptResume, onUserAction, onUserInputConfirm, onUserShortcutConfirm }` | 自定义消息列表区域，`goalCard` 为当前 `GoalActivityMessage` 或 `undefined`。未提供时渲染默认 `MessageContainer`。替换后没有内置滚动容器，[消息定位器](#消息定位器)不会出现 |
| group             | `{ group: MessageGroup }`                                                                    | 自定义单个消息组，透传至 MessageContainer `#group`；替换默认 Checkbox、消息列表与工具栏                  |
| interruptQuestion | `{ question, qIndex, answer, setAnswer, confirm }`                                           | 自定义 UserQuestion 单题渲染，透传至 UserQuestionCard `#question`                                        |
| message           | `MessageSlotProps`（同 MessageContainer `#default`）                                          | 自定义单条消息，会接管全部角色；不需要自定义的消息用 `<MessageRender v-bind="slotProps" />` 保持默认渲染与工具栏回调 |
| welcome           | `{ openingRemark?: string; welcomeTitle?: string }`                                          | 无消息时自定义欢迎页；传入则整块替换默认 Banner、标题与开场白                                            |

### Expose

| 方法/属性名     | 类型                        | 说明           |
| --------------- | --------------------------- | -------------- |
| submitShortcut | `(shortcut: Shortcut) => Promise<boolean>` | 开启 `features.shortcuts` 后，有待提交的新建、切换或退出操作且未打开表单时可直接提交指令。仅显示当前目标标签时返回 `false`，不会发送普通消息 |
| selectedTab     | `Ref<CustomTab>`            | 当前选中的 Tab |
| addCustomTab    | `(tab: CustomTab) => void`  | 添加自定义 Tab |
| removeCustomTab | `(tabName: string) => void` | 移除自定义 Tab |
| selectCustomTab | `(tab: CustomTab) => void`  | 切换到指定 Tab |
| enterShareMode  | `() => void`                | 手动进入分享多选模式（不预选消息） |
| exitShareMode   | `() => void`                | 退出分享多选模式，并清空已选消息 |

## 渲染模式

通过 `v-model:render-mode` 控制容器的渲染行为。`ChatContainer` 会把当前 `renderMode` 注入给后代组件，供内容渲染根据场景收敛交互能力。

| `renderMode` | 侧边栏 Tab             | 底部输入区域                      | MessageTools 工具栏   | 说明                             |
| ------------ | ---------------------- | --------------------------------- | --------------------- | -------------------------------- |
| `Chat`       | 正常显示               | 正常显示（ChatInput / ShortcutRender / SelectionFooter） | 全部工具按钮          | 默认对话模式                     |
| `Share`      | 正常显示（开放只读查看） | **隐藏**             | **隐藏**（多选模式）  | 分享预览模式；开放侧栏详情/证据、消息中的执行情况与耗时，隐藏「重试/跳过」等交互 |
| `Test`       | 正常显示               | 正常显示                          | 过滤掉「分享」和「创建分支」按钮 | 测试/嵌入模式，保留已有分支的来源链接     |

```vue
<template>
  <ChatContainer
    v-model="inputValue"
    v-model:render-mode="renderMode"
    :messages="messages"
    :message-status="messageStatus"
    :on-send-message="handleSendMessage"
  />
</template>

<script setup lang="ts">
  import { shallowRef } from 'vue';
  import { ChatContainer, RenderMode } from '@blueking/chat-x';

  const renderMode = shallowRef<RenderMode>(RenderMode.Chat);
</script>
```

## 类型定义

```typescript
import type { Component } from 'vue';
import {
  ChatContainer,
  RenderMode,
  MessageRole,
  type CustomTabData,
  type ShortcutComponent,
  type Message,
} from '@blueking/chat-x';

// 消息组（由 useMessageGroup 生成）
interface MessageGroup {
  checked: boolean;
  isHover: boolean;
  messages: Message[];
  pause?: boolean;
  startTime?: number;
  type: MessageRole;
  uid: string;
}

// 自定义 Tab（data 可与 messageUid 组合，供侧栏定位主对话）
interface CustomTab<T extends CustomTabData<Record<string, unknown>>> {
  label: string;
  name: string;
  icon?: Component;
  order?: number; // 升序，缺省 100；文件产物为 -1
  visible?: boolean; // 缺省 true；false 时不展示标签和内容，自动选中首个可见 Tab
  closable?: boolean; // 缺省 true；false 时隐藏默认关闭按钮
  loadOnSelect?: boolean; // 缺省 true；false 时跳过 onCustomTabChange 和 getSideRenderComponent
  data?: T & { messageUid?: string };
}

// 模型选项（透传至 ChatInput / ModelSelector，贴合后端接口结构；能力标签由 property 派生）
interface IModelOption {
  id: number;
  llm_code: string;
  llm_name: string; // 展示名，同时作为选中值
  llm_type: string;
  space_auth_mode: string;
  user_auth_mode: string;
  max_token_size: number;
  property: {
    support_thinking?: boolean; // → 深度思考
    support_thinking_quick?: boolean; // → 快速思考
    support_vision?: boolean; // → 图生文
    [key: string]: unknown;
  };
  icon?: string;
  description?: string;
  base_model?: string;
  tag_names?: string[];
  disabled?: boolean; // 前端扩展字段
}

// 快捷指令
interface Shortcut {
  id: string;
  name: string;
  components?: ShortcutComponent[];
}
```

## 关联组件

- [MessageContainer](/components/setup/message-container) — 默认消息列表；`getScrollElement` / `locate` 供消息定位器使用
- [useMessageMinimap](/composables/use-message-minimap) — 消息定位器的轮次划分与可视区计算
- [ChatInput](/components/input/chat-input) — 输入与快捷指令
- [ModelSelector](/components/input/model-selector) — 模型选择器（透传 `models` / `selectedModel`）
- [ShortcutRender](/components/input/shortcut-render) — 快捷指令表单
- [FileArtifactPanel](/components/message/file-artifact-panel) — 文件产物侧栏
- [SelectionFooter](/components/input/selection-footer) — 多选操作栏
- [ToolBtn](/components/feedback/tool-btn) — 侧栏全屏按钮
- [useFullScreen](/composables/use-full-screen) — 侧栏全屏控制
- [useToast](/composables/use-toast) — 统一提示与 toast 挂载容器
- [useGlobalConfig](/composables/use-global-config) — 注入 `size`、`features.fileUpload`、`timezone` 与 `menuSources`
- [useInputMention](/composables/use-input-mention) — 开放「资源插入输入框」能力
- [主题配置](/theme/theme) — 字号主题 CSS 变量
