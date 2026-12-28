---
name: useArtifactPreview
slug: use-artifact-preview
category: composable
description: >-
  Provider/Consumer 模式的文件产物预览状态管理，用于 ChatContainer 侧栏「文件产物」Tab 的命中与切换。
  Provider 在 ChatContainer 中创建，Consumer 在深层文件卡片中注入使用。
aiSummary: >
  useArtifactPreviewProvider 维护 activeArtifactId（值为 outputId），openPreview 命中文件并触发 onOpen 打开侧栏 Tab；
  并通过 getOnArtifactClick 封装 resolveArtifactUrls（每次重新取链，并发去重）；
  useArtifactPreviewConsumer 在后代注入同一套 API。SessionArtifact 即 AIFileInfo，会话内以 outputId 为唯一键。
  FileArtifactPanel 使用 download_url 预览文本类文件和图片，使用可 fetch 的 preview_url 预览 PDF 和在线阅读页。跨域读取需配置 CORS。
  FILE_ARTIFACT_TAB_NAME 标识固定「文件产物」Tab。
relatedComponents:
  - slug: chat-container
    relation: Provider 主场景，聚合 sessionArtifacts 并挂载 FileArtifactPanel
  - slug: file-artifact-panel
    relation: 侧栏面板消费 activeArtifactId 与 setActiveArtifactId；预览加载在面板内 Host
  - slug: assistant-message
    relation: 文件产物来源 property.artifacts
sinceVersion: 0.0.20
---

# useArtifactPreview 文件产物预览

> **分类**：composable

Provider/Consumer 模式的文件产物预览状态管理。Provider 在 `ChatContainer` 中创建，负责维护当前命中的文件 `outputId`；Consumer 在深层 `ArtifactFileCard` 中注入，用于点击卡片触发预览。

**职责边界**：

- **本 composable**：向后代提供传入的 `artifacts` 列表，维护「命中文件」与「URL 解析」（每次重新取链 + 并发去重）；打开侧栏 Tab（`addCustomTab`）由容器通过 `onOpen` 注入
- `useMessageGroup.sessionArtifacts` 聚合会话文件列表，`FileArtifactPanel` 按文件类型加载和展示预览。切换 `outputId` 或 `type` 时重新加载。

## 函数签名

### useArtifactPreviewProvider

```typescript
function useArtifactPreviewProvider(options: {
  /** 向面板提供的文件列表；未传时为空列表 */
  artifacts?: ComputedRef<SessionArtifact[]>;
  /** 读取业务侧异步取链回调（getter 保持对 props 变更敏感） */
  getOnArtifactClick?: () => OnArtifactClick | undefined;
  /** 命中文件后触发：由容器负责 addCustomTab + 展开侧栏 + 选中 Tab */
  onOpen: (outputId: string) => void;
}): {
  activeArtifactId: ShallowRef<string>;
  artifacts: ComputedRef<SessionArtifact[]>;
  canResolveArtifactUrl: ComputedRef<boolean>;
  openPreview: (payload: OpenArtifactPreviewPayload) => void;
  resolveArtifactUrls: (file: AIFileInfo) => Promise<ArtifactUrlResult>;
  setActiveArtifactId: (id: string) => void;
};
```

### useArtifactPreviewConsumer

```typescript
function useArtifactPreviewConsumer():
  | undefined
  | {
      activeArtifactId: Ref<string>;
      artifacts: ComputedRef<SessionArtifact[]>;
      canResolveArtifactUrl: ComputedRef<boolean>;
      openPreview: (payload: OpenArtifactPreviewPayload) => void;
      resolveArtifactUrls: (file: AIFileInfo) => Promise<ArtifactUrlResult>;
      setActiveArtifactId: (id: string) => void;
    };
```

## 使用示例

### Provider（ChatContainer）

会话文件由 [`useMessageGroup`](./use-message-group) 聚合（`sessionArtifacts`，包含助手产物与用户附件），并通过 Provider 的 `artifacts` 传给面板。以下为容器内部接线示意；实际 `ChatContainer` 还会合并输入区已上传待发送文件。业务使用容器时无需重复挂 Provider，内部面板的相对路径仅用于本仓库文档 / 调试。

```typescript
import { watch } from 'vue';
import {
  useArtifactPreviewProvider,
  useCustomTabProvider,
  useMessageGroup,
  FILE_ARTIFACT_TAB_NAME,
  t,
} from '@blueking/chat-x';
import FileArtifactPanel from '../../src/components/chat-message/assistant-message/message-artifacts/file-artifact-panel.vue';

// 会话级文件产物聚合已内聚在 useMessageGroup，直接消费
const { sessionArtifacts } = useMessageGroup({ messages, selectedUserMessages });

const FILE_ARTIFACT_TAB = {
  closable: false,
  data: { component: FileArtifactPanel },
  label: t('文件产物'),
  loadOnSelect: false,
  name: FILE_ARTIFACT_TAB_NAME,
  order: -1,
};

// 常驻挂载：不随产物有无增删，无产物时由面板展示空态
const { addCustomTab } = useCustomTabProvider({ defaultTab: FILE_ARTIFACT_TAB });

const { activeArtifactId, setActiveArtifactId } = useArtifactPreviewProvider({
  artifacts: sessionArtifacts,
  getOnArtifactClick: () => props.onArtifactClick,
  // 点击文件卡片：展开侧栏并选中「文件产物」Tab
  onOpen: () => {
    addCustomTab(FILE_ARTIFACT_TAB);
  },
});

// 仅维护命中态：无产物清空，命中项失效时回落到第一个
watch(sessionArtifacts, list => {
  if (!list.length) {
    setActiveArtifactId('');
    return;
  }
  if (!list.some(item => item.outputId === activeArtifactId.value)) {
    setActiveArtifactId(list[0].outputId);
  }
}, { immediate: true });
```

### Consumer（ArtifactFileCard）

```typescript
import { computed } from 'vue';
import { useArtifactPreviewConsumer } from '@blueking/chat-x';

const artifactPreview = useArtifactPreviewConsumer();

// 有 Provider 时卡片可点击；无 Provider 时返回 undefined，卡片不可点击
const clickable = computed(() => !!props.onPreview || !!artifactPreview);

const handleCardClick = () => {
  if (props.onPreview) {
    props.onPreview(props.file);
    return;
  }
  artifactPreview?.openPreview({ file: props.file });
};
```

### 侧栏列表内切换命中文件

```vue
<!-- FileArtifactPanel 从 Provider 注入 artifacts / activeArtifactId，无需传入 props。
     列表点击直接 setActiveArtifactId；右侧预览由 ArtifactPreviewHost 自行取链。 -->
<FileArtifactPanel />
```

### 业务侧取链（ChatContainer `onArtifactClick`）

按文件类型返回预览所需的链接。若要支持下载原文件，请提供 `download_url`。

- 代码、Markdown、HTML 和纯文本通过 `fetch` 读取 `download_url`。HTML 在沙箱内显示，复制保留原文。图片直接使用 `download_url`。
- PDF、Office 等文档预览只需 `preview_url`。请返回绝对 HTTP(S) 地址或以单个 `/` 开头的站内路径，确保浏览器可以 `fetch` 该地址，跨域时需配置 CORS。服务可提供 PDF 文件或 `text/html` 在线阅读页。

```typescript
const onArtifactClick = async (file: AIFileInfo) => {
  const res = await api.getArtifactUrls(file.outputId);
  return {
    download_url: res.download_url,
    preview_url: res.preview_url,
  };
};
```

## 内置常量

| 常量名                    | 值                 | 说明                                      |
| ------------------------- | ------------------ | ----------------------------------------- |
| `FILE_ARTIFACT_TAB_NAME`  | `'file-artifact'`  | 「文件产物」侧栏 Tab 的固定标识，不可关闭 |
| `ARTIFACT_PREVIEW_TOKEN`  | `Symbol`           | provide/inject 注入 Token                 |

## triggerArtifactDownload

从包入口导出，用临时 `<a download>` 触发浏览器下载（面板下载按钮内部使用）：

```typescript
import { triggerArtifactDownload } from '@blueking/chat-x';

triggerArtifactDownload(downloadUrl, file.name);
```

## 返回值说明

| 属性/方法名         | 类型                                      | 说明                                                                 |
| ------------------- | ----------------------------------------- | -------------------------------------------------------------------- |
| activeArtifactId    | `ShallowRef<string>`                      | 当前命中的文件 `outputId`                                            |
| artifacts           | `ComputedRef<SessionArtifact[]>`          | 向面板提供的文件列表；未传入时为空数组 |
| canResolveArtifactUrl | `ComputedRef<boolean>`                  | 是否具备异步取链能力（有 `onArtifactClick` 时为 true，下载按钮据此显隐） |
| openPreview         | `(payload: OpenArtifactPreviewPayload) => void` | 由文件卡片或 `artifact` 资源标签触发：以 `file.outputId` 更新命中态、调用 `onOpen`；入参只需 `{ file: { outputId } }` |
| resolveArtifactUrls | `(file: AIFileInfo) => Promise<ArtifactUrlResult>` | 调用 `onArtifactClick` 取链；每次重新获取，不缓存；同文件并发去重 |
| setActiveArtifactId | `(id: string) => void`                    | 直接设置命中文件 `outputId`；侧栏列表内切换选中时使用                |

## 类型定义

```typescript
import type { AIFileInfo } from '@blueking/chat-x';

/**
 * 打开预览时的入参。
 * 命中逻辑只依赖 outputId，因此不要求完整的 AIFileInfo——
 * 输入框内的 @ 文件标签只持有 id 与名称，无需为了调用而伪造 size / type。
 */
type OpenArtifactPreviewPayload = {
  file: Pick<AIFileInfo, 'outputId'>;
};

/**
 * 会话级文件产物：以 outputId 为会话内唯一键（同 outputId 视为同一文件）。
 * 拍平去重后即为 AIFileInfo，此处用别名标明语义。
 */
type SessionArtifact = AIFileInfo;

/** onArtifactClick 返回值（snake_case） */
type ArtifactUrlResult = {
  /** 下载原文件，也用于文本类文件和图片预览 */
  download_url?: string;
  /** 可 fetch 的 PDF 或在线阅读页地址 */
  preview_url?: string;
};
```

## 唯一键规则

会话内以 **`outputId`** 作为文件产物唯一键：

- 同一 `outputId` 在助手产物或用户附件中重复出现时，`sessionArtifacts` 去重并保留**最后一次**出现的文件信息
- `activeArtifactId`、列表 `:key`、`setActiveArtifactId` 参数均使用 `outputId`
- 文件名可能重复，**不可**作为唯一键

## 完整触发链路

```
ArtifactFileCard（点击）
  └─ useArtifactPreviewConsumer().openPreview({ file })
       └─ useArtifactPreviewProvider（ChatContainer）
            ├─ activeArtifactId = file.outputId
            └─ onOpen(outputId) → addCustomTab(FILE_ARTIFACT_TAB) 展开并选中
                 └─ FileArtifactPanel（列表 + 下载头，点击列表 → setActiveArtifactId）
                      └─ ArtifactPreviewHost（loader + 分类型 renderer）

容器初始化
  └─ useCustomTabProvider({ defaultTab: FILE_ARTIFACT_TAB }) 常驻挂载（不展开侧栏）；因 order:-1 排在首位，
     未主动切换过 Tab 时会成为默认选中面板；无产物时由面板展示整块空态

sessionArtifacts 变化
  └─ 仅维护命中态（无产物清空，命中项失效回落第一个）；不增删 Tab
```

分类型预览策略见 [FileArtifactPanel 预览机制](../components/message/file-artifact-panel#预览机制)。

## 设计特点

- **职责单一**：`onOpen` 控制侧栏 Tab 的打开方式，面板负责加载和渲染预览
- **ShallowRef 优先**：`activeArtifactId` 使用 `shallowRef`，避免不必要的深层响应式开销
- **Consumer 兜底**：`useArtifactPreviewConsumer` 无 Provider 时返回 `undefined`，文件卡片在无容器上下文时自动不可点击
- **与 useCustomTab 协作**：点击卡片走 `addCustomTab`（展开 + 选中）；容器初始化时通过 `defaultTab` 常驻挂载（不展开；`order: -1` 排在首位），无产物也不移除，由面板展示空态

## 关联组件

- [ChatContainer](../components/setup/chat-container) — Provider 主场景，内置「文件产物」Tab
- [FileArtifactPanel](../components/message/file-artifact-panel) — 侧栏列表与预览 Host 挂载
- [AssistantMessage](../components/message/assistant-message) — 文件产物来源（`property.artifacts`）
- [useCustomTab](./use-custom-tab) — `addCustomTab` / `ensureCustomTab` 分工
