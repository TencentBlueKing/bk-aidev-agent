# 工具函数

`@blueking/chat-x` 提供了一些工具函数，用于处理 Markdown、Cookie 等常见操作。

## 函数列表

| 函数名 | 说明 |
| --- | --- |
| `completeMarkdownSyntax` | 流式 Markdown 语法补全，返回 `{ content, suffix; isIncomplete?: boolean }` |
| `needsMarkdownCompletion` | 是否仍缺闭合语法（行切分实现） |
| `removeCompletionSuffix` | 去掉上一轮补全后缀（行切分实现） |
| `MarkdownCompleteOptions` / `MarkdownCompleteResult` | 行切分补全器的选项与结果类型；同名函数已被 stream 版覆盖 |
| `getCookieByName` | 获取 Cookie 值 |
| `formatDuration` / `formatElapsedTime` / `generateUUID` | 耗时格式化与 id |
| `mergeToolsById` | 按 id 合并消息工具栏按钮，只合并工具配置 |
| [`resolveChatFeatures`](#resolve-chat-features) | 补齐功能默认值，展开分项开关并应用调试模式限制 |
| [`isMessageToolEnabled`](#is-message-tool-enabled) | 按消息侧和工具 `id` 判断内置操作是否开启 |
| `collectMessageArtifacts` | 从会话消息收集产物菜单条目 |
| `getMessageArtifacts` | 从单条消息提取带 `outputId` 的产物 |
| `toArtifactMenuItem` | 把单个文件产物转成输入框菜单条目 |
| `toArtifactTagNode` | 把文件转成 `artifact` 标签节点 |
| `appendArtifactTags` / `omitArtifactTags` | 发送前补标签 / 回显前剥标签 |
| `ArtifactIdentityLike` | `omitArtifactTags` 用来匹配待剥离标签的身份类型 |
| `isImageFile` / `getFilePreviewUrl` / `getFileExtension` | 文件类型与预览 URL |
| `formatBytes` / `formatFileSize` / `formatUploadNotAddedMessage` | 体积与「未添加」文案 |
| `normalizeAcceptTokens` / `isDefaultUploadAccept` / `isFileAcceptedByAccept` / `formatDefaultUploadAcceptTip` | accept 校验与提示 |
| `UploadFileLike` / `getFileIdentity` / `getUploadFileKey` / `isUploadImageFile` | 上传附件身份 |
| `getUploadFileName` / `getUploadFileSize` / `formatUploadFileSize` / `splitUploadFiles` / `toUploadArtifact` | 上传附件取值与分组 |
| `AIFileKind` / `normalizeFileExtension` / `resolveFileKind` | 文件分类（图标与预览策略） |

`ALLOWED_UPLOAD_EXTENSIONS` / `DEFAULT_UPLOAD_ACCEPT` 也从本模块导出，见下方 [上传常量](#上传常量)。

## Markdown 语法补全

### completeMarkdownSyntax

用于流式输入时自动补全未闭合的 Markdown 语法。包入口导出的是 `src/utils/stream-markdown-completer.ts` 的实现，签名为 `completeMarkdownSyntax(content: string)`，返回 `{ content, suffix; isIncomplete?: boolean }`，**不是**字符串。该文件里的 `CompletionResult` 类型与 `guessEnvironmentName` **没有**经 `utils/index.ts` 再导出，不能 `from '@blueking/chat-x'`。

````typescript
import { completeMarkdownSyntax } from '@blueking/chat-x';

const incomplete = '```javascript\nconst a = 1;';
const { content, suffix } = completeMarkdownSyntax(incomplete);
// content 为补全后的全文；suffix 为追加的闭合标记
````

### 支持补全的语法

| 语法     | 示例            | 补全结果             |
| -------- | --------------- | -------------------- |
| 代码块   | ` ```js\ncode ` | ` ```js\ncode\n``` ` |
| 行内代码 | `` `code ``     | `` `code` ``         |
| 粗体     | `**bold`        | `**bold**`           |
| 斜体     | `*italic`       | `*italic*`           |
| 删除线   | `~~strike`      | `~~strike~~`         |
| 链接     | `[text](`       | `[text](#)`          |
| 图片     | `![alt](`       | `![alt](#)`          |

## 消息工具栏合并

### mergeToolsById

按 `id` 将自定义按钮合并到内置列表。同 `id` 的按钮只覆盖传入的字段，新 `id` 追加到末尾。内置消息组件会在合并后应用 `features`。自绘工具栏可按下例自行过滤。

### resolveChatFeatures {#resolve-chat-features}

`resolveChatFeatures(features?: ChatFeatures, renderMode?: RenderMode): ResolvedChatFeatures`

省略 `features` 或传入 `{}` 时使用 [ChatContainer 默认值](/components/setup/chat-container#features)。`fileUpload` 和 `sessionSteer` 默认关闭，其余开关默认开启。独立使用 `ChatInput` 时，组件会将上传默认值设为开启。

- `messageCopy` 和 `messageDelete` 展开为 `{ user, assistant }`，`messageFeedback` 展开为 `{ like, unlike }`。布尔值控制两项，对象中未指定的子项默认为 `true`。
- `RenderMode.Test` 会将 `sessionFork` 和 `messageShare` 设为 `false`，即使调用方显式开启这两项。切换模式时，用原始配置重新解析。

### isMessageToolEnabled {#is-message-tool-enabled}

`isMessageToolEnabled(features: ResolvedChatFeatures, side: 'assistant' | 'user', tool: IToolBtn): boolean`

传入解析结果或消息插槽提供的 `features`。`copy` 和 `delete` 按 `side` 读取对应开关，`edit`、`rebuild`、`fork`、`share`、`like`、`unlike` 按 `tool.id` 判断，与工具所在的分组无关。自定义 `id` 默认返回 `true`，由调用方决定是否加入列表。自绘工具栏还需处理分享页只读状态和 `messageToolsStatus`。

```typescript
import { isMessageToolEnabled, mergeToolsById, RenderMode, resolveChatFeatures } from '@blueking/chat-x';

const features = resolveChatFeatures({ messageDelete: { user: false }, sessionFork: true }, RenderMode.Test);
const tools = mergeToolsById(
  [
    { id: 'copy', name: '复制' },
    { id: 'fork', name: '创建分支' },
    { id: 'delete', name: '删除' },
  ],
  [
    { id: 'copy', name: '复制全文' },
    { id: 'save', name: '收藏', triggerSelection: true },
  ],
);

// 助手侧保留「复制全文」「删除」「收藏」。调试模式关闭「创建分支」。
const visibleTools = tools.filter(tool => isMessageToolEnabled(features, 'assistant', tool));
const canDeleteUserMessage = isMessageToolEnabled(features, 'user', { id: 'delete' }); // false
```

## 会话产物收集

### collectMessageArtifacts

从会话消息里收集「会话产物」，产出 `IInputMenuItem[]`，作为输入框 `@` 菜单的 `artifact` 选项。[ChatContainer](/components/setup/chat-container#输入框菜单与资源引用) 在业务方未自行提供 `artifact` 条目时自动调用它。

收集两个来源：

| 来源                            | id 取值                                          | 名称                   |
| ------------------------------- | ------------------------------------------------ | ---------------------- |
| 助手消息的 `property.artifacts` | `file.outputId`                   | `file.name`            |
| 用户消息里的二进制附件          | `content.outputId` | `content.filename` 或 id |

缺少 `outputId` 的文件会被跳过；上传响应中的 `path` 由 `ChatInput` 映射为 `outputId`。同一 id 多次出现时取最后一次的名称（文件可能被后续轮次更新），位置保持首次出现的顺序。

```typescript
import { collectMessageArtifacts } from '@blueking/chat-x';

const artifactItems = collectMessageArtifacts(messages.value);
// => [{ id: 'output-1', type: 'artifact', name: '巡检报告.pdf' }, ...]
```

### toArtifactMenuItem

把单个 `AIFileInfo` 转成菜单条目。「消息里自动收集」与「点击引用按钮插入」必须共用这套映射——id 不一致会导致 `@` 菜单的去重与已插入标签的匹配同时失效。

```typescript
import { toArtifactMenuItem, useInputMentionConsumer } from '@blueking/chat-x';

const inputMention = useInputMentionConsumer();
inputMention?.insertMention(toArtifactMenuItem(file));
```

> 详见 [useInputMention](/composables/use-input-mention) 与 [ChatInput](/components/input/chat-input) 的统一菜单说明。

## Cookie 工具

### getCookieByName

获取指定名称的 Cookie 值：

```typescript
import { getCookieByName } from '@blueking/chat-x';

// 获取语言设置
const lang = getCookieByName('blueking_language');
console.log(lang); // 'zh-cn' 或 'en'

// 获取不存在的 Cookie 返回 null
const notExist = getCookieByName('not_exist');
console.log(notExist); // null
```

## 使用示例

### 流式渲染时补全 Markdown

````vue
<template>
  <MarkdownContent
    :content="completedContent"
    :status="MessageStatus.Streaming"
  />
</template>

<script setup lang="ts">
  import { computed, ref } from 'vue';
  import { MarkdownContent, MessageStatus, completeMarkdownSyntax } from '@blueking/chat-x';

  const rawContent = ref('');

  // 自动补全未闭合的语法
  const completedContent = computed(() => completeMarkdownSyntax(rawContent.value).content);

  // 模拟流式输入
  const simulateStreaming = async () => {
    const text = '```javascript\nconst greeting = "Hello";\nconsole.log(greeting);\n```';
    for (const char of text) {
      await new Promise(r => setTimeout(r, 50));
      rawContent.value += char;
    }
  };
</script>
````

### 根据语言设置切换显示

```typescript
import { getCookieByName } from '@blueking/chat-x';

const lang = getCookieByName('blueking_language');
const isEnglish = lang === 'en';

const greeting = isEnglish ? 'Hello' : '你好';
```

## 上传常量

与 [ChatInput 文件上传](/components/input/chat-input#file-upload) 共用，从 `@blueking/chat-x` 导出（源码 `src/utils/upload-accept.ts`）。

| 常量 | 说明 |
| ---- | ---- |
| `ALLOWED_UPLOAD_EXTENSIONS` | 按 `image` / `document` / `text` / `code` 分类的扩展名（含点），分类用于 tooltip |
| `DEFAULT_UPLOAD_ACCEPT` | 上述分类展平后的逗号串；`ChatInput.accept` 缺省值，「文件」项 / 拖拽 / 粘贴共用 |

```typescript
import { DEFAULT_UPLOAD_ACCEPT } from '@blueking/chat-x';
```

## 注意事项

1. `completeMarkdownSyntax` 主要用于流式渲染场景，请使用返回值的 `.content`
2. `src/utils/markdown-completer.ts` 另有行切分实现，但同名函数被 stream 版覆盖；`needsMarkdownCompletion` / `removeCompletionSuffix` / `MarkdownCompleteOptions` / `MarkdownCompleteResult` 仍从该文件公开导出
3. `tokens-to-vnodes.ts`、`guessEnvironmentName`、`CompletionResult` **不是**包入口 API
4. `getCookieByName` 在服务端渲染时 `document` 不可用，会返回 `null`
