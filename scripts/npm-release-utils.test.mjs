#!/usr/bin/env node
import assert from 'node:assert/strict';
import test from 'node:test';

import { existingVersionDecision, isNpmjsRegistry, normalizeRegistry, validateManifestDeclaration } from './npm-release-utils.mjs';

test('registry 校验统一处理末尾斜杠，继续拒绝其他来源', () => {
  assert.equal(normalizeRegistry('https://registry.npmjs.org/'), 'https://registry.npmjs.org');
  assert.equal(isNpmjsRegistry('https://registry.npmjs.org/'), true);
  assert.equal(isNpmjsRegistry('https://registry.npmjs.org'), true);
  assert.equal(isNpmjsRegistry('https://mirrors.tencent.com/npm/'), false);
  const errors = validateManifestDeclaration({
    manifest: {
      name: '@blueking/chat-helper',
      version: '3.2.0-beta.9',
      publishConfig: { access: 'public', registry: 'https://registry.npmjs.org/' },
    },
    packageName: '@blueking/chat-helper',
    version: '3.2.0-beta.9',
    files: new Set(),
  });
  assert.deepEqual(errors, []);
  const bad = validateManifestDeclaration({
    manifest: {
      name: '@blueking/chat-helper',
      version: '3.2.0-beta.9',
      publishConfig: { access: 'public', registry: 'https://mirrors.tencent.com/npm/' },
    },
    packageName: '@blueking/chat-helper',
    version: '3.2.0-beta.9',
    files: new Set(),
  });
  assert.ok(bad.some(msg => /必须指向 npmjs/.test(msg)));
});

test('写入 job 遇到已存在版本一律拒绝（首次 dispatch 与重跑 attempt 2 都不允许占版跳过）', () => {
  for (const runAttempt of ['1', '2']) {
    const decision = existingVersionDecision({
      runAttempt,
      existingIntegrity: 'sha512-same',
      expectedIntegrity: 'sha512-same',
      existingTagValue: '3.2.0-beta.9',
      version: '3.2.0-beta.9',
    });
    assert.equal(decision.action, 'reject');
    assert.match(decision.reason, /写入 job 遇到占版一律拒绝/);
  }
});

test('integrity 或 tag 不一致时拒绝并说明原因', () => {
  assert.match(
    existingVersionDecision({
      existingIntegrity: 'sha512-other',
      expectedIntegrity: 'sha512-same',
      existingTagValue: '3.2.0-beta.9',
      version: '3.2.0-beta.9',
    }).reason,
    /integrity 不一致/,
  );
  assert.match(
    existingVersionDecision({
      existingIntegrity: 'sha512-same',
      expectedIntegrity: 'sha512-same',
      existingTagValue: '3.2.0-beta.8',
      version: '3.2.0-beta.9',
    }).reason,
    /候选 tag 当前指向/,
  );
});
