---
name: ai-blueking-dev
description: 蓝鲸 AI 小鲸组件开发指南。基于 @blueking/chat-x（UI 组件）和 @blueking/chat-helper（业务 SDK）开发 AI 聊天应用、智能体、对话界面。涵盖 ChatBot 独立使用、嵌入模式业务 Header（会话名称 + asideCollapsed 侧栏开关）、AIBlueking 完整集成、流式响应、快捷指令、划词选择、模型选择（Model Select）、自定义消息渲染（图表/表单/iframe）、HITL 人机协同（工具审批/用户提问/中断恢复）、流程化智能体节点重试跳过、渲染模式（chat/share/test 分享态）、字号主题、消息时间（timezone / MessageTime 四档格式）、消息折叠（enableMessageCollapse）、侧栏自定义与自定义 Tab、欢迎区 `#welcome` 插槽、Header `#headerLeft` / `#headerActions` 插槽、消息工具栏扩展（messageTools/updateTools）、非 Vue 宿主挂载等。触发场景：开发 AI 小鲸、集成 AI Agent、使用 chat-x/chat-helper、构建 AI 对话 UI、实现流式聊天、模型热切换、自定义消息组件渲染、human-in-the-loop、interrupt/resume、flow agent、自定义欢迎页、自定义消息工具按钮、嵌入式 ChatBot Header、侧栏展开收起、消息时间、timezone、headerActions。
metadata:
  author: blueking
  version: '5.60'
---

# AI 小鲸组件开发指南

`@blueking/ai-blueking`、`@blueking/chat-x` 和 `@blueking/chat-helper` 使用同一版本，见 [package.json](../../package.json)。

## 何时激活此 Skill

- 开发 AI 聊天界面、对话应用
- 集成 `@blueking/chat-x` 或 `@blueking/chat-helper`
- 使用 `ChatBot`、`AIBlueking`、`ChatContainer`、`MessageContainer` 等组件
- 实现流式响应、会话管理、快捷指令、模型选择
- 基于 `ai-blueking` 组件进行二次开发
- 自定义消息渲染（`parseCustomBlocks`、`custom-component` 代码块、`#message` 插槽自定义组件）
- 人机协同 HITL（工具审批、用户提问、流程节点重试/跳过、中断与恢复）
- 渲染模式（`renderMode`：chat/share/test）、字号主题、侧栏自定义渲染与自定义 Tab
- 欢迎区 `#welcome` 插槽；Header `#headerLeft` / `#headerActions` 插槽；消息工具栏 `messageTools` / `updateTools` 扩展与 `agent-action` / `confirm-share(source)`；Claw 智能体（`agentType === 'claw'`）自动隐藏编辑/删除/重新生成
- 非 Vue 宿主挂载（`mountAIBlueking` / `mountChatBot`）
- 嵌入式 ChatBot 业务 Header（会话名称 + `v-model:asideCollapsed` 侧栏开关）
- 消息时间展示（`timezone`、`MessageTime` 四档格式、`createdAt` 来源）
- 消息顶层折叠（`enableMessageCollapse`，默认折叠并展示过程状态栏）

## 架构概览

```
┌──────────────────────────────────────────────────────┐
│                  应用层 (Your App)                      │
├──────────────────────────────────────────────────────┤
│  @blueking/ai-blueking (业务组件层)                     │
│    AIBlueking ── 完整面板（Header + ChatBot + 拖拽）    │
│    ChatBot ───── 独立聊天组件（composable 组装层）       │
│    Managers ──── 业务管理器（Session/Chat/Shortcut）     │
├────────────────────┬─────────────────────────────────┤
│  @blueking/chat-x  │  @blueking/chat-helper           │
│  (纯 UI 组件库)     │  (AG-UI 业务 SDK)                 │
│  ChatContainer     │  useChatHelper()                  │
│  ChatInput         │  AGUIProtocol (流式协议)           │
│  MessageContainer  │  agent / session / message 模块   │
├────────────────────┴─────────────────────────────────┤
│                      后端 API                           │
└──────────────────────────────────────────────────────┘
```

**关键约束**：chat-x 和 chat-helper 互不依赖，ai-blueking 是唯一的组装层。

## 使用模式选择

| 场景                                           | 推荐模式               | 说明                     |
| ---------------------------------------------- | ---------------------- | ------------------------ |
| 需要完整面板（Header、拖拽、悬浮球、划词选择） | AIBlueking             | 开箱即用的完整体验       |
| 只需聊天区域，嵌入到自定义布局中               | ChatBot 独立模式       | 轻量、灵活；Header / 侧栏开关需业务自建 |
| 需要精细控制每个 UI 组件                       | 原子组件 + chat-helper | 最大灵活度，自行组装     |

## 快速开始

### ChatBot 独立使用

```vue
<template>
  <div style="width: 600px; height: 800px;">
    <ChatBot
      ref="chatBotRef"
      url="https://your-api.com/api/"
      :shortcuts="shortcuts"
      :request-options="requestOptions"
      hello-text="欢迎使用 AI 助手"
      @send-message="handleSendMessage"
      @error="handleError"
    />
  </div>
</template>

<script setup lang="ts">
  import { ref } from 'vue';
  import { ChatBot } from '@blueking/ai-blueking';
  import type { ChatBotExpose } from '@blueking/ai-blueking';

  const chatBotRef = ref<ChatBotExpose>();
  const requestOptions = {
    headers: () => ({ Authorization: `Bearer ${getToken()}` }),
  };
  const shortcuts = [{ id: 'summary', name: '总结内容', icon: 'icon-summary' }];

  const handleSendMessage = (message: string) => console.log('发送:', message);
  const handleError = (error: Error) => console.error('错误:', error);
</script>
```

> **嵌入模式不是开箱即用的完整工作台**：`ChatBot` 只有聊天区。会话标题、侧栏展开/收起必须由业务 Header 提供（`v-model:asideCollapsed` + `CollapsedAsideIcon`）。可运行样例：`packages/ai-blueking/playground/views/EmbeddedHeaderView.vue`（标题栏「查看源码」可复制最小接入代码）；生产级实现：`publish-template/src/views/ChatWindow.vue`。详见 [集成模式 · 嵌入式业务 Header](references/integration-patterns.md#嵌入式-chatbot业务-header--侧栏开关)。

### AIBlueking 完整面板

```vue
<template>
  <AIBlueking
    ref="aiBluekingRef"
    url="https://your-api.com/api/"
    :request-options="requestOptions"
    :shortcuts="shortcuts"
    :enable-popup="true"
    :draggable="true"
    @send-message="handleSendMessage"
  />
</template>

<script setup lang="ts">
  import { ref } from 'vue';
  import { AIBlueking } from '@blueking/ai-blueking';
  import type { AIBluekingExpose } from '@blueking/ai-blueking';

  const aiBluekingRef = ref<AIBluekingExpose>();
  const showPanel = () => aiBluekingRef.value?.show();
</script>
```

> 原子组件自行组装的完整示例见 [集成模式与示例](references/integration-patterns.md)。

## 关键陷阱

### 生成中回车 = Steer（Agent Steering）

- 默认 `enableSteer: true`（`AIBlueking` / `ChatBot` / Vue2 wrapper 均支持；`ChatInput` 对应 `sendWhileStreaming`）。
- 开启时，流式生成中（`Streaming` / `Pending` / `Fetching`「请求中」）输入框为空时右下角仍显示停止按钮；输入内容或添加附件后右下角切换为发送按钮，点击发送或按 `Enter` 会先将条目加入输入框上方的 `SteerPendingList`「待插入」列表（最多显示 5 行，超出滚动，无操作按钮），若本轮流尚未收到 `RUN_STARTED` 则等 `RUN_STARTED` 到来后再发 `chat_steer/`。发送清空输入后右下角自动切回停止按钮；仅 `StopLoading` / `Disabled` 拦截发送与重试。
- 正在监听的 `chat_completion` SSE 收到 `role: 'user'` 的文本消息事件（`TEXT_MESSAGE_START` / `TEXT_MESSAGE_CHUNK`；兼容 `CUSTOM steer_accepted` 与重连首帧 `MESSAGES_SNAPSHOT` 兜底，且不会用重复 SSE 回放覆写已落库消息）后，按同 `messageId` / `input_id`（含 `CUSTOM run_input_status` 映射的后端 `message_id`）从待插入列表移除对应条目，并将用户消息插入会话末尾；若 `chat_steer/` 返回 `409` 且业务码为 `STEER_RUN_ENDED`（后端旧 run 已结束但前端旧 SSE 尚未接收完），SDK 会跳过全局错误提示，等待上一条 `chat_completion` 流完整收尾后再按 FIFO 顺序降级为新一轮 `chat_completion`（若旧轮以 HITL 门控结束则不自动降级并显式 reject；降级首条保存失败时同批未发兄弟条目一并 reject；等待期间停止、切会话或 `abortChat` 立即结算取消）；同批次后续请求在降级启动期间同样按提交序排队。其它错误会上报，输入框未再次编辑且无新增附件、无活跃 HITL 门控时回填原纯文本；否则会话内保留失败条目，支持原样重试或移除（`Disabled` / 待审批 / 活跃 `UserQuestion` / `StopLoading` / 关闭 `enableSteer` 且生成中禁用重试；清空历史、删除会话或替换 helper 时自动清理并隔离迟到失败）。
- HITL 活跃提问中断优先于 steer；本轮收到终态事件（`RUN_FINISHED` / `RUN_ERROR`）时（无需等待 EOF）、停止、切会话或 `abortChat` 时清空待插入列表。
- 需要保持「生成中禁止回车发送」的旧行为时，传 `:enable-steer="false"`。

### 嵌入式 ChatBot 没有 Header / 侧栏开关

浮窗（`AIBlueking`）的展开/收起在 `AIHeader`。嵌入式 `ChatBot` **不提供**该按钮；不传 `asideCollapsed` 时内部自持（默认折叠），业务无法从外部切换。必须：

1. 自己画 Header（左侧会话名，右侧开关）
2. `v-model:asideCollapsed` 绑定（只写 `:aside-collapsed` 会让文件卡片 / `addCustomTab` 的内部展开失效）
3. 图标复用 `@blueking/chat-x` 的 `CollapsedAsideIcon`（它是 VNode，模板里用 `cloneVNode` 包一层组件）

侧栏固定从右侧展开，**已移除 `placement`**。

> **Vue2**：`ChatBotV2` **未注册** `asideCollapsed` / `enableModelSelect` / `models` / `renderMode` / `errorToast` / `skills`。嵌入式侧栏开关与模型选择请用 Vue3 `ChatBot`。

### `#welcome` 与消息工具栏扩展

- `#welcome`：`AIBlueking` → `ChatBot` → `ChatContainer`，scope `{ openingRemark, welcomeTitle }`；无插槽时默认欢迎 UI 不变
- `messageTools` / `updateTools`：透传 chat-x 按 id 合并；`triggerSelection` 确认走 `confirm-share(messages, source)`；其它自定义按钮走 `agent-action`
- 内置 `fork`（新建分支会话）由 ChatBot / AIBlueking 处理，**不**走 `agent-action`。隐藏：`{ id: 'fork', hidden: true }`。点击分隔线切回来源会话，失败则进入新会话。详见 [ChatBot API](references/chatbot-api.md#分支会话fork)
- 仅 `!source || source.id === 'share'` 执行内置分享（方案 A）

详见 [ChatBot API](references/chatbot-api.md#消息工具栏扩展messagetools--updatetools)。

### `#message` 插槽透传 (CRITICAL)

`MessageContainer` 默认插槽，以及 `ChatContainer` / `ChatBot` / `AIBlueking` 的 `#message`，共用 `@blueking/chat-x` 导出的 `MessageSlotProps`。字段与 `MessageRender` 的 props 对齐，宿主可以直接 `<MessageRender v-bind="slotProps" />`：

- 原有：`message`、`messageToolsStatus`、`onInterruptResume`
- 新增（回调已绑定当前 message）：`messageTools`、`tippyOptions`、`onAction`、`onInputConfirm`、`onShortcutConfirm`、`onForkSourceClick`

`ChatBot` / `AIBlueking` 再加 `renderDefault: () => VNode`。只自定义部分角色时，其余消息调用它，就会走默认渲染（含用户消息工具栏和 `#codeHeader`）。

未传 `#message` 时，`ChatContainer` 不再占住 `MessageContainer` 的默认插槽，消息仍由内部 `MessageRender` 渲染。直接使用 `ChatContainer` 时，`#codeHeader` 会透传到这份默认渲染。

AI 消息工具栏仍在 `MessageContainer` 内部，不经过 `#message`。漏传 `onInterruptResume` 时，HITL 卡片能画出来，但审批取消 / 提问作答 / 节点重试跳过会失效（详见 [HITL](references/hitl.md)）。

```vue
<!-- ❌ 只绑 message：用户消息工具和 HITL 恢复都会丢 -->
<template #message="{ message }">
  <MessageRender :message="message" />
</template>

<!-- ✅ ChatContainer / MessageContainer：整份作用域交给 MessageRender -->
<template #message="slotProps">
  <MessageRender v-bind="slotProps" />
</template>

<!-- ✅ ChatBot / AIBlueking：只换 assistant，其余走默认渲染 -->
<template #message="{ message, renderDefault }">
  <MyCard v-if="message.role === 'assistant'" :message="message" />
  <component :is="renderDefault()" v-else />
</template>
```

`renderDefault` 不是 `MessageRender` 的 prop。在 `ChatBot` / `AIBlueking` 上把整个 slotProps `v-bind` 给 `MessageRender` 之前，先去掉 `renderDefault`，或直接调用 `renderDefault()`。

### `requestOptions` 响应式

`requestOptions`（及 chat-helper 的 `requestData.headers` / `requestData.data`）支持：

- 普通对象、`() => object`
- `ref` / `computed`（修改 `.value` 后后续请求自动生效）
- 外层 `requestOptions` 可为 `ref` / `computed`（AIBlueking / ChatBot / `useChatBootstrap`）
- `context`：合并到消息 `property.extra.context`（简单 KV 自动转结构化条目；与 shortcuts 表单数据同级，key 冲突时 `context` 覆盖）

旧写法无需修改；需要动态 token、租户 ID 时可直接传 `ref`，不必再包一层稳定闭包。

### `requestOptions.data` 注入规则

`requestOptions.data`（及 chat-helper `requestData.data`）按方法自动分流：

- POST/PUT/PATCH/DELETE → 合并进请求体
- GET/HEAD/OPTIONS → 合并进 query（`params`），不会写入 body
- `context` 不走 HTTP 分流，始终写入消息 `property.extra.context`

### 编程式渲染事件只用 emit

通过 `h()` + `render()` 渲染的组件，事件只用 emit，**不要在 props 中定义 `on*` 回调**，否则会导致同一事件触发两次。详见项目规则 `vue3-h-render-events.mdc`。

### `new-chat` vs `new-chat-created` 事件

AIHeader 新增会话成功后触发两个事件，职责不同：

| 事件 | 参数 | 触发时机 | 说明 |
|------|------|----------|------|
| `new-chat` | 无 | 每次点击新增按钮 | V1 兼容，仅通知"用户点了新增"，不携带数据 |
| `new-chat-created` | `(session: { sessionCode: string; sessionName?: string; createdAt?: string })` | `sessionBusinessManager.createNewSession()` 成功后 | 携带新会话信息，仅 V2 有 `sessionBusinessManager` 时触发 |

```vue
<!-- AIBlueking 中监听（事件会从 AIHeader 透传到 AIBlueking） -->
<AIBlueking
  @new-chat="handleNewChat"
  @new-chat-created="handleNewChatCreated"
/>

<script setup>
const handleNewChat = () => {
  // V1 兼容：仅知道用户点击了新增
};

const handleNewChatCreated = (session) => {
  // V2：拿到新会话的 sessionCode、sessionName、createdAt
  console.log('新会话:', session.sessionCode, session.sessionName);
};
</script>
```

> **注意**：当无 `sessionBusinessManager`（V1 模式）时，`new-chat-created` 不会触发。依赖此事件的业务需处理该情况。

### `addNewSession` 接受 `CreateSessionOptions`

`AIBluekingExpose.addNewSession` 签名为 `(options?: CreateSessionOptions) => Promise<void>`，不传参数则自动生成 sessionCode/name。`CreateSessionOptions` 包含 `sessionCode?`、`name?`、`isTemporary?`。

### Nimbus 自定义大小与位置

`nimbusSize` 保留 `'small' | 'normal' | 'large'`（40 / 48 / 56px），也可传像素直径（钳制 28–120，小数四舍五入）。`nimbusPosition` 按视口边缘定位：水平 `left` 优先于 `right`（缺省 `right: 16`），垂直 `top` 优先于 `bottom`（缺省 `bottom: 40`）；偏移严格校验数字 px、`'24px'`、`'20%'`。悬浮球仍只竖向拖拽，按展开态水平中心自动左/右贴边最小化；`resize` 保留竖向拖拽偏移，修改 `nimbusPosition` 重置偏移。Vue2 通过 `reactiveProps` 轻量桥接（不放 `deepWatchProps`，避免整树重挂）；Standalone 宿主更新请通过 `updateProps({ nimbusPosition: 新对象 })`。

### `beforeNimbusClick` 拦截 Nimbus 点击

`AIBluekingProps.beforeNimbusClick` 可拦截 Nimbus 悬浮球点击。返回 `false` 阻止默认 `showPanel`，返回 `true` 或不返回继续默认行为。支持 `async`。Vue2 wrapper 中此 prop 已加入 `deepWatchProps`，动态切换时会重新 mount 内部 Vue3 组件。

### 错误处理：ChatBot `@error` vs AIBlueking `@sdk-error`

两种模式的错误事件接口不同：

| 模式 | 事件 | 参数 | 说明 |
|------|------|------|------|
| ChatBot 独立模式 | `@error` | `(error: Error)` | 原始 Error 对象；默认同时弹 Message（`errorToast`，文案 `error.message`） |
| AIBlueking 集成模式 | `@sdk-error` | `{ apiName, code, message, data }` | 结构化错误数据；父层统一 toast，内嵌 ChatBot 关闭 toast 防双弹 |

**AIBlueking 不对外暴露 `@error` 事件**，所有错误统一通过 `@sdk-error` 输出。`apiName` 为 `'chat' | 'getAgentInfo' | 'init' | 'session' | 'share'`，另有可选 `action?`、`source?`（`'business' | 'http' | 'protocol'`）：

- `init` — 初始化（会话加载 / bootstrap）
- `getAgentInfo` — 拉取 Agent 信息失败
- `chat` — 流式对话（SSE onError、ChatBot 内部错误）
- `session` — 会话操作（切换 / 删除 / 重命名等）
- `share` — 分享确认失败

> **2.4.x 实测**：`code` 恒为 `-1`，HTTP 状态码要读 `(payload.data as { response?: { status?: number } })?.response?.status`；初始化阶段的 agent/info 失败与 401 都以 `apiName: 'init'` 上报；流中途的 AG-UI `RUN_ERROR` 由协议层渲染成一条失败的助手消息，**不**触发 `@sdk-error`。

```vue
<!-- ChatBot 独立模式 -->
<ChatBot url="/api/" @error="(err) => console.error(err)" />

<!-- AIBlueking 集成模式 -->
<AIBlueking url="/api/" @sdk-error="handleSdkError" />

<script setup>
const handleSdkError = ({ apiName, code, message, data, action, source }) => {
  if (apiName === 'init' || apiName === 'getAgentInfo') {
    // 初始化 / Agent 信息失败
  } else if (apiName === 'chat') {
    // 对话错误
  } else if (apiName === 'session') {
    // 会话操作失败（看 action：historySwitch / rename 等）
  }
};
</script>
```

#### `@error` 的触发范围（重要）

ChatBot 内部所有错误都汇聚到单一出口 `useErrorReporter`（`src/components/composables/use-error-reporter.ts`），覆盖两类来源：

1. **调用点 catch**：初始化、切换会话、发送消息、快捷指令、消息工具操作（重发 / 删除 / 反馈）、中断恢复、`updateAgentInfo`、停止生成，以及独立模式下 AGUI 流式协议的 `onError`。
2. **业务管理器失败事件**：`ChatBusinessManager` / `SessionBusinessManager` 的 `chat-error` / `receive-error` / `session-error` 经 `managerErrorBridge` 汇入同一出口，覆盖调用点没有 catch 的路径。

这个出口保证两件事：

- **参数一定是 `Error` 实例**。非 Error 的 reject（字符串、裸对象）会经 `toError()` 归一化，对象带 `message` 字段时取该字段作为 `error.message`。不要再假设 `@error` 可能收到字符串。
- **同一个错误只触发一次**。业务管理器普遍「emit 失败事件后 rethrow」，同一个 Error 实例会同时经桥接和调用点 catch 抵达，出口按实例去重。注意去重按**实例**而非 message，两次独立请求失败仍会触发两次。

仍有边界：纯 HTTP 层失败（既不在上述调用点，业务管理器也没包）不会触发 `@error`。要覆盖全部 HTTP 错误，用 AIBlueking 的 `@sdk-error`（内部注册了 `chatHelper.onError` 全局兜底），或自行对 `getChatHelper()?.onError(...)` 注册处理器。

**停止生成（`stopChat`）的行为**：接口成功才 emit `stop`，失败改为 emit `error`。此前失败会被静默吞掉并照常 emit `stop`，业务方无法感知；如果代码里依赖「`stop` 一定会触发」做收尾，需改为同时监听 `error`。

**`abortChat` vs `stopChat`（重要）**：

| API | 作用 | 何时调用 |
| --- | --- | --- |
| `abortChat()` | 仅断开前端 `chat_completion` SSE，**后端 agent 继续跑** | URL 变化 / 组件卸载 / 切会话 / 静默重连替换旧连接 |
| `stopChat(sessionCode)` | 通知后端真正停止生成；后端经 SSE 推 `RUN_ERROR`（用户已取消）后关流 | **仅用户主动点击停止**（`stopGeneration`） |

ChatBot 在 `url` / `chatHelper` 变化或卸载时只会 `abortChat()`，不会自动调 `stopChat`。
**`stopGeneration` 只调 `stopChat`，不断开 SSE**：前端 abort 会打乱后端 stop 时序。流由后端 `RUN_ERROR` 收尾；`RUN_ERROR` / `RUN_FINISHED` 均为终端事件，关流后不静默重连。

**点击停止立即封口（流世代封口）**：`stopChat` 在发停止请求前会同步封住当前流——本轮未完成消息收为 `Stop`（过程栏显示「已停止」，思考块显示「思考已停止」；尾段无助手正文——仅思考 / 工具调用或完全为空——时补一条 `status: error` 的「用户已取消」，与后端取消回写规则一致，带感叹号、过程栏显示「失败」），`isChatting` 立即变 `false`，且该连接后续 SSE 事件（正文、工具、思考、`MESSAGES_SNAPSHOT`、终端事件）全部被丢弃，不再触发静默重连；协议 `onDone` 在封口时同步触发一次，作为本轮唯一的 `receive-end`。注意：

- **不要在 `receive-end` 回调里整表 `getMessages` 刷新列表**，否则会把封口后服务端多生成的内容拉回来，封口失效。
- 同会话下一轮 `streamRequest(stream_mode: start)`（含发送、重发、HITL 恢复）会先等在途停止请求落定再开新流；`attach` 不等待。宿主无需自己串行化。排队期间 `isChatting` 为 `true`（仍显示停止按钮）；此时再 `stopChat` 只取消排队的 start、不重复发停止请求；`abortChat` 或切走会话也会作废排队的 start。
- 封口冻结的是点击瞬间的前端列表。后端取消生效前仍可能多生成并落库，**刷新/重进会话后内容可能比点击时更长**，以服务端为准。
- `ChatBusinessManager.isStopLoading` 已废弃（恒为 `false`）：停止不再有「正在停止」中间态。

### 助手过程状态栏与删除整轮（3.1.0-beta.1）

`MessageContainer` 给每一轮有内容的助手组加上过程状态栏（不导出）。生成中最后一组是「处理中」；终态看组内最后一条：`error` → 失败，`stop` → 已停止，`disabled` → 已禁用，其余已完成。终态且至少两条时默认只渲染最后一条，`#message` / `#default` 也只收到可见消息。`#group` 换掉整组后没有这栏。耗时从紧邻用户消息的 `createdAt` 算到组内最晚 `createdAt`，文案形如「已完成，耗时 2m2s」。

删除助手回复或用户消息时，ChatBot 用 `collectTurnMessages` / `collectTurnMessagesByAnchor` 收集整轮再 `deleteMessages`。锚点对不上唯一一轮则放弃。`deleteMessages` 请求体只有用户消息 id。

模型 `description` 去空白后非空时，选项 hover 约 300ms 出纯文本气泡，复用外层 tippy 的 `appendTo` / `placement` / `zIndex`。

### 侧栏内建「执行情况」Tab 已下线（chat-x 3.0.0）

常驻默认 Tab 是「文件产物」（`order: -1`，`loadOnSelect: false`，不走 `getSideRenderComponent` / `onCustomTabChange`）。`executionTabVisible` 仍在 ChatBot / AIBlueking props 里并被透传，`ChatContainer` 不读取，设置无效。`useMessageGroup` 不再接收 `keyword`，也不再返回 `executionGroups`。对话流标题栏的执行统计、失败节点重试 / 跳过仍在。文档站示例依赖 npm 2.4.1，示例里还有执行情况 Tab。

### `#headerLeft` 插槽自定义 Header 左侧

AIBlueking 的 Header 区域分为 `.left-section`（logo + 标题 + 更多）和 `.right-section`（工具栏图标），两者之间提供 `#headerLeft` 插槽，用于在标题右侧、工具栏左侧插入自定义内容（如标签、状态指示器、自定义按钮）。

**Vue3 用法：**

```vue
<AIBlueking :url="apiUrl">
  <template #headerLeft>
    <span class="pro-tag">Pro</span>
  </template>
</AIBlueking>
```

**Vue2 用法：**

Vue2 的 `createElement` 产生的是 Vue2 VNode，无法被内部 Vue3 应用渲染。需使用包导出的 `h` 函数：

```javascript
import AIBluekingV2, { h } from '@blueking/ai-blueking/vue2';

// 在 template 中使用 scoped slot
<AIBluekingV2 :url="apiUrl">
  <template #headerLeft>
    <span class="pro-tag">Pro</span>
  </template>
</AIBluekingV2>

// 或在 render 函数中使用 h()
render(h2) {
  return h2(AIBluekingV2, {
    props: { url: apiUrl },
    scopedSlots: {
      headerLeft: () => h('span', { class: 'pro-tag' }, 'Pro'),
    },
  });
}
```

**插槽链路**：`AIBlueking #headerLeft` → `AIHeader #headerLeft`，无 slot props。

### `#headerActions` 插槽自定义右侧工具栏图标

`#headerActions` 插在 `.right-section` 内部：会话类操作（新增 / 历史 / 转人工）之后、窗口控制（压缩 / 关闭 / 侧栏）之前。与 `showHistoryIcon` 独立——隐藏内置历史时仍可只留自定义图标。

**Vue3 用法：**

```vue
<AIBlueking :url="apiUrl" :show-history-icon="true">
  <template #headerActions>
    <i class="bkai-icon" @click="onCustomAction">
      <!-- 自定义 svg / 图标字体 -->
    </i>
  </template>
</AIBlueking>
```

**Vue2 用法：** 与 `#headerLeft` 相同，使用包导出的 `h` 或 template scoped slot，插槽名为 `headerActions`。

**插槽链路**：`AIBlueking #headerActions` → `AIHeader #headerActions`，无 slot props。子节点带 `bkai-icon` 时套用 Header 工具栏 20px / hover 样式。

**右侧工具栏顺序**（对齐设计稿）：`新增` → `历史` → `转人工` → `#headerActions` → `压缩` → `关闭` → 竖线分隔 → `侧栏展开/收起`。

**约束**：
- 插槽内容应保持简洁（推荐单行），避免破坏 Header 高度（48px）和拖拽交互
- 插槽内容不可见时（如条件渲染）不影响 Header 布局
- 不要用 `#headerLeft` 塞工具栏图标，它不在 `.right-section` 内

### 自定义消息渲染 (v2.1.4+)

AI 输出中嵌入图表、表单、iframe 等任意自定义组件。核心流程：

1. AI 回复中使用 ` ```custom-component ` 代码块输出 JSON 数据
2. `parseCustomBlocks()`（从 `@blueking/ai-blueking` 导出）解析为 `ContentBlock[]`
3. `CustomMessageRenderer` 根据 `block.data.type` 分发到业务组件

```vue
<ChatBot :url="apiUrl">
  <template #message="{ message }">
    <CustomMessageRenderer :message="message" />
  </template>
</ChatBot>
```

> 完整实现代码（ChartWidget / IframeWidget / FormWidget / 扩展指南 / Prompt 指南）见 [自定义消息渲染](references/custom-message-rendering.md)。

### HITL 人机协同（v2.2+）

Agent 可在流式执行中**中断**，把控制权交回用户，处理后再**恢复**。三类场景：

| 场景 | 中断/操作 | UI |
|------|-----------|----|
| 工具审批 | `InterruptReason.AIDevToolApproval` | 审批卡片（会话流内） |
| 用户提问 | `InterruptReason.UserQuestion` | 提问浮层（输入框上方） |
| 流程节点失败 | `FlowNodeRetry` / `FlowNodeSkip` | 节点重试/跳过按钮 |

**ChatBot / AIBlueking 开箱即用**，无需额外代码。唯一注意点是上面的 `#message` 插槽必须透传 `onInterruptResume`。原子组件模式需自行把 `onInterruptResume` 接到 `MessageContainer`，并用 `agent.streamRequest` / `agent.userOperationStreamRequest` 实现恢复。

- 恢复统一入口：chat-x 的 `OnInterruptResume = (payload: InterruptResume, interrupt?) => Promise<void> | void`
- 底层原语：chat-helper 的 `agent.streamRequest({ sessionCode, resume })` 与 `agent.userOperationStreamRequest(sessionCode, operation, payload)`
- HITL / 新发送默认 `streamMode: 'start'`；刷新、切会话、静默重连走 `resumeStreamingChat`（`stream_mode=attach`），详见 [chat-helper SDK API](references/chat-helper-api.md#streamrequest)
- chat-helper **没有** `onInterruptResume` 方法（它只提供原语 + `IResume` 结构）；统一回调在 chat-x/ai-blueking 层

> 完整协议、组件、集成示例（含用户「直接在输入框作答」旁路、流程节点重试/跳过、只读回显）见 [HITL 人机协同](references/hitl.md)。

### 渲染模式 `renderMode`（chat / share / test）

`RenderMode`（从 `@blueking/chat-x` / `@blueking/ai-blueking` 导出）控制整体交互形态，AIBlueking / ChatBot / ChatContainer 均支持（ChatContainer 为 v-model）：

| 值 | 说明 |
|----|------|
| `RenderMode.Chat`（默认） | 正常对话 |
| `RenderMode.Share` | **只读分享态**：隐藏输入与交互元素、禁用审批取消、流程节点仅保留「详情」。这是「分享态开放流程智能体查看能力」的实现方式 |
| `RenderMode.Test` | 测试态：隐藏 `share` 工具 |

`renderMode` 是现代分享方案，**取代**了手动切换 `enableSelection` 的旧写法（`enableSelection` 仍用于「多选消息以生成分享链接」的选择动作，二者职责不同）。字号主题（`size: 'normal' | 'small'`）已在 `AIBlueking` / `ChatBot` / `ChatContainer` 全链路透传。

### 消息时间（≥ v2.2.3）

对话区默认在工具栏旁展示 `createdAt`，无需开关：

- **用户消息**：工具栏左侧，取该条 `createdAt`
- **AI 回复组**：工具栏右侧，取组内最后一条带 `createdAt` 的消息（本轮完成时间）；`reasoning` / `activity` 不单独展示
- **四档格式**：今天 `12:00` / 昨天 `昨天 12:00` / 今年内 `3-12 12:00` / 跨年 `2025-3-12 12:00`（时分补零、月日不补零；分档与展示取同一时区日历日）
- **时区**：`timezone` 为 IANA 名（如 `Asia/Shanghai`）。`MessageTime` 优先用自身 props，否则读 `injectGlobalConfig().timezone`（由 `ChatContainer` 注入），都未配置时按浏览器时区；非法时区名回退浏览器时区
- **数据**：历史消息 REST `created_at` → `IMessage.createdAt`；本轮流式用 `RUN_FINISHED.timestamp` 转 ISO 后补上（已有时间不覆盖）；无值不渲染

详见 [ChatBot API](references/chatbot-api.md) 与 [chat-x 组件 API](references/chat-x-api.md)。

### 消息顶层折叠（`enableMessageCollapse`）

`AIBlueking` / `ChatBot` 透传至 `ChatContainer`，默认 `true`，与 chat-x 一致：

- `true`：终态折叠本轮展示起点之前的过程消息，并展示过程状态栏（处理中 / 已完成 / 失败 / 已停止 / 已禁用及耗时）
- `false`：所有轮次（含分享模式）完整展示，整个过程状态栏不渲染
- 工具栏、思考块等消息内部折叠不受影响；动态改回 `true` 会恢复折叠、状态栏和耗时

```vue
<AIBlueking url="/api/" :enable-message-collapse="false" />
<ChatBot url="/api/" :enable-message-collapse="false" />
```

Vue2 的 `AIBluekingV2` / `ChatBotV2` 均已注册该 prop，默认 `true`。

### 模型选择（Model Select，≥ v2.2.2）

默认 `enableModelSelect: true`。初始化并行拉取 `GET llms/`；列表非空时在输入区展示 ModelSelector。

```vue
<!-- 默认开启 -->
<AIBlueking url="/api/" />

<!-- 关闭 -->
<ChatBot url="/api/" :enable-model-select="false" />

<!-- 外部列表（跳过内部拉取） -->
<ChatBot url="/api/" :models="myModels" />
```

**关键语义**：

| 规则 | 说明 |
| --- | --- |
| 展示 | `enableModelSelect !== false` 且列表非空 |
| 选中值 | UI 绑定 `llm_name`；发送传 `llm_code`（`agent.chat` 第 6 参） |
| 跟随 session | 切换历史会话时，用 `session.model` 同步 ModelSelector（命中列表时） |
| 写回 | 用户切换模型 → `ModelSelectionManager.persistSessionModel`（`session.model` 唯一写回出口） |
| 思考深度 | 模型 `property.reasoning` 非空时，hover 卡片调档。进入会话用 `effectiveReasoningEffort` 回显；改档防抖后单独 `updateReasoningEffort`（不要和 `model` 同一次提交）。小鲸每轮 `chat` 第 7 参传当前档，未选时用模型 `default_effort`，不支持则 `null`。HITL 恢复（`userOperationStreamRequest` 第 6 参、`pollResumeSession` 第 3 参、`streamRequest({ reasoningEffort })`）同样经 `ChatBusinessManager.resolveChatReasoningEffort()` 显式传入，不读会话缓存。≥ 3.1.1：档位 `none` 回显「关闭思考」；下拉默认 `bottom-end`，可用 `tippyOptions.placement` 覆盖 |
| 新建 | **所有建会话路径**（含初始化 `loadRecentSession`）统一经 `resolveModelForSession`：优先当前选中 / preferred，校验落在可用列表内；`enableModelSelect=false` 时不强制写 model |
| 空列表 | 启用模型选择但无可用模型 → 抛 `ModelUnavailableError`，阻断建会话并上报 `sdk-error`（`apiName: session`） |
| 首次 / 兜底 | `session.model` 命中列表 → 选中；空/未知且无有效选中 → `property.default` / 首项 |
| 附件按钮 | 常驻开启；不再跟随 `support_vision` 或快捷指令 `supportUpload.vision` |

编排入口：`ModelSelectionManager`（`models` / `selectedLlmCode` / `resolveModelForSession` / `persistSessionModel`）。
AIBlueking 创建实例并注入内嵌 ChatBot（`modelSelectionManager` prop），外壳层与聊天层共享同一份选中状态。
`ChatBusinessManager` / `SessionBusinessManager` 均委托该管理器，不再各自持有模型状态。
SDK：`agent.getLlms()` → `agent.models`（含 `property.reasoning`）；热切换 `agent.chat(..., property, llm_code, reasoningEffort)`。思考深度写会话用 `session.updateReasoningEffort(sessionCode, effort | 'default')`，不要放进 `updateSession`。自定义请求参数（如 `temperature`）走 `config.data`，**不要**把 `model` 塞进 `config.data`。

## 参考资源

- [ChatBot 组件 API](references/chatbot-api.md) — Props / Events / Slots / Expose、两种模式区别、初始化流程
- [架构设计原则](references/architecture.md) — 分层架构、数据流、职责边界、Composable 依赖图、开发检查清单
- [chat-x 组件 API](references/chat-x-api.md) — ChatContainer / ChatInput / MessageContainer、`useMessageGroup`、枚举与 `IToolBtn`
- [chat-helper SDK API](references/chat-helper-api.md) — agent / session / message 模块方法、AGUIProtocol、类型定义
- [集成模式与示例](references/integration-patterns.md) — 各场景完整代码示例、包导出、常见任务速查；含 [嵌入式业务 Header](references/integration-patterns.md#嵌入式-chatbot业务-header--侧栏开关)
- [内部开发模式](references/development-patterns.md) — Manager 使用、工具操作处理、文件上传、chatHelper 进阶用法
- [测试指南](references/testing.md) — 测试配置、Mock 工厂、withSetup 模式、编写示例
- [自定义消息渲染](references/custom-message-rendering.md) — 图表/表单/iframe 自定义组件、parseCustomBlocks、扩展指南
- [HITL 人机协同](references/hitl.md) — 中断/恢复协议、工具审批、用户提问、流程节点重试跳过、`onInterruptResume` 契约、只读回显
- [Playground 实例索引](references/playground-examples.md) — 两套 playground 的**可运行真实代码**索引；HITL、侧栏自定义、自定义消息等「照着写」的权威参考
- [常见问题](references/faq.md) — FAQ 和问题排查

> 💡 **本 Skill 自包含**，无需仓库即可使用——HITL 插槽接线、中断数据结构、侧栏自定义契约等关键示例均已内联在各 reference 文档中。**若能访问源码仓库**，`packages/ai-blueking/playground`（集成层）与 `packages/chat-x/playground`（组件层）另有可运行的完整示例，见 [Playground 实例索引](references/playground-examples.md)。
