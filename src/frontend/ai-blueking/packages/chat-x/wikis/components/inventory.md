---
name: 组件源码审计清单
slug: component-inventory
kind: guide
description: src/components 与 wiki 文档覆盖关系。
aiSummary: >
  以 packages/chat-x/src/components 为真相源列出所有组件文档覆盖情况。
  导出状态以 src/components/index.ts 及子 barrel 为准：公开可从 @blueking/chat-x import，内部仅实现契约，占位无能力。
---

# 组件源码审计清单

本文以 `packages/chat-x/src/components` 为真相源，列出源码组件与 wiki 文档的覆盖关系。导出状态以包入口 barrel 为准。

| 文档 | 能力域 | 源码位置 | 导出状态 | 覆盖 |
| ---- | ------ | -------- | -------- | ---- |
| [DetailSection 详情分段](/components/agent/detail-section) | Agent 能力 | `src/components/chat-content/flow-agent-content/detail-section.vue` | 内部 | 已覆盖 |
| [FlowAgentContent FlowAgent 执行内容](/components/agent/flow-agent-content) | Agent 能力 | `src/components/chat-content/flow-agent-content/flow-agent-content.vue` | 内部 | 已覆盖 |
| [FlowAgentNodeDetail FlowAgent 节点详情](/components/agent/flow-agent-node-detail) | Agent 能力 | `src/components/chat-content/flow-agent-content/flow-agent-node-detail.vue` | 内部 | 已覆盖 |
| [InterruptMessageRender 中断消息](/components/agent/interrupt-message) | Agent 能力 | `src/components/chat-message/interrupt-message/interrupt-message.vue` | 公开（`InterruptMessageRender`；类型仍为 `InterruptMessage`） | 已覆盖 |
| [KnowledgeRagContent 知识召回内容](/components/agent/knowledge-rag-content) | Agent 能力 | `src/components/chat-content/knowledge-rag-content/knowledge-rag-content.vue` | 内部 | 已覆盖 |
| [ReferenceDocContent 引用文档活动](/components/agent/reference-doc-content) | Agent 能力 | `src/components/chat-content/reference-doc-content/reference-doc-content.vue` | 内部 | 已覆盖 |
| [SimpleTable 简易表格](/components/agent/simple-table) | Agent 能力 | `src/components/chat-content/flow-agent-content/simple-table.vue` | 内部 | 已覆盖 |
| [ToolApprovalCard 工具审批卡片](/components/agent/tool-approval-card) | Agent 能力 | `src/components/chat-message/interrupt-message/tool-approval-card.vue` | 内部 | 已覆盖 |
| [ToolCallRender 工具调用渲染器](/components/agent/toolcall-render) | Agent 能力 | `src/components/tool-call/toolcall-render/toolcall-render.vue` | 公开（`ToolCallRender`） | 已覆盖 |
| [UserQuestionAnsweredCard 用户问题回答回显](/components/agent/user-question-answered-card) | Agent 能力 | `src/components/chat-message/interrupt-message/user-question/user-question-answered-card.vue` | 公开 | 已覆盖 |
| [UserQuestionCard 用户问题中断](/components/agent/user-question-card) | Agent 能力 | `src/components/chat-message/interrupt-message/user-question/user-question-card.vue`（一次一题分页） | 公开 | 已覆盖 |
| [UserQuestionChoice 用户问题选择题](/components/agent/user-question-choice) | Agent 能力 | `src/components/chat-message/interrupt-message/user-question/user-question-choice.vue` | 公开 | 已覆盖 |
| [UserQuestionOption 用户问题选项](/components/agent/user-question-option) | Agent 能力 | `src/components/chat-message/interrupt-message/user-question/user-question-option.vue` | 公开 | 已覆盖 |
| [DeleteTool 删除确认按钮](/components/feedback/delete-tool) | 工具与反馈 | `src/components/message-tools/delete-tool/delete-tool.vue` | 内部 | 已覆盖 |
| [MessageTime 消息时间](/components/feedback/message-time) | 工具与反馈 | `src/components/message-tools/message-time/message-time.vue` | 公开 | 已覆盖 |
| [MessageTools 消息工具栏](/components/feedback/message-tools) | 工具与反馈 | `src/components/message-tools/message-tools.vue` | 公开 | 已覆盖 |
| [ScrollBtn 滚动按钮](/components/feedback/scroll-btn) | 工具与反馈 | `src/components/ai-buttons/scroll-btn/scroll-btn.vue` | 公开 | 已覆盖 |
| [ToolBtn 工具按钮](/components/feedback/tool-btn) | 工具与反馈 | `src/components/ai-buttons/tool-btn/tool-btn.vue` | 内部 | 已覆盖 |
| [MessageUserFeedback 用户反馈](/components/feedback/user-feedback) | 工具与反馈 | `src/components/message-tools/user-feedback/user-feedback.vue` | 公开（`MessageUserFeedback`） | 已覆盖 |
| [ActivityLayout 活动布局](/components/helper/activity-layout) | 辅助能力 | `src/components/chat-content/activity-layout/activity-layout.vue` | 内部 | 已覆盖 |
| [AiLoading 三点加载](/components/helper/ai-loading) | 辅助能力 | `src/components/ai-loading/ai-loading.vue` | 公开 | 已覆盖 |
| [FileIcon 文件类型图标](/components/helper/file-icon) | 辅助能力 | `src/components/file-icon/file-icon.vue` | 公开 | 已覆盖 |
| [HighlightKeyword 关键词高亮](/components/helper/highlight-keyword) | 辅助能力 | `src/components/highlight-keyword/highlight-keyword.ts` | 公开 | 已覆盖 |
| [MessageLoading 品牌加载](/components/helper/message-loading) | 辅助能力 | `src/components/message-loading/message-loading.vue` | 公开 | 已覆盖 |
| [QuestionsContainer 问题容器占位](/components/helper/questions-container) | 辅助能力 | `src/components/ai-questions/questions-container.vue` | 占位 | 空源码占位 |
| [ResourceIcon 资源图标](/components/helper/resource-icon) | 辅助能力 | `src/components/resource-icon/resource-icon.vue` | 内部 | 已覆盖 |
| [SelectionQuestion 选择问题占位](/components/helper/selection-question) | 辅助能力 | `src/components/ai-questions/selection-question.vue` | 占位 | 空源码占位 |
| [VNodeRenderer VNode 渲染器](/components/helper/vnode-renderer) | 辅助能力 | `src/components/chat-content/vnode-renderer.ts` | 公开 | 已覆盖 |
| [AddMenuBtn 添加菜单按钮](/components/input/add-menu-btn) | 输入交互 | `src/components/ai-buttons/add-menu-btn/add-menu-btn.vue` | 内部 | 已覆盖 |
| [AiSelection 划词选择](/components/input/ai-selection) | 输入交互 | `src/components/ai-selection/ai-selection.vue` | 公开 | 已覆盖 |
| [AiSlashInput 富文本命令输入](/components/input/ai-slash-input) | 输入交互 | `src/components/chat-input/ai-slash-input/ai-slash-input.vue` | 内部 | 已覆盖 |
| [ChatInput 聊天输入框](/components/input/chat-input) | 输入交互 | `src/components/chat-input/chat-input.vue` | 公开 | 已覆盖 |
| [FileUploadBtn 文件上传按钮](/components/input/file-upload-btn) | 输入交互 | `src/components/ai-buttons/file-upload-btn/file-upload-btn.vue` | 内部 | 已覆盖（ChatInput 内部已改用 AddMenuBtn） |
| [InputAttachment 输入附件区](/components/input/input-attachment) | 输入交互 | `src/components/chat-input/input-attachment/input-attachment.vue` | 内部 | 已覆盖 |
| [InputInfoAlert 输入提示条](/components/input/input-info-alert) | 输入交互 | `src/components/chat-input/input-info-alert.vue` | 内部 | 已覆盖 |
| [InputMenuPanel 输入框菜单](/components/input/input-menu-panel) | 输入交互 | `src/components/chat-input/input-menu/`（`input-menu.vue`、`input-menu-panel.vue`、`input-menu-option.vue`、`use-input-menu.ts`、`constants.ts`） | 内部 | 已覆盖 |
| [ModelSelector 模型选择器](/components/input/model-selector) | 输入交互 | `src/components/chat-input/model-selector/model-selector.vue` | 公开 | 已覆盖 |
| [SelectionFooter 多选操作栏](/components/input/selection-footer) | 输入交互 | `src/components/selection-footer/selection-footer.vue` | 公开 | 已覆盖 |
| [ShortcutBtn 快捷指令按钮](/components/input/shortcut-btn) | 输入交互 | `src/components/ai-shortcut/shortcut-btn/shortcut-btn.vue` | 公开 | 已覆盖 |
| [ShortcutBtns 快捷指令按钮组](/components/input/shortcut-btns) | 输入交互 | `src/components/ai-shortcut/shortcut-btns/shortcut-btns.vue` | 公开 | 已覆盖 |
| [ShortcutRender 快捷指令表单](/components/input/shortcut-render) | 输入交互 | `src/components/ai-shortcut/shortcut-render/shortcut-render.vue` | 公开 | 已覆盖 |
| [SteerPendingList 改道待插入列表](/components/input/steer-pending-list) | 输入交互 | `src/components/chat-input/steer-pending-list/steer-pending-list.vue` | 公开 | 已覆盖 |
| [AiImage 图片展示](/components/medias/ai-image) | 媒体文件 | `src/components/image-preview/image.vue` | 公开 | 已覆盖 |
| [FileContent 文件内容](/components/medias/file-content) | 媒体文件 | `src/components/chat-content/file-content/file-content.vue` | 内部 | 已覆盖 |
| [ImageContent 图片内容](/components/medias/image-content) | 媒体文件 | `src/components/markdown-token/image-content/image-content.vue` | 公开 | 已覆盖 |
| [ImagePreview 图片预览](/components/medias/image-preview) | 媒体文件 | `src/components/image-preview/image-preview.vue` | 公开 | 已覆盖 |
| [ImagePreviewGroup 图片预览组](/components/medias/image-preview-group) | 媒体文件 | `src/components/image-preview/image-preview-group.vue` | 公开 | 已覆盖 |
| [PreviewToolbar 图片预览工具栏](/components/medias/preview-toolbar) | 媒体文件 | `src/components/image-preview/preview-toolbar.vue` | 内部 | 已覆盖 |
| [ActivityMessage 活动消息](/components/message/activity-message) | 消息系统 | `src/components/chat-message/activity-message/activity-message.vue` | 内部 | 已覆盖 |
| [AssistantMessage AI 助手消息](/components/message/assistant-message) | 消息系统 | `src/components/chat-message/assistant-message/assistant-message.vue` | 内部 | 已覆盖 |
| [FileArtifactPanel 文件产物预览](/components/message/file-artifact-panel) | 消息系统 | `src/components/chat-message/assistant-message/message-artifacts/file-artifact-panel.vue` | 内部 | 已覆盖 |
| [InfoMessage 信息消息](/components/message/info-message) | 消息系统 | `src/components/chat-message/info-message/info-message.vue` | 内部 | 已覆盖 |
| [LoadingMessage 加载消息](/components/message/loading-message) | 消息系统 | `src/components/chat-message/loading-message/loading-message.vue` | 内部 | 已覆盖 |
| [MessageRender 消息渲染器](/components/message/message-render) | 消息系统 | `src/components/chat-message/message-render/message-render.vue` | 公开 | 已覆盖 |
| [ReasoningMessage 推理消息](/components/message/reasoning-message) | 消息系统 | `src/components/chat-message/reasoning-message/reasoning-message.vue` | 内部 | 已覆盖 |
| [ToolMessage 工具消息](/components/message/tool-message) | 消息系统 | `src/components/chat-message/tool-message/tool-message.vue` | 内部 | 已覆盖 |
| [UserMessage 用户消息](/components/message/user-message) | 消息系统 | `src/components/chat-message/user-message/user-message.vue` | 内部 | 已覆盖 |
| [AnimationText 动画文本](/components/rendering/animation-text) | 内容渲染 | `src/components/animation-text/animation-text.vue` | 内部（公开的是 composable `useAnimationText`） | 已覆盖 |
| [CiteContent 引用内容](/components/rendering/cite-content) | 内容渲染 | `src/components/chat-content/cite-content/cite-content.vue` | 内部 | 已覆盖 |
| [CodeContent 代码块](/components/rendering/code-content) | 内容渲染 | `src/components/markdown-token/code-content/code-content.vue` | 公开 | 已覆盖 |
| [CollapsibleContent 折叠内容](/components/rendering/collapsible-content) | 内容渲染 | `src/components/chat-content/collapsible-content/collapsible-content.vue` | 内部 | 已覆盖 |
| [commonErrorContent 错误内容](/components/rendering/common-error-content) | 内容渲染 | `src/components/chat-content/common-error-content/common-error-content.vue` | 公开（`commonErrorContent`） | 已覆盖 |
| [ContentRender 内容渲染器](/components/rendering/content-render) | 内容渲染 | `src/components/chat-content/content-render/content-render.vue` | 公开 | 已覆盖 |
| [DescPanel 描述面板](/components/rendering/desc-panel) | 内容渲染 | `src/components/tool-call/desc-panel/desc-panel.vue` | 内部 | 已覆盖 |
| [KeyValueContent 键值内容](/components/rendering/key-value-content) | 内容渲染 | `src/components/chat-content/key-value-content/key-value-content.vue` | 内部 | 已覆盖 |
| [LatexContent LaTeX 公式](/components/rendering/latex-content) | 内容渲染 | `src/components/markdown-token/latex-content/latex-content.vue` | 公开 | 已覆盖 |
| [MarkdownContent Markdown 内容渲染](/components/rendering/markdown-content) | 内容渲染 | `src/components/chat-content/markdown-content/markdown-content.vue` | 公开 | 已覆盖 |
| [MentionTag 资源标签](/components/rendering/mention-tag) | 内容渲染 | `src/components/mention/mention-tag.vue`（气泡见 `mention-popover.vue`、`create-mention-tippy.ts`） | 内部 | 已覆盖 |
| [MentionText 标签文本](/components/rendering/mention-text) | 内容渲染 | `src/components/mention/mention-text.vue` | 内部 | 已覆盖 |
| [MermaidContent Mermaid 图表](/components/rendering/mermaid-content) | 内容渲染 | `src/components/markdown-token/mermaid-content/mermaid-content.vue` | 公开 | 已覆盖 |
| [ReferenceContent 引用来源](/components/rendering/reference-content) | 内容渲染 | `src/components/chat-content/reference-content/reference-content.vue` | 内部 | 已覆盖 |
| [TextContent 文本内容](/components/rendering/text-content) | 内容渲染 | `src/components/chat-content/text-content/text-content.vue` | 内部 | 已覆盖 |
| [ChatContainer 聊天容器](/components/setup/chat-container) | 对话搭建 | `src/components/chat-container/chat-container.vue` | 公开 | 已覆盖 |
| [MessageContainer 消息列表容器](/components/setup/message-container) | 对话搭建 | `src/components/chat-message/message-container/message-container.vue` | 公开 | 已覆盖 |
| [MessageMinimap 消息定位器](/components/setup/chat-container#消息定位器) | 对话搭建 | `src/components/chat-message/message-minimap/message-minimap.vue`（由 `ChatContainer` 挂载） | 内部 | 已覆盖 |
| [MessageProcessHeader 过程状态栏](/components/setup/message-container#助手过程状态栏) | 对话搭建 | `src/components/chat-message/message-process/message-process-header.vue` | 内部 | 已覆盖 |
| [MessageProcessList 过程消息列表](/components/setup/message-container#助手过程状态栏) | 对话搭建 | `src/components/chat-message/message-process/message-process-list.vue` | 内部 | 已覆盖 |
