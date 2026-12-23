---
name: ChatInput 聊天输入框
slug: chat-input
kind: component
domain: input
description: 聊天输入区，组合富文本输入、统一菜单（@ / \ 与 + 号）、快捷指令、附件、引用、发送/停止等交互。
aiSummary: >
  聊天输入区，组合富文本输入、统一菜单、快捷指令、附件、引用、发送/停止等交互。
  menuSources 提供业务菜单项。加号菜单根据 features.fileUpload 和 goalComposer 分别添加文件和目标入口。
  源码位置：src/components/chat-input/chat-input.vue。
relatedComponents:
  - slug: ai-slash-input
    relation: 内部富文本编辑区，负责触发符识别与标签插入
  - slug: input-menu-panel
    relation: 输入框正上方的统一菜单面板
  - slug: add-menu-btn
    relation: 左下角 + 号，唤起聚合菜单
  - slug: mention-tag
    relation: 菜单选中的资源以标签形式嵌入编辑器
  - slug: model-selector
    relation: 传入 models 后在发送按钮左侧默认展示模型选择器
  - slug: shortcut-btns
    relation: 底部附件区默认展示的快捷指令列表
  - slug: cite-content
    relation: 消息引用区展示选中的上下文片段
  - slug: chat-container
    relation: 顶层聊天布局中作为输入区子组件
sinceVersion: 1.0.0
---

<script lang="ts" setup>
  import { ref } from 'vue'
  import ChatInputComp from '../../../src/components/chat-input/chat-input.vue'

  const inputBasic = ref('');
  const inputCite = ref('');
  const inputPlaceholder = ref('');
  const inputStreaming = ref('');
  const inputSteer = ref('改成 ToC 口径');
  const inputBlocked = ref('这条消息暂时不能发送');
  const inputShortcut = ref('');
  const inputUpload = ref('');
  const inputSlot = ref('');
  const inputModel = ref('');
  const selectedModelId = ref('GPT-4');

  // 统一菜单数据源：同一份数组按 type 分发到 / @ \ 与 + 号
  const menuSources = [
    { id: 'translate', type: 'skill', name: '翻译', description: '把选中的文本翻译成目标语言' },
    { id: 'summarize', type: 'skill', name: '总结' },
    { id: 'database-server', type: 'mcp', name: 'database-server' },
    { id: 'weather', type: 'tool', name: '天气查询', description: '按城市查询实时天气' },
    { id: 'kb-api', type: 'knowledgebase', name: 'API 接口文档' },
    { id: 'kb-spec', type: 'knowledgebase', name: '开发规范手册' },
    { id: 'output-1', type: 'artifact', name: '巡检报告.pdf' },
    { id: 'prompt-article', type: 'prompt', name: '写文章', content: '帮我写一篇关于 {topic} 的文章' },
  ];

  const models = [
    { id: 1, llm_name: 'GPT-4', property: { support_thinking: true } },
    { id: 2, llm_name: 'Claude 3', property: { support_thinking_quick: true } },
    { id: 3, llm_name: 'DeepSeek', property: { support_vision: true } },
  ];

  const handleModelChange = (model) => {
    console.log('模型切换:', model);
  };

  const citeContent = ref('Vue 3 的 Composition API 提供了更灵活的逻辑组织方式，能够更好地进行代码复用和类型推断。');
  const interruptTip = '当前会话有 1 个待审批单，如需继续，请先取消审批';

  const handleSendMessage = async (value, docSchema) => {
    console.log('发送消息:', value, docSchema);
  };

  const handleStopSending = async () => {
    console.log('停止发送');
  };

  const handleUploadDemo = async (files) => {
    return files.map(file => ({ download_url: URL.createObjectURL(file) }));
  };

  const shortcuts = [
    { id: 'translate', name: '翻译' },
    { id: 'explain', name: '解释代码' },
    { id: 'summarize', name: '总结' },
  ];
</script>

# ChatInput 聊天输入框

> **能力域**：输入交互

## 源码事实

- **源码位置**：`src/components/chat-input/chat-input.vue`
- **能力说明**：聊天输入区，组合富文本输入、统一菜单、快捷指令、附件、引用、发送/停止等交互。
- **菜单数据源唯一**：`menuSources` 一份数组按 `type` 分发到 `/`、`@`、`\` 三个触发符与左下角 + 号，组件内部不再区分 `skills` / `prompts` / `resources`。

## 组件结构

```
ai-chat-input-container（padding: 0 16px 16px）
├── slot#top（框体外顶部）
├── slot#interrupt（框体外顶部，位于 top 之后）
├── slot#panel（提供时隐藏常规输入区，保留原草稿）
└── chat-input-wrapper（宽度 168px ~ 1000px）
    └── InputMenu（vue-tippy 挂到输入框，菜单激活且有条目时展开；面板在 body，框体上方 8px、与框体等宽）
        └── chat-input（框体，min-height 110px，max-height 由 inputMaxHeight 控制）
            ├── slot#input-header（默认：cite 非空时渲染 CiteContent）
            ├── slot#files（默认：有上传文件时渲染 FileContent）
            ├── AiSlashInput（富文本编辑区，默认保持 4 行高度）
            └── InputAttachment（底部工具栏，固定 32px 高）
                ├── slot#default → 隐藏 file input + AddMenuBtn（+ 号）+ 分隔线 + GoalTag + slot#attachment
                ├── slot#before-send → slot#model-selector（默认 ModelSelector）
                └── slot#send-icon（默认：发送 / 停止图标）
```

> `slot#attachment` 只替换快捷指令区，`AddMenuBtn` 在其外部，使用该插槽不会移除 + 号。`slot#send-icon` 替换发送区；未传入时仍用默认发送 / 停止图标。自定义该插槽时需自行处理禁用，作用域参数 `sendDisabledTip` 为上传中 / 失败等拦截文案。

## 基础用法

```vue
<template>
  <ChatInput
    v-model="inputValue"
    :menu-sources="menuSources"
    :message-status="messageStatus"
    :on-send-message="handleSendMessage"
    :on-stop-sending="handleStopSending"
  />
</template>

<script setup lang="ts">
  import { ref } from 'vue';
  import { ChatInput, MessageStatus, type IInputMenuItem, type TagSchema } from '@blueking/chat-x';

  const inputValue = ref('');
  const messageStatus = ref(MessageStatus.Complete);

  const menuSources: IInputMenuItem[] = [
    { id: 'translate', type: 'skill', name: '翻译', description: '把选中的文本翻译成目标语言' },
    { id: 'database-server', type: 'mcp', name: 'database-server' },
    { id: 'weather', type: 'tool', name: '天气查询' },
    { id: 'kb-api', type: 'knowledgebase', name: 'API 接口文档' },
    { id: 'prompt-article', type: 'prompt', name: '写文章', content: '帮我写一篇关于 {topic} 的文章' },
  ];

  const handleSendMessage = async (content: string, docSchema: TagSchema) => {
    // content：纯文本字符串（无文件时）或 InputContent[] 数组（有文件时）
    // docSchema：当前编辑器文档，含标签结构，可持久化用于回显
    messageStatus.value = MessageStatus.Streaming;
    // ... 发送 AI 请求
    messageStatus.value = MessageStatus.Complete;
  };

  const handleStopSending = async () => {
    messageStatus.value = MessageStatus.Stop;
  };
</script>
```

**渲染效果**（输入 `/` `@` `\` 或点击左下角 + 号唤出菜单）

<div class="demo">
  <ChatInputComp
    v-model="inputBasic"
    message-status="complete"
    :menu-sources="menuSources"
    :on-send-message="handleSendMessage"
    :on-stop-sending="handleStopSending"
  />
</div>

## 统一菜单（menuSources）

### 触发方式与分组

菜单面板固定展示在输入框**正上方**并与输入框等宽（不跟随光标），最大高度 400px，超出滚动。四种触发方式共用同一份 `menuSources`，各自展示的分组不同：

| 触发方式         | 分组顺序                                                       | 说明                                       |
| ---------------- | -------------------------------------------------------------- | ------------------------------------------ |
| `/`              | Skill、MCP、工具                                               | 智能体能力                                 |
| `@`              | 知识库、会话产物                                               | 可引用的上下文资源                         |
| `\`              | Prompt                                                         | 提示词模板                                 |
| + 号（`plus`）   | 添加、Skill、MCP、工具、知识库、会话产物、Prompt               | 聚合全部分组，「添加」组下方有分隔线       |

分组与 `type` 的对应关系：

| 分组标题   | 覆盖的 `type`              | 备注                                             |
| ---------- | -------------------------- | ------------------------------------------------ |
| 添加       | `file`、`goal`             | 组件内置项，只出现在 + 号菜单                    |
| Skill      | `skill`                    | 插入后序列化为 `/<id>`                           |
| MCP        | `mcp`                      |                                                  |
| 工具       | `tool`                     |                                                  |
| 知识库     | `knowledgebase`、`doc`     | 后端两种历史命名合并为一个分组                   |
| 会话产物   | `artifact`                 | 无数据时不展示该分组                             |
| Prompt     | `prompt`                   | 选中后整体替换输入框内容                         |

### 关键行为

- **过滤**：触发符之后输入的文本作为关键字，按 `name` 不区分大小写包含匹配。+ 号菜单的关键字取「唤起时光标位置 → 当前光标」之间的文本。
- **折叠**：每个分组默认展示 `menuGroupItemLimit`（默认 4）条，超出折叠为「更多 +N」，点击展开；关键字或触发方式变化后折叠状态重置。
- **去重**：已插入编辑器的标签按 `type:id` 从候选中剔除，不会重复出现。
- **空面板不弹出**：初始化或搜索后没有任何匹配条目时，面板不会展示。空分组也不会被算进结果（见 [InputMenuPanel](/components/input/input-menu-panel)）。
- **内置「文件」项**：`features.fileUpload` 为 `true` 时注入，**不要**写进 `menuSources`。选中后唤起隐藏文件选择器并走 `onUpload`；`accept` 与入队校验见 [文件上传](#file-upload)。
- **内置「目标」项**由 `goalComposer` 控制。选择后保留输入、附件和快捷指令。`goalComposer.selected` 控制标签，`goalComposer.submit` 决定本次提交是否交给目标回调。已有目标时直接补充仍走 `onSendMessage`，详见[目标模式](/components/setup/goal-mode)。
- **+ 号显隐**取决于文件上传、目标入口和可用的菜单项。三者中任意一项可用就显示。例如，未提供 `goalComposer` 且同时关闭 `features.fileUpload` 和 `features.promptMenu` 时，仅含 `prompt` 的列表会隐藏 + 号，含 `skill` 等其他资源的列表仍会显示 + 号。
- **选中动作**：`prompt` 整体替换输入框内容（取 `content`，缺省取 `name`）；`file` 唤起文件选择器；其余类型插入资源标签并补一个空格。

```vue
<template>
  <ChatInput
    :model-value="inputValue"
    :menu-sources="menuSources"
    :menu-group-item-limit="6"
    :message-status="messageStatus"
    :on-send-message="handleSendMessage"
    @update:model-value="handleModelValueUpdate"
  />
</template>

<script setup lang="ts">
  import { ref } from 'vue';
  import { ChatInput, MessageStatus, type IInputMenuItem, type TagSchema } from '@blueking/chat-x';

  const inputValue = ref<string | TagSchema>('');

  const handleModelValueUpdate = (value: string | TagSchema, selectedResourceList: IInputMenuItem[]) => {
    inputValue.value = value;
    // selectedResourceList 为当前编辑器内已插入的菜单条目（能在 menuSources 中反查到的部分）
    console.log('已选资源:', selectedResourceList);
  };
</script>
```

> `v-model` 仍可用（Vue 自动绑定第一个参数）；需要 `selectedResourceList` 时改用 `@update:model-value` 显式监听。

### 图标

在 `item.icon` 传入业务自己的 Vue 组件或图片 URL，菜单项和选中后的输入框标签会显示同一图标。PNG 等静态资源可以直接传打包工具导入的 URL，无需在 chat-x 注册图标。

图片 URL 会随标签保存。恢复草稿时，输入框按 `type` 和 `id` 从当前菜单数据源查找 Vue 图标组件。没有对应组件时使用标签保存的图片 URL，无可用图片时由 [ResourceIcon](/components/helper/resource-icon) 按类型显示默认图标。

### 自定义菜单项内容

`ChatInput` 和 `ChatContainer` 均支持 `#menu-item="{ item, active }"`。插槽替换菜单行的名称区域，默认显示 `item.name`。`active` 表示键盘导航当前高亮的条目。菜单继续处理图标、点击、键盘选择和禁用状态。搜索和选中标签仍使用 `item.name`。

```vue
<script setup lang="ts">
  import { ref } from 'vue';
  import { ChatInput, type IInputMenuItem, type TagSchema } from '@blueking/chat-x';
  import LogSearchIcon from './LogSearchIcon.vue';
  import reportIconUrl from './report.png';

  const draft = ref<string | TagSchema>('');
  const menuSources: IInputMenuItem[] = [
    { id: 'logs', type: 'tool', name: '日志检索', icon: LogSearchIcon, description: '按关键字查询服务日志' },
    { id: 'report', type: 'tool', name: '生成报表', icon: reportIconUrl },
  ];
</script>

<template>
  <ChatInput v-model="draft" :menu-sources="menuSources">
    <template #menu-item="{ item }">
      {{ item.name }}
      <small v-if="item.description">（{{ item.description }}）</small>
    </template>
  </ChatInput>
</template>
```

### 发送后的文本形态

标签在发送文本中按类型序列化：`skill` 输出 `/<id>`，其余类型输出 `@<name>`。因此 `skill` 的 `id` 需要是后端可识别的编码。

## 从 skills / prompts / resources 迁移

旧版三个数据源与 `AiSkillList` / `AiPromptList` / `AiSlashMenu` 三个菜单组件已移除，统一为 `menuSources`：

| 旧 API                                   | 新写法                                                                              |
| ---------------------------------------- | ----------------------------------------------------------------------------------- |
| `skills: ISkillListItem[]`               | `menuSources` 中 `type: 'skill'`；`skill_code` → `id`，`skill_name` → `name`         |
| `prompts: string[]`                      | `type: 'prompt'`；`name` 为菜单展示名，`content` 为插入正文                          |
| `resources: IAiSlashMenuItem[]`          | `type` 取 `tool` / `mcp` / `knowledgebase` / `doc` / `artifact`                      |
| `resources` 中的 `type: 'shortcut'`      | 不再进入菜单，快捷指令走 `shortcuts` + `shortcutId`                                  |
| `ISkillListItem` / `IAiSlashMenuItem`    | 统一为 `IInputMenuItem`（`resourceTypeMap`、`ResourceType` 一并移除）                |
| `\` 唤出 Prompt、`/` 唤出 Skill          | 触发符不变，`@` 新增「会话产物」分组，并新增 + 号聚合菜单                            |

```typescript
// 旧
const skills = [{ skill_code: 'translate', skill_name: '翻译', description: '翻译文本', icon: '' }];
const prompts = ['帮我写一篇关于 {topic} 的文章'];
const resources = [{ id: 'tool1', name: '天气查询', type: 'tool', icon: '' }];

// 新
const menuSources: IInputMenuItem[] = [
  { id: 'translate', type: 'skill', name: '翻译', description: '翻译文本' },
  { id: 'prompt-article', type: 'prompt', name: '写文章', content: '帮我写一篇关于 {topic} 的文章' },
  { id: 'tool1', type: 'tool', name: '天气查询' },
];
```

## 占位符

未传 `placeholder` 时，组件按功能开关过滤后的菜单类型生成提示行。关闭 `features.promptMenu` 会移除 Prompt 提示，最后一行始终保留。

```
输入 "/" 唤出 Skill，工具，MCP        // menuSources 含 skill / tool / mcp 任一
输入 "@" 唤出会话产物，知识库          // 含 knowledgebase / doc / artifact 任一
输入 "\" 唤出 Prompt                  // 含 prompt
通过 Shift + Enter 进行换行输入        // 始终显示
```

显式传入 `placeholder`（含空字符串）时完全覆盖上述文案，支持用 `\n` 换行。

<div class="demo">
  <ChatInputComp
    v-model="inputPlaceholder"
    message-status="complete"
    placeholder="你好，我是 AI 小鲸！&#10;输入 / 唤出 Skill&#10;输入 @ 唤出知识库&#10;按 Shift + Enter 换行"
    :menu-sources="menuSources"
    :on-send-message="handleSendMessage"
    :on-stop-sending="handleStopSending"
  />
</div>

## 发送状态（messageStatus）

`messageStatus` 控制底部按钮渲染，但**输入框为空且没有附件时始终置灰禁用**（生成中的停止按钮除外），无论传入什么值。

| `messageStatus`                      | 有内容或已有附件                                       | 空且无附件               |
| ------------------------------------ | ------------------------------------------------------ | ------------------------ |
| `complete` / `stop` / `error`        | 蓝色发送按钮，点击触发 `onSendMessage`                 | 灰色禁用                 |
| `streaming` / `pending` / `fetching` | 蓝色停止按钮（Loading 图标），点击触发 `onStopSending` | 蓝色停止按钮（仍可点击） |
| `disabled`                           | 灰色禁用，点击无效                                     | 灰色禁用                 |

内部由 `messageState` 计算：`pending` / `streaming` / `fetching` / `stop-loading` 默认直接沿用传入状态；否则**已有上传附件即视为可发送**（纯附件消息无需文字）；再否则输入为空或仅空白字符时强制为 `disabled`。默认情况下，`fetching` 时按 Enter **不会**触发发送，避免请求中重复提交。

`features.stopGeneration` 默认为 `true`。关闭时隐藏停止按钮，包括运行中目标的暂停入口，不会自动允许发送。

开启 `features.sessionSteer` 后，`streaming` / `pending` / `fetching` 且输入框有文字或附件时，`messageState` 会切成 `complete`，右下角变成发送按钮，点击或回车时，普通补充走 `onSendMessage`，待提交的目标操作走 `goalComposer.submit`。清空输入后，若允许停止则恢复停止按钮。`stop-loading` / `disabled` 即使有内容也保持停止，不发送。停止态与可改道态集合抽到 `send-status.ts`（`STOP_MESSAGE_STATUSES` / `STEERABLE_MESSAGE_STATUSES` / `isComposerSendBlocked`），与 [ChatContainer](/components/setup/chat-container) 失败改道重试按钮共用同一套门控。

<div class="demo">
  <p style="margin: 0 0 4px; font-size: 12px; color: #979ba5;">messageStatus = "streaming"，显示停止按钮（无论输入框是否为空）</p>
  <ChatInputComp
    v-model="inputStreaming"
    message-status="streaming"
    :on-send-message="handleSendMessage"
    :on-stop-sending="handleStopSending"
  />
</div>

<div class="demo">
  <p style="margin: 0 0 4px; font-size: 12px; color: #979ba5;">features.sessionSteer + streaming：有内容时显示发送按钮</p>
  <ChatInputComp
    v-model="inputSteer"
    message-status="streaming"
    :features="{ sessionSteer: true }"
    :on-send-message="handleSendMessage"
    :on-stop-sending="handleStopSending"
  />
</div>

### onSendMessage 第三参数 options（UserQuestion 上下文）

`ChatInput` 自身调用 `onSendMessage` 时只传前两个参数。当组件被 [ChatContainer](/components/setup/chat-container) 包裹且存在待回答 `UserQuestion` 中断时，容器会在用户点击发送时注入第三个参数：

| 字段        | 类型              | 说明                                                             |
| ----------- | ----------------- | ---------------------------------------------------------------- |
| `interrupt` | `Interrupt`       | 当前激活的 `UserQuestionInterrupt`                               |
| `payload`   | `InterruptResume` | skip resume（`status: 'cancelled'`，`payload.answers` 为空数组） |

此场景下容器**不会**自动清空 `modelValue`，业务侧需在 `onSendMessage` 内自行处理消息发送与 `resumeAgent` 的先后顺序。结构化作答仍通过 `UserQuestionCard` → `onInterruptResume` 完成。

```typescript
const handleSendMessage = async (
  content: UserMessage['content'],
  docSchema: TagSchema,
  options?: { interrupt?: Interrupt; payload?: InterruptResume },
) => {
  if (options?.interrupt && options?.payload) {
    await resumeAgent({ interruptId: options.interrupt.id, resume: options.payload });
    return;
  }
  await sendMessage(content, docSchema);
};
```

### sendDisabledTip（业务阻塞发送）

需要临时阻止发送但仍允许输入时传入 `sendDisabledTip`：置灰发送按钮、按钮 tooltip 展示该文案，并拦截点击发送、Enter 发送与 `triggerSendMessage()`。

<div class="demo">
  <ChatInputComp
    v-model="inputBlocked"
    message-status="complete"
    :send-disabled-tip="interruptTip"
    :on-send-message="handleSendMessage"
    :on-stop-sending="handleStopSending"
  >
    <template #interrupt>
      <div style="width: 100%; max-width: 1000px; padding: 6px 8px; margin-bottom: 6px; font-size: 12px; line-height: 20px; color: #4d4f56; background: #f0f5ff; border: 1px solid #a3c5fd; border-radius: 4px;">
        {{ interruptTip }}
      </div>
    </template>
  </ChatInputComp>
</div>

## 引用消息（v-model:cite）

通过 `v-model:cite` 绑定引用内容，引用区显示在编辑器上方，用户可点击关闭取消引用。发送时引用内容需自行读取 `cite` 变量，`onSendMessage` 的 `content` 不包含它。

```vue
<template>
  <ChatInput
    v-model="inputValue"
    v-model:cite="citeContent"
    :message-status="messageStatus"
    :on-send-message="handleSendMessage"
  />
</template>

<script setup lang="ts">
  const handleSendMessage = async (content: string) => {
    console.log('引用内容:', citeContent.value);
    citeContent.value = ''; // 发送后自行清空
  };
</script>
```

<div class="demo">
  <ChatInputComp
    v-model="inputCite"
    v-model:cite="citeContent"
    message-status="complete"
    :menu-sources="menuSources"
    :on-send-message="handleSendMessage"
    :on-stop-sending="handleStopSending"
  />
</div>

## 快捷指令

`shortcuts` 传入列表，底部工具栏展示快捷指令按钮；`shortcutId` 控制选中态：

- `shortcutId` 为空 → 显示全部快捷指令按钮
- `shortcutId` 命中某个 `shortcut.id` → 收起列表，显示已选指令 + 关闭图标

```vue
<template>
  <ChatInput
    v-model="inputValue"
    :shortcuts="shortcuts"
    :shortcut-id="selectedShortcutId"
    :on-send-message="handleSendMessage"
    @select-shortcut="selectedShortcutId = $event.id"
    @delete-shortcut="selectedShortcutId = ''"
  />
</template>
```

<div class="demo">
  <ChatInputComp
    v-model="inputShortcut"
    message-status="complete"
    :menu-sources="menuSources"
    :shortcuts="shortcuts"
    :on-send-message="handleSendMessage"
    :on-stop-sending="handleStopSending"
  />
</div>

## 文件上传 {#file-upload}

`features.fileUpload` 默认 `true`。附件入口有三条路径：**+ 号菜单的「文件」项**、**拖拽到输入框**、**粘贴（Ctrl+V）**。`type: 'file'` 是组件内置动作项，不要写进 `menuSources`。

选中「文件」后唤起隐藏 `input[type=file]`，与拖拽 / 粘贴共用同一套 `handleUpload` / `onUpload`。系统选择器与入队校验都走 `accept` prop（默认 `DEFAULT_UPLOAD_ACCEPT`，含图片 / 文档 / 文本 / 代码扩展名）。

- `onUpload` 一次选择传入**全部** `File[]`，返回同序的结果数组（也可对单文件返回单个对象）；元素为 `{ download_url?: string; id?: string; path?: string; status?: 'failed' | 'success' }`
- 文件自动去重（基于 `name + size + lastModified` 复合键），不会重复上传
- 上传成功后将响应 `path` 保存为附件的 `outputId`（`id` 缺省时也以 `path` 回填）。**展示名始终取本地 `File.name`（编辑态回填时取 `filename`），选中即可见、不等上传返回，上传完成后也不会跳变**；`artifact` 标签的 `label` 与 `@` 菜单条目名同源于此。具有 `outputId` 的文件立即进入 `@` / `+` 的「会话产物」菜单和容器预览侧栏；发送时保留 `outputId`，已发送附件与助手产物共用引用、预览和下载能力。仅有 `id`、URL 或文件名的旧附件不作为会话产物收集。
- 取消附件时立即从 UI 移除，并触发 `deleteFile` 事件（模板使用 `@delete-file`），参数为 `Partial<UploadFile>`。业务方可根据 `file.id` 调用删除接口；组件不等待接口结果，成功或失败均不恢复附件。上传中 / 上传失败的附件也会触发事件，此时 `id` 可能为空，由业务方决定是否调用接口。发送后清空列表不会触发此事件。
- 待发送附件列表变化时触发 `uploadFilesChange`（模板使用 `@upload-files-change`），参数为当前 `Partial<UploadFile>[]` 快照：文件入队成功（`handleUpload` 接受后）以及用户删除导致列表长度变化时发出。发送成功后自动清空列表不会触发此事件。[ChatContainer](/components/setup/chat-container) 会原样转发该事件。
- **上传中或存在失败附件时禁止发送**（点击、Enter、`triggerSendMessage` 均拦截）。失败附件需用户删除后才能再发；不要把附件 Pending 映射成 `MessageStatus.Pending`
- 拖拽只响应从系统拖入的文件（编辑器内部标签拖动不会误触发），悬停时框体切换为蓝色描边 + 浅蓝底
- 发送成功后待发送列表自动清空；文件加入列表后光标自动回到输入区

**个数、大小与格式校验**：

- 列表最多保留 **`MAX_UPLOAD_FILES`（9）** 个待发送附件；已满时再次选择/拖入/粘贴文件会通过 **[`useToast`](../../composables/use-toast.md)** 弹出错误提示（`formatUploadNotAddedMessage`），且不会继续入队。宿主声明了 toast 容器时（如 AIBlueking 浮层），提示挂进该容器，避免被浮窗挡住。
- 在未满的前提下：空文件、单文件大小 **`>= MAX_UPLOAD_FILE_SIZE`（20MB，即 `20 * 1024 * 1024` 字节）** 会被跳过并弹出超大小/个数提示。与已有文件重复的项只去重、不弹这条误导文案。
- **文件类型**：默认使用 `DEFAULT_UPLOAD_ACCEPT`（图片 / 文档 / 文本 / 代码扩展名列表）。系统文件选择框带 `accept` 过滤；选择后、拖拽、粘贴仍会再按扩展名校验，不支持的格式弹出「因格式不支持未添加」并不会入队。可通过 `accept` prop 覆盖（空字符串表示不限制）。
- 个数上限、重复、大小与类型校验都在 `ChatInput` 的 `handleUpload` 中统一处理（含 + 号菜单唤起的系统文件选择器、拖拽和粘贴）。

**发送内容格式**（有文件时 `content` 变为数组）：

```typescript
[
  { type: 'binary', url: '...', mimeType: 'image/png', filename: 'a.png', size: 10240 },
  { type: 'binary', url: '...', mimeType: 'application/pdf', filename: 'b.pdf', size: 20480 },
  // 输入框有实际文字时才追加文本段，纯附件消息不带空文本
  { type: 'text', text: '请帮我分析这两个文件' },
];
```

```vue
<template>
  <ChatInput
    v-model="inputValue"
    :accept="DEFAULT_UPLOAD_ACCEPT"
    :message-status="messageStatus"
    :on-send-message="handleSendMessage"
    :on-stop-sending="handleStopSending"
    :on-upload="handleUpload"
  />
</template>

<script setup lang="ts">
  import { ref } from 'vue';
  import {
    ChatInput,
    DEFAULT_UPLOAD_ACCEPT,
    MessageStatus,
    type TagSchema,
    type UserMessage,
  } from '@blueking/chat-x';

  const inputValue = ref('');
  const messageStatus = ref(MessageStatus.Complete);

  // accept 约束「文件」项 / 拖拽 / 粘贴以及入队校验（默认已含图片扩展名）。

  const handleSendMessage = async (content: UserMessage['content'], docSchema: TagSchema) => {
    if (Array.isArray(content)) {
      // 有文件时 content 为数组
      content.forEach(item => {
        if (item.type === 'binary') console.log('文件:', item.filename, item.url);
        if (item.type === 'text') console.log('文字:', item.text);
      });
    } else {
      // 无文件时 content 为纯字符串
      console.log('文字:', content);
    }
  };

  const handleStopSending = async () => {
    messageStatus.value = MessageStatus.Stop;
  };

  // 「文件」选中后走这里：一次选择多个文件只回调一次，按文件顺序返回结果
  const handleUpload = async (files: File[]) => {
    const formData = new FormData();
    files.forEach(file => formData.append('files', file));
    const res = await fetch('/api/upload', { method: 'POST', body: formData });
    return res.json(); // ChatInputUploadResult[]
  };
</script>
```

**渲染效果**（点击左下角 +，「添加」分组里选「文件」）

<div class="demo">
  <ChatInputComp
    v-model="inputUpload"
    message-status="complete"
    :menu-sources="menuSources"
    :on-send-message="handleSendMessage"
    :on-stop-sending="handleStopSending"
    :on-upload="handleUploadDemo"
  />
</div>

### 预设上传文件（defaultUploadFiles）

设置初始已上传文件，出现在文件预览区并随下次发送一起携带：

```typescript
import { type UploadFile, UploadStatus } from '@blueking/chat-x';

const defaultFiles: UploadFile[] = [
  {
    type: 'binary',
    url: 'https://example.com/report.pdf',
    filename: 'report.pdf',
    mimeType: 'application/pdf',
    status: UploadStatus.Success,
  },
];
```

## 模型选择

传入 `models` 后在发送按钮左侧展示 [ModelSelector](/components/input/model-selector)。选中值（模型的 `llm_name`）通过 `v-model:selected-model` 双向绑定，`@model-change` 可获取完整模型对象，能力标签由组件依据 `property` 自动派生。模型带 `property.reasoning` 时，可在选项 hover 卡片里调节思考深度，档位通过 `v-model:reasoning-effort` 绑定，`@reasoning-effort-change` 通知接入方写入会话（详见 [ModelSelector 思考深度](/components/input/model-selector#思考深度)）。默认选择器展开时会收起输入框菜单；自定义 `#model-selector` 时需自行处理。

```vue
<template>
  <ChatInput
    v-model="inputValue"
    v-model:selected-model="selectedModel"
    v-model:reasoning-effort="reasoningEffort"
    :models="models"
    :on-send-message="handleSendMessage"
    @model-change="handleModelChange"
    @reasoning-effort-change="handleReasoningEffortChange"
  />
</template>
```

<div class="demo">
  <ChatInputComp
    v-model="inputModel"
    v-model:selected-model="selectedModelId"
    message-status="complete"
    :models="models"
    :on-send-message="handleSendMessage"
    @model-change="handleModelChange"
  />
</div>

也可通过 `#model-selector` 插槽完全自定义，插槽参数为 `{ models, selectedModel, reasoningEffort }`：

```vue
<template>
  <ChatInput v-model="inputValue" :models="models">
    <template #model-selector="{ models, selectedModel }">
      <span>当前：{{ selectedModel || '未选择' }}（共 {{ models.length }} 个）</span>
    </template>
  </ChatInput>
</template>
```

## 自定义插槽

<div class="demo">
  <ChatInputComp
    v-model="inputSlot"
    message-status="complete"
    :menu-sources="menuSources"
    :on-send-message="handleSendMessage"
    :on-stop-sending="handleStopSending"
  >
    <template #top>
      <div style="padding: 6px 12px; font-size: 12px; color: #979ba5; text-align: center; background: #f5f7fa; border-radius: 4px 4px 0 0;">当前模型: GPT-4 · 剩余 Token: 12,800</div>
    </template>
    <template #interrupt>
      <div style="width: 100%; max-width: 1000px; padding: 6px 8px; margin-bottom: 6px; font-size: 12px; line-height: 20px; color: #4d4f56; background: #f0f5ff; border: 1px solid #a3c5fd; border-radius: 4px;">
        当前会话有待审批单，暂时不能继续发送
      </div>
    </template>
  </ChatInputComp>
</div>

```vue
<template>
  <ChatInput v-model="inputValue" :on-send-message="handleSendMessage">
    <!-- 框体外顶部，适合展示模型信息、Token 消耗 -->
    <template #top>
      <div class="input-tips">当前模型: GPT-4 · 剩余 Token: 12,800</div>
    </template>

    <!-- 框体外顶部，适合展示中断、审批提示 -->
    <template #interrupt>
      <div class="input-alert">当前会话有待审批单，暂时不能继续发送</div>
    </template>

    <!-- 替换引用区 -->
    <template #input-header>
      <div class="custom-header">自定义头部内容</div>
    </template>

    <!-- 替换文件预览区，接收 files 参数 -->
    <template #files="{ files }">
      <span v-for="file in files" :key="file.filename">{{ file.filename }}</span>
    </template>

    <!-- 替换快捷指令区（+ 号仍在左侧） -->
    <template #attachment>
      <button @click="handleCustomAction">自定义操作</button>
    </template>

    <!-- 替换发送按钮图标（点击逻辑不变） -->
    <template #send-icon>
      <span>🚀</span>
    </template>
  </ChatInput>
</template>
```

## Expose（模板引用）

```vue
<template>
  <ChatInput ref="chatInputRef" v-model="inputValue" :on-send-message="handleSendMessage" />
  <button @click="chatInputRef?.focus()">聚焦输入框</button>
  <button @click="chatInputRef?.insertMention({ id: 'output-1', type: 'artifact', name: '巡检报告.pdf' })">
    引用产物
  </button>
</template>

<script setup lang="ts">
  import { useTemplateRef } from 'vue';
  import { ChatInput } from '@blueking/chat-x';

  const chatInputRef = useTemplateRef<InstanceType<typeof ChatInput>>('chatInputRef');
</script>
```

> 在 [ChatContainer](/components/setup/chat-container) 内部时，消息区与侧栏可以直接用 [useInputMention](/composables/use-input-mention) 把资源「@ 进输入框」，无需自行持有 `ChatInput` 实例。

## API

### Props

| 属性名             | 类型                                                 | 默认值   | 必填 | 说明                                                                 |
| ------------------ | ---------------------------------------------------- | -------- | ---- | -------------------------------------------------------------------- |
| modelValue         | `string \| TagSchema`                                | -        | ✅   | 编辑器的值，支持 `v-model`                                           |
| menuSources        | `IInputMenuItem[]`                                   | `[]`     | -    | 统一菜单数据源，按 `type` 分发到 `/` `@` `\` 与 + 号                 |
| menuGroupItemLimit | `number`                                             | `4`      | -    | 每个分组默认展示条数，超出折叠为「更多 +N」                          |
| selectedModel      | `string`                                             | -        | -    | 当前选中模型的 `llm_name`，支持 `v-model:selected-model`             |
| reasoningEffort    | `null \| ReasoningEffort`                            | -        | -    | 当前模型的思考深度档位，支持 `v-model:reasoning-effort`；为空时按模型默认档位展示，切换模型时清空 |
| cite               | `string`                                             | `''`     | -    | 引用内容，支持 `v-model:cite`，不为空时显示引用区                    |
| messageStatus      | `MessageStatus`                                      | -        | -    | 消息状态，控制按钮；输入为空且无附件时内部强制 `disabled`            |
| shortcuts          | `Shortcut[]`                                         | -        | -    | 快捷指令列表，显示在底部工具栏                                       |
| shortcutId         | `string`                                             | -        | -    | 当前选中的快捷指令 ID，命中时列表收起为已选样式                      |
| models             | `IModelOption[]`                                     | -        | -    | 可选模型列表，非空时在发送按钮左侧展示模型选择器                     |
| placeholder        | `string`                                             | 动态默认 | -    | 编辑器占位符，支持多行；未传时按 `menuSources` 的类型动态拼接        |
| inputMaxHeight     | `number`                                             | `280`    | -    | 框体最大高度（px），有文件时自动叠加文件预览区高度                   |
| defaultUploadFiles | `UploadFile[]`                                       | -        | -    | 预设已上传的文件列表                                                 |
| sendDisabledTip    | `string`                                             | -        | -    | 阻塞发送时的 tooltip；传入后点击、Enter 与 `triggerSendMessage()` 均不发送 |
| features | `ChatInputFeatures` | `{}` | - | [输入区功能](../setup/chat-container#features)，独立输入框默认开启上传，默认关闭引导。 |
| accept             | `string`                                             | `DEFAULT_UPLOAD_ACCEPT` | - | 「文件」项 / 拖拽 / 粘贴的过滤类型，同时用于入队后的扩展名校验；空字符串表示不限制 |
| tippyOptions       | `AITippyProps`                                       | -        | -    | 透传给 AddMenuBtn、InputAttachment、ModelSelector 的 tooltip 配置    |
| goalComposer | `GoalComposer` | — | — | 使用 `useGoalMode` 返回的 `composer`。通常由 `ChatContainer` 自动提供 |
| onSendMessage      | `(content: UserMessage['content'], docSchema: TagSchema, options?: { interrupt?: Interrupt; payload?: InterruptResume }) => Promise<void>` | - | - | 发送回调；无文件时 `content` 为字符串，有文件时为数组；第三参数由 [ChatContainer](/components/setup/chat-container) 在 UserQuestion 场景注入 |
| onStopSending      | `() => Promise<void>`                                | -        | -    | 普通停止回调。通过 ChatContainer 接入[目标模式](/components/setup/goal-mode)后，运行中的目标由 `onGoalAction` 接收 `pause` 操作                                                         |
| onUpload           | `(files: File[]) => Promise<ChatInputUploadResult \| ChatInputUploadResult[]>` | -        | -    | 文件上传回调（一次选择批量传入）；上传中/失败附件会阻塞发送 |

### Events

| 事件名            | 参数                                                                  | 触发时机                                                     |
| ----------------- | --------------------------------------------------------------------- | ------------------------------------------------------------ |
| update:modelValue | `(value: string \| TagSchema, selectedResourceList: IInputMenuItem[])` | 编辑器值变化；第二参数为文档中能在 `menuSources` 反查到的条目 |
| modelChange       | `(model: IModelOption)`                                               | 用户切换模型                                                 |
| reasoningEffortChange | `(model: IModelOption, effort: ReasoningEffort)`                  | 用户在模型描述卡片里调整思考深度                             |
| selectShortcut    | `(shortcut: Shortcut)`                                                | 点击底部快捷指令按钮                                         |
| deleteShortcut    | -                                                                     | 点击已选快捷指令旁的关闭按钮                                 |
| deleteFile        | `(file: Partial<UploadFile>)`                                         | 用户取消附件；携带文件 `id`、状态等信息，UI 立即移除，不等待删除接口 |
| uploadFilesChange | `(files: Partial<UploadFile>[])`                                      | 待发送附件列表变化；入队成功或删除导致长度变化时发出当前快照，发送后清空不触发 |

### Slots

| 插槽名         | 参数                                                             | 说明                                                     |
| -------------- | ---------------------------------------------------------------- | -------------------------------------------------------- |
| menu-item | `{ item: IInputMenuItem; active: boolean }` | 自定义菜单行名称区域，默认显示 `item.name` |
| top            | -                                                                | 框体外部顶部，适合展示模型 / Token 信息                  |
| interrupt      | -                                                                | 框体外部顶部，位于 `top` 之后，适合展示审批 / 中断提示   |
| input-header   | -                                                                | 框体内顶部，替换引用区（`CiteContent`）                  |
| panel | — | 临时显示表单或编辑面板，原输入保留草稿并暂停提交 |
| files          | `{ files: Partial<UploadFile>[] }`                               | 文件预览区                                               |
| attachment     | -                                                                | 底部快捷指令区，`AddMenuBtn` 在其左侧，不受此插槽影响    |
| model-selector | `{ models: IModelOption[]; selectedModel: string \| undefined; reasoningEffort: null \| ReasoningEffort \| undefined }` | 发送按钮左侧模型选择区，默认渲染 `ModelSelector`         |
| send-icon      | `{ sendDisabledTip?: string }`                                   | 替换发送区；自定义时需自行处理禁用，拦截文案见 `sendDisabledTip` |

### Expose

`uploadedArtifacts`：只读 `AIFileInfo[]`，包含输入框中已上传且具有 `outputId` 的附件；供容器合并到侧栏预览列表，取消或发送后同步更新。

| 方法名             | 类型                              | 说明                                             |
| ------------------ | --------------------------------- | ------------------------------------------------ |
| focus              | `() => void`                      | 聚焦编辑器并把光标置于末尾                       |
| insertMention      | `(item: IInputMenuItem) => void`  | 把条目以标签形式追加到文档末尾（不依赖当前光标） |
| getUploadFiles     | `() => Partial<UploadFile>[]`     | 当前待发送附件快照（编辑态取消时据此清理本次新文件） |
| triggerSendMessage | `() => Promise<boolean>`          | 手动触发发送；真正发出返回 `true`，上传中/失败拦截返回 `false` |
| uploadedArtifacts  | `AIFileInfo[]`                    | 已上传且带 `outputId` 的附件列表（只读）         |
| sendDisabledTip | `string \| undefined` | 当前阻止发送的提示，包含业务传入的提示、目标操作状态和附件上传状态 |

## 键盘快捷键

| 快捷键          | 说明                                             |
| --------------- | ------------------------------------------------ |
| `Enter`         | 发送消息；菜单展开时改为选中当前高亮条目         |
| `Shift + Enter` | 换行                                             |
| `/` `@` `\`     | 唤出对应菜单                                     |
| `↑` / `↓`       | 在菜单条目间导航                                 |
| `Esc`           | 关闭菜单                                         |

> 点击输入区之外（`mousedown` 捕获阶段）同样会关闭菜单。

## 类型定义

> `MessageStatus` 完整取值见 [常量枚举](../../types/constants)。与输入区相关：`pending` / `streaming` / `fetching` / `stop-loading` → 停止按钮；`complete` / `completed` / `error` / `stop` → 发送；`disabled` → 置灰。开启 `features.sessionSteer` 且 `streaming` / `pending` / `fetching` 有内容时内部切为发送。

```typescript
import type { Component } from 'vue';

// file 和 goal 是组件内置动作，业务不传入 menuSources
type MenuItemType = 'file' | 'goal' | 'skill' | 'mcp' | 'tool' | 'knowledgebase' | 'doc' | 'artifact' | 'prompt';

// 菜单触发方式；plus 由左下角 + 号唤起
type MenuTrigger = '/' | '@' | '\\' | 'plus';

interface IInputMenuItem {
  id: string;
  name: string;
  type: MenuItemType;
  /** Prompt 全文；选中 prompt 时整体替换输入框内容 */
  content?: string;
  /** 描述文案，有值时 hover 弹出气泡说明 */
  description?: string;
  disabled?: boolean;
  /** 图标 URL 或 Vue 组件；缺省按 type 回退，artifact 按文件名后缀推导 */
  icon?: Component | string;
}

// 上传状态
enum UploadStatus {
  Pending = 'pending',
  Success = 'success',
  Error = 'error',
}

// 上传文件
type UploadFile = {
  type: 'binary';
  url?: string;
  filename?: string;
  mimeType?: string;
  file?: File;
  status?: UploadStatus;
};

// onSendMessage 的 content 参数
type SendContent =
  | string
  | Array<
      { type: 'binary'; url?: string; mimeType: string; filename: string; size?: number } | { type: 'text'; text: string }
    >;

// onSendMessage 完整签名（第三参数由 ChatContainer 在 UserQuestion 场景注入）
type OnSendMessage = (
  content: SendContent,
  docSchema: TagSchema,
  options?: { interrupt?: Interrupt; payload?: InterruptResume },
) => Promise<void>;
```

## 关联组件

- [AiSlashInput](/components/input/ai-slash-input) — 内部富文本编辑区与标签插入
- [InputMenuPanel](/components/input/input-menu-panel) — 统一菜单面板与分组折叠逻辑
- [AddMenuBtn](/components/input/add-menu-btn) — 左下角 + 号聚合菜单入口
- [MentionTag](/components/rendering/mention-tag) — 编辑器与消息中的资源标签
- [ModelSelector](/components/input/model-selector) — 模型下拉选择器
- [ShortcutBtns](/components/input/shortcut-btns) / [ShortcutBtn](/components/input/shortcut-btn) — 快捷指令按钮
- [CiteContent](/components/rendering/cite-content) — 引用区内容展示
- [ChatContainer](/components/setup/chat-container) — 顶层布局中包裹输入区
- [useInputMention](/composables/use-input-mention) — 从消息区 / 侧栏把资源插入输入框
