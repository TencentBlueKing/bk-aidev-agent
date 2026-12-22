#!/usr/bin/env node
import assert from 'node:assert/strict';
import { execFileSync } from 'node:child_process';
import { chmodSync, mkdtempSync, readFileSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import path from 'node:path';
import test from 'node:test';

const SCRIPT = path.resolve(import.meta.dirname, 'promote_npm_dist_tags.mjs');

const FAKE_NPM = `#!/usr/bin/env node
const fs = require("fs");
const statePath = process.env.FAKE_NPM_STATE;
const state = JSON.parse(fs.readFileSync(statePath, "utf8"));
const args = process.argv.slice(2);
const filtered = [];
for (let i = 0; i < args.length; i++) {
  if (args[i] === "--registry") { i++; continue; }
  filtered.push(args[i]);
}
const save = () => fs.writeFileSync(statePath, JSON.stringify(state, null, 2));
const fail = (msg) => { console.error("npm error code E404\\n" + msg); process.exit(1); };
const parseNameVersion = spec => {
  const idx = spec.lastIndexOf("@");
  return { name: spec.slice(0, idx), version: spec.slice(idx + 1) };
};
const takeFault = key => {
  if (state.failOnce && state.failOnce[key]) {
    delete state.failOnce[key];
    save();
    return true;
  }
  return false;
};
if (filtered[0] === "view") {
  const { name, version } = parseNameVersion(filtered[1]);
  const pkg = state.packages[name];
  if (!pkg || !pkg.versions.includes(version)) fail("Not found: " + name + "@" + version);
  if (filtered[2] === "version" && filtered[3] !== "--json") {
    console.log(version);
  } else if (filtered[2] === "dist-tags") {
    if (state.viewSequence?.[name]?.length) {
      const next = state.viewSequence[name].shift();
      save();
      if (next === "timeout") {
        console.error("npm error code ETIMEDOUT\\nnetwork timeout");
        process.exit(1);
      }
      if (next === "stale") {
        console.log(JSON.stringify(state.preWriteTags?.[name] || pkg.tags));
        process.exit(0);
      }
    }
    if ((state.failViewsAlways || []).includes(name)) {
      console.error("npm error code ETIMEDOUT\\nnetwork timeout");
      process.exit(1);
    }
    if ((state.failViewsFor?.[name] || 0) > 0) {
      state.failViewsFor[name]--;
      save();
      console.error("npm error code ETIMEDOUT\\nnetwork timeout");
      process.exit(1);
    }
    console.log(JSON.stringify(pkg.tags));
  } else {
    fail("unsupported view: " + filtered.join(" "));
  }
  process.exit(0);
}
if (filtered[0] === "dist-tag") {
  const cmd = filtered[1];
  state.log = state.log || [];
  state.log.push(filtered.join(" "));
  if (cmd === "add") {
    const { name, version } = parseNameVersion(filtered[2]);
    const tag = filtered[3];
    const pkg = state.packages[name];
    if (!pkg || !pkg.versions.includes(version)) fail("missing package/version");
    const faultKey = "add:" + name + ":" + tag + ":" + version;
    if (takeFault(faultKey + ":before")) fail("simulated add failure before write");
    state.preWriteTags = { ...(state.preWriteTags || {}), [name]: JSON.parse(JSON.stringify(pkg.tags)) };
    pkg.tags[tag] = version;
    if (takeFault(faultKey + ":after")) { save(); fail("simulated timeout after write"); }
    if (state.concurrentDevOnAdd && tag === state.concurrentDevOnAdd.tag) {
      state.packages[state.concurrentDevOnAdd.name].tags.dev = state.concurrentDevOnAdd.dev;
    }
    const activate = (mapKey) => {
      const map = state[mapKey] || {};
      for (const [n, count] of Object.entries(map)) {
        if (n !== name) continue;
        if (count < 0) state.failViewsAlways = [...(state.failViewsAlways || []), n];
        else state.failViewsFor = { ...(state.failViewsFor || {}), [n]: (state.failViewsFor?.[n] || 0) + count };
      }
    };
    activate("failViewsAfterAdd");
    if (state.viewSequenceAfterAdd?.[name]) {
      state.viewSequence = { ...(state.viewSequence || {}), [name]: [...state.viewSequenceAfterAdd[name]] };
      delete state.viewSequenceAfterAdd[name];
    }
    save();
    console.log("+" + tag + ": " + name + "@" + version);
    process.exit(0);
  }
  if (cmd === "rm") {
    const name = filtered[2];
    const tag = filtered[3];
    const pkg = state.packages[name];
    if (!pkg) fail("missing package");
    const faultKey = "rm:" + name + ":" + tag;
    if (takeFault(faultKey + ":before")) fail("simulated rm failure before write");
    state.preWriteTags = { ...(state.preWriteTags || {}), [name]: JSON.parse(JSON.stringify(pkg.tags)) };
    const previous = pkg.tags[tag];
    delete pkg.tags[tag];
    const activate = (mapKey) => {
      const map = state[mapKey] || {};
      for (const [n, count] of Object.entries(map)) {
        if (n !== name) continue;
        if (count < 0) state.failViewsAlways = [...(state.failViewsAlways || []), n];
        else state.failViewsFor = { ...(state.failViewsFor || {}), [n]: (state.failViewsFor?.[n] || 0) + count };
      }
    };
    activate("failViewsAfterRm");
    if (state.viewSequenceAfterRm?.[name]) {
      state.viewSequence = { ...(state.viewSequence || {}), [name]: [...state.viewSequenceAfterRm[name]] };
      delete state.viewSequenceAfterRm[name];
    }
    if (takeFault(faultKey + ":after")) { save(); fail("simulated timeout after rm"); }
    save();
    console.log("-" + tag + ": " + name + (previous ? "@" + previous : ""));
    process.exit(0);
  }
}
fail("unsupported command: " + filtered.join(" "));
`;

const makeState = () => ({
  packages: {
    '@blueking/chat-helper': {
      versions: ['3.2.0-beta.6', '3.2.0-beta.7'],
      tags: { latest: '3.1.3', dev: '3.0.0-beta.2', tui: '3.2.2-tui.1', 'steer-next': '3.2.0-beta.7' },
    },
    '@blueking/chat-x': {
      versions: ['3.2.0-beta.6', '3.2.0-beta.7'],
      tags: { latest: '3.1.4', dev: '3.2.1-beta.1', 'steer-next': '3.2.0-beta.7' },
    },
  },
  log: [],
});

const runScript = (state, env = {}) => {
  const dir = mkdtempSync(path.join(tmpdir(), 'promote-test-'));
  const statePath = path.join(dir, 'state.json');
  writeFileSync(statePath, JSON.stringify(state, null, 2));
  const fakeNpm = path.join(dir, 'fake-npm');
  writeFileSync(fakeNpm, FAKE_NPM);
  chmodSync(fakeNpm, 0o755);
  const result = { code: 0, stdout: '', stderr: '' };
  try {
    result.stdout = execFileSync('node', [SCRIPT], {
      env: {
        ...process.env,
        NPM_BIN: fakeNpm,
        FAKE_NPM_STATE: statePath,
        REGISTRY: 'https://registry.example/',
        TARGET_TAG: 'beta',
        STAGE_TAG: 'steer-next',
        RETRY_INTERVAL_SECONDS: '0',
        WRITE_VERIFY_SECONDS: '0',
        INPUT_CHAT_HELPER_VERSION: '3.2.0-beta.7',
        INPUT_CHAT_X_VERSION: '3.2.0-beta.7',
        ...env,
      },
      encoding: 'utf8',
    });
  } catch (err) {
    result.code = err.status || 1;
    result.stdout = err.stdout ? String(err.stdout) : '';
    result.stderr = err.stderr ? String(err.stderr) : '';
  }
  result.state = JSON.parse(readFileSync(statePath, 'utf8'));
  return result;
};

test('拒绝把受保护 tag 作为 stage_tag，且不执行任何 npm 写操作', () => {
  const state = makeState();
  const res = runScript(state, { STAGE_TAG: 'latest' });
  assert.notEqual(res.code, 0);
  assert.match(res.stderr, /受保护的正式 tag/);
  assert.deepEqual(res.state.log, []);
  assert.equal(res.state.packages['@blueking/chat-helper'].tags.latest, '3.1.3');
});

test('stage_tag 指向另一批次版本时拒绝操作', () => {
  const state = makeState();
  state.packages['@blueking/chat-helper'].tags['steer-next'] = '3.2.0-beta.6';
  const res = runScript(state);
  assert.notEqual(res.code, 0);
  assert.match(res.stderr, /不是目标版本/);
  assert.deepEqual(res.state.log, []);
  assert.equal(res.state.packages['@blueking/chat-helper'].tags.beta, undefined);
});

test('stage_tag 缺失且目标未对齐时拒绝操作', () => {
  const state = makeState();
  delete state.packages['@blueking/chat-x'].tags['steer-next'];
  const res = runScript(state);
  assert.notEqual(res.code, 0);
  assert.match(res.stderr, /缺少临时 tag/);
  assert.deepEqual(res.state.log, []);
});

test('正常提升 target_tag 后清理 stage_tag，其它 tag 保持不变', () => {
  const state = makeState();
  for (const pkg of Object.values(state.packages)) pkg.tags.beta = '3.2.0-beta.1';
  const res = runScript(state);
  assert.equal(res.code, 0, res.stderr);
  for (const pkg of Object.values(res.state.packages)) {
    assert.equal(pkg.tags.beta, '3.2.0-beta.7');
    assert.equal(pkg.tags['steer-next'], undefined);
  }
  assert.equal(res.state.packages['@blueking/chat-helper'].tags.dev, '3.0.0-beta.2');
  assert.equal(res.state.packages['@blueking/chat-x'].tags.dev, '3.2.1-beta.1');
  // 先全部 add beta，再清理 stage
  const log = res.state.log;
  assert.deepEqual(log, [
    'dist-tag add @blueking/chat-helper@3.2.0-beta.7 beta',
    'dist-tag add @blueking/chat-x@3.2.0-beta.7 beta',
    'dist-tag rm @blueking/chat-helper steer-next',
    'dist-tag rm @blueking/chat-x steer-next',
  ]);
});

test('幂等重跑：已对齐且无 stage tag 时成功且无写操作', () => {
  const state = makeState();
  for (const pkg of Object.values(state.packages)) {
    pkg.tags.beta = '3.2.0-beta.7';
    delete pkg.tags['steer-next'];
  }
  const res = runScript(state);
  assert.equal(res.code, 0, res.stderr);
  assert.deepEqual(res.state.log, []);
});

test('dry-run 完整预检但不改任何 tag，也不执行写操作', () => {
  const state = makeState();
  const res = runScript(state, { DRY_RUN: 'true' });
  assert.equal(res.code, 0, res.stderr);
  assert.match(res.stdout, /dry-run/);
  assert.deepEqual(res.state.log, []);
  assert.equal(res.state.packages['@blueking/chat-helper'].tags.beta, undefined);
  assert.equal(res.state.packages['@blueking/chat-helper'].tags['steer-next'], '3.2.0-beta.7');
});

test('add 命令客户端超时但服务端已写入：复核确认生效并继续完成', () => {
  const state = makeState();
  state.failOnce = { 'add:@blueking/chat-x:beta:3.2.0-beta.7:after': true };
  const res = runScript(state);
  assert.equal(res.code, 0, res.stderr);
  for (const pkg of Object.values(res.state.packages)) {
    assert.equal(pkg.tags.beta, '3.2.0-beta.7');
    assert.equal(pkg.tags['steer-next'], undefined);
  }
});

test('第二个包 add 失败：回滚第一个包已做的改动', () => {
  const state = makeState();
  state.failOnce = { 'add:@blueking/chat-x:beta:3.2.0-beta.7:before': true };
  const res = runScript(state);
  assert.notEqual(res.code, 0);
  assert.equal(res.state.packages['@blueking/chat-helper'].tags.beta, undefined);
  assert.equal(res.state.packages['@blueking/chat-x'].tags.beta, undefined);
  assert.equal(res.state.packages['@blueking/chat-helper'].tags['steer-next'], '3.2.0-beta.7');
  assert.equal(res.state.packages['@blueking/chat-x'].tags['steer-next'], '3.2.0-beta.7');
});

test('清理 stage 中断：逆序回滚 target tag 与已清理的 stage tag', () => {
  const state = makeState();
  state.failOnce = { 'rm:@blueking/chat-x:steer-next:before': true };
  const res = runScript(state);
  assert.notEqual(res.code, 0);
  for (const pkg of Object.values(res.state.packages)) {
    assert.equal(pkg.tags.beta, undefined);
    assert.equal(pkg.tags['steer-next'], '3.2.0-beta.7');
  }
});

test('回滚不撤销并发的其它 tag 改动', () => {
  const state = makeState();
  state.failOnce = { 'add:@blueking/chat-x:beta:3.2.0-beta.7:before': true };
  state.concurrentDevOnAdd = {
    tag: 'beta',
    name: '@blueking/chat-helper',
    dev: '9.9.9-concurrent',
  };
  const res = runScript(state);
  assert.notEqual(res.code, 0);
  assert.equal(res.state.packages['@blueking/chat-helper'].tags.beta, undefined);
  assert.equal(res.state.packages['@blueking/chat-helper'].tags.dev, '9.9.9-concurrent');
});

test('add 后首次读超时但有限重试成功：继续完成提升与清理', () => {
  const state = makeState();
  state.failViewsAfterAdd = { '@blueking/chat-x': 1 };
  const res = runScript(state, { WRITE_VERIFY_SECONDS: '3', RETRY_INTERVAL_SECONDS: '1' });
  assert.equal(res.code, 0, res.stderr);
  for (const pkg of Object.values(res.state.packages)) {
    assert.equal(pkg.tags.beta, '3.2.0-beta.7');
    assert.equal(pkg.tags['steer-next'], undefined);
  }
});

test('rm 后首次读超时但有限重试成功：不会误丢 stage tag', () => {
  const state = makeState();
  state.failViewsAfterRm = { '@blueking/chat-helper': 1 };
  const res = runScript(state, { WRITE_VERIFY_SECONDS: '3', RETRY_INTERVAL_SECONDS: '1' });
  assert.equal(res.code, 0, res.stderr);
  for (const pkg of Object.values(res.state.packages)) {
    assert.equal(pkg.tags.beta, '3.2.0-beta.7');
    assert.equal(pkg.tags['steer-next'], undefined);
  }
});

test('add 后读持续失败：已写入的包标为不确定并列入人工恢复清单，同时回滚此前已确认改动', () => {
  const state = makeState();
  state.failViewsAfterAdd = { '@blueking/chat-x': -1 };
  const res = runScript(state);
  assert.notEqual(res.code, 0);
  assert.equal(res.state.packages['@blueking/chat-helper'].tags.beta, undefined);
  assert.equal(res.state.packages['@blueking/chat-x'].tags.beta, '3.2.0-beta.7');
  assert.match(res.stderr, /以下改动未能确认恢复/);
  assert.match(res.stderr, /@blueking\/chat-x: tag=beta/);
  assert.match(res.stderr, /恢复建议：npm dist-tag rm @blueking\/chat-x beta/);
  assert.doesNotMatch(res.stderr, /本次已确认的改动均已恢复/);
});

test('rm 后读持续失败：无法确认的包列入人工清单，其它包可确认的改动仍回滚', () => {
  const state = makeState();
  state.failViewsAfterRm = { '@blueking/chat-helper': -1 };
  const res = runScript(state);
  assert.notEqual(res.code, 0);
  // helper 的读持续失败，beta 与 stage tag 都只能列入人工清单
  assert.equal(res.state.packages['@blueking/chat-helper'].tags.beta, '3.2.0-beta.7');
  assert.equal(res.state.packages['@blueking/chat-helper'].tags['steer-next'], undefined);
  // chat-x 读正常，已确认写入的 beta 被回滚回原值（不存在），stage tag 尚未清理
  assert.equal(res.state.packages['@blueking/chat-x'].tags.beta, undefined);
  assert.equal(res.state.packages['@blueking/chat-x'].tags['steer-next'], '3.2.0-beta.7');
  assert.match(res.stderr, /以下改动未能确认恢复/);
  assert.match(res.stderr, /@blueking\/chat-helper: tag=steer-next/);
  assert.match(res.stderr, /@blueking\/chat-helper: tag=beta/);
  assert.match(res.stderr, /恢复建议：npm dist-tag add @blueking\/chat-helper@3\.2\.0-beta\.7 steer-next/);
  assert.match(res.stderr, /恢复建议：npm dist-tag rm @blueking\/chat-helper beta/);
});

test('dry-run 计划顺序与执行一致：先全部 add 再全部 rm', () => {
  const state = makeState();
  const res = runScript(state, { DRY_RUN: 'true' });
  assert.equal(res.code, 0, res.stderr);
  const lines = res.stdout.split('\n').filter(line => line.trim().startsWith('npm dist-tag'));
  assert.deepEqual(lines, [
    '  npm dist-tag add @blueking/chat-helper@3.2.0-beta.7 beta',
    '  npm dist-tag add @blueking/chat-x@3.2.0-beta.7 beta',
    '  npm dist-tag rm @blueking/chat-helper steer-next',
    '  npm dist-tag rm @blueking/chat-x steer-next',
  ]);
  assert.deepEqual(res.state.log, []);
});

test('版本号前导 0 prerelease 等非法版本被拒绝', () => {
  const state = makeState();
  const res = runScript(state, { INPUT_CHAT_HELPER_VERSION: '3.2.0-beta.07' });
  assert.notEqual(res.code, 0);
  assert.match(res.stderr, /不合法/);
  assert.deepEqual(res.state.log, []);
});

test('add 后先读到旧值再超时：不回判 not-applied，回滚重新取证并恢复全部改动', () => {
  const state = makeState();
  for (const pkg of Object.values(state.packages)) pkg.tags.beta = '3.2.0-beta.6';
  state.viewSequenceAfterAdd = { '@blueking/chat-x': ['stale', 'timeout', 'timeout'] };
  const res = runScript(state, { WRITE_VERIFY_SECONDS: '2', RETRY_INTERVAL_SECONDS: '1' });
  assert.notEqual(res.code, 0);
  for (const pkg of Object.values(res.state.packages)) {
    assert.equal(pkg.tags.beta, '3.2.0-beta.6');
    assert.equal(pkg.tags['steer-next'], '3.2.0-beta.7');
  }
  assert.doesNotMatch(res.stderr, /以下改动未能确认恢复/);
  assert.match(res.stderr, /本次已确认的改动均已恢复/);
});

test('rm 后先读到旧值再超时：回滚重新取证并恢复被移除的 stage tag', () => {
  const state = makeState();
  for (const pkg of Object.values(state.packages)) pkg.tags.beta = '3.2.0-beta.6';
  state.viewSequenceAfterRm = { '@blueking/chat-helper': ['stale', 'timeout', 'timeout'] };
  const res = runScript(state, { WRITE_VERIFY_SECONDS: '2', RETRY_INTERVAL_SECONDS: '1' });
  assert.notEqual(res.code, 0);
  for (const pkg of Object.values(res.state.packages)) {
    assert.equal(pkg.tags.beta, '3.2.0-beta.6');
    assert.equal(pkg.tags['steer-next'], '3.2.0-beta.7');
  }
  assert.doesNotMatch(res.stderr, /以下改动未能确认恢复/);
  assert.match(res.stderr, /本次已确认的改动均已恢复/);
});

test('add 后旧值+超时且回滚时仍不可读：明确列出未恢复项', () => {
  const state = makeState();
  for (const pkg of Object.values(state.packages)) pkg.tags.beta = '3.2.0-beta.6';
  state.viewSequenceAfterAdd = { '@blueking/chat-x': ['stale', ...Array(20).fill('timeout')] };
  const res = runScript(state, { WRITE_VERIFY_SECONDS: '2', RETRY_INTERVAL_SECONDS: '1' });
  assert.notEqual(res.code, 0);
  assert.equal(res.state.packages['@blueking/chat-helper'].tags.beta, '3.2.0-beta.6');
  assert.equal(res.state.packages['@blueking/chat-x'].tags.beta, '3.2.0-beta.7');
  assert.match(res.stderr, /以下改动未能确认恢复/);
  assert.match(res.stderr, /@blueking\/chat-x: tag=beta/);
  assert.match(res.stderr, /恢复建议：npm dist-tag add @blueking\/chat-x@3\.2\.0-beta\.6 beta/);
  assert.doesNotMatch(res.stderr, /本次已确认的改动均已恢复/);
});

test('rm 后旧值+超时且回滚时仍不可读：明确列出未恢复项', () => {
  const state = makeState();
  for (const pkg of Object.values(state.packages)) pkg.tags.beta = '3.2.0-beta.6';
  state.viewSequenceAfterRm = { '@blueking/chat-helper': ['stale', ...Array(20).fill('timeout')] };
  const res = runScript(state, { WRITE_VERIFY_SECONDS: '2', RETRY_INTERVAL_SECONDS: '1' });
  assert.notEqual(res.code, 0);
  assert.equal(res.state.packages['@blueking/chat-helper'].tags['steer-next'], undefined);
  assert.match(res.stderr, /以下改动未能确认恢复/);
  assert.match(res.stderr, /@blueking\/chat-helper: tag=steer-next/);
  assert.match(res.stderr, /恢复建议：npm dist-tag add @blueking\/chat-helper@3\.2\.0-beta\.7 steer-next/);
  assert.doesNotMatch(res.stderr, /本次已确认的改动均已恢复/);
});

test('拒绝预览版本与预览 stage/tag（pv- / preview）', () => {
  const base = makeState();
  const previewVersion = runScript(base, { INPUT_CHAT_HELPER_VERSION: '3.2.0-preview.12345.1.gabc1234' });
  assert.notEqual(previewVersion.code, 0);
  assert.match(previewVersion.stderr, /预览版本/);
  assert.deepEqual(previewVersion.state.log, []);

  const previewTagState = makeState();
  const previewTag = runScript(previewTagState, { STAGE_TAG: 'pv-12345-1-gabc1234-canary' });
  assert.notEqual(previewTag.code, 0);
  assert.match(previewTag.stderr, /预览 tag/);
  assert.deepEqual(previewTag.state.log, []);
});

test('latest 仅允许稳定版，beta/rc 仅允许预发布版', () => {
  const latestState = makeState();
  for (const pkg of Object.values(latestState.packages)) pkg.tags['rel-2026-stage'] = '3.2.0-beta.7';
  const latest = runScript(latestState, { TARGET_TAG: 'latest', STAGE_TAG: 'rel-2026-stage' });
  assert.notEqual(latest.code, 0);
  assert.match(latest.stderr, /latest 仅允许稳定版/);

  const betaState = makeState();
  for (const pkg of Object.values(betaState.packages)) pkg.tags['rel-2026-stage'] = '3.2.0';
  const beta = runScript(betaState, { TARGET_TAG: 'beta', STAGE_TAG: 'rel-2026-stage', INPUT_CHAT_HELPER_VERSION: '3.2.0', INPUT_CHAT_X_VERSION: '3.2.0' });
  assert.notEqual(beta.code, 0);
  assert.match(beta.stderr, /仅允许预发布版本/);
});
