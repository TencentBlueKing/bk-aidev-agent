#!/usr/bin/env node
import assert from 'node:assert/strict';
import { execFileSync } from 'node:child_process';
import { mkdirSync, mkdtempSync, readFileSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import path from 'node:path';
import test from 'node:test';

import { validateTarball } from './validate-release-tarball.mjs';

const makeTarball = (fields = {}) => {
  const dir = mkdtempSync(path.join(tmpdir(), 'validate-tarball-'));
  const pkgDir = path.join(dir, 'package');
  mkdirSync(path.join(pkgDir, 'dist'), { recursive: true });
  writeFileSync(path.join(pkgDir, 'dist/index.js'), 'export {};\n');
  writeFileSync(path.join(pkgDir, 'dist/index.d.ts'), 'export {};\n');
  const manifest = {
    name: '@blueking/chat-helper',
    version: '3.2.0-beta.9',
    main: 'dist/index.js',
    module: 'dist/index.js',
    types: 'dist/index.d.ts',
    exports: { '.': { import: './dist/index.js', types: './dist/index.d.ts' } },
    dependencies: { '@blueking/chat-x': '3.2.0-beta.9' },
    peerDependencies: { vue: '^3.5.24' },
    publishConfig: { access: 'public', registry: 'https://registry.npmjs.org/' },
    ...fields,
  };
  writeFileSync(path.join(pkgDir, 'package.json'), `${JSON.stringify(manifest, null, 2)}\n`);
  const tgz = path.join(dir, 'pkg.tgz');
  execFileSync('tar', ['-czf', tgz, '-C', dir, 'package']);
  return { tgz, dir };
};

const base = { packageName: '@blueking/chat-helper', version: '3.2.0-beta.9' };

test('合法 tarball 通过并校验预期依赖/peer', () => {
  const { tgz } = makeTarball();
  const res = validateTarball({
    ...base,
    tarball: tgz,
    expectedDeps: { '@blueking/chat-x': '3.2.0-beta.9' },
    expectedPeers: { vue: '^3.5.24' },
  });
  assert.equal(res.ok, true, res.errors.join('\n'));
});

test('残留 workspace: 或 publishConfig 不符被拒绝', () => {
  const { tgz } = makeTarball({ dependencies: { '@blueking/chat-helper': 'workspace:*' } });
  assert.equal(validateTarball({ ...base, tarball: tgz }).ok, false);

  const bad = makeTarball({ publishConfig: { access: 'restricted', registry: 'https://mirrors.tencent.com/npm/' } });
  const res = validateTarball({ ...base, tarball: bad.tgz });
  assert.equal(res.ok, false);
  assert.match(res.errors.join('\n'), /publishConfig/);
});

test('入口文件缺失或 expected 版本不一致被拒绝', () => {
  const { tgz } = makeTarball({ exports: { '.': { import: './dist/missing.js' } } });
  assert.equal(validateTarball({ ...base, tarball: tgz }).ok, false);
  const { tgz: okTgz } = makeTarball();
  const res = validateTarball({
    ...base,
    tarball: okTgz,
    expectedDeps: { '@blueking/chat-x': '3.2.0-beta.10' },
  });
  assert.equal(res.ok, false);
  assert.match(res.errors.join('\n'), /dependencies\['@blueking\/chat-x'\]/);
});

test('真实四包 manifest：末尾斜杠 publishConfig、通配符 exports、bin 与 required 文件均通过', () => {
  const realManifest = rel => JSON.parse(readFileSync(new URL(`../${rel}`, import.meta.url), 'utf8'));
  const makeRealTarball = (rel, extraFiles = []) => {
    const dir = mkdtempSync(path.join(tmpdir(), 'validate-real-'));
    const pkgDir = path.join(dir, 'package');
    mkdirSync(pkgDir, { recursive: true });
    const manifest = realManifest(rel);
    for (const file of new Set(extraFiles)) {
      const full = path.join(pkgDir, file);
      mkdirSync(path.dirname(full), { recursive: true });
      writeFileSync(full, '// stub\n');
    }
    writeFileSync(path.join(pkgDir, 'package.json'), `${JSON.stringify(manifest, null, 2)}\n`);
    const tgz = path.join(dir, 'pkg.tgz');
    execFileSync('tar', ['-czf', tgz, '-C', dir, 'package']);
    return { manifest, tgz };
  };
  const cases = [
    {
      rel: 'src/frontend/ai-blueking/packages/chat-helper/package.json',
      packageName: '@blueking/chat-helper',
      files: ['dist/index.ts.js', 'dist/index.d.ts'],
    },
    {
      rel: 'src/frontend/ai-blueking/packages/chat-x/package.json',
      packageName: '@blueking/chat-x',
      files: [
        'dist/index.js',
        'dist/index.d.ts',
        'dist/extra.js',
        'dist/mcp/index.js',
        'dist/mcp/generated/index.json',
        'dist/generative-ui/agent.d.ts',
        'dist/generative-ui/catalog.mjs',
        'dist/generative-ui/runtime.d.ts',
        'dist/generative-ui/vue.mjs',
        'docs/generative-ui/catalog.schema.json',
        'docs/generative-ui/spec.schema.json',
        'generative-ui/catalog.json',
        'generative-ui/components.schema.json',
      ],
      requiredFiles: ['dist/mcp/index.js', 'dist/mcp/generated/index.json'],
      expectedDevDeps: { '@blueking/chat-helper': '3.2.0-beta.9' },
    },
    {
      rel: 'src/frontend/ai-blueking/packages/ai-blueking/package.json',
      packageName: '@blueking/ai-blueking',
      files: [
        'dist/vue3.d.ts',
        'dist/vue3/index.es.min.js',
        'dist/vue3/index.umd.min.js',
        'dist/vue2.d.ts',
        'dist/vue2/index.es.min.js',
        'dist/vue2/index.umd.min.js',
        'dist/standalone.d.ts',
        'dist/standalone/index.es.min.js',
        'dist/standalone/index.umd.min.js',
        'dist/extra.js',
      ],
    },
    {
      rel: 'src/frontend/web/package.json',
      packageName: 'ai-blueking-docs',
      files: ['dist/index.cjs', 'dist/index.mjs', 'dist/index.d.ts', 'dist/static/index.html'],
      versionOverride: manifest => manifest.version,
    },
  ];
  for (const c of cases) {
    const base = realManifest(c.rel);
    const version = c.versionOverride ? c.versionOverride(base) : '3.2.0-beta.9';
    // 用临时 fixture 的版本覆盖真实 manifest version（真实 develop 可能版本漂移）
    const manifest = { ...base, version };
    for (const field of ['dependencies', 'devDependencies', 'optionalDependencies']) {
      for (const [name, spec] of Object.entries(manifest[field] || {})) {
        if (typeof spec === 'string' && spec.startsWith('workspace:')) {
          manifest[field] = { ...manifest[field], [name]: version };
        }
      }
    }
    for (const [name, expected] of Object.entries(c.expectedDevDeps || {})) {
      manifest.devDependencies = { ...(manifest.devDependencies || {}), [name]: expected };
    }
    const dir = mkdtempSync(path.join(tmpdir(), 'validate-real-'));
    const pkgDir = path.join(dir, 'package');
    mkdirSync(pkgDir, { recursive: true });
    for (const file of new Set(c.files)) {
      const full = path.join(pkgDir, file);
      mkdirSync(path.dirname(full), { recursive: true });
      writeFileSync(full, '// stub\n');
    }
    writeFileSync(path.join(pkgDir, 'package.json'), `${JSON.stringify(manifest, null, 2)}\n`);
    const tgz = path.join(dir, 'pkg.tgz');
    execFileSync('tar', ['-czf', tgz, '-C', dir, 'package']);
    const res = validateTarball({
      packageName: c.packageName,
      version,
      tarball: tgz,
      requiredFiles: c.requiredFiles || [],
      expectedDevDeps: c.expectedDevDeps || {},
    });
    assert.equal(res.ok, true, `${c.packageName}: ${res.errors.join('; ')}`);
  }
});

test('通配符 exports 零命中、bin 缺失、require-file 缺失均被拒绝', () => {
  for (const [overrides, pattern] of [
    [{ exports: { '.': './dist/index.js', './dist/mcp/*': './dist/mcp/*' } }, /通配符无命中/],
    [{ bin: { cli: 'dist/mcp/missing.js' } }, /bin\.cli 指向的文件不在 tarball 中/],
  ]) {
    const dir = mkdtempSync(path.join(tmpdir(), 'validate-neg-'));
    const pkgDir = path.join(dir, 'package');
    mkdirSync(path.join(pkgDir, 'dist'), { recursive: true });
    writeFileSync(path.join(pkgDir, 'dist/index.js'), '');
    const manifest = {
      name: '@blueking/chat-helper',
      version: '3.2.0-beta.9',
      main: 'dist/index.js',
      exports: { '.': './dist/index.js' },
      publishConfig: { access: 'public', registry: 'https://registry.npmjs.org/' },
      ...overrides,
    };
    if (overrides.exports && overrides.exports['./dist/*']) {
      writeFileSync(path.join(pkgDir, 'dist/index.js'), '');
    }
    writeFileSync(path.join(pkgDir, 'package.json'), JSON.stringify(manifest));
    const tgz = path.join(dir, 'pkg.tgz');
    execFileSync('tar', ['-czf', tgz, '-C', dir, 'package']);
    const res = validateTarball({ packageName: '@blueking/chat-helper', version: '3.2.0-beta.9', tarball: tgz });
    assert.equal(res.ok, false);
    if (overrides.exports) assert.match(res.errors.join('\n'), pattern);
    if (overrides.bin) assert.match(res.errors.join('\n'), pattern);
  }
  const { tgz } = makeTarball();
  const missingReq = validateTarball({
    packageName: '@blueking/chat-helper',
    version: '3.2.0-beta.9',
    tarball: tgz,
    requiredFiles: ['dist/mcp/generated/index.json'],
  });
  assert.equal(missingReq.ok, false);
  assert.match(missingReq.errors.join('\n'), /缺少必需文件/);
});
