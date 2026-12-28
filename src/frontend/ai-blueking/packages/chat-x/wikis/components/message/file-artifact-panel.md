---
name: FileArtifactPanel 文件产物预览
slug: file-artifact-panel
kind: component
domain: message
description: 汇总当前会话全部文件产物，支持搜索、选中与分类型预览，挂载在 ChatContainer 侧栏「文件产物」Tab。
aiSummary: >
  汇总当前会话的 AI 文件产物、用户附件及输入区已上传待发送文件（按 outputId 去重），支持关键词搜索、列表选中、复制、引用到输入框与下载；
  代码、Markdown、HTML、纯文本和图片使用 download_url。HTML 在沙箱中预览，复制保留原文。
  其余文件使用可 fetch 的 preview_url，跨域需配置 CORS。在线阅读页在沙箱中打开，PDF 由浏览器内置阅读器展示。
  onArtifactClick 每次重新获取链接，同一文件的并发请求合并。切换 outputId 或 type、点击重试时重新加载。
  源码位置：src/components/chat-message/assistant-message/message-artifacts/file-artifact-panel.vue。
relatedComponents:
  - slug: assistant-message
    relation: 文件产物来源于 AssistantMessage.property.artifacts
  - slug: chat-container
    relation: 面板挂载在侧栏「文件产物」Tab（固定、不可关闭），并通过 onArtifactClick 异步取链
  - slug: message-loading
    relation: ArtifactPreviewHost 取链 / 拉取正文过程使用 MessageLoading
  - slug: mention-tag
    relation: 引用后文件以资源标签形态进入输入框
sinceVersion: 0.0.20
exportStatus: internal
---

<script lang="ts" setup>
  import { computed } from 'vue'

  import { MOCK_FILE_ARTIFACTS, mockArtifactClick } from '../../../playground/mock'
  import FileArtifactPanelComp from '../../../src/components/chat-message/assistant-message/message-artifacts/file-artifact-panel.vue'
  import { useArtifactPreviewProvider } from '../../../src/composables/use-artifact-preview'

  const demoArtifacts = MOCK_FILE_ARTIFACTS

  // 文档站单独挂载面板时需自行提供 Provider；业务侧由 ChatContainer 注入
  const { setActiveArtifactId } = useArtifactPreviewProvider({
    artifacts: computed(() => demoArtifacts),
    getOnArtifactClick: () => mockArtifactClick,
    onOpen: () => {},
  })

  setActiveArtifactId(demoArtifacts[0]?.outputId ?? '')
</script>

# FileArtifactPanel 文件产物预览

## 源码事实

- **源码位置**：`src/components/chat-message/assistant-message/message-artifacts/file-artifact-panel.vue`
- **能力域**：消息系统
- **能力说明**：汇总当前会话全部文件产物；左侧列表搜索与选中，右侧预览委托内部 `ArtifactPreviewHost`。

> **导出说明**：内部侧栏面板组件，**通常不直接使用**；由 `ChatContainer` 在「文件产物」Tab 内自动挂载。预览加载与渲染为同目录下 `artifact-preview/` 内部实现，不单独导出。

点击 AI 回复中的[文件卡片](/components/message/assistant-message)后，`ChatContainer` 侧栏会弹出固定的「文件产物」Tab，展示当前会话的 AI 文件产物、用户消息附件及输入区已上传待发送文件（按 `outputId` 去重），并命中被点击的文件进行预览。

面板左侧为可搜索的文件列表，右侧为预览区。通常不需要直接使用，由 `ChatContainer` 在侧栏内自动渲染。

## 核心能力

- **会话级聚合**：`useMessageGroup.sessionArtifacts` 聚合 AI 文件产物和带 `outputId` 的用户附件，容器再合并输入区已上传待发送文件，以 `outputId` 去重后展示
- **唯一命中**：以 `outputId` 作为会话内唯一键（同 `outputId` 视为同一文件）；文件名可能重复，不可作唯一键
- **关键词搜索**：按文件名实时过滤列表
- **整块空态**：`artifacts` 为空时不渲染列表与预览区，整块展示 bkui `Exception`「暂无数据」（Tab 常驻，无数据也可正常打开侧栏）
- **异步取链**：`AIFileInfo` 本身不含 `url` / `previewUrl`，通过 `ChatContainer` 的 `onArtifactClick` 按 `outputId` 获取 `download_url` / `preview_url`（不做 URL 缓存，每次重新取链；同文件进行中的请求并发去重）
- **引用到输入框**：预览头提供「引用」按钮（位于下载左侧），点击后该文件以资源标签形态进入输入框
- **职责拆分**：
  - **面板本身**：列表、搜索、预览头（文件名 / 图标 / 复制 / 引用 / 下载）
  - **`ArtifactPreviewHost`**：按策略加载正文或预览 URL，分派到对应 renderer；展示 loading / empty / error（含重试）
- **未传 `onArtifactClick`**：下载按钮隐藏，预览区展示无数据

## 基础用法

面板**未从包入口导出**，业务侧请走下方「业务接入」；下列示例仅用于文档站 / 本地调试（相对路径引入 + 自行挂 Provider）。

```vue
<template>
  <div style="height: 480px; border: 1px solid #dcdee5; border-radius: 8px; overflow: hidden;">
    <FileArtifactPanel />
  </div>
</template>

<script setup lang="ts">
  import { computed } from 'vue'
  import { useArtifactPreviewProvider } from '@blueking/chat-x'
  import type { SessionArtifact } from '@blueking/chat-x'
  // 内部组件：仅文档 / 调试；业务请用 ChatContainer 自动挂载
  import FileArtifactPanel from '../../../src/components/chat-message/assistant-message/message-artifacts/file-artifact-panel.vue'

  const sessionArtifacts: SessionArtifact[] = [
    { name: '周报.html', outputId: 'a-html', size: 10240, type: 'html' },
    { name: '说明.md', outputId: 'a-md', size: 8192, type: 'md' },
    { name: '纪要.txt', outputId: 'a-txt', size: 4096, type: 'txt' },
    { name: '配置.json', outputId: 'a-json', size: 2048, type: 'json' },
    { name: '立项.pdf', outputId: 'a-pdf', size: 204800, type: 'pdf' },
  ]

  const { setActiveArtifactId } = useArtifactPreviewProvider({
    artifacts: computed(() => sessionArtifacts),
    getOnArtifactClick: () => async file => {
      // 文本类和图片用 download_url，PDF 和 Office 文档用可 fetch 的 preview_url
      const res = await api.getArtifactUrls(file.outputId)
      return { download_url: res.download_url, preview_url: res.preview_url }
    },
    onOpen: () => {},
  })

  setActiveArtifactId(sessionArtifacts[0]?.outputId ?? '')
</script>
```

**渲染效果**（点击左侧列表切换文件，PDF 使用浏览器内置阅读器）

<div class="demo">
  <div style="height: 480px; border: 1px solid #dcdee5; border-radius: 8px; overflow: hidden;">
    <FileArtifactPanelComp />
  </div>
</div>

## 业务接入（ChatContainer）

日常用法是给容器传 `messages`（含 `property.artifacts`）与 `onArtifactClick`，点击文件卡片即可打开侧栏面板：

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

## 触发链路

```
ArtifactFileCard（点击文件卡片）
  └─ useArtifactPreviewConsumer().openPreview({ file })
       └─ useArtifactPreviewProvider（ChatContainer 内）
            ├─ 记录命中文件 activeArtifactId = file.outputId
            └─ onOpen → addCustomTab(FILE_ARTIFACT_TAB) 展开并选中侧栏 Tab
                 └─ FileArtifactPanel
                      ├─ 点击列表 → setActiveArtifactId(outputId)
                      ├─ 下载 → resolveArtifactUrls + triggerArtifactDownload
                      └─ ArtifactPreviewHost
                           ├─ useArtifactPreviewLoader（策略 + fetch / 取链，防竞态）
                           └─ CodePreview | HtmlPreview | ImagePreview | MarkdownPreview | TxtPreview | UrlIframePreview | 原生 PDF 阅读器

容器初始化
  └─ useCustomTabProvider({ defaultTab: FILE_ARTIFACT_TAB }) 常驻挂载（不展开侧栏）；order:-1 排在首位，
     未主动切换过 Tab 时会成为默认选中面板；无产物时由面板展示整块空态
```

- 文件卡片通过 `useArtifactPreviewConsumer` 注入预览上下文，无 Provider 时卡片不可点击（兜底 `undefined`）
- `ChatContainer` 通过 `useArtifactPreviewProvider` 提供上下文，并把「打开侧栏 Tab」这一副作用以 `onOpen` 注入，保持 composable 职责单一
- 侧栏「文件产物」Tab 默认不显示关闭按钮，`order: -1` 排在缺省权重 `100` 的自定义 Tab 之前；**常驻不随产物有无增删**，无产物时由面板展示整块空态

## 引用到输入框

预览头与消息区文件卡片都提供「引用」入口（设计稿中位于下载左侧），点击后文件以资源标签形态追加进输入框，等价于用户在 `@` 菜单里选中它：

```
预览头 / 文件卡片「引用」
  └─ useInputMentionConsumer()?.insertMention(toArtifactMenuItem(file))
       └─ ChatContainer 提供的 insertMention
            └─ ChatInput.insertMention → AiSlashInput.appendMention（追加到文档末尾）
```

- **入口显隐**：`useInputMentionConsumer()` 为 `undefined`（没有输入框，如 `Share` 只读态）时不渲染引用按钮，无需额外开关
- **id 一致性**：统一走 [`toArtifactMenuItem`](/utils/#会话产物收集) 生成菜单条目，与 `@` 菜单里自动收集的产物同源；id 不一致会导致去重与已插入标签匹配同时失效
- **消息区文件卡片**：`ArtifactFileCard` 右侧操作区 hover 时显示，引用在下载左侧

## 唯一键规则

会话内以 **`outputId`** 作为文件产物唯一键：

- 同一 `outputId` 在多条消息中出现时，聚合列表去重并保留最后一次出现的文件信息
- 命中态与列表 `:key` 均使用 `outputId`，由 `ARTIFACT_PREVIEW_TOKEN` 注入
- 文件名可能重复，**不可**作为唯一键

## 预览机制

面板根据文件扩展名选择预览方式。`onArtifactClick` 按下表返回预览所需的地址。要支持下载原文件，请同时提供 `download_url`。

| 分类 | 覆盖扩展名 | 预览所需字段 | 展示方式 |
| ---- | ---------- | ------------ | -------- |
| `code` | `py` `js` `mjs` `cjs` `ts` `tsx` `jsx` `vue` `go` `rs` `rb` `java` `kt` `swift` `c` `h` `cpp` `hpp` `cs` `php` `lua` `r` `scala` `dart` `sh` `bash` `zsh` `ps1` `sql` `css` `scss` `less` `json` `jsonc` `yaml` `yml` `toml` `ini` `cfg` `conf` `env` `xml` `tex` `Dockerfile` `Makefile` `gitignore` `dockerignore` `editorconfig` | `download_url` | highlight.js 代码高亮 |
| `markdown` | `md` `markdown` | `download_url` | Markdown 富文本 |
| `html` | `html` `htm` | `download_url` | 沙箱内展示 HTML，复制时保留原文 |
| `text` | `txt` `rst` | `download_url` | 纯文本 |
| `image` | `png` `jpg` `jpeg` `svg` | `download_url` | 原图等比缩放 |
| `binary` | `pdf` `docx` `xlsx` `xlsm` `xls` `pptx` `csv` `tsv` 及未登记的扩展名 | `preview_url` | 浏览器内置 PDF 阅读器或沙箱内的在线阅读页 |

**HTML 报告**通过 `fetch` 读取正文。请把脚本和样式内联到 HTML 中，图片和字体用 `data:` 地址嵌入。外部资源加载和接口请求受限，内联脚本还需符合宿主页面的内容安全策略（CSP）。

**PDF 和 Office 等文档**的 `preview_url` 应来自可信的预览服务。可使用绝对 HTTP(S) 地址或以单个 `/` 开头的站内路径。地址须允许浏览器 `fetch`，跨域时预览服务需配置 CORS。

- **PDF 文件**（含 Office 转码结果）建议返回 `Content-Type: application/pdf`。面板读取完整文件，校验响应类型和 PDF 文件头后，使用浏览器内置阅读器展示。浏览器需启用 PDF 预览，宿主 CSP 需允许 `object` 加载 `blob:` 地址。
- **在线阅读页**应返回 `Content-Type: text/html`。面板先读取响应类型，再用隔离的 iframe 打开同一地址。请确保链接允许重复访问并支持嵌入。

关于类型解析：

- `AIFileInfo.type` 为**扩展名字符串**（如 `'pdf'` / `'py'`）或无扩展名的文件名（如 `'Dockerfile'`），大小写不敏感
- `type` 缺省时回退 `name` 推断；`报告.final.xlsx` 取 `xlsx`，`.gitignore` 取 `gitignore`
- `md` 为后台扩展名别名，与 `markdown` 等价，共用 Markdown 直渲染

`CodePreview` 的语言由扩展名映射到 highlight.js（`vue → xml`、`tsx → typescript`、`env / cfg / conf → ini` 等，其余交给 hljs 自身别名表，识别不了则按 `plaintext` 转义输出）。单文件超过 300KB 时跳过高亮直接转义，避免同步解析阻塞主线程。

### 加载态

| status | 表现 |
| ------ | ---- |
| `loading` | 预览区 [MessageLoading](/components/helper/message-loading) |
| `ready` | 对应 renderer 渲染 |
| `empty` | 「暂无可预览的文件」（无文件 / 未传 `onArtifactClick` / 缺所需 URL） |
| `error` | 显示「预览加载失败」，可点击「重试」。若已提供 `download_url`，也可从预览区顶部下载原文件 |

### 重载与取链约定

- **重载键**：`ArtifactPreviewHost` 以 `` `${outputId}:${type}` `` 监听文件变化；`outputId` 或 `type` 任一变化会重新 `load()`，仅改文件名等其它字段不会
- **取链**：`resolveArtifactUrls(file)` 每次重新调用 `onArtifactClick`；同文件进行中的请求会复用（并发去重）
- **重试**：错误态点击重试再次走 `load()`，重新取链并加载
- **竞态**：切换文件时 `useArtifactPreviewLoader` 用 `loadSeq` + `AbortController` 中断上一次 `fetch`，避免过期结果覆盖最新内容

下载图标仍由面板用 bkui `Loading` spin 单独表达。

## 内部结构（不导出）

```
message-artifacts/
├── file-artifact-panel.vue          # 列表 + 下载头 + 挂载 Host
└── artifact-preview/
    ├── artifact-preview-host.vue    # 状态机 UI + 分派 renderer
    ├── preview-security.ts          # HTML 沙箱策略、预览地址与 PDF 校验
    ├── preview-strategy.ts          # getArtifactPreviewStrategy（分类 → 策略查表）
    ├── use-artifact-preview-loader.ts
    └── renderers/
        ├── code-preview.vue
        ├── html-preview.vue
        ├── image-preview.vue
        ├── markdown-preview.vue
        ├── txt-preview.vue
        └── url-iframe-preview.vue
```

分类表与扩展名归一化在 `src/utils/file-type.ts`（导出 `AIFileKind` / `resolveFileKind` / `normalizeFileExtension`），与[文件图标](/components/helper/file-icon)共用同一份解析入口。

## API

面板无 Props / Events。`artifacts`、`activeArtifactId`、`setActiveArtifactId` 均通过 `ARTIFACT_PREVIEW_TOKEN` 注入；无 Provider 时按空列表降级为空态。

### Slots / Expose

无。

## 类型定义

```typescript
// 以下为类型结构节选；业务可从 @blueking/chat-x 导入 AIFileInfo、SessionArtifact

// 会话级文件产物：拍平去重后即为 AIFileInfo
type SessionArtifact = AIFileInfo;

type AIFileInfo = {
  name: string;
  outputId: string;
  size: number;
  /** 扩展名（如 'pdf' / 'py'）或无扩展名文件名（如 'Dockerfile'），大小写不敏感 */
  type: string;
};
```

> **破坏性变更**：原 `AIFileType` 枚举已移除，`AIFileInfo.type` 改为 `string`。此前写 `type: AIFileType.Pdf` 的代码改为 `type: 'pdf'` 即可；枚举成员的值与新字符串一一对应，运行时数据无需迁移。

## 关联 Composable

预览**命中与取链**由 [useArtifactPreview](/composables/use-artifact-preview) 提供（Provider / Consumer + `ARTIFACT_PREVIEW_TOKEN`）。**正文加载与渲染**由内部 `useArtifactPreviewLoader` + `ArtifactPreviewHost` 完成，不在该 composable 内。**引用到输入框**由 [useInputMention](/composables/use-input-mention) 提供。

## 关联组件

- [AssistantMessage](/components/message/assistant-message) — 文件产物来源（`property.artifacts`）
- [ChatContainer](/components/setup/chat-container) — 侧栏「文件产物」Tab 挂载场景，提供 `onArtifactClick`
- [MessageLoading](/components/helper/message-loading) — Host 预览区异步加载态
- [MentionTag](/components/rendering/mention-tag) — 引用后在输入框内的标签形态
- [useInputMention](/composables/use-input-mention) — 引用入口的上下文来源
