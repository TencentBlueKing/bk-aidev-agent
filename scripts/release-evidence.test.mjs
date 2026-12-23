#!/usr/bin/env node
import assert from 'node:assert/strict';
import { mkdtempSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import path from 'node:path';
import test from 'node:test';

import {
  EVIDENCE_SCHEMA,
  buildWriteRecord,
  computeIntegrity,
  emitEvidence,
  evidenceArtifactName,
  validateEvidence,
  validateRunSource,
  verifyDependencyEvidence,
  writeRecordArtifactName,
} from './release-evidence.mjs';

const REPO = 'TencentBlueKing/bk-aidev-agent';
const SOURCE_SHA = 'abc123def456';
const VERSION = '3.2.0-beta.9';
const TAG = 'rel-2026-stage';
const WORKFLOW = '.github/workflows/publish-chat-helper.yml';
const RUN_ID = '123456';
const BUILD_ARTIFACT_ID = '99';
const TARBALL_BYTES = Buffer.from('tarball-bytes');
const INTEGRITY = computeIntegrity(TARBALL_BYTES);

const makeRes = (status, body, json = false) => ({
  status,
  ok: status >= 200 && status < 300,
  json: async () => (json ? body : JSON.parse(body)),
  text: async () => (typeof body === 'string' ? body : JSON.stringify(body)),
  arrayBuffer: async () => body,
});

const makeRun = (overrides = {}) => ({
  id: Number(RUN_ID),
  repository: { full_name: REPO },
  head_repository: { full_name: REPO },
  event: 'workflow_dispatch',
  head_branch: 'develop',
  head_sha: SOURCE_SHA,
  path: WORKFLOW,
  status: 'completed',
  conclusion: 'success',
  run_attempt: 1,
  ...overrides,
});

const makeEvidence = (overrides = {}) => ({
  schema: EVIDENCE_SCHEMA,
  package: '@blueking/chat-helper',
  version: VERSION,
  sourceSha: SOURCE_SHA,
  tag: TAG,
  integrity: INTEGRITY,
  workflow: WORKFLOW,
  runId: RUN_ID,
  writeAttempt: '1',
  evidenceAttempt: '1',
  artifactId: BUILD_ARTIFACT_ID,
  ...overrides,
});

const baseArtifacts = attempt => [
  { id: Number(BUILD_ARTIFACT_ID), name: 'chat-helper-release-build', expired: false },
  { id: 500, name: writeRecordArtifactName('@blueking/chat-helper'), expired: false },
  { id: 501, name: evidenceArtifactName('@blueking/chat-helper', attempt), expired: false },
];

const makeFetch =
  ({
    run = makeRun(),
    artifacts,
    evidenceIntegrity = INTEGRITY,
    tarballBytes = TARBALL_BYTES,
    distTags = { [TAG]: VERSION },
  } = {}) =>
  async url => {
    if (String(url).includes('/actions/runs/') && String(url).includes('/artifacts?')) {
      const list = artifacts ?? baseArtifacts(run.run_attempt);
      const start = (Number(new URL(url).searchParams.get('page')) - 1) * 100;
      return makeRes(200, { total_count: list.length, artifacts: list.slice(start, start + 100) }, true);
    }
    if (String(url).includes('/actions/runs/')) return makeRes(200, run, true);
    if (String(url).includes('registry.npmjs.org') && String(url).includes('/dist-tags')) {
      return makeRes(200, distTags, true);
    }
    if (String(url).includes('registry.npmjs.org') && String(url).endsWith('.tgz')) {
      return makeRes(200, tarballBytes);
    }
    if (String(url).includes('registry.npmjs.org')) {
      return makeRes(
        200,
        {
          name: '@blueking/chat-helper',
          version: VERSION,
          dist: { integrity: evidenceIntegrity, tarball: 'https://registry.npmjs.org/pkg.tgz' },
        },
        true,
      );
    }
    throw new Error(`unexpected fetch ${url}`);
  };

const verify = (overrides = {}) =>
  verifyDependencyEvidence({
    repo: REPO,
    token: 'token',
    packageName: '@blueking/chat-helper',
    version: VERSION,
    tag: TAG,
    expectedSourceSha: SOURCE_SHA,
    workflowPath: WORKFLOW,
    runId: RUN_ID,
    fetchImpl: overrides.fetchImpl || makeFetch(overrides.fetchOptions),
    readArtifact: async ({ filename }) => {
      if (filename.endsWith('.tgz')) return overrides.tgz ?? TARBALL_BYTES;
      if (filename === 'release-write-record.json') return JSON.stringify(makeEvidence(overrides.record));
      return JSON.stringify(makeEvidence(overrides.evidence));
    },
  });

test('artifact 名称区分 write/evidence 与 attempt', () => {
  assert.equal(writeRecordArtifactName('@blueking/chat-helper'), 'release-write-record-blueking-chat-helper');
  assert.equal(evidenceArtifactName('@blueking/chat-helper', 2), 'release-evidence-blueking-chat-helper-attempt-2');
});

test('validateRunSource：合法 run 通过，旧提交/非 develop/非 dispatch/失败/错误 workflow/错误仓库均拒绝', () => {
  assert.deepEqual(validateRunSource(makeRun(), { repo: REPO, expectedSourceSha: SOURCE_SHA, expectedWorkflowPath: WORKFLOW }), []);
  for (const [override, pattern] of [
    [{ head_sha: 'oldbeta8sha' }, /同一发布提交/],
    [{ head_branch: 'feat/test' }, /head_branch/],
    [{ event: 'push' }, /event/],
    [{ conclusion: 'failure' }, /conclusion/],
    [{ status: 'in_progress' }, /status/],
    [{ path: '.github/workflows/publish-chat-x.yml' }, /workflow path/],
    [{ head_repository: { full_name: 'forrany/bk-aidev-agent-public' } }, /head_repository/],
  ]) {
    const errors = validateRunSource(makeRun(override), { repo: REPO, expectedSourceSha: SOURCE_SHA, expectedWorkflowPath: WORKFLOW });
    assert.ok(errors.some(message => pattern.test(message)), `${JSON.stringify(override)} -> ${errors.join('; ')}`);
  }
});

test('validateEvidence：跨批次/版本/来源/attempt/artifactId/摘要均拒绝', () => {
  const base = {
    packageName: '@blueking/chat-helper',
    version: VERSION,
    sourceSha: SOURCE_SHA,
    tag: TAG,
    workflowPath: WORKFLOW,
    runId: RUN_ID,
    evidenceAttempt: '1',
  };
  assert.deepEqual(validateEvidence(makeEvidence(), base), []);
  for (const [override, pattern] of [
    [{ tag: 'rel-other-stage' }, /evidence tag/],
    [{ version: '3.2.0-beta.8' }, /evidence version/],
    [{ sourceSha: 'other' }, /evidence sourceSha/],
    [{ workflow: '.github/workflows/publish-chat-x.yml' }, /evidence workflow/],
    [{ runId: '999' }, /evidence runId/],
    [{ writeAttempt: '2', evidenceAttempt: '1' }, /晚于 evidenceAttempt/],
    [{ artifactId: '' }, /artifactId/],
    [{ integrity: 'sha256-bad' }, /integrity/],
    [{ package: 'other' }, /evidence package/],
  ]) {
    const errors = validateEvidence(makeEvidence(override), base);
    assert.ok(errors.some(message => pattern.test(message)), `${JSON.stringify(override)} -> ${errors.join('; ')}`);
  }
});

test('verifyDependencyEvidence：合法证据 + 同 run attempt artifact + registry 实物通过', async () => {
  const evidence = await verify();
  assert.equal(evidence.integrity, INTEGRITY);
});

test('verifyDependencyEvidence：旧 attempt 证据不采信；旧新并存选新 attempt；当次重复拒绝', async () => {
  // run 当前 attempt=2，只剩 attempt-1 证据 -> 拒绝
  await assert.rejects(
    verify({
      fetchOptions: { run: makeRun({ run_attempt: 2 }), artifacts: baseArtifacts(1) },
      evidence: { evidenceAttempt: '2', writeAttempt: '1' },
    }),
    /旧 attempt 证据不采信/,
  );
  // 旧 attempt-1 与当前 attempt-2 并存 -> 选当前 attempt-2 通过
  const both = [...baseArtifacts(1), { id: 502, name: evidenceArtifactName('@blueking/chat-helper', 2), expired: false }];
  const selected = await verify({
    fetchOptions: { run: makeRun({ run_attempt: 2 }), artifacts: both },
    evidence: { evidenceAttempt: '2', writeAttempt: '1' },
  });
  assert.equal(selected.evidenceAttempt, '2');
  // 当次 attempt 重复 -> 拒绝
  await assert.rejects(
    verify({
      fetchOptions: {
        run: makeRun({ run_attempt: 2 }),
        artifacts: [
          ...baseArtifacts(2),
          { id: 503, name: evidenceArtifactName('@blueking/chat-helper', 2), expired: false },
        ],
      },
      evidence: { evidenceAttempt: '2', writeAttempt: '1' },
    }),
    /多个同名/,
  );
});

test('verifyDependencyEvidence：artifact 缺失/过期、build artifactId 不属于 run、摘要不符拒绝', async () => {
  await assert.rejects(verify({ fetchOptions: { artifacts: [] } }), /缺少 release-evidence/);
  await assert.rejects(
    verify({
      fetchOptions: {
        artifacts: [
          { id: Number(BUILD_ARTIFACT_ID), name: 'chat-helper-release-build', expired: false },
          { id: 9, name: evidenceArtifactName('@blueking/chat-helper', 1), expired: true },
        ],
      },
    }),
    /已过期/,
  );
  await assert.rejects(
    verify({
      fetchOptions: {
        artifacts: [{ id: 501, name: evidenceArtifactName('@blueking/chat-helper', 1), expired: false }],
      },
    }),
    /缺少 chat-helper-release-build/,
  );
  await assert.rejects(
    verify({
      evidence: { integrity: computeIntegrity(Buffer.from('other-bytes')) },
      record: { integrity: computeIntegrity(Buffer.from('other-bytes')) },
      tgz: Buffer.from('other-bytes'),
      fetchOptions: { evidenceIntegrity: INTEGRITY },
    }),
    /与证据 .* 不一致/,
  );
});

test('verifyDependencyEvidence：证据 version/source 与旧 sibling 不符拒绝', async () => {
  await assert.rejects(verify({ evidence: { version: '3.2.0-beta.8' } }), /evidence version/);
  await assert.rejects(verify({ fetchOptions: { run: makeRun({ head_sha: 'old-beta8-sha' }) } }), /同一发布提交/);
});

test('buildWriteRecord + emitEvidence：绑定写入 attempt/artifactId/摘要，并区分 evidenceAttempt', async () => {
  const dir = mkdtempSync(path.join(tmpdir(), 'evidence-emit-'));
  const tgz = path.join(dir, 'pkg.tgz');
  writeFileSync(tgz, TARBALL_BYTES);
  const record = buildWriteRecord({
    packageName: '@blueking/chat-helper',
    version: VERSION,
    sourceSha: SOURCE_SHA,
    tag: TAG,
    workflowPath: WORKFLOW,
    runId: RUN_ID,
    writeAttempt: '1',
    artifactId: BUILD_ARTIFACT_ID,
    tarballPath: tgz,
  });
  const recordPath = path.join(dir, 'write-record.json');
  writeFileSync(recordPath, JSON.stringify(record));
  const evidence = await emitEvidence({
    packageName: '@blueking/chat-helper',
    version: VERSION,
    sourceSha: SOURCE_SHA,
    tag: TAG,
    workflowPath: WORKFLOW,
    runId: RUN_ID,
    evidenceAttempt: '2',
    writeRecordPath: recordPath,
    tarballPath: tgz,
    fetchImpl: makeFetch(),
  });
  assert.equal(evidence.integrity, INTEGRITY);
  assert.equal(evidence.writeAttempt, '1');
  assert.equal(evidence.evidenceAttempt, '2');
  assert.equal(evidence.artifactId, BUILD_ARTIFACT_ID);

  // 写入记录来源不匹配 / tarball 被替换 -> 拒绝
  const wrong = path.join(dir, 'wrong.tgz');
  writeFileSync(wrong, Buffer.from('other-bytes'));
  await assert.rejects(
    emitEvidence({
      packageName: '@blueking/chat-helper',
      version: VERSION,
      sourceSha: SOURCE_SHA,
      tag: TAG,
      workflowPath: WORKFLOW,
      runId: RUN_ID,
      evidenceAttempt: '2',
      writeRecordPath: recordPath,
      tarballPath: wrong,
      fetchImpl: makeFetch(),
    }),
    /与 build artifact/,
  );
});

test('emitEvidence：registry tag 不符拒绝', async () => {
  const dir = mkdtempSync(path.join(tmpdir(), 'evidence-emit-'));
  const tgz = path.join(dir, 'pkg.tgz');
  writeFileSync(tgz, TARBALL_BYTES);
  const record = buildWriteRecord({
    packageName: '@blueking/chat-helper',
    version: VERSION,
    sourceSha: SOURCE_SHA,
    tag: TAG,
    workflowPath: WORKFLOW,
    runId: RUN_ID,
    writeAttempt: '1',
    artifactId: BUILD_ARTIFACT_ID,
    tarballPath: tgz,
  });
  const recordPath = path.join(dir, 'write-record.json');
  writeFileSync(recordPath, JSON.stringify(record));
  await assert.rejects(
    emitEvidence({
      packageName: '@blueking/chat-helper',
      version: VERSION,
      sourceSha: SOURCE_SHA,
      tag: TAG,
      workflowPath: WORKFLOW,
      runId: RUN_ID,
      evidenceAttempt: '2',
      writeRecordPath: recordPath,
      tarballPath: tgz,
      fetchImpl: makeFetch({ distTags: { [TAG]: '3.2.0-beta.8' } }),
    }),
    /dist-tag .*预期/,
  );
});

test('reject self-reference, wrong/dangling build ID, duplicate pages and stale or mismatched write records', async () => {
  const [build, record, proof] = baseArtifacts(1);
  for (const artifactId of ['501', '500', '123'])
    await assert.rejects(verify({ evidence: { artifactId } }), /Wrong build/);
  await assert.rejects(
    verify({ fetchOptions: { artifacts: [proof] }, evidence: { artifactId: '501' } }),
    /缺少 chat-helper/,
  );
  const page = [...baseArtifacts(1), ...Array.from({ length: 97 }, (_, i) => ({ id: 1000 + i, name: 'other-' + i }))];
  for (const artifacts of [
    [{ ...build, name: 'unrelated' }, record, proof],
    [{ ...build, expired: true }, record, proof],
    [{ ...build, workflow_run: { id: RUN_ID, head_sha: 'wrong' } }, record, proof],
    [{ ...build, id: 501 }, record, proof],
    [build, proof],
    [...page, { ...build, id: 77 }],
    [...page, { ...record, id: 77 }],
    [...page, { ...proof, id: 77 }],
  ])
    await assert.rejects(verify({ fetchOptions: { artifacts } }));
  for (const change of [
    { artifactId: '11' },
    { tag: 'wrong' },
    { sourceSha: 'wrong' },
    { writeAttempt: '2' },
    { runId: '5' },
    { integrity: 'bad' },
  ]) {
    await assert.rejects(verify({ record: change }), /Write record mismatch/);
  }
  await assert.rejects(verify({ tgz: Buffer.from('bad') }), /Build tarball/);
  assert.equal(
    (await verify({ fetchOptions: { artifacts: [...page.slice(1), { id: 4, name: 'other' }, build] } })).artifactId,
    BUILD_ARTIFACT_ID,
  );
});
