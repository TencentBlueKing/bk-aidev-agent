#!/usr/bin/env node
import assert from 'node:assert/strict';
import { execFileSync, spawnSync } from 'node:child_process';
import { mkdirSync, mkdtempSync, readFileSync, writeFileSync } from 'node:fs';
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

test('candidate CLI only writes an explicit stage and refuses to adopt an occupied version', () => {
  const tgz = makeTarball();
  const root = path.dirname(tgz);
  const log = path.join(root, 'args');
  const stub = path.join(root, 'fake.mjs');
  writeFileSync(path.join(root, 'npm'), '#!/bin/sh\nprintf "%s\\n" "$@" >> "$LOG"\n', { mode: 0o755 });
  writeFileSync(
    stub,
    [
      "import {readFileSync} from 'node:fs';",
      "import {createHash} from 'node:crypto';",
      "const integrity = 'sha512-' + createHash('sha512').update(readFileSync(process.env.TARBALL)).digest('base64');",
      "globalThis.fetch = async url => url.endsWith('dist-tags') ? Response.json({'rel-1234-stage':process.env.VERSION}) :",
      'process.env.OCCUPIED ? Response.json({dist:{integrity}}) : new Response(null,{status:404});',
    ].join('\n'),
  );
  const run = (overrides) =>
    spawnSync(process.execPath, ['--import', stub, SCRIPT], {
      encoding: 'utf8',
      env: {
        PATH: root + ':/usr/bin:/bin',
        LOG: log,
        TARBALL: tgz,
        PACKAGE_NAME: '@blueking/chat-helper',
        VERSION: '3.2.0-beta.9',
        TARGET_TAG: 'rel-1234-stage',
        WRITE_ONLY: 'true',
        ...overrides,
      },
    });
  const first = run({});
  assert.equal(first.status, 0, first.stderr);
  const args = readFileSync(log, 'utf8').trim().split('\n');
  assert.equal(args[args.indexOf('--tag') + 1], 'rel-1234-stage');
  assert(args.includes('--provenance'));
  for (const TARGET_TAG of ['beta', 'latest', 'rc', 'pv-bad']) assert.equal(run({ TARGET_TAG }).status, 1);
  assert.equal(run({ OCCUPIED: '1' }).status, 1);
  assert.equal(run({ OCCUPIED: '1', VERIFY_ONLY: 'true', WRITE_ONLY: '' }).status, 0);
  assert.equal(readFileSync(log, 'utf8').trim(), args.join('\n'));
});
