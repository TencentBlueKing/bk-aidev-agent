# ai-blueking-docs

AI 小鲸智能对话组件文档站 npm 包。将 VitePress 文档站打包为可插拔的 Koa 中间件，支持在主站任意路由下挂载。

## 安装

```bash
npm install ai-blueking-docs
```

本包不在运行时依赖 `@blueking/ai-blueking`。宿主无需对齐 SDK 版本即可并列安装；文档内 Demo 使用本发布版本预构建的快照。

Peer dependencies（需要主站自行安装）：

```bash
npm install koa koa-mount @koa/router koa-send
```

## 使用

### NestJS / Express（推荐）

```ts
import {
  createDocsAssetService,
  getDefaultStaticDir,
  resolveDocsBasePath,
  dispatchMockAguiRequest,
} from 'ai-blueking-docs';

// siteUrl 与主站 SITE_URL 一致，如 '' 或 '/prod--foo'
const docsBase = resolveDocsBasePath(siteUrl); // => '/docs' 或 '/prod--foo/docs'

const assetService = createDocsAssetService({
  staticDir: getDefaultStaticDir(),
  basePath: docsBase,
  // BK_AIDEV_URL：顶栏「返回 AIDev」按钮跳转；BK_AIDEV_API_URL：在线 Demo
  globals: {
    BK_AIDEV_API_URL: process.env.BK_AIDEV_API_URL || '',
    BK_AIDEV_URL: process.env.BK_AIDEV_URL || '',
  },
});

// GET 请求：assetService.handleGet(relativePath) 返回 text/file/not_found
// Mock API：dispatchMockAguiRequest(method, relativePath, body, res)
```

主站子路径部署时，入口链接与运行时 base 均使用 `SITE_URL + '/docs'`。

### Koa 挂载（兼容）

```js
const mount = require('koa-mount');
const { createDocsMiddleware } = require('ai-blueking-docs');

// 挂载文档站到 /docs 路由
app.use(mount('/docs', createDocsMiddleware()));
```

### 含 Mock API（支持在线 Demo）

```js
const mount = require('koa-mount');
const { createDocsMiddleware, createMockAguiRouter } = require('ai-blueking-docs');

// 挂载文档站
// BK_AIDEV_URL：顶栏「返回 AIDev」按钮跳转；BK_AIDEV_API_URL：在线 Demo
app.use(mount('/docs', createDocsMiddleware({
  globals: {
    BK_AIDEV_API_URL: process.env.BK_AIDEV_API_URL || '',
    BK_AIDEV_URL: process.env.BK_AIDEV_URL || '',
  }
})));

// 挂载 mock API（让文档中的在线 Demo 可用）
app.use(mount('/docs/mock-agui/api', createMockAguiRouter()));
```

### 全局变量注入

```js
app.use(mount('/docs', createDocsMiddleware({
  globals: {
    BK_AIDEV_API_URL: 'https://api.example.com/prod/bk_plugin/plugin_api/',
    BK_AIDEV_URL: 'https://bkaidev.example.com',
  }
})));
```

注入的变量会作为 `window.BK_AIDEV_URL`、`window.BK_AIDEV_API_URL` 出现在 HTML 的 `<head>` 中。

| 变量 | 用途 |
| --- | --- |
| `BK_AIDEV_URL` | 顶栏「返回 AIDev」按钮跳转地址；空字符串或不传则隐藏按钮 |
| `BK_AIDEV_API_URL` | 文档页在线 Demo 的智能体 API；空则 Demo 显示提示、不加载组件 |

### 卸载

```bash
npm uninstall ai-blueking-docs
```

移除 Koa 服务中的挂载代码即可，主站无任何其他改动。

## API

### `createDocsMiddleware(options?)`

创建文档站 Koa 中间件。

**Options:**
- `staticDir?: string` — 静态文件目录，默认为包内的 `dist/static/`
- `basePath?: string` — 运行时 base；未指定时从 `koa-mount` 的 `ctx.mountPath` 推导
- `globals?: Record<string, string>` — 注入到 HTML `<head>` 的全局变量。常用：`BK_AIDEV_URL`（返回 AIDev）、`BK_AIDEV_API_URL`（在线 Demo）

### `createDocsAssetService(options)`

框架无关的静态资源服务（NestJS / Express 推荐）。`options.basePath` 必填；`globals` 与中间件相同。

### `createMockAguiRouter()`

创建 Mock AG-UI API Koa 路由。提供 REST + SSE 流式对话模拟，用于文档中的在线 Demo（智能体信息、模型、会话、消息、快捷指令、停止生成等，足以驱动完整的 `AIBlueking`）。

### `createMockAguiNodeMiddleware()`

与上面相同的 Mock，connect 风格中间件，适用于 Express / Vite dev server：

```js
app.use('/docs/mock-agui/api', createMockAguiNodeMiddleware());
```

两者共用 `dispatchMockAguiRequest` 一份实现。Mock 状态保存在进程内存中，按请求头 `x-mock-client`（文档站 Demo 自动为每个标签页生成）隔离访客，并对访客数、会话数、消息数设上限。

### `warmCache(staticDir: string)`

预热 HTML 缓存。可选，在生产环境启动时调用以避免首次请求的文件读取延迟。

## 开发

```bash
# 本地开发（VitePress 原有体验不变）
pnpm dev

# 构建独立站点（base = /，用于 Express 服务直接部署）
pnpm build

# 预览独立站点（pnpm build + Express，含 mock API）
pnpm preview

# 预览 npm 包构建产物（pnpm build:npm 后 dist/static/，含 __DOCS_BASE__ 替换）
# 访问 http://localhost:4173/（根路径），不要带 /__DOCS_BASE__/
pnpm preview:npm

# 生产静态服务（自动识别 dist/ 或 dist/static/）
pnpm server
# 或指定目录 / 注入运行时全局变量：
# DOCS_STATIC_DIR=./dist/static DOCS_BASE=/ BK_AIDEV_URL=https://... BK_AIDEV_API_URL=https://... pnpm server
#
# 本地 pnpm dev 读取 docs/.env.development（可填 BK_AIDEV_URL / BK_AIDEV_API_URL）
# pnpm preview / preview:npm 读取 docs/.env（git 忽略，需自行创建）

# 构建 npm 包（base = __DOCS_BASE__/，用于中间件运行时替换）
pnpm build:npm
```

### 两种构建模式的区别

本项目有两种构建模式，产出不同的 `dist/`，适用于不同场景：

| | 独立构建 (`pnpm build`) | npm 包构建 (`pnpm build:npm`) |
|---|---|---|
| **base 路径** | `/` | `__DOCS_BASE__/`（占位符） |
| **用途** | 直接部署到站点根路径，由 Express 服务 (`server.cjs`) 提供服务 | 打包为 npm 包，由主站 Koa 中间件在任意路由下挂载 |
| **HTML 中的路径** | `/assets/style.css` | `__DOCS_BASE__/assets/style.css` |
| **运行时** | 路径已确定，无需替换 | 中间件将 `__DOCS_BASE__/` 替换为实际挂载路径（如 `/docs/`） |
| **命令** | `pnpm build` / `pnpm preview` | `pnpm build:npm` |

> `server.cjs` 与 npm 包的 Koa 中间件都会把无后缀地址映射到页面文件：`/guide/introductions` → `guide/introductions.html`，`/demos/` → `demos/index.html`；找不到对应页面时才回退到首页。

**为什么要区分？** VitePress 构建时必须确定 base 路径（用于路由和资源引用）。独立部署时 base 固定为 `/`；npm 包需要支持任意路由挂载，所以构建时使用占位符，运行时由中间件替换。

## 工作原理

构建时 VitePress 使用 `__DOCS_BASE__/` 作为 base 路径占位符。运行时 Koa 中间件读取 HTML 文件并将占位符替换为实际的挂载路径。静态资源（JS/CSS/图片）直接提供服务，不做替换。
