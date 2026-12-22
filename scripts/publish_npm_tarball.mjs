#!/usr/bin/env node
/**
 * 发布一个已经构建好的 npm tarball（当前用于 ai-blueking-docs），并在发布前后做一致性校验：
 * 1. 校验 tarball 内 package/package.json 的 name/version 与输入一致，计算 dist.integrity；
 * 2. 查询 registry 上该版本是否已存在：
 *    - 已存在：写入模式始终拒绝，仅 VERIFY_ONLY 模式可验收原产物；
 *    - 不存在：仅写入模式执行一次 npm publish；WRITE_ONLY 成功后立即交由工作流保存回执；
 *    - 其他查询错误立即失败；
 * 3. 发布/跳过之后轮询 registry 直到版本可见，核对 dist.integrity 与目标 dist-tag 指向该版本；
 *    超时或 tag 不符时失败并打印恢复提示（不会重复发布同一版本）。
 *
 * 环境变量：
 * - PACKAGE_NAME / VERSION / TARBALL: 必填
 * - TARGET_TAG: 发布使用的 dist-tag（必填，如 rel-1234-stage）
 * - REGISTRY: 默认 https://registry.npmjs.org/
 * - VERIFY_WAIT_SECONDS: 发布后等待可见与 tag 生效的最长秒数（默认 900）
 * - RETRY_INTERVAL_SECONDS: 轮询间隔秒数（默认 10）
 * - VERIFY_ONLY: true/1 时只校验已有版本与 tag，不执行发布（用于本地/排障）
 *
 * 认证：npm publish 由 npm CLI 处理（Actions 中使用 Trusted Publishing OIDC，无长期 npm 凭据）。
 */
import { execFileSync } from 'node:child_process';
import { createHash } from 'node:crypto';
import { existsSync, readFileSync } from 'node:fs';

import { existingVersionDecision, NPMJS_REGISTRY, normalizeRegistry, validateManifestDeclaration } from './npm-release-utils.mjs';

const REGISTRY = normalizeRegistry(process.env.REGISTRY || NPMJS_REGISTRY);
const PACKAGE_NAME = (process.env.PACKAGE_NAME || '').trim();
const VERSION = (process.env.VERSION || '').trim();
const TARBALL = (process.env.TARBALL || '').trim();
const TARGET_TAG = (process.env.TARGET_TAG || '').trim();
const VERIFY_ONLY = /^(1|true|yes)$/i.test(process.env.VERIFY_ONLY || '');

// 正式候选 tag 只能由批次生成：rel-<batch>-stage（禁止直发 beta/rc/latest、pv-*、preview）
const RELEASE_STAGE_TAG_RE = /^rel-[a-z0-9][a-z0-9.-]*-stage$/;
const PROTECTED_TAGS = new Set(['latest', 'beta', 'rc', 'alpha', 'dev', 'tui', 'next']);

const fail = message => {
  console.error(`::error::${message}`);
  process.exit(1);
};

const parseNonNegativeInt = (raw, name, fallback) => {
  if (raw === undefined || raw === '') return fallback;
  if (!/^\d+$/.test(String(raw).trim())) fail(`${name} 必须是非负整数秒数`);
  return Number(String(raw).trim());
};

const verifyWaitSeconds = parseNonNegativeInt(process.env.VERIFY_WAIT_SECONDS, 'VERIFY_WAIT_SECONDS', 900);
const retryIntervalSeconds = parseNonNegativeInt(
  process.env.RETRY_INTERVAL_SECONDS,
  'RETRY_INTERVAL_SECONDS',
  10,
);

if (!PACKAGE_NAME) fail('缺少 PACKAGE_NAME');
if (!/^(0|[1-9]\d*)\.(0|[1-9]\d*)\.(0|[1-9]\d*)(?:-(?:0|[1-9]\d*|\d*[A-Za-z-][0-9A-Za-z-]*)(?:\.(?:0|[1-9]\d*|\d*[A-Za-z-][0-9A-Za-z-]*))*)?(?:\+(?:[0-9A-Za-z-]+(?:\.[0-9A-Za-z-]+)*))?$/.test(VERSION)) fail(`VERSION "${VERSION}" 不是严格 semver`);
const allowProtectedForVerifyOnly =
  VERIFY_ONLY && /^(1|true|yes)$/i.test(process.env.ALLOW_PROTECTED_TARGET_TAG || '');
if (PROTECTED_TAGS.has(TARGET_TAG)) {
  if (!allowProtectedForVerifyOnly) {
    fail(
      `发布 workflow 不允许直接写正式 dist-tag "${TARGET_TAG}"；请先发布到临时 tag（如 *-next），验证后再用 promote workflow 提升`,
    );
  }
} else if (!RELEASE_STAGE_TAG_RE.test(TARGET_TAG) || /preview/i.test(TARGET_TAG)) {
  fail(`TARGET_TAG "${TARGET_TAG}" 必须是由批次生成的正式候选 tag（形如 rel-<batch>-stage）`);
}
if (!TARBALL || !existsSync(TARBALL)) fail(`TARBALL 不存在：${TARBALL}`);

const sleep = seconds => {
  if (seconds <= 0) return;
  execFileSync('sleep', [String(seconds)]);
};

// 1. 校验 tarball 内 package.json / 声明 / 入口与 integrity（独立于 build job 再校验一次）
let manifest;
let tarFiles;
try {
  const raw = execFileSync('tar', ['-xzOf', TARBALL, 'package/package.json'], {
    encoding: 'utf8',
    stdio: ['ignore', 'pipe', 'pipe'],
  });
  manifest = JSON.parse(raw);
  tarFiles = new Set(
    execFileSync('tar', ['-tzf', TARBALL], { encoding: 'utf8' })
      .split('\n')
      .filter(Boolean)
      .filter(item => item.startsWith('package/'))
      .map(item => item.slice('package/'.length)),
  );
} catch (err) {
  fail(`读取 tarball 失败：${err.message}`);
}
const declarationErrors = validateManifestDeclaration({
  manifest,
  packageName: PACKAGE_NAME,
  version: VERSION,
  files: tarFiles,
  expectedRegistry: REGISTRY,
});
if (Object.keys(manifest.publishConfig || {}).some(key => !['access', 'registry'].includes(key))) {
  fail('Unexpected publishConfig override');
}
if (declarationErrors.length) fail(declarationErrors.join('; '));
const tarballBytes = readFileSync(TARBALL);
const expectedIntegrity = `sha512-${createHash('sha512').update(tarballBytes).digest('base64')}`;
if (process.env.EXPECTED_TARBALL_INTEGRITY && process.env.EXPECTED_TARBALL_INTEGRITY !== expectedIntegrity) {
  fail(
    `tarball integrity ${expectedIntegrity} 与构建产物记录 ${process.env.EXPECTED_TARBALL_INTEGRITY} 不一致，拒绝发布`,
  );
}
console.log(`tarball: ${TARBALL}`);
console.log(`package: ${PACKAGE_NAME}@${VERSION}`);
console.log(`integrity: ${expectedIntegrity}`);

const encodedName = encodeURIComponent(PACKAGE_NAME);
const versionUrl = `${REGISTRY}/${encodedName}/${encodeURIComponent(VERSION)}`;
const distTagsUrl = `${REGISTRY}/-/package/${encodedName}/dist-tags`;

const request = async url => {
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), 20_000);
  try {
    const res = await fetch(url, {
      headers: { accept: 'application/json' },
      signal: controller.signal,
    });
    const text = await res.text();
    let json = null;
    try {
      json = text ? JSON.parse(text) : null;
    } catch {
      // non-json body; keep text for error details
    }
    return { status: res.status, json, text };
  } catch (err) {
    return { status: 0, error: err.message };
  } finally {
    clearTimeout(timer);
  }
};

const isRetryableHttp = status => status === 0 || status === 429 || (status >= 500 && status <= 599);
const isAuthHttp = status => status === 401 || status === 403;

const fetchVersionMeta = async () => {
  const res = await request(versionUrl);
  if (res.status === 200) return { state: 'exists', meta: res.json, text: res.text };
  if (res.status === 404) return { state: 'missing', text: res.text };
  if (isAuthHttp(res.status)) {
    fail(`查询 ${versionUrl} 失败 HTTP ${res.status}（认证/权限错误）：${res.text?.slice(0, 200)}`);
  }
  if (isRetryableHttp(res.status)) {
    return { state: 'retryable', detail: res.error || `HTTP ${res.status}` };
  }
  fail(`查询 ${versionUrl} 失败 HTTP ${res.status}：${res.text?.slice(0, 200)}`);
};

const fetchDistTags = async () => {
  const res = await request(distTagsUrl);
  if (res.status === 200 && res.json && typeof res.json === 'object' && !Array.isArray(res.json)) {
    return { state: 'ok', tags: res.json };
  }
  if (isAuthHttp(res.status)) {
    fail(`查询 ${distTagsUrl} 失败 HTTP ${res.status}（认证/权限错误）`);
  }
  if (isRetryableHttp(res.status)) {
    return { state: 'retryable', detail: res.error || `HTTP ${res.status}` };
  }
  return { state: 'error', detail: `HTTP ${res.status}: ${res.text?.slice(0, 200)}` };
};

// 2. 查询当前是否已存在该版本（仅对临时网络错误做少量重试，错误分类明确）
let existing = null;
for (let attempt = 1; attempt <= 3; attempt += 1) {
  const meta = await fetchVersionMeta();
  if (meta.state === 'exists' || meta.state === 'missing') {
    existing = meta;
    break;
  }
  if (attempt === 3) fail(`查询版本是否存在连续失败：${meta.detail}`);
  console.log(`查询版本状态遇到临时错误（${meta.detail}），5s 后重试（${attempt}/3）`);
  sleep(5);
}

if (existing.state === 'exists') {
  const remoteIntegrity = existing.meta?.dist?.integrity;
  if (VERIFY_ONLY) {
    if (remoteIntegrity !== expectedIntegrity) {
      fail(
        `npm 上已存在 ${PACKAGE_NAME}@${VERSION}，但 integrity 不一致（线上 ${remoteIntegrity}，本地 ${expectedIntegrity}）。`,
      );
    }
    console.log(`[VERIFY_ONLY] npm 已存在 ${PACKAGE_NAME}@${VERSION} 且 integrity 与本地 tarball 一致，跳过发布`);
  } else {
    const tagsResult = await fetchDistTags();
    if (tagsResult.state !== 'ok') {
      fail(`无法读取 ${PACKAGE_NAME} dist-tags 判断既有版本：${tagsResult.detail || '未知错误'}`);
    }
    const decision = existingVersionDecision({
      existingIntegrity: remoteIntegrity,
      expectedIntegrity,
      existingTagValue: tagsResult.tags[TARGET_TAG],
      version: VERSION,
    });
    if (decision.action === 'reject') fail(`${PACKAGE_NAME}@${VERSION} 已存在：${decision.reason}`);
    console.log(`${decision.reason}`);
  }
} else if (VERIFY_ONLY) {
  console.log('Waiting for registry visibility (read only)');
} else {
  console.log(`发布 ${PACKAGE_NAME}@${VERSION}（tag: ${TARGET_TAG}）...`);
  try {
    execFileSync(
      'npm',
      [
        'publish',
        TARBALL,
        '--access',
        'public',
        '--tag',
        TARGET_TAG,
        '--registry',
        REGISTRY,
        '--ignore-scripts',
        '--provenance',
      ],
      {
        stdio: 'inherit',
        env: { ...process.env, npm_config_registry: REGISTRY },
      },
    );
  } catch (err) {
    fail(
      `npm publish 失败：${err.message}。请先确认 ${PACKAGE_NAME}@${VERSION} 在 npm 上是否已实际写入，` +
        ' 再决定用同版本重跑（会先核对 integrity/tag）或换新版本号。',
    );
  }
}

// Persist a write record before waiting on eventual registry visibility.
if (!VERIFY_ONLY && process.env.WRITE_ONLY === "true") process.exit(0);

// 3. 发布后/已有版本：轮询直到版本可见并核对 integrity 与目标 tag
const deadline = Date.now() + verifyWaitSeconds * 1000;
let versionConfirmed = false;
let lastDetail = '';
while (Date.now() <= deadline) {
  const meta = await fetchVersionMeta();
  if (meta.state === 'exists') {
    const remoteIntegrity = meta.meta?.dist?.integrity;
    if (remoteIntegrity !== expectedIntegrity) {
      fail(
        `线上 ${PACKAGE_NAME}@${VERSION} integrity 不一致（线上 ${remoteIntegrity}，本地 ${expectedIntegrity}）。` +
          ' 请立即人工核对来源与产物，不要重复发布同版本。',
      );
    }
    versionConfirmed = true;
    break;
  }
  if (meta.state === 'missing' || meta.state === 'retryable') {
    lastDetail = meta.detail || '版本尚未可见（npm validating/传播延迟）';
    const remain = deadline - Date.now();
    if (remain <= 0) break;
    sleep(Math.min(retryIntervalSeconds, Math.max(1, Math.ceil(remain / 1000))));
    continue;
  }
}
if (!versionConfirmed) {
  fail(
    `${PACKAGE_NAME}@${VERSION} 发布后未在 ${verifyWaitSeconds}s 内可见：${lastDetail || '未知原因'}。` +
      ' 版本可能仍在 npm validating；请稍后用核对命令确认，有写入记录时仅重跑原批次失败的验收 job。',
  );
}

let tagConfirmed = false;
let lastTags = null;
while (Date.now() <= deadline) {
  const result = await fetchDistTags();
  if (result.state === 'ok') {
    lastTags = result.tags;
    if (result.tags[TARGET_TAG] === VERSION) {
      tagConfirmed = true;
      break;
    }
  } else if (result.state === 'error') {
    fail(`查询 dist-tag 失败：${result.detail}`);
  }
  const remain = deadline - Date.now();
  if (remain <= 0) break;
  sleep(Math.min(retryIntervalSeconds, Math.max(1, Math.ceil(remain / 1000))));
}
if (!tagConfirmed) {
  fail(
    `${PACKAGE_NAME}@${VERSION} 的 dist-tag "${TARGET_TAG}" 未指向该版本（当前 ${JSON.stringify(lastTags)}）。` +
      ` 版本已存在且 integrity 已核对；请用 promote workflow 或人工核对 tag 后处理，不要重复发布同版本。`,
  );
}

console.log(`✓ ${PACKAGE_NAME}@${VERSION} 已发布并核对：integrity 一致，dist-tag ${TARGET_TAG}=${VERSION}`);
console.log(`✓ dist-tags: ${JSON.stringify(lastTags)}`);
