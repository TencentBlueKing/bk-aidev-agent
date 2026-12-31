#!/usr/bin/env node
/**
 * 小鲸前端正式发布版本准备 / 漂移检查。
 *
 * 用法：
 *   node scripts/frontend-release-version.mjs prepare --version <semver> [--root <repoRoot>]
 *   node scripts/frontend-release-version.mjs check [--root <repoRoot>]
 *
 * 约束（规划师评审定稿）：
 * - chat-helper / chat-x / ai-blueking 三包版本必须一致，且为严格 semver；
 * - ai-blueking 的 dependencies 中 chat-helper、chat-x 继续 workspace:*；
 *   peerDependencies['@blueking/chat-x'] 若声明则保持显式精确值，等于三包版本；未声明时不补回；
 * - 文档 web/package.json 的 devDependencies 中三包精确版本等于三包版本；
 * - src/frontend/pnpm-lock.yaml 的 web importer 中三包 specifier 等于三包版本。
 *
 * prepare 只修改上述 package.json 字段、Python 包和模板依赖、lockfile 的 specifier（不联网）；
 * 仅用于本地检查。线上表单通过 frontend-batch.mjs 管理准备态链接和最终锁回写。
 */
import { existsSync, readFileSync, writeFileSync } from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

export const STRICT_SEMVER_RE =
  /^(0|[1-9]\d*)\.(0|[1-9]\d*)\.(0|[1-9]\d*)(?:-(?:0|[1-9]\d*|\d*[A-Za-z-][0-9A-Za-z-]*)(?:\.(?:0|[1-9]\d*|\d*[A-Za-z-][0-9A-Za-z-]*))*)?(?:\+(?:[0-9A-Za-z-]+(?:\.[0-9A-Za-z-]+)*))?$/;


// 只允许稳定版与可映射到 Python 版本（aN/bN/rcN）的 alpha/beta/rc 预发布版本；
// 拒绝 preview、自定义后缀与构建元数据（避免 npm 成功后 Python/PyPI 才失败）
export const RELEASE_VERSION_RE =
  /^(0|[1-9]\d*)\.(0|[1-9]\d*)\.(0|[1-9]\d*)(?:-(alpha|beta|rc)\.(0|[1-9]\d*))?$/;

export const PATHS = {
  chatHelper: 'src/frontend/ai-blueking/packages/chat-helper/package.json',
  chatX: 'src/frontend/ai-blueking/packages/chat-x/package.json',
  aiBlueking: 'src/frontend/ai-blueking/packages/ai-blueking/package.json',
  web: 'src/frontend/web/package.json',
  lockfile: 'src/frontend/pnpm-lock.yaml',
  pyproject: 'src/plugins/aidev_ai_blueking/pyproject.toml',
  templateRequirements: 'template/builtin/{{cookiecutter.project_name}}/requirements.txt',
  templatePyproject: 'template/builtin/{{cookiecutter.project_name}}/pyproject.toml',
  remoteRequirements: 'template/remote/{{cookiecutter.project_name}}/requirements.txt',
  remotePyproject: 'template/remote/{{cookiecutter.project_name}}/pyproject.toml',
};

export const toPythonVersion = npmVersion =>
  npmVersion.replace(/-alpha\./g, 'a').replace(/-beta\./g, 'b').replace(/-rc\./g, 'rc');

const CORE_PACKAGES = ['@blueking/chat-helper', '@blueking/chat-x', '@blueking/ai-blueking'];

export const readJson = file => JSON.parse(readFileSync(file, 'utf8'));
export const writeJson = (file, data) => {
  writeFileSync(file, `${JSON.stringify(data, null, 2)}\n`);
};

const getWebImporterBlock = lockText => {
  const lines = lockText.split('\n');
  const start = lines.findIndex(line => /^  web:\s*$/.test(line));
  if (start === -1) return null;
  let end = lines.length;
  for (let i = start + 1; i < lines.length; i += 1) {
    if (/^  \S/.test(lines[i]) && !/^    /.test(lines[i])) {
      end = i;
      break;
    }
    if (/^[A-Za-z]/.test(lines[i])) {
      end = i;
      break;
    }
  }
  return { lines, start, end };
};

const findLockSpecifierLine = (block, packageName) => {
  const { lines, start, end } = block;
  for (let i = start; i < end; i += 1) {
    if (!lines[i].includes(`'${packageName}':`) && !lines[i].includes(`"${packageName}":`)) continue;
    for (let j = i + 1; j < Math.min(i + 8, end); j += 1) {
      const match = lines[j].match(/^(\s*specifier:\s*)(.*)$/);
      if (match) return { lineIndex: j, prefix: match[1], value: match[2].trim().replace(/^['"]|['"]$/g, '') };
    }
  }
  return null;
};

export function checkReleaseConfig(root) {
  const errors = [];
  const files = {};
  for (const [key, rel] of Object.entries(PATHS)) {
    const file = path.join(root, rel);
    if (!existsSync(file)) {
      errors.push(`缺少文件：${rel}`);
      continue;
    }
    files[key] = file;
  }
  if (errors.length) return { ok: false, errors, version: null };

  const helper = readJson(files.chatHelper);
  const chatX = readJson(files.chatX);
  const aiBlueking = readJson(files.aiBlueking);
  const web = readJson(files.web);

  for (const [label, pkg] of [
    ['chat-helper', helper],
    ['chat-x', chatX],
    ['ai-blueking', aiBlueking],
  ]) {
    if (!STRICT_SEMVER_RE.test(String(pkg.version || ''))) {
      errors.push(`${label} 版本号不合法（需要严格 semver）：${pkg.version}`);
    } else if (!RELEASE_VERSION_RE.test(String(pkg.version || ''))) {
      errors.push(`${label} 版本号 ${pkg.version} 不在允许范围（稳定版或 alpha.N/beta.N/rc.N，不含 preview/自定义后缀/构建元数据）`);
    }
  }
  const version = helper.version;
  if (chatX.version !== version) errors.push(`chat-x 版本 ${chatX.version} 与 chat-helper ${version} 不一致`);
  if (aiBlueking.version !== version) {
    errors.push(`ai-blueking 版本 ${aiBlueking.version} 与 chat-helper ${version} 不一致`);
  }

  if (aiBlueking.dependencies?.['@blueking/chat-helper'] !== 'workspace:*') {
    errors.push("ai-blueking dependencies['@blueking/chat-helper'] 必须是 workspace:*");
  }
  if (aiBlueking.dependencies?.['@blueking/chat-x'] !== 'workspace:*') {
    errors.push("ai-blueking dependencies['@blueking/chat-x'] 必须是 workspace:*");
  }
  const peer = aiBlueking.peerDependencies?.['@blueking/chat-x'];
  if (peer !== undefined && (typeof peer !== 'string' || peer.startsWith('workspace:') || peer !== version)) {
    errors.push(
      `ai-blueking peerDependencies['@blueking/chat-x'] 必须精确等于三包版本 ${version}（当前：${peer}）；本轮不允许 workspace:* 或范围`,
    );
  }

  for (const name of CORE_PACKAGES) {
    const spec = web.devDependencies?.[name];
    if (spec !== version) {
      errors.push(`web devDependencies['${name}'] 必须精确等于三包版本 ${version}（当前：${spec}）`);
    }
  }

  // Python 包与两个模板的依赖版本与三包版本对齐
  if (STRICT_SEMVER_RE.test(String(version || ''))) {
    const pyVersion = toPythonVersion(version);
    const pyprojectText = readFileSync(files.pyproject, 'utf8');
    const pyMatch = pyprojectText.match(/^version = "([^"]+)"/m);
    if (!pyMatch || pyMatch[1] !== pyVersion) {
      errors.push(`${PATHS.pyproject} version=${pyMatch?.[1]}，预期 ${pyVersion}`);
    }
    const pin = `aidev-ai-blueking==${pyVersion}`;
    for (const key of ['templateRequirements', 'remoteRequirements']) {
      if (!readFileSync(files[key], 'utf8').split(/\r?\n/).includes(pin)) errors.push(`${PATHS[key]} 缺少 ${pin}`);
    }
    for (const key of ['templatePyproject', 'remotePyproject']) {
      if (!readFileSync(files[key], 'utf8').includes(`"${pin}"`)) errors.push(`${PATHS[key]} 缺少 "${pin}"`);
    }
  }

  const lockFile = files.lockfile;
  if (!existsSync(lockFile)) {
    errors.push(`缺少 ${PATHS.lockfile}`);
  } else {
    const block = getWebImporterBlock(readFileSync(lockFile, 'utf8'));
    if (!block) {
      errors.push(`${PATHS.lockfile} 中找不到 web importer`);
    } else {
      for (const name of CORE_PACKAGES) {
        const entry = findLockSpecifierLine(block, name);
        if (!entry) {
          errors.push(`${PATHS.lockfile} web importer 中找不到 ${name} 的 specifier`);
        } else if (entry.value !== version) {
          errors.push(`${PATHS.lockfile} web importer ${name} specifier=${entry.value}，应为 ${version}`);
        }
      }
    }
  }

  return { ok: errors.length === 0, errors, version };
}

export function prepareReleaseConfig(root, version) {
  if (!STRICT_SEMVER_RE.test(version)) {
    throw new Error(`版本号不合法（需要严格 semver，不含 v 前缀、prerelease 无前导 0）：${version}`);
  }
  if (!RELEASE_VERSION_RE.test(version)) {
    throw new Error(`版本号不合法（仅允许稳定版或 alpha.N/beta.N/rc.N，拒绝 preview/自定义后缀/构建元数据）：${version}`);
  }
  const helperFile = path.join(root, PATHS.chatHelper);
  const chatXFile = path.join(root, PATHS.chatX);
  const aiFile = path.join(root, PATHS.aiBlueking);
  const webFile = path.join(root, PATHS.web);
  const lockFile = path.join(root, PATHS.lockfile);

  for (const [file, pkg] of [
    [helperFile, readJson(helperFile)],
    [chatXFile, readJson(chatXFile)],
  ]) {
    pkg.version = version;
    writeJson(file, pkg);
  }

  const aiBlueking = readJson(aiFile);
  aiBlueking.version = version;
  aiBlueking.dependencies = aiBlueking.dependencies || {};
  aiBlueking.dependencies['@blueking/chat-helper'] = 'workspace:*';
  aiBlueking.dependencies['@blueking/chat-x'] = 'workspace:*';
  if (Object.hasOwn(aiBlueking.peerDependencies || {}, '@blueking/chat-x')) {
    aiBlueking.peerDependencies['@blueking/chat-x'] = version;
  }
  writeJson(aiFile, aiBlueking);

  const web = readJson(webFile);
  web.devDependencies = web.devDependencies || {};
  for (const name of CORE_PACKAGES) {
    web.devDependencies[name] = version;
  }
  writeJson(webFile, web);

  const pyVersion = toPythonVersion(version);
  const pyprojectFile = path.join(root, PATHS.pyproject);
  if (existsSync(pyprojectFile)) {
    const text = readFileSync(pyprojectFile, 'utf8');
    writeFileSync(pyprojectFile, text.replace(/^version = "[^"]*"/m, `version = "${pyVersion}"`));
  }
  for (const rel of [PATHS.templateRequirements, PATHS.remoteRequirements]) {
    const file = path.join(root, rel);
    if (!existsSync(file)) continue;
    const text = readFileSync(file, 'utf8');
    writeFileSync(file, text.replace(/^aidev-ai-blueking==.*/m, `aidev-ai-blueking==${pyVersion}`));
  }
  for (const rel of [PATHS.templatePyproject, PATHS.remotePyproject]) {
    const file = path.join(root, rel);
    if (!existsSync(file)) continue;
    const text = readFileSync(file, 'utf8');
    writeFileSync(file, text.replace(/"aidev-ai-blueking==[^"]*"/g, `"aidev-ai-blueking==${pyVersion}"`));
  }

  if (existsSync(lockFile)) {
    const lockText = readFileSync(lockFile, 'utf8');
    const block = getWebImporterBlock(lockText);
    if (!block) throw new Error(`${PATHS.lockfile} 中找不到 web importer`);
    let changed = false;
    for (const name of CORE_PACKAGES) {
      const entry = findLockSpecifierLine(block, name);
      if (!entry) throw new Error(`${PATHS.lockfile} web importer 中找不到 ${name} 的 specifier`);
      if (entry.value !== version) {
        block.lines[entry.lineIndex] = `${entry.prefix}${version}`;
        changed = true;
      }
    }
    if (changed) writeFileSync(lockFile, block.lines.join('\n'));
  }
  return checkReleaseConfig(root);
}

function main() {
  const args = process.argv.slice(2);
  const command = args[0];
  const rootIndex = args.indexOf('--root');
  const root = rootIndex >= 0 ? path.resolve(args[rootIndex + 1]) : process.cwd();
  if (command === 'check') {
    const result = checkReleaseConfig(root);
    if (!result.ok) {
      for (const message of result.errors) console.error(`::error::${message}`);
      process.exit(1);
    }
    console.log(`✓ 前端发布版本配置一致：${result.version}`);
    return;
  }
  if (command === 'prepare') {
    const versionIndex = args.indexOf('--version');
    const version = versionIndex >= 0 ? args[versionIndex + 1] : '';
    if (!version) {
      console.error('usage: node scripts/frontend-release-version.mjs prepare --version <semver> [--root <dir>]');
      process.exit(1);
    }
    const result = prepareReleaseConfig(root, version);
    if (!result.ok) {
      for (const message of result.errors) console.error(`::error::${message}`);
      process.exit(1);
    }
    console.log(`✓ 已准备发布版本 ${result.version}`);
    console.log('仅供本地演练。正式候选使用 Release frontend candidates 表单，自动校验并回写锁文件。');
    return;
  }
  console.error('usage: node scripts/frontend-release-version.mjs <prepare --version <semver> | check> [--root <dir>]');
  process.exit(1);
}

if (process.argv[1] === fileURLToPath(import.meta.url)) main();
