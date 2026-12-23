import { defineConfig } from "vitepress"
import { createMockAguiNodeMiddleware } from "../../src/mock-node-adapter.ts"
import { buildDemosSidebar } from "./demos-catalog.ts"
import { resolveDevRuntimeGlobalsScript } from "./utils/dev-runtime-globals.js"
import { aiBluekingVersion as version } from "./utils/resolve-sdk-version.js"

const base = process.env.VITEPRESS_BASE || '/__DOCS_BASE__/'
const faviconHref = `${base.endsWith("/") ? base : `${base}/`}ai-logo.svg`

export default defineConfig({
  title: "AI 小鲸",
  description: `智能对话组件文档 — SDK v${version}`,
  lang: "zh-CN",
  base,
  head: [["link", { rel: "icon", type: "image/svg+xml", href: faviconHref }]],
  /** 文档内嵌 bkui-vue / chat-x 等组件仅针对浅色主题调优，固定浅色避免深色模式样式错乱 */
  appearance: false,
  outDir: "../dist",
  themeConfig: {
    logo: "/ai-logo.svg",
    nav: [
      { text: "指南", link: "/guide/introductions", activeMatch: "/guide/" },
      { text: "API 文档", link: "/api/overview", activeMatch: "/api/" },
      { text: "示例", link: "/demos/", activeMatch: "/demos/" },
      { text: "更新日志", link: "/changelog" },
      { text: "常见问题", link: "/faq" },
      {
        text: version,
        items: [
          { text: "更新日志", link: "/changelog" },
          { text: "v1.x → v2.0 迁移指南", link: "/guide/migration-2.0" },
        ],
      },
    ],

    sidebar: {
      "/guide/": [
        {
          text: "开始",
          items: [
            { text: "组件介绍", link: "/guide/introductions" },
            { text: "快速开始", link: "/guide/quick-start" },
          ],
        },
        {
          text: "集成模式",
          items: [
            { text: "AIBlueking 浮窗模式", link: "/guide/integration-modes/aiblueking-floating" },
            { text: "ChatBot 页面嵌入模式", link: "/guide/integration-modes/chatbot-embedded" },
            { text: "Standalone 非 Vue 宿主", link: "/guide/integration-modes/standalone-bundle" },
            { text: "原子组件组装", link: "/guide/integration-modes/atomic-composition" },
          ],
        },
        {
          text: "功能说明",
          items: [
            { text: "聊天交互", link: "/guide/core-features/chat-interaction" },
            { text: "蓝鲸行内富文本", link: "/guide/core-features/markdown-inline-style" },
            { text: "内容引用", link: "/guide/core-features/content-referencing" },
            { text: "快捷指令", link: "/guide/core-features/shortcuts" },
            { text: "提示词与资源", link: "/guide/core-features/prompts" },
            { text: "会话管理", link: "/guide/core-features/session-management" },
            { text: "模型选择", link: "/guide/core-features/model-selection" },
            { text: "消息分享", link: "/guide/core-features/sharing" },
            { text: "消息自定义渲染", link: "/guide/core-features/custom-message-rendering" },
            { text: "侧栏 Tab 自定义渲染", link: "/guide/core-features/side-render-customization" },
            { text: "UI 定制", link: "/guide/core-features/ui-customization" },
            { text: "Skill 指引", link: "/guide/core-features/skill-guide" },
          ],
        },
        {
          text: "高级用法",
          items: [
            { text: "自定义会话列表", link: "/guide/advanced-usage/external-session-list" },
            { text: "自定义请求", link: "/guide/advanced-usage/custom-requests" },
            { text: "编程式控制", link: "/guide/advanced-usage/programmatic-control" },
            { text: "多 Agent 切换", link: "/guide/advanced-usage/multi-agent-switching" },
          ],
        },
        {
          text: "架构与内部设计",
          collapsed: true,
          items: [
            { text: "架构概览", link: "/guide/architecture" },
            { text: "Manager 模式", link: "/guide/internals/manager-pattern" },
            { text: "事件系统", link: "/guide/internals/event-system" },
            { text: "初始化生命周期", link: "/guide/internals/chat-bootstrap" },
            { text: "消息属性系统", link: "/guide/internals/message-property" },
          ],
        },
        {
          text: "版本迁移",
          items: [{ text: "从 v1.x 迁移到 v2.0", link: "/guide/migration-2.0" }],
        },
      ],
      "/api/": [
        { text: "API 概览", link: "/api/overview" },
        {
          text: "@blueking/ai-blueking",
          collapsed: false,
          items: [
            { text: "ChatBot 组件", link: "/api/ai-blueking/chatbot" },
            { text: "AIBlueking 组件", link: "/api/ai-blueking/aiblueking" },
            { text: "Standalone 子入口", link: "/api/ai-blueking/standalone" },
            { text: "业务管理器", link: "/api/ai-blueking/managers" },
            { text: "类型定义", link: "/api/ai-blueking/types" },
          ],
        },
        {
          text: "@blueking/chat-x",
          collapsed: false,
          items: [
            { text: "UI 组件", link: "/api/chat-x/components" },
            { text: "类型定义", link: "/api/chat-x/types" },
          ],
        },
        {
          text: "@blueking/chat-helper",
          collapsed: false,
          items: [
            { text: "SDK 模块", link: "/api/chat-helper/sdk" },
            { text: "类型定义", link: "/api/chat-helper/types" },
          ],
        },
      ],
      "/demos/": buildDemosSidebar(),
    },

    socialLinks: [{ icon: "github", link: "https://github.com/TencentBlueKing/bk-aidev-agent" }],

    footer: {
      message: "All Rights Reserved. 腾讯蓝鲸 版权所有",
      copyright: "Copyright © 2025 Blueking",
    },
    search: {
      provider: "local",
    },
  },
  vite: {
    plugins: [
      {
        name: "inject-dev-runtime-globals",
        apply: "serve",
        transformIndexHtml() {
          const script = resolveDevRuntimeGlobalsScript({ mode: "development" })
          if (!script) {
            return []
          }
          return [{ tag: "script", children: script, injectTo: "head" }]
        },
      },
      {
        name: "mock-agui-api",
        configureServer(server) {
          server.middlewares.use("/mock-agui/api", createMockAguiNodeMiddleware())
        },
      },
    ],
    ssr: {
      noExternal: ["@blueking/ai-blueking", "@blueking/chat-x", "@blueking/chat-helper", "bkui-vue"],
    },
    define: {
      __AI_BLUEKING_VERSION__: JSON.stringify(version),
    },
  },
})
