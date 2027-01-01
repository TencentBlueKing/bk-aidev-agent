---
name: ReferenceContent 引用来源
slug: reference-content
kind: component
domain: rendering
description: 渲染引用文档/来源列表。
aiSummary: >
  渲染引用文档/来源列表。
  源码位置：src/components/chat-content/reference-content/reference-content.vue。
relatedComponents:
  - slug: content-render
    relation: ReferenceDocument 类型内容路由到本组件
  - slug: activity-message
    relation: 知识库等活动场景内嵌引用列表
sinceVersion: 1.0.0
exportStatus: internal
---

<script lang="ts" setup>
  import ReferenceContent from '../../../src/components/chat-content/reference-content/reference-content.vue'

  const basicRefs = [
    { name: '蓝鲸 PaaS 平台文档', url: 'https://bk.tencent.com' },
    { name: '组件库使用指南', url: 'https://bk.tencent.com/docs' },
  ];

  const fullRefs = [
    {
      name: '知识库文章：如何配置告警策略',
      url: 'https://bk.tencent.com/preview/article-001',
      originFileUrl: 'https://bk.tencent.com/docs/article-001',
    },
    {
      name: '最佳实践：蓝鲸运维自动化',
      url: 'https://bk.tencent.com/preview/article-002',
      originFileUrl: 'https://bk.tencent.com/docs/article-002',
    },
    {
      name: '常见问题：Agent 部署失败排查',
      url: 'https://bk.tencent.com/preview/article-003',
      originFileUrl: 'https://bk.tencent.com/docs/article-003',
    },
  ];

  const mixedRefs = [
    { name: '兼容旧字段', url: 'https://example.com/preview', originFile: 'https://example.com/origin' },
    { name: '只有一个地址', url: 'https://example.com/only' },
    { name: '地址相同', url: 'https://example.com/doc', originFileUrl: 'https://example.com/doc' },
    { name: '', url: 'https://example.com/filtered' },
  ];
</script>

# ReferenceContent 引用文档内容

> **导出状态**：内部实现，未从 `@blueking/chat-x` 包入口导出。
> 业务可通过 [ContentRender](/components/rendering/content-render) 展示列表，或通过 [MessageRender](/components/message/message-render) 展示活动消息。
> 文档站 demo 使用相对路径引入源码；不要写 `import { ReferenceContent } from '@blueking/chat-x'`。

## 源码事实

- **源码位置**：`src/components/chat-content/reference-content/reference-content.vue`
- **能力域**：内容渲染
- **能力说明**：渲染引用文档/来源列表。



> **能力域**：内容渲染

引用文档列表渲染基础组件，用于展示 AI 回复中引用的参考文档，每项包含文档图标、标题、预览与跳转操作。

主要由 `ActivityMessage`（知识库问答场景）和 `ContentRender`（`reference_document` 类型内容）内部使用。

## 标题与操作图标

点击文档标题时，按 `originFileUrl`、旧字段 `originFile`、`url` 的顺序打开第一个可用地址。请使用 HTTP(S) 地址或以 `/` 开头的站内路径。单独的文件名不能用作链接。

| 可用地址 | 点击标题 | 悬停时的操作 |
| --- | --- | --- |
| 原文和预览地址不同 | 打开原文 | “预览内容”打开 `url`，“跳转详情”打开原文 |
| 只有一个地址，或两个地址相同 | 打开该地址 | 隐藏两个操作图标 |
| 没有可用地址 | 不跳转 | 隐藏两个操作图标 |

## 基础用法

```vue
<template>
  <ContentRender :content="references" />
</template>

<script setup lang="ts">
  import { ContentRender, type ReferenceDocumentContent } from '@blueking/chat-x';

  const references: ReferenceDocumentContent[] = [
    { name: '蓝鲸 PaaS 平台文档', url: 'https://bk.tencent.com' },
    { name: '组件库使用指南', url: 'https://bk.tencent.com/docs' },
  ];
</script>
```

<div class="demo">
  <ReferenceContent :content="basicRefs" />
</div>

## 同时提供原文和预览

将知识库预览地址填入 `url`，将文档原文地址填入 `originFileUrl`。

```typescript
const references = [
  { name: '接入指南', url: 'https://example.com/preview/guide', originFileUrl: 'https://example.com/docs/guide' },
];
```

<div class="demo">
  <ReferenceContent :content="fullRefs" />
</div>

## 混合场景

`name` 为空的条目会被过滤。下例中只有第一项在悬停时显示操作图标。

```typescript
const refs = [
  { name: '兼容旧字段', url: 'https://example.com/preview', originFile: 'https://example.com/origin' },
  { name: '只有一个地址', url: 'https://example.com/only' },
  { name: '地址相同', url: 'https://example.com/doc', originFileUrl: 'https://example.com/doc' },
  { name: '', url: 'https://example.com/filtered' },
];
```

<div class="demo">
  <ReferenceContent :content="mixedRefs" />
</div>

## API

### Props

| 属性名  | 类型                         | 必填 | 说明                                          |
| ------- | ---------------------------- | ---- | --------------------------------------------- |
| content | `ReferenceDocumentContent[]` | ✓    | 引用文档列表；`name` 为空的项会被过滤，不渲染 |

### 类型定义

```typescript
export type ReferenceDocumentContent = {
  name: string; // 文档标题，同一列表内用作 key
  url: string; // 预览地址，缺少原文时作为标题链接
  originFileUrl?: string; // 原文地址
  originFile?: string; // 兼容旧字段，优先使用 originFileUrl
};
```

## 使用场景

- `ContentRender` 接收引用文档数组时展示列表。
- `ActivityMessage` 的 `reference_document` 活动使用 `content` 数组，`knowledge_rag` 活动使用 `content.referenceDocument`。两种活动共用相同的跳转规则。

## 关联组件

- [ContentRender](/components/rendering/content-render) — 内容类型分发
- [ActivityMessage](/components/message/activity-message) — 活动消息内引用
