#!/usr/bin/env node
/**
 * 小鲸消费方安装冒烟（独立于仓库 / workspace 的空目录）：
 * 1. 创建临时 fixture，仅安装 vue（固定 3.5.24）、精确版本的 @blueking/chat-helper / @blueking/chat-x，
 *    以及待验收的 @blueking/ai-blueking（registry 精确版本，或 --tarball 本地候选 tgz）；
 * 2. 使用 `npm install --strict-peer-deps`，不使用 alias / link / override / legacy-peer-deps；
 * 3. 检查包声明、npm ls、宿主与 ai-blueking 解析到的 chat-x 是否同一实例/版本，lockfile integrity 与 registry 一致；
 * 4. 用 Vite 构建一个经 @blueking/ai-blueking 公开入口渲染 ChatBot 的最小 Vue 3 应用，
 *    并在 happy-dom 中实际挂载，断言可观察 DOM；
 * 5. 当前 develop 的公开 ChatBot/chat-x 还没有 `features` 接口，本脚本不造假接口/不伪造断言；
 *    首次引入 features 的 PR 必须在此补充公开入口的可见行为正反例（确认旧实现即使改平 peer 也失败）。
 *
 * 环境变量：
 * - VERSION：核心三包版本（必填）
 * - AI_BLUEKING_TARBALL：可选，安装候选 tgz 路径；不传则从 registry 安装 @blueking/ai-blueking@VERSION
 * - REGISTRY：默认 https://registry.npmjs.org/
 * - KEEP_FIXTURE：true 时保留临时目录方便排查
 */
import { execFileSync } from 'node:child_process';
import { createHash } from 'node:crypto';
import { createRequire } from 'node:module';
import { existsSync, mkdirSync, mkdtempSync, readFileSync, realpathSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import path from 'node:path';

const VERSION = (process.env.VERSION || '').trim();
const REGISTRY = (process.env.REGISTRY || 'https://registry.npmjs.org/').replace(/\/+$/, '');
const TARBALL = (process.env.AI_BLUEKING_TARBALL || '').trim();
const VUE_VERSION = '3.5.24';
const STRICT_SEMVER_RE =
  /^(0|[1-9]\d*)\.(0|[1-9]\d*)\.(0|[1-9]\d*)(?:-(?:0|[1-9]\d*|\d*[A-Za-z-][0-9A-Za-z-]*)(?:\.(?:0|[1-9]\d*|\d*[A-Za-z-][0-9A-Za-z-]*))*)?(?:\+(?:[0-9A-Za-z-]+(?:\.[0-9A-Za-z-]+)*))?$/;

const fail = message => {
  console.error(`::error::${message}`);
  process.exit(1);
};

if (!STRICT_SEMVER_RE.test(VERSION)) fail(`VERSION "${VERSION}" 不是严格 semver`);
if (TARBALL && !existsSync(TARBALL)) fail(`AI_BLUEKING_TARBALL 不存在：${TARBALL}`);

const run = (cmd, args, cwd, env = {}) => {
  try {
    return execFileSync(cmd, args, {
      cwd,
      env: { ...process.env, ...env },
      encoding: 'utf8',
      stdio: ['ignore', 'pipe', 'pipe'],
    });
  } catch (err) {
    const stdout = err.stdout ? String(err.stdout).slice(-4000) : '';
    const stderr = err.stderr ? String(err.stderr).slice(-4000) : '';
    throw new Error(`${cmd} ${args.join(' ')} 失败：\n${stdout}\n${stderr}`);
  }
};

const fetchJson = async url => {
  const res = await fetch(url, { signal: AbortSignal.timeout(20_000) });
  if (!res.ok) throw new Error(`GET ${url} HTTP ${res.status}`);
  return res.json();
};

const findPackageJsonDirs = (root, packageName) => {
  const nodeModules = path.join(root, 'node_modules');
  if (!existsSync(nodeModules)) return [];
  const pattern = `${packageName}/package.json`;
  try {
    return run('find', ['node_modules', '-path', `*${pattern}`, '-type', 'f'], root)
      .split('\n')
      .filter(Boolean)
      .map(rel => path.resolve(root, rel));
  } catch {
    return [];
  }
};

const walkUpPackageVersion = file => {
  let dir = path.dirname(file);
  while (true) {
    const pkg = path.join(dir, 'package.json');
    if (existsSync(pkg)) return JSON.parse(readFileSync(pkg, 'utf8')).version;
    const parent = path.dirname(dir);
    if (parent === dir) return null;
    dir = parent;
  }
};

const main = async () => {
  const fixture = mkdtempSync(path.join(tmpdir(), 'ai-blueking-consumer-smoke-'));
  console.log(`fixture: ${fixture}`);

  const pkg = {
    name: 'ai-blueking-consumer-smoke',
    private: true,
    type: 'module',
    dependencies: {
      '@blueking/ai-blueking': TARBALL ? `file:${path.resolve(TARBALL)}` : VERSION,
      '@blueking/chat-helper': VERSION,
      '@blueking/chat-x': VERSION,
      vue: VUE_VERSION,
    },
    devDependencies: {
      '@vitejs/plugin-vue': '6.1.2',
      '@vue/test-utils': '2.4.6',
      'happy-dom': '20.3.7',
      less: '4.6.4',
      vite: '8.0.8',
    },
  };
  writeFileSync(path.join(fixture, 'package.json'), `${JSON.stringify(pkg, null, 2)}\n`);

  console.log('安装候选包（npm install --strict-peer-deps，无 alias/link/override）...');
  run(
    'npm',
    ['install', '--strict-peer-deps', '--no-audit', '--no-fund', '--registry', REGISTRY],
    fixture,
    { npm_config_registry: REGISTRY },
  );

  // 1. 包声明与解析实例
  const chatXFiles = findPackageJsonDirs(fixture, '@blueking/chat-x');
  if (chatXFiles.length !== 1) {
    fail(`消费方安装后 @blueking/chat-x 应只有 1 份，实际 ${chatXFiles.length} 份：${chatXFiles.join(', ')}`);
  }
  const chatXPkg = JSON.parse(readFileSync(chatXFiles[0], 'utf8'));
  if (chatXPkg.version !== VERSION) fail(`实际解析 chat-x 版本 ${chatXPkg.version}，预期 ${VERSION}`);
  const aiPkgPath = path.join(fixture, 'node_modules/@blueking/ai-blueking/package.json');
  const aiPkg = JSON.parse(readFileSync(aiPkgPath, 'utf8'));
  if (aiPkg.version !== VERSION) fail(`实际安装 ai-blueking 版本 ${aiPkg.version}，预期 ${VERSION}`);
  if (aiPkg.dependencies?.['@blueking/chat-x'] !== VERSION) {
    fail(`ai-blueking dependencies['@blueking/chat-x']=${aiPkg.dependencies?.['@blueking/chat-x']}，预期 ${VERSION}`);
  }
  const aiChatXPeer = aiPkg.peerDependencies?.['@blueking/chat-x'];
  if (aiChatXPeer !== undefined && aiChatXPeer !== VERSION) {
    fail(`ai-blueking peerDependencies['@blueking/chat-x']=${aiChatXPeer}，预期 ${VERSION}（未声明则跳过）`);
  }
  if (aiPkg.dependencies?.['@blueking/chat-helper'] !== VERSION) {
    fail(`ai-blueking dependencies['@blueking/chat-helper']=${aiPkg.dependencies?.['@blueking/chat-helper']}，预期 ${VERSION}`);
  }
  for (const [field, deps] of Object.entries({
    dependencies: aiPkg.dependencies,
    peerDependencies: aiPkg.peerDependencies,
    devDependencies: aiPkg.devDependencies,
  })) {
    for (const [name, spec] of Object.entries(deps || {})) {
      if (typeof spec === 'string' && /^(workspace:|link:)/.test(spec)) {
        fail(`安装后 ai-blueking ${field}['${name}'] 残留 ${spec}`);
      }
    }
  }

  // 宿主与 ai-blueking 各自解析到同一个 chat-x 实例（realpath + 版本）
  const aiBluekingDir = path.join(fixture, 'node_modules/@blueking/ai-blueking');
  const nestedCandidates = findPackageJsonDirs(aiBluekingDir, '@blueking/chat-x');
  if (nestedCandidates.length > 0) {
    fail(`ai-blueking 下发现嵌套 @blueking/chat-x，重复实例：${nestedCandidates.join(', ')}`);
  }
  const requireHost = createRequire(path.join(fixture, 'smoke.cjs'));
  const requireAi = createRequire(aiPkgPath);
  let hostEntry;
  let aiEntry;
  try {
    hostEntry = requireHost.resolve('@blueking/chat-x');
    aiEntry = requireAi.resolve('@blueking/chat-x');
  } catch (err) {
    fail(`解析 @blueking/chat-x 入口失败：${err.message}`);
  }
  if (realpathSync(hostEntry) !== realpathSync(aiEntry)) {
    fail(`宿主与 ai-blueking 解析到的 chat-x 入口不是同一文件：${realpathSync(hostEntry)} vs ${realpathSync(aiEntry)}`);
  }
  const hostChatXVersion = walkUpPackageVersion(hostEntry);
  const aiChatXVersion = walkUpPackageVersion(aiEntry);
  if (hostChatXVersion !== VERSION || aiChatXVersion !== VERSION) {
    fail(`解析到的 chat-x 版本不一致：host=${hostChatXVersion} ai=${aiChatXVersion} 预期 ${VERSION}`);
  }

  const lsJson = JSON.parse(run('npm', ['ls', '--all', '--json', '--registry', REGISTRY], fixture));
  const chatXEntries = [];
  const walk = (node, chain) => {
    if (!node || typeof node !== 'object') return;
    for (const [name, dep] of Object.entries(node.dependencies || {})) {
      if (name === '@blueking/chat-x') chatXEntries.push({ chain: [...chain, name], version: dep.version });
      walk(dep, [...chain, name]);
    }
  };
  walk(lsJson, []);
  const versions = new Set(chatXEntries.map(item => item.version));
  if (versions.size !== 1 || [...versions][0] !== VERSION) {
    fail(`npm ls 中 @blueking/chat-x 版本不唯一或不为 ${VERSION}: ${JSON.stringify(chatXEntries)}`);
  }
  if (lsJson.problems?.length) fail(`npm ls 存在问题：${lsJson.problems.join('; ')}`);

  // lockfile integrity：chat-helper/chat-x 与 registry 一致；ai-blueking 与本地候选或 registry 一致
  const lock = JSON.parse(readFileSync(path.join(fixture, 'package-lock.json'), 'utf8'));
  for (const name of ['@blueking/chat-helper', '@blueking/chat-x']) {
    const meta = await fetchJson(`${REGISTRY}/${encodeURIComponent(name)}/${encodeURIComponent(VERSION)}`);
    const lockEntry = lock.packages?.[`node_modules/${name}`];
    if (!lockEntry) fail(`package-lock.json 缺少 node_modules/${name}`);
    if (lockEntry.version !== VERSION) fail(`lockfile ${name} 版本 ${lockEntry.version} != ${VERSION}`);
    if (lockEntry.integrity !== meta?.dist?.integrity) {
      fail(`lockfile ${name} integrity ${lockEntry.integrity} 与 registry ${meta?.dist?.integrity} 不一致`);
    }
  }
  const aiLockEntry = lock.packages?.['node_modules/@blueking/ai-blueking'];
  if (!aiLockEntry || aiLockEntry.version !== VERSION) {
    fail(`lockfile @blueking/ai-blueking 版本异常：${JSON.stringify(aiLockEntry)}`);
  }
  let expectedAiIntegrity;
  if (TARBALL) {
    expectedAiIntegrity = `sha512-${createHash('sha512').update(readFileSync(TARBALL)).digest('base64')}`;
    if (process.env.EXPECTED_AI_BLUEKING_INTEGRITY && process.env.EXPECTED_AI_BLUEKING_INTEGRITY !== expectedAiIntegrity) {
      fail(`候选 ai-blueking tarball integrity ${expectedAiIntegrity} 与预期 ${process.env.EXPECTED_AI_BLUEKING_INTEGRITY} 不一致（候选被替换？）`);
    }
  } else {
    const meta = await fetchJson(`${REGISTRY}/${encodeURIComponent('@blueking/ai-blueking')}/${encodeURIComponent(VERSION)}`);
    expectedAiIntegrity = meta?.dist?.integrity;
    if (process.env.EXPECTED_AI_BLUEKING_INTEGRITY && process.env.EXPECTED_AI_BLUEKING_INTEGRITY !== expectedAiIntegrity) {
      fail(`registry ai-blueking integrity ${expectedAiIntegrity} 与预期 ${process.env.EXPECTED_AI_BLUEKING_INTEGRITY} 不一致`);
    }
  }
  if (aiLockEntry.integrity !== expectedAiIntegrity) {
    fail(`lockfile @blueking/ai-blueking integrity ${aiLockEntry.integrity} 与预期 ${expectedAiIntegrity} 不一致`);
  }
  console.log('✓ 依赖声明、单实例解析、lockfile integrity 检查通过');

  // 2. Vite 构建
  mkdirSync(path.join(fixture, 'src'), { recursive: true });
  writeFileSync(
    path.join(fixture, 'index.html'),
    '<!doctype html><html><body><div id="app"></div><script type="module" src="/src/main.js"></script></body></html>\n',
  );
  writeFileSync(
    path.join(fixture, 'vite.config.js'),
    "import { defineConfig } from 'vite';\nimport vue from '@vitejs/plugin-vue';\nexport default defineConfig({ plugins: [vue()] });\n",
  );
  writeFileSync(
    path.join(fixture, 'src/App.vue'),
    `<script setup>\nimport { ChatBot } from '@blueking/ai-blueking';\n</script>\n<template>\n  <ChatBot url="/api/ai" :auto-load="false" />\n</template>\n`,
  );
  writeFileSync(path.join(fixture, 'src/main.js'), "import { createApp } from 'vue';\nimport App from './App.vue';\ncreateApp(App).mount('#app');\n");
  run(path.join(fixture, 'node_modules/.bin/vite'), ['build'], fixture);
  if (!existsSync(path.join(fixture, 'dist/index.html'))) fail('Vite build 未产出 dist/index.html');
  console.log('✓ Vite 构建公开入口 ChatBot 通过');

  // 3. 用 Vite 打一个把公开入口 ChatBot 挂载逻辑打包的自包含 ESM，再在 happy-dom 中实际挂载
  writeFileSync(
    path.join(fixture, 'src/mount-app.js'),
    `import { createApp, h, nextTick } from 'vue';
import { ChatBot } from '@blueking/ai-blueking';
export async function mountChatBot(root) {
  let mountError = null;
  const app = createApp({ render: () => h(ChatBot, { url: '/api/ai', autoLoad: false }) });
  app.config.errorHandler = err => { mountError = err; };
  app.mount(root);
  await nextTick();
  await new Promise(resolve => setTimeout(resolve, 100));
  if (mountError) throw mountError;
  return { unmount: () => app.unmount() };
}
`,
  );
  writeFileSync(
    path.join(fixture, 'vite.mount.config.js'),
    `import { defineConfig } from 'vite';
import vue from '@vitejs/plugin-vue';
export default defineConfig({
  plugins: [vue()],
  build: {
    outDir: 'dist-mount',
    emptyOutDir: true,
    lib: { entry: 'src/mount-app.js', formats: ['es'], fileName: 'mount-app' },
    cssCodeSplit: false,
  },
});
`,
  );
  run(path.join(fixture, 'node_modules/.bin/vite'), ['build', '--config', 'vite.mount.config.js'], fixture);
  const mountBundle = existsSync(path.join(fixture, 'dist-mount/mount-app.js'))
    ? path.join(fixture, 'dist-mount/mount-app.js')
    : path.join(fixture, 'dist-mount/mount-app.mjs');
  if (!existsSync(mountBundle)) fail('Vite mount bundle 未产出');
  const mountFile = path.join(fixture, 'mount-smoke.mjs');
  writeFileSync(
    mountFile,
    `import { Window } from 'happy-dom';
const win = new Window({ url: 'http://localhost/' });
for (const key of ['window','document','navigator','HTMLElement','HTMLInputElement','HTMLTextAreaElement','HTMLDivElement','HTMLButtonElement','HTMLImageElement','HTMLCanvasElement','Element','Node','NodeList','SVGElement','MutationObserver','getComputedStyle','requestAnimationFrame','cancelAnimationFrame','Event','CustomEvent','UIEvent','MouseEvent','PointerEvent','KeyboardEvent','FocusEvent','InputEvent','TouchEvent','DragEvent','WheelEvent','ClipboardEvent','IntersectionObserver','ResizeObserver','DOMParser','XMLHttpRequest','FileReader','Blob','File','FormData','CSSStyleSheet','Image','localStorage','sessionStorage']) {
  if (!(key in win)) continue;
  try {
    Object.defineProperty(globalThis, key, { value: win[key], configurable: true, writable: true });
  } catch {}
}
globalThis.ResizeObserver ??= class { observe() {} unobserve() {} disconnect() {} };
globalThis.matchMedia ??= () => ({ matches: false, addEventListener() {}, removeEventListener() {}, addListener() {}, removeListener() {} });
const { mountChatBot } = await import(${JSON.stringify(mountBundle)});
const root = document.createElement('div');
root.id = 'app';
document.body.appendChild(root);
const handle = await mountChatBot(root);
const el = document.querySelector('.ai-chatbot');
if (!el) throw new Error('ChatBot 未渲染 .ai-chatbot');
const renderedNodes = el.querySelectorAll('*').length;
if (renderedNodes === 0) throw new Error('ChatBot 未渲染内部元素');
console.log('mounted ChatBot DOM ok:', el.className, 'nodes=', renderedNodes);
handle.unmount();
`,
  );
  const mountOut = run('node', [mountFile], fixture);
  console.log(mountOut.trim());
  console.log('✓ 公开入口组件在独立 Vue 3 + happy-dom 环境实际挂载成功');

  console.log(`✓ 消费方冒烟通过：ai-blueking@${VERSION}（chat-x=${chatXPkg.version}, chat-helper=${VERSION}）`);
  console.log(`KEEP_FIXTURE=${process.env.KEEP_FIXTURE === 'true' ? fixture : 'false'}`);
};

main().catch(err => {
  fail(err.message);
});
