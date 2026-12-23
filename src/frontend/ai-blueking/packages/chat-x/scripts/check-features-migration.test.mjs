/*
 * Tencent is pleased to support the open source community by making
 * 蓝鲸智云PaaS平台 (BlueKing PaaS) available.
 *
 * Copyright (C) 2021 THL A29 Limited, a Tencent company.  All rights reserved.
 *
 * 蓝鲸智云PaaS平台 (BlueKing PaaS) is licensed under the MIT License.
 */
import assert from 'node:assert/strict';
import { spawnSync } from 'node:child_process';
import { mkdirSync, mkdtempSync, readFileSync, rmSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { test } from 'node:test';
import { fileURLToPath } from 'node:url';

const script = fileURLToPath(new URL('./check-features-migration.mjs', import.meta.url));

function check(t, source) {
  const dir = mkdtempSync(join(tmpdir(), 'chat-x-check-'));
  t.after(() => rmSync(dir, { recursive: true, force: true }));
  const path = join(dir, 'sample.vue');
  writeFileSync(path, source);
  mkdirSync(join(dir, 'node_modules'));
  writeFileSync(join(dir, 'node_modules', 'skip.js'), 'const props = { sendWhileStreaming: false }');
  const result = spawnSync(process.execPath, [script, dir], { encoding: 'utf8' });
  assert.equal(readFileSync(path, 'utf8'), source);
  assert.equal(result.stderr, '');
  return result;
}

test('定位旧组件属性、透传、带有隐藏配置的工具，报告行号和迁移目标', t => {
  const result = check(
    t,
    [
      '<ChatContainer :support-upload="ok" send-while-streaming />',
      '<chat-input v-bind="settings" />',
      'const settings = { supportUpload: true, sendWhileStreaming: false }',
      'const tools = [{ id: "delete", hidden: hasNoPermission }]',
      '<MessageContainer {...options} />',
      'const props = { "enable-message-collapse": false, enableMessageMinimap: true }',
    ].join('\n'),
  );
  assert.equal(result.status, 1);
  for (const [line, target] of [
    [1, 'fileUpload'],
    [1, 'sessionSteer'],
    [2, '透传'],
    [3, 'fileUpload'],
    [3, 'sessionSteer'],
    [4, 'messageDelete'],
    [5, '透传'],
    [6, 'messageCollapse'],
    [6, 'messageMinimap'],
  ]) {
    assert.ok(
      result.stdout.split('\n').some(s => s.includes(`sample.vue:${line}`) && s.includes(target)),
      result.stdout,
    );
  }
});

test('不对其他组件的专用属性和对象透传提供迁移建议', t => {
  const result = check(
    t,
    [
      '<ChatBot v-bind="settings" />',
      '<AIBlueking {...options} />',
      'const settings = { enableSteer: true, enableModelSelect: true, dropdownMenuConfig: { showShare: false } }',
    ].join('\n'),
  );
  assert.equal(result.status, 0);
});

test('忽略新配置、接口数据、工具栏状态、无关表单和依赖', t => {
  const result = check(
    t,
    [
      '<ChatContainer :features="config" message-tools-status="hidden" />',
      'const metadata = { supportUpload: { vision: true } }',
      'const enabled = promptSetting?.supportUpload?.vision',
      'interface Command { supportUpload?: ISupportUpload }',
      '<div hidden v-bind="attrs"></div>',
    ].join('\n'),
  );
  assert.equal(result.status, 0);
});

test('未知动态工具和对象写法提示手动核对', t => {
  const result = check(t, 'const x = { supportUpload: canUpload }; const tools = [{id: variable, hidden: true}]');
  assert.equal(result.status, 1);
  assert.match(result.stdout, /fileUpload/);
  assert.match(result.stdout, /hidden/);
});

test('覆盖工具数组展开、简写属性及动态赋值', t => {
  const result = check(
    t,
    [
      'const updates = tools.map(tool => ({ ...tool, hidden: disabled }))',
      'const item = { id: "copy", hidden }',
      'editTool.hidden = !canEdit',
      'const more = [{ "id": "share", "hidden": true }]',
    ].join('\n'),
  );
  assert.equal(result.status, 1);
  for (const [line, target] of [
    [1, 'hidden'],
    [2, 'messageCopy'],
    [3, 'hidden'],
    [4, 'messageShare'],
  ]) {
    assert.ok(
      result.stdout.split('\n').some(s => s.includes(`sample.vue:${line}`) && s.includes(target)),
      result.stdout,
    );
  }
});
