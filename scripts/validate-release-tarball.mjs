#!/usr/bin/env node
/**
 * 校验准备发布的 npm tarball（委托 npm-release-utils 统一规则）：
 * - 支持 --expected-dep / --expected-dev-dep / --expected-peer name=version；
 * - 支持 --require-file <tar 内路径>（如 chat-x 的 dist/mcp/generated/index.json）；
 * - exports 支持通配符（如 ./dist/*），要求至少命中一个 tarball 内文件；
 * - bin/main/module/types 指向的文件必须存在。
 */
import { execFileSync } from 'node:child_process';
import { fileURLToPath } from 'node:url';

import { NPMJS_REGISTRY, validateManifestDeclaration } from './npm-release-utils.mjs';

export function validateTarball({
  packageName,
  version,
  tarball,
  expectedDeps = {},
  expectedDevDeps = {},
  expectedPeers = {},
  requiredFiles = [],
  registry = NPMJS_REGISTRY,
}) {
  let listed;
  let manifest;
  try {
    listed = execFileSync('tar', ['-tzf', tarball], { encoding: 'utf8' }).split('\n').filter(Boolean);
    manifest = JSON.parse(execFileSync('tar', ['-xzOf', tarball, 'package/package.json'], { encoding: 'utf8' }));
  } catch (err) {
    return { ok: false, errors: [`读取 tarball 失败：${err.message}`] };
  }
  const files = new Set(listed.filter(item => item.startsWith('package/')).map(item => item.slice('package/'.length)));
  const errors = validateManifestDeclaration({
    manifest,
    packageName,
    version,
    files,
    expectedRegistry: registry,
    expectedDeps,
    expectedDevDeps,
    expectedPeers,
  });
  if (!files.has('package.json')) errors.push('tarball 缺少 package/package.json');
  for (const required of requiredFiles) {
    const rel = String(required).replace(/^\.\//, '');
    if (!files.has(rel)) errors.push(`tarball 缺少必需文件：${rel}`);
  }
  return { ok: errors.length === 0, errors, manifest };
}

function parseNameValueArgs(args, flag) {
  const result = {};
  for (let i = 0; i < args.length; i += 1) {
    if (args[i] !== flag) continue;
    const raw = args[i + 1] || '';
    const idx = raw.lastIndexOf('=');
    if (idx <= 0) throw new Error(`${flag} 参数格式应为 name=version：${raw}`);
    result[raw.slice(0, idx)] = raw.slice(idx + 1);
  }
  return result;
}

function parseMultiArgs(args, flag) {
  const result = [];
  for (let i = 0; i < args.length; i += 1) {
    if (args[i] === flag && args[i + 1]) result.push(args[i + 1]);
  }
  return result;
}

function main() {
  const args = process.argv.slice(2);
  const valueOf = flag => {
    const idx = args.indexOf(flag);
    return idx >= 0 ? args[idx + 1] : '';
  };
  const packageName = valueOf('--package');
  const version = valueOf('--version');
  const tarball = valueOf('--tarball');
  if (!packageName || !version || !tarball) {
    console.error(
      'usage: node scripts/validate-release-tarball.mjs --package <name> --version <semver> --tarball <path> [--expected-dep name=version]... [--expected-dev-dep name=version]... [--expected-peer name=version]... [--require-file path]...',
    );
    process.exit(1);
  }
  const result = validateTarball({
    packageName,
    version,
    tarball,
    expectedDeps: parseNameValueArgs(args, '--expected-dep'),
    expectedDevDeps: parseNameValueArgs(args, '--expected-dev-dep'),
    expectedPeers: parseNameValueArgs(args, '--expected-peer'),
    requiredFiles: parseMultiArgs(args, '--require-file'),
  });
  if (!result.ok) {
    for (const message of result.errors) console.error(`::error::${message}`);
    process.exit(1);
  }
  console.log(`✓ tarball 校验通过：${packageName}@${version}`);
}

if (process.argv[1] === fileURLToPath(import.meta.url)) main();
