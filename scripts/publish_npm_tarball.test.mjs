#!/usr/bin/env node
import assert from 'node:assert/strict';
import { execFileSync, spawnSync } from 'node:child_process';
import { mkdirSync, mkdtempSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import path from 'node:path';
import test from 'node:test';

const SCRIPT = new URL('./publish_npm_tarball.mjs', import.meta.url).pathname;

const makeTarball = () => {
  const dir = mkdtempSync(path.join(tmpdir(), 'publish-tarball-'));
  const pkgDir = path.join(dir, 'package');
  mkdirSync(path.join(pkgDir, 'dist'), { recursive: true });
  writeFileSync(path.join(pkgDir, 'dist/index.js'), 'export {};\n');
  writeFileSync(path.join(pkgDir, 'dist/index.d.ts'), 'export {};\n');
  writeFileSync(
    path.join(pkgDir, 'package.json'),
    JSON.stringify({
      name: '@blueking/chat-helper',
      version: '3.2.0-beta.9',
      main: 'dist/index.js',
      module: 'dist/index.js',
      types: 'dist/index.d.ts',
      exports: { '.': './dist/index.js' },
      publishConfig: { access: 'public', registry: 'https://registry.npmjs.org/' },
    }),
  );
  const tgz = path.join(dir, 'pkg.tgz');
  execFileSync('tar', ['-czf', tgz, '-C', dir, 'package']);
  return tgz;
};

test('同名同版但内容不同：预期 integrity 不一致时写入前拒绝（不访问 registry/不发布）', () => {
  const tgz = makeTarball();
  const res = spawnSync('node', [SCRIPT], {
    env: {
      ...process.env,
      PACKAGE_NAME: '@blueking/chat-helper',
      VERSION: '3.2.0-beta.9',
      TARBALL: tgz,
      TARGET_TAG: 'rel-2026-stage',
      EXPECTED_TARBALL_INTEGRITY: 'sha512-wrong',
      REGISTRY: 'https://registry.npmjs.org/',
    },
    encoding: 'utf8',
  });
  assert.notEqual(res.status, 0);
  assert.match(res.stderr, /与构建产物记录 sha512-wrong 不一致，拒绝发布/);
});

test('真实 manifest 的 publishConfig 末尾斜杠可通过发布前校验（进入 integrity 比较）', () => {
  const tgz = makeTarball();
  const res = spawnSync('node', [SCRIPT], {
    env: {
      ...process.env,
      PACKAGE_NAME: '@blueking/chat-helper',
      VERSION: '3.2.0-beta.9',
      TARBALL: tgz,
      TARGET_TAG: 'rel-2026-stage',
      EXPECTED_TARBALL_INTEGRITY: 'sha512-wrong',
      REGISTRY: 'https://registry.npmjs.org/',
    },
    encoding: 'utf8',
  });
  assert.doesNotMatch(res.stderr, /publishConfig\.registry/);
});
