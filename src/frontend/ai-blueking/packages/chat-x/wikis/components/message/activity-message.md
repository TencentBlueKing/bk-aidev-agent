---
name: ActivityMessage 活动消息
slug: activity-message
kind: component
domain: message
description: 按 activityType 展示单轮初始化进度、流程、知识召回、引用文档和普通任务步骤。
aiSummary: >
  run.initialization 通过 LoadingMessage 展示 content.message。GOAL 中只有 goal_content 为空字符串的完整任务快照在消息列表中渲染。
  源码位置：src/components/chat-message/activity-message/activity-message.vue。
relatedComponents:
  - slug: message-render
    relation: 由 MessageRender 在 role 为 activity 时创建
  - slug: goal-mode
    relation: 区分输入区的目标进度和消息区的普通任务步骤
  - slug: flow-agent-content
    relation: activityType 为 flow_agent 时渲染
  - slug: knowledge-rag-content
    relation: activityType 为 knowledge_rag 时渲染
  - slug: reference-doc-content
    relation: activityType 为 reference_document 时渲染
  - slug: loading-message
    relation: 展示 run.initialization 的进度文案
  - slug: chat-container
    relation: uid / onInterruptResume / 侧栏 Tab 与 ChatContainer 联动
sinceVersion: 0.0.20
exportStatus: internal
---

<script lang="ts" setup>
  import { ref } from 'vue'
  import ActivityMessageComp from '../../../src/components/chat-message/activity-message/activity-message.vue'

  // 引用文档列表
  const refDocs = [
    { name: 'Vue 3 组合式 API 指南', url: 'https://example.com/vue3-composition', originFile: 'vue3-composition.md' },
    { name: 'TypeScript 高级类型手册', url: 'https://example.com/ts-advanced', originFile: 'ts-advanced.pdf' },
    { name: '蓝鲸前端开发规范 v2.0', url: 'https://example.com/bk-standard', originFile: 'bk-standard.docx' },
  ];

  // 知识检索结果（单引用）
  const ragContent = {
    content: '根据知识库检索，Vue 3 引入了 Composition API，提供了一种更灵活的方式来组织组件逻辑。与 Options API 相比，开发者可以按照逻辑关注点来组织代码，而不是按选项类型（data、methods、computed 等）分割。',
    referenceDocument: [
      { name: '知识库文档：Composition API 详解', url: 'https://example.com/kb1', originFile: 'kb1.md' },
    ],
  };

  // 知识检索结果（多引用 + Markdown）
  const ragContentMultiRef = {
    content: '经过知识库检索，以下是关于**蓝鲸智云 (BK-CI)** 持续集成平台的核心概念：\n\n1. **流水线 (Pipeline)**：用于编排 CI/CD 任务的核心组件\n2. **模板 (Template)**：可复用的流水线配置片段\n3. **凭证管理 (Credential)**：安全存储敏感信息的机制',
    referenceDocument: [
      { name: 'BK-CI 用户指南', url: 'https://example.com/bkci-guide', originFile: 'bkci-guide.md' },
      { name: '流水线配置参考', url: 'https://example.com/pipeline-ref', originFile: 'pipeline-ref.pdf' },
      { name: '最佳实践手册', url: 'https://example.com/best-practice', originFile: 'best-practice.docx' },
    ],
  };

  const collapsedRef = ref(false);
  const collapsedCollapsed = ref(true);
</script>

# ActivityMessage 活动消息

## 源码事实

- **源码位置**：`src/components/chat-message/activity-message/activity-message.vue`
- **能力域**：消息系统
- **能力说明**：按 `activityType` 分发 FlowAgent、知识召回、引用文档等活动内容；未知类型不渲染。

> **导出说明**：`ActivityMessage` **未**从 `@blueking/chat-x` 包入口导出（入口同名导出是 TS interface）。消费方请通过 `MessageRender` / `MessageContainer` 渲染 `role: 'activity'`。下文带 `*Comp` 的 demo 为文档站内部相对路径示例。

`ActivityMessage` 按 `activityType` 选择子组件。初始化进度显示在加载行中。知识检索、引用文档与 FlowAgent 使用可折叠的活动面板。普通任务组在消息区显示，显式目标由 `ChatContainer` 在输入框上方展示。

组件会将父级传入消息上的 **`uid`** 以 **`message-uid`** 形式透传给各活动子组件（`FlowAgentContent` / `KnowledgeRagContent` / `ReferenceDocContent`），用于侧栏自定义 Tab、`addCustomTab` 的 `data.messageUid` 与主对话区「在对话中定位」联动（详见 [ChatContainer](/components/setup/chat-container)）。

`onInterruptResume` 仅由 `FlowAgentContent` 消费（失败节点「重试 / 跳过」），由 `MessageRender` 从 `ChatContainer` 透传；知识检索、引用文档等活动子组件忽略该 prop。

## 活动类型

组件根据 `activityType` 的值决定渲染模式：

| `activityType`          | 模式           | 标题文案                             | 图标             | 内容区                              |
| ----------------------- | -------------- | ------------------------------------ | ---------------- | ----------------------------------- |
| `'knowledge_rag'`       | 知识检索模式   | 检索中 / 检索完成（随 status 切换）  | Loading / 文档   | Markdown 检索摘要 + 引用列表        |
| `'flow_agent'`          | FlowAgent 模式 | 执行情况: 成功 N / 失败 N / 执行中 N | Loading / 箭头   | 任务节点树 + 节点详情（自定义 Tab） |
| `'reference_document'`  | 引用文档模式   | 引用 N 篇资料作为参考                | 文档图标（固定） | 引用文档列表                        |
| `'run.initialization'` | 单轮初始化 | 无折叠标题 | Loading | `content.message` 纯文本 |
| `'GOAL'` | [目标和任务](/components/setup/goal-mode) | 普通任务步骤及当前状态 | 目标图标 | 有序任务列表 |
| 其他未映射值            | —              | —                                    | —                | **不渲染**（`activityComponent` 为 falsy） |

> `GOAL` 还会校验 `content`。单独使用 `MessageRender` 时，只有通过 `isGoalTaskGroup(content)` 校验的普通任务组会显示步骤卡片。

## 单轮初始化进度

`chat-helper` 将 `CUSTOM run.initialization` 事件转换为 `role: 'activity'` 消息。将消息列表交给 `ChatContainer` 即可。自定义 `#message` 插槽时，保留原始消息并交给 `MessageRender` 渲染。

<div class="demo">
  <ActivityMessageComp
    activity-type="run.initialization"
    status="streaming"
    :content="{ threadId: 's1', runId: 'r1', operation: 'cold_start', status: 'started', message: '正在启动沙箱…' }"
  />
</div>

| `content.status` | 消息 `status` | 加载行 |
| --- | --- | --- |
| `started` | `streaming` | 显示动画和服务端文案，文案为空时显示「请求中...」 |
| `succeeded` | `complete` | 暂停动画，显示成功文案 |
| `failed` | `error` | 暂停动画，显示失败文案 |

冷启动（`cold_start`）、适配器升级（`adapter_upgrade`）和配置重载（`config_reload`）共用同一行。连续事件原地更新，HTML 和 Markdown 按纯文本展示。下一条消息到达后，加载行消失。分享预览和回答复制都不包含这条进度。

## 引用文档模式

`activityType` 必须为 `MessageContentType.ReferenceDocument`（`'reference_document'`），`content` 传入文档对象数组。

标题自动显示文档数量，始终展示文档图标，`status` 不影响标题和图标。

```vue
<!-- 消费方：经 MessageRender 渲染 -->
<template>
  <MessageRender :message="message" />
</template>

<script setup lang="ts">
  import { MessageRender, MessageContentType, MessageRole, MessageStatus } from '@blueking/chat-x';

  const message = {
    id: '2',
    messageId: '2',
    role: MessageRole.Activity,
    activityType: MessageContentType.ReferenceDocument,
    status: MessageStatus.Complete,
    uid: 'activity-ref-1',
    content: [
      {
        name: 'Vue 3 组合式 API 指南',
        url: 'https://cn.vuejs.org/guide/extras/composition-api-faq.html',
        originFile: 'composition-api.md',
      },
      { name: 'TypeScript 高级类型手册', url: 'https://www.typescriptlang.org/docs/', originFile: 'ts-advanced.pdf' },
    ],
  };
</script>
```

**渲染效果**

<div class="demo">
  <ActivityMessageComp
    v-model:collapsed="collapsedRef"
    :content="refDocs"
    status="complete"
    activity-type="reference_document"
  />
</div>

## 知识检索模式

`activityType` 设为 `MessageContentType.KnowledgeRag`（`'knowledge_rag'`），`content` 传入包含 `content`（检索摘要）和 `referenceDocument`（引用文档列表）的对象。

标题和图标随 `status` 动态变化：

| `status`                | 图标     | 标题     |
| ----------------------- | -------- | -------- |
| `pending` / `streaming` | Loading  | 检索中   |
| 其他（`complete` 等）   | 文档图标 | 检索完成 |

```vue
<template>
  <MessageRender :message="message" />
</template>

<script setup lang="ts">
  import { MessageRender, MessageContentType, MessageRole, MessageStatus } from '@blueking/chat-x';

  const message = {
    id: '1',
    messageId: '1',
    role: MessageRole.Activity,
    activityType: MessageContentType.KnowledgeRag,
    status: MessageStatus.Complete,
    uid: 'activity-rag-1',
    content: {
      content: '根据知识库检索，Vue 3 引入了 Composition API...',
      referenceDocument: [
        { name: '知识库文档：Composition API 详解', url: 'https://example.com/kb1', originFile: 'kb1.md' },
      ],
    },
  };
</script>
```

**渲染效果（检索完成 + 单引用）**

<div class="demo">
  <ActivityMessageComp
    :content="ragContent"
    status="complete"
    activity-type="knowledge_rag"
  />
</div>

**渲染效果（检索完成 + 多引用 + Markdown 摘要）**

<div class="demo">
  <ActivityMessageComp
    :content="ragContentMultiRef"
    status="complete"
    activity-type="knowledge_rag"
  />
</div>

## 状态变化（知识检索模式）

`knowledge_rag` 模式下，`status` 决定图标和标题文案：

**检索中（`pending`）**

<div class="demo">
  <ActivityMessageComp
    :content="ragContent"
    status="pending"
    activity-type="knowledge_rag"
  />
</div>

**检索中（`streaming`）**

<div class="demo">
  <ActivityMessageComp
    :content="ragContent"
    status="streaming"
    activity-type="knowledge_rag"
  />
</div>

**检索完成（`complete`）**

<div class="demo">
  <ActivityMessageComp
    :content="ragContent"
    status="complete"
    activity-type="knowledge_rag"
  />
</div>

> **引用文档模式**不受 `status` 影响，始终显示文档图标和文档数量，不会出现 Loading 动画。

## 折叠/展开

通过 `v-model:collapsed` 控制内容区的折叠状态，点击整个标题栏均可切换。默认为 `false`（展开）。

文档站内部示例（相对路径引入组件本体）可通过 `v-model:collapsed` 控制；消费方一般不直接绑定，折叠状态由活动子组件内部管理。

```vue
<!-- 文档站内部示例 -->
<ActivityMessageComp
  v-model:collapsed="collapsed"
  :content="docs"
  status="complete"
  activity-type="reference_document"
/>
```

```ts
const collapsed = ref(false); // false = 展开，true = 折叠
```

**渲染效果（展开状态）**

<div class="demo">
  <ActivityMessageComp
    v-model:collapsed="collapsedRef"
    :content="refDocs"
    status="complete"
    activity-type="reference_document"
  />
</div>

**渲染效果（折叠状态）**

<div class="demo">
  <ActivityMessageComp
    v-model:collapsed="collapsedCollapsed"
    :content="refDocs"
    status="complete"
    activity-type="reference_document"
  />
</div>

## FlowAgent 执行情况模式

`activityType` 设为 `MessageContentType.FlowAgent`（`'flow_agent'`），`content` 传入 `BkFlowMessageContent` 任务数组。用于展示一个或多个蓝鲸标准运维（BkFlow）任务的执行状态、节点列表和统计信息。

### 核心交互

- **标题栏**：显示「执行情况」+ 所有任务聚合后的各状态计数（执行中 / 成功 / 失败 / 挂起 / 已终止 / 待执行 / 跳过），颜色区分。任一任务 `task_state === REVOKED` 时前置橙红色「已终止」并用括号包裹统计
- **任务组**：逐个展示任务行，带状态图标、总耗时；点击箭头图标可折叠/展开节点列表
- **有效证据**：`task.has_confidence === true` 时，任务行右侧展示「有效证据」按钮，点击后在侧栏打开置信度/证据详情 Tab（`props.has_confidence: true`）
- **默认激活**：当 `MessageContainer` 已注入滚动上下文（`useContainerScrollProvider`，供 `FlowAgentContent` 内 `useContainerScrollConsumer` 读取）时，组件挂载后若存在 `task.is_active === true` 且 `task.has_confidence === true` 的任务，会自动在侧栏打开该任务的「有效证据」Tab；无滚动 Provider（例如独立演示）时不做自动打开。用户手动切换 Tab 后不再沿用 `is_active` 默认高亮
- **选中态**：当前侧栏 Tab 与任务行 / 节点行联动高亮（`is-selected`）；任务 Tab 与「有效证据」Tab 均视为该任务的选中态
- **节点列表**：每个节点显示状态圆点、名称和耗时；`REVOKED` 叶子节点使用已终止圆点（`#F55B0E` 描边 / `#FEE8DD` 浅底）；hover 时出现行尾操作按钮组
- **失败节点操作**：失败且 `retryable` / `skippable` 为 `true` 的节点，hover 时额外展示「重试」「跳过」按钮，点击后通过 `onInterruptResume` 回传 Agent（不传 `interrupt`）。`RenderMode.Share` 下隐藏这两个操作，只保留「详情」
- **节点详情**：点击「详情」会通过 `useCustomTabConsumer` 在 `ChatContainer` 侧边栏新增自定义 Tab，展示节点配置（基础信息、输入参数、输出参数）

> `FlowAgentContent` 会读取 `ChatContainer` 注入的 `renderMode`。当 `renderMode === RenderMode.Share` 时，任务行不展示总耗时与「有效证据」，节点列表不展示耗时与「详情」按钮，避免分享预览中出现可交互入口。独立使用 `ActivityMessage` 且没有上层 Provider 时，默认按 `Chat` 模式渲染。

### 内部渲染结构

```
FlowAgentContent（activityType = 'flow_agent'）
├── ActivityLayout（公共折叠布局容器）
│   └── #title
│       ├── Loading / ArrowIcon（随 status 切换）
│       └── 执行情况：[已终止（] 执行中 N / 成功 N / 失败 N / 挂起 N / 已终止 N [）]
└── #default
    └── TaskGroup × N
        ├── TaskHeader（is-selected / has-confidence；箭头点击折叠）
        │   ├── 状态图标（running=Loading / success / failed / terminated / suspended）
        │   ├── task_name（HighlightKeyword 支持搜索高亮）
        │   └── trailing：总耗时 + 「有效证据」（has_confidence 时）
        └── NodeList
            └── NodeItem × N（is-selected 与侧栏 Tab 联动）
                ├── 状态圆点（颜色对应状态）
                ├── node.name（HighlightKeyword 支持搜索高亮）
                ├── node.elapsed_time
                └── 行尾操作按钮组（hover 显示）
                    ├── 重试（失败 + retryable；分享态隐藏）→ onInterruptResume
                    ├── 跳过（失败 + skippable；分享态隐藏）→ onInterruptResume
                    └── 详情 → 打开节点详情 Tab
```

### 用法示例

```vue
<template>
  <MessageRender
    :message="message"
    :on-interrupt-resume="handleInterruptResume"
  />
</template>

<script setup lang="ts">
  import { MessageRender, MessageContentType, MessageRole, MessageStatus } from '@blueking/chat-x';
  import type { BkFlowMessageContent, OnInterruptResume } from '@blueking/chat-x';

  const flowContent: BkFlowMessageContent = [
    {
      task_id: 100,
      task_name: '数据清洗流程',
      task_state: 'FINISHED',
      task_outputs: [],
      statistics: {
        total: 3,
        state_counts: { FINISHED: 2, FAILED: 1 },
      },
      nodes: {
        node1: {
          id: 'node1',
          name: '数据拉取',
          state: 'FINISHED',
          elapsed_time: 12,
          start_time: '2025-01-01 10:00:00',
          finish_time: '2025-01-01 10:00:12',
          loop: 1,
          retry: 0,
          skip: false,
          type: 'ServiceActivity',
        },
        node3: {
          id: 'node3',
          name: '结果写入',
          state: 'FAILED',
          elapsed_time: 3,
          start_time: '2025-01-01 10:00:57',
          finish_time: '2025-01-01 10:01:00',
          loop: 1,
          retry: 0,
          skip: false,
          retryable: true,
          skippable: true,
          type: 'ServiceActivity',
        },
      },
    },
  ];

  const message = {
    id: '3',
    messageId: '3',
    role: MessageRole.Activity,
    activityType: MessageContentType.FlowAgent,
    status: MessageStatus.Complete,
    uid: 'activity-flow-1',
    content: flowContent,
  };

  const handleInterruptResume: OnInterruptResume = async payload => {
    console.log('节点重试/跳过', payload);
  };
</script>
```

## GOAL 目标与任务

`GoalActivityMessage` 的 `activityType` 为 `MessageContentType.Goal`，`content` 必须是包含 `revision` 和 `tasks` 的完整快照 `GoalContent`。显式目标只更新 `ChatContainer` 输入框上方的目标栏和步骤浮层。仅普通任务组（`goal_content === ''`）在消息列表中展示卡片，默认展开。整体状态取自 `goal_status`，任务按 `tasks` 顺序渲染。会话恢复和步骤更新详见[接入指南](/components/setup/goal-mode)。

## 未知 activityType（不渲染）

未映射的 `activityType` 不会回退到引用文档模式，组件直接不渲染：

```vue
<template>
  <MessageRender :message="message" />
  <!-- 页面上无任何活动内容输出 -->
</template>

<script setup lang="ts">
  import { MessageRender, MessageRole, MessageStatus } from '@blueking/chat-x';

  const message = {
    id: 'x',
    messageId: 'x',
    role: MessageRole.Activity,
    activityType: 'unknown_activity',
    status: MessageStatus.Complete,
    content: [{ name: '不会展示', url: '#', originFile: 'a.md' }],
  };
</script>
```

### 在 MessageContainer 中自动渲染

```typescript
const messages = [
  {
    id: '3',
    role: 'activity',
    activityType: MessageContentType.FlowAgent, // 'flow_agent'
    status: MessageStatus.Streaming,
    content: [
      {
        task_id: 100,
        task_name: '数据清洗流程',
        task_state: 'RUNNING',
        task_outputs: [],
        statistics: { total: 3, state_counts: { RUNNING: 1, FINISHED: 2 } },
        nodes: {
          /* ... */
        },
      },
    ],
  },
];
```

### 节点状态映射

组件内部将 BkFlow 原始状态归并为收敛显示状态：

| 归并状态     | 原始状态                                                                            | 颜色      | 统计 | 整体 header |
| ------------ | ----------------------------------------------------------------------------------- | --------- | ---- | ----------- |
| `running`    | CREATED / LOOP_READY / READY / RUNNING / BLOCKED / ROLLING_BACK / ROLL_BACK_SUCCESS | #3A84FF   | 是   | 否          |
| `success`    | FINISHED                                                                            | #65C389   | 是   | 否          |
| `failed`     | FAILED / ROLL_BACK_FAILED                                                           | #EA3636   | 是   | 否          |
| `suspended`  | SUSPENDED                                                                           | #F59500   | 是   | 否          |
| `terminated` | REVOKED                                                                             | #F55B0E   | 是   | 是          |
| `pending`    | PENDING                                                                             | #4D4F56   | 是   | 否          |
| `skipped`    | SKIPPED                                                                             | #5B7290   | 是   | 否          |

### 侧栏 Tab 命名规则

| 场景       | `tab.name` 格式                          |
| ---------- | ---------------------------------------- |
| 任务详情   | `{task_id}`                              |
| 有效证据   | `{task_id}`（与任务 Tab 同名，label 为「有效证据」，`order: 10` 排在「文件产物」之后、默认权重的节点详情之前） |
| 节点详情   | `{task_id}\|{node.id}\|{node.name}`      |

`CustomBkFlowTabData` 支持 `has_confidence?: boolean`，用于侧栏详情组件区分证据视图与节点视图。应用层可通过 `ChatContainer` 的 `getSideRenderComponent` 覆盖渲染组件。

### 节点详情 Tab

点击节点的「详情」按钮，内部调用 `useCustomTabConsumer().addCustomTab()` 在 `ChatContainer` 侧边栏新开一个 Tab，渲染 `FlowAgentNodeDetail`（或 `getSideRenderComponent` 返回的自定义组件），该组件提供：

- **节点配置** Tab：基础信息表单（流程模板、节点名称、步骤名称、失败处理、超时控制）+ 输入参数表 + 输出参数表
- **节点输出** Tab：结构化输出参数表
- **骨架屏**：`loading` 为 `true` 时展示骨架屏占位

### 相关类型定义

```typescript
import { MessageContentType, type BkFlowMessageContent, type BkFlowNode, type BkFlowTask } from '@blueking/chat-x';

type BkFlowMessageContent = BkFlowTask[];

type BkFlowTask = {
  has_confidence?: boolean; // 是否展示「有效证据」入口；与 is_active 同时为 true 且在消息容器滚动上下文中时，挂载后自动打开「有效证据」侧栏 Tab
  is_active?: boolean; // 是否默认激活；需配合 has_confidence 且存在滚动 Provider 才会自动打开侧栏「有效证据」Tab
  nodes: Record<string, BkFlowNode>;
  statistics: { state_counts: Record<string, number>; total: number };
  task_id: number;
  task_name: string;
  task_outputs: unknown;
  task_state: string;
};

type BkFlowNode = {
  elapsed_time: number;
  finish_time: string;
  id: string;
  loop: number;
  name: string;
  retry: number;
  retryable?: boolean;
  skip: boolean;
  skippable?: boolean;
  start_time: string;
  state: string;
  type: string;
};

enum MessageContentType {
  FlowAgent = 'flow_agent',
  Goal = 'GOAL',
  KnowledgeRag = 'knowledge_rag',
  ReferenceDocument = 'reference_document',
  // ...
}
```

## 在 MessageContainer 中使用

独立使用 `MessageContainer` 时，通过 `useMessageGroup` 生成 `messageGroups`。下面的普通任务组会在消息区展示两步任务。将正文改为非空字符串后，需要使用 `ChatContainer` 才能看到输入区目标栏。

```vue
<template>
  <MessageContainer :messages="messages" :message-groups="messageGroups" />
</template>

<script setup lang="ts">
  import { computed, shallowRef } from 'vue'
  import {
    MessageContainer, MessageContentType, MessageRole, MessageStatus,
    useMessageGroup, type GoalActivityMessage, type Message,
  } from '@blueking/chat-x'

  const group: GoalActivityMessage = {
    id: 'tasks-1', messageId: 'tasks-1', role: MessageRole.Activity,
    activityType: MessageContentType.Goal, status: MessageStatus.Complete,
    content: {
      goal_id: 'g1', goal_version: 1, source_message_id: 'u1', revision: 1,
      goal_content: '', goal_status: 'running',
      tasks: [
        { task_id: 't1', subject: '读取数据', description: '读取发布单', status: 'completed' },
        { task_id: 't2', subject: '生成周报', description: '整理发布记录', status: 'running' },
      ],
    },
  }
  const messages = computed<Message[]>(() => [group])
  const { messageGroups } = useMessageGroup({ messages, selectedUserMessages: shallowRef<Message[]>([]) })
</script>
```

## API

### Props

| 属性名            | 类型                                                                        | 默认值 | 说明                                                                                         |
| ----------------- | --------------------------------------------------------------------------- | ------ | -------------------------------------------------------------------------------------------- |
| content | `ActivityMessage['content']` | - | `GOAL` 对应 `GoalContent`，`run.initialization` 对应 `RunInitializationMessageContent` |
| activityType | `ActivityMessage['activityType']` | - | 见上方活动类型表。缺失或未知时不渲染 |
| status            | `MessageStatus`                                                             | -      | `knowledge_rag` 影响标题和图标，`flow_agent` 影响标题 Loading，`run.initialization` 用于判断是否继续播放加载动画                                 |
| id                | `string \| number`                                                          | -      | 消息 ID                                                                                      |
| messageId         | `string \| number`                                                          | -      | 消息唯一标识                                                                                 |
| uid               | `string`                                                                    | -      | 透传为子组件 `message-uid`，用于侧栏 Tab / 「在对话中定位」                                  |
| onInterruptResume | `OnInterruptResume`                                                         | -      | 仅 `flow_agent` 子组件消费；失败节点「重试 / 跳过」，由 `MessageRender` 透传                 |

### v-model

| 属性名    | 类型      | 默认值  | 说明                        |
| --------- | --------- | ------- | --------------------------- |
| collapsed | `boolean` | `false` | 内容折叠状态，`true` 为折叠 |

### Events / Slots / Expose

无。

## 类型定义

从包入口引入活动消息的类型。读取目标步骤时用 `isGoalActivity` 确认是完整快照，再用 `isGoalTaskGroup` 区分普通任务组和显式目标。

```typescript
import {
  MessageContentType, isGoalActivity, isGoalTaskGroup,
  type ActivityMessage, type GoalActivityMessage, type RunInitializationMessageContent,
  type BkFlowMessageContent, type KnowledgeRagMessageContent, type ReferenceDocumentContent,
} from '@blueking/chat-x'
```

## 使用场景

- **展示目标和任务**时，由 `ChatContainer` 展示当前目标，普通任务组在消息列表中展示步骤。

- **知识检索过程**：以 `knowledge_rag` 模式展示 RAG 检索全过程，从"检索中"到"检索完成"的状态流转
- **参考资料引用**：以 `reference_document` 模式展示 AI 回复所引用的参考文档列表
- **FlowAgent 执行监控**：以 `flow_agent` 模式展示 BkFlow 流程执行状态、节点列表和详情
- **流式场景**：`pending` → `streaming` → `complete` 状态变化配合流式响应实时更新
- **自动渲染**：通过 `MessageContainer` 或 `MessageRender` 自动处理 `role: 'activity'` 消息，无需手动引入

## 关联组件

- [MessageRender](/components/message/message-render) — activity 角色由其实例化
- [AssistantMessage](/components/message/assistant-message) — 常与助手主回复配合出现
