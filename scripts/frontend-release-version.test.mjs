#!/usr/bin/env node
import assert from 'node:assert/strict';
import { mkdtempSync, mkdirSync, readFileSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import path from 'node:path';
import test from 'node:test';

import { checkReleaseConfig, prepareReleaseConfig, PATHS } from './frontend-release-version.mjs';

const makeFixture = () => {
  const root = mkdtempSync(path.join(tmpdir(), 'frontend-release-version-'));
  for (const [key, rel] of Object.entries(PATHS)) {
    const file = path.join(root, rel);
    mkdirSync(path.dirname(file), { recursive: true });
    if (key === 'chatHelper') {
      writeFileSync(file, JSON.stringify({ name: '@blueking/chat-helper', version: '3.2.0-beta.9' }, null, 2) + '\n');
    } else if (key === 'chatX') {
      writeFileSync(file, JSON.stringify({ name: '@blueking/chat-x', version: '3.2.0-beta.9' }, null, 2) + '\n');
    } else if (key === 'aiBlueking') {
      writeFileSync(
        file,
        JSON.stringify(
          {
            name: '@blueking/ai-blueking',
            version: '3.2.0-beta.9',
            dependencies: { '@blueking/chat-helper': 'workspace:*', '@blueking/chat-x': 'workspace:*' },
            peerDependencies: { '@blueking/chat-x': '3.2.0-beta.9', vue: '^3.5.24' },
          },
          null,
          2,
        ) + '\n',
      );
    } else if (key === 'web') {
      writeFileSync(
        file,
        JSON.stringify(
          {
            name: 'ai-blueking-docs',
            version: '3.2.1-beta.3',
            devDependencies: {
              '@blueking/ai-blueking': '3.2.0-beta.9',
              '@blueking/chat-helper': '3.2.0-beta.9',
              '@blueking/chat-x': '3.2.0-beta.9',
            },
          },
          null,
          2,
        ) + '\n',
      );
    } else if (key === 'pyproject') {
      writeFileSync(file, '[project]\nname = "aidev-ai-blueking"\nversion = "3.2.0b9"\n');
    } else if (key === 'templateRequirements' || key === 'remoteRequirements') {
      writeFileSync(file, 'aidev-agent==3.2.0rc293\naidev-ai-blueking==3.2.0b9\n');
    } else if (key === 'templatePyproject' || key === 'remotePyproject') {
      writeFileSync(file, '[project]\ndependencies = [\n  "aidev-ai-blueking==3.2.0b9",\n]\n');
    } else if (key === 'lockfile') {
      writeFileSync(
        file,
        `lockfileVersion: '9.0'

importers:

  web:
    devDependencies:
      '@blueking/ai-blueking':
        specifier: 3.2.0-beta.9
        version: 3.2.0-beta.9(vue@3.5.24)
      '@blueking/chat-helper':
        specifier: 3.2.0-beta.9
        version: 3.2.0-beta.9(vue@3.5.24)
      '@blueking/chat-x':
        specifier: 3.2.0-beta.9
        version: 3.2.0-beta.9

  publish-template:
    dependencies: {}
`,
      );
    }
  }
  return root;
};

const editJson = (root, rel, fn) => {
  const file = path.join(root, rel);
  const data = JSON.parse(readFileSync(file, 'utf8'));
  fn(data);
  writeFileSync(file, JSON.stringify(data, null, 2) + '\n');
};

test('配置一致时 check 通过', () => {
  const root = makeFixture();
  const result = checkReleaseConfig(root);
  assert.equal(result.ok, true, result.errors.join('\n'));
  assert.equal(result.version, '3.2.0-beta.9');
});

test('三包版本不一致时报错', () => {
  const root = makeFixture();
  editJson(root, PATHS.chatX, pkg => {
    pkg.version = '3.2.0-beta.10';
  });
  const result = checkReleaseConfig(root);
  assert.equal(result.ok, false);
  assert.match(result.errors.join('\n'), /chat-x 版本 .* 不一致/);
});

test('ai-blueking peer 仍是旧版本或写成 workspace:* 时都报错', () => {
  for (const badValue of ['3.2.0-beta.7', 'workspace:*', '>=3.2.0-beta.7']) {
    const root = makeFixture();
    editJson(root, PATHS.aiBlueking, pkg => {
      pkg.peerDependencies['@blueking/chat-x'] = badValue;
    });
    const result = checkReleaseConfig(root);
    assert.equal(result.ok, false);
    assert.match(result.errors.join('\n'), /peerDependencies\['@blueking\/chat-x'\] 必须精确等于/);
  }
});

test('ai-blueking 未声明 chat-x peer 时 check 通过且 prepare 不补回', () => {
  const root = makeFixture();
  editJson(root, PATHS.aiBlueking, pkg => {
    delete pkg.peerDependencies['@blueking/chat-x'];
  });
  const result = checkReleaseConfig(root);
  assert.equal(result.ok, true, result.errors.join('\n'));
  const prepared = prepareReleaseConfig(root, '3.2.0-beta.10');
  assert.equal(prepared.ok, true, prepared.errors.join('\n'));
  const pkg = JSON.parse(readFileSync(path.join(root, PATHS.aiBlueking), 'utf8'));
  assert.equal(Object.hasOwn(pkg.peerDependencies, '@blueking/chat-x'), false);
  assert.equal(pkg.peerDependencies.vue, '^3.5.24');
});

test('web devDependencies 或 lockfile specifier 漂移时报错', () => {
  const root = makeFixture();
  editJson(root, PATHS.web, pkg => {
    pkg.devDependencies['@blueking/chat-x'] = '3.2.0-beta.8';
  });
  assert.equal(checkReleaseConfig(root).ok, false);
  const lockFile = path.join(root, PATHS.lockfile);
  writeFileSync(
    lockFile,
    readFileSync(lockFile, 'utf8').replace(/specifier: 3\.2\.0-beta\.9/, 'specifier: 3.2.0-beta.8'),
  );
  const result = checkReleaseConfig(root);
  assert.equal(result.ok, false);
  assert.match(result.errors.join('\n'), /specifier=3\.2\.0-beta\.8/);
});

test('ai-blueking dependencies 必须保持 workspace:*', () => {
  const root = makeFixture();
  editJson(root, PATHS.aiBlueking, pkg => {
    pkg.dependencies['@blueking/chat-helper'] = '3.2.0-beta.9';
  });
  const result = checkReleaseConfig(root);
  assert.equal(result.ok, false);
  assert.match(result.errors.join('\n'), /必须是 workspace:\*/);
});

test('prepare 会一次更新三包版本、peer、web devDeps 与 lockfile specifier', () => {
  const root = makeFixture();
  // 先制造全部漂移
  editJson(root, PATHS.chatHelper, pkg => {
    pkg.version = '3.2.0-beta.8';
  });
  editJson(root, PATHS.chatX, pkg => {
    pkg.version = '3.2.0-beta.8';
  });
  editJson(root, PATHS.aiBlueking, pkg => {
    pkg.version = '3.2.0-beta.8';
    pkg.peerDependencies['@blueking/chat-x'] = '3.2.0-beta.7';
  });
  editJson(root, PATHS.web, pkg => {
    pkg.devDependencies['@blueking/chat-x'] = '3.2.0-beta.7';
  });
  const lockFile = path.join(root, PATHS.lockfile);
  writeFileSync(lockFile, readFileSync(lockFile, 'utf8').replaceAll('3.2.0-beta.9', '3.2.0-beta.7'));
  assert.equal(checkReleaseConfig(root).ok, false);

  const result = prepareReleaseConfig(root, '3.2.0-beta.10');
  assert.equal(result.ok, true, result.errors.join('\n'));
  assert.equal(result.version, '3.2.0-beta.10');
  assert.equal(JSON.parse(readFileSync(path.join(root, PATHS.aiBlueking), 'utf8')).peerDependencies['@blueking/chat-x'], '3.2.0-beta.10');
  assert.match(readFileSync(lockFile, 'utf8'), /specifier: 3\.2\.0-beta\.10/);
});

test('prepare 拒绝非法 semver', () => {
  const root = makeFixture();
  assert.throws(() => prepareReleaseConfig(root, '3.2.0-beta.01'), /版本号不合法/);
  assert.throws(() => prepareReleaseConfig(root, 'v3.2.0'), /版本号不合法/);
});

test('Python 版本或模板 pin 漂移时 check/prepare 覆盖它们', () => {
  const root = makeFixture();
  const pyFile = path.join(root, PATHS.pyproject);
  writeFileSync(pyFile, readFileSync(pyFile, 'utf8').replace('3.2.0b9', '3.2.0b8'));
  const result = checkReleaseConfig(root);
  assert.equal(result.ok, false);
  assert.match(result.errors.join('\n'), /pyproject\.toml version=3\.2\.0b8/);
  const prepared = prepareReleaseConfig(root, '3.2.0-beta.10');
  assert.equal(prepared.ok, true, prepared.errors.join('\n'));
  assert.match(readFileSync(pyFile, 'utf8'), /version = "3\.2\.0b10"/);
  assert.match(readFileSync(path.join(root, PATHS.templateRequirements), 'utf8'), /aidev-ai-blueking==3\.2\.0b10/);
  assert.match(readFileSync(path.join(root, PATHS.templatePyproject), 'utf8'), /"aidev-ai-blueking==3\.2\.0b10"/);
});

test('版本白名单拒绝 preview / 自定义后缀 / 构建元数据', () => {
  for (const bad of ['3.2.0-preview.1', '3.2.0-custom.1', '3.2.0-beta.9+build.1']) {
    const root = makeFixture();
    assert.throws(() => prepareReleaseConfig(root, bad), /版本号不合法/);
  }
  const root = makeFixture();
  editJson(root, PATHS.chatHelper, pkg => {
    pkg.version = '3.2.0-preview.1';
  });
  const result = checkReleaseConfig(root);
  assert.equal(result.ok, false);
  assert.match(result.errors.join('\n'), /不在允许范围/);
});
