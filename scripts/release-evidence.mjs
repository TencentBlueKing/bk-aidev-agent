#!/usr/bin/env node
/**
 * 小鲸前端正式候选的同批发布证据：
 * - record-write: 写入 job 确认 npm publish 成功后，生成写入记录 artifact
 *   （绑定写入 run/attempt、source SHA、包名版本、批次 tag、build artifact ID、tarball SHA-512）；
 * - emit: 验收 job 读取本 run 的写入记录与 build artifact，回读 npm registry 实物核对后生成证据 artifact
 *   （区分 writeAttempt 与 evidenceAttempt）；
 * - verify-deps: ai-blueking 发布前通过 GitHub API 校验 helper / chat-x 指定 run 的来源（上游仓库、
 *   workflow_dispatch、develop、同一 source SHA、success、对应 build artifact、当前 attempt 的唯一证据 artifact），
 *   并核对 registry 实物摘要。
 *
 * 环境变量：
 * record-write: PACKAGE_NAME VERSION SOURCE_SHA TAG WORKFLOW_PATH RUN_ID RUN_ATTEMPT ARTIFACT_ID TARBALL OUT_FILE
 * emit: PACKAGE_NAME VERSION SOURCE_SHA TAG WORKFLOW_PATH RUN_ID EVIDENCE_ATTEMPT WRITE_RECORD_FILE TARBALL OUT_FILE [REGISTRY]
 * verify-deps: GITHUB_TOKEN GITHUB_REPOSITORY EXPECTED_SOURCE_SHA EXPECTED_VERSION EXPECTED_TAG
 *              HELPER_RUN_ID CHAT_X_RUN_ID [REGISTRY]
 */
import { execFileSync } from 'node:child_process';
import { createHash } from 'node:crypto';
import { mkdtempSync, readFileSync, rmSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

export const EVIDENCE_SCHEMA = 1;
const DEFAULT_REGISTRY = 'https://registry.npmjs.org/';

const slug = packageName => packageName.replace(/^@/, '').replace(/\//g, '-');
export const writeRecordArtifactName = packageName => `release-write-record-${slug(packageName)}`;
export const evidenceArtifactName = (packageName, evidenceAttempt) =>
  `release-evidence-${slug(packageName)}-attempt-${evidenceAttempt}`;

export const computeIntegrity = buffer => `sha512-${createHash('sha512').update(buffer).digest('base64')}`;

export function validateRunSource(run, { repo, expectedSourceSha, expectedWorkflowPath }) {
  const errors = [];
  const check = (cond, message) => {
    if (!cond) errors.push(message);
  };
  check(run, '找不到 workflow run');
  if (!run) return errors;
  check(run.repository?.full_name === repo, `run repository=${run.repository?.full_name}，预期 ${repo}`);
  check(run.head_repository?.full_name === repo, `run head_repository=${run.head_repository?.full_name}，预期 ${repo}`);
  check(run.event === 'workflow_dispatch', `run event=${run.event}，预期 workflow_dispatch`);
  check(run.head_branch === 'develop', `run head_branch=${run.head_branch}，预期 develop`);
  check(run.head_sha === expectedSourceSha, `run head_sha=${run.head_sha}，预期同一发布提交 ${expectedSourceSha}`);
  check(run.path === expectedWorkflowPath, `run workflow path=${run.path}，预期 ${expectedWorkflowPath}`);
  check(run.status === 'completed', `run status=${run.status}，预期 completed`);
  check(run.conclusion === 'success', `run conclusion=${run.conclusion}，预期 success`);
  return errors;
}

export function validateEvidence(evidence, expected) {
  const errors = [];
  const check = (cond, message) => {
    if (!cond) errors.push(message);
  };
  check(evidence && typeof evidence === 'object', '缺少 evidence');
  if (!evidence) return errors;
  check(evidence.schema === EVIDENCE_SCHEMA, `evidence schema=${evidence.schema}，预期 ${EVIDENCE_SCHEMA}`);
  check(evidence.package === expected.packageName, `evidence package=${evidence.package}，预期 ${expected.packageName}`);
  check(evidence.version === expected.version, `evidence version=${evidence.version}，预期 ${expected.version}`);
  check(evidence.sourceSha === expected.sourceSha, `evidence sourceSha=${evidence.sourceSha}，预期 ${expected.sourceSha}`);
  check(evidence.tag === expected.tag, `evidence tag=${evidence.tag}，预期 ${expected.tag}`);
  check(evidence.workflow === expected.workflowPath, `evidence workflow=${evidence.workflow}，预期 ${expected.workflowPath}`);
  check(String(evidence.runId) === String(expected.runId), `evidence runId=${evidence.runId}，预期 ${expected.runId}`);
  check(
    Number.isInteger(Number(evidence.writeAttempt)) && Number(evidence.writeAttempt) >= 1,
    `evidence writeAttempt 非法：${evidence.writeAttempt}`,
  );
  check(
    String(evidence.evidenceAttempt) === String(expected.evidenceAttempt),
    `evidence evidenceAttempt=${evidence.evidenceAttempt}，预期当前验收 attempt ${expected.evidenceAttempt}`,
  );
  check(
    Number(evidence.writeAttempt) <= Number(evidence.evidenceAttempt),
    `evidence writeAttempt=${evidence.writeAttempt} 晚于 evidenceAttempt=${evidence.evidenceAttempt}`,
  );
  check(
    typeof evidence.artifactId === 'string' && evidence.artifactId.length > 0,
    `evidence artifactId 非法：${evidence.artifactId}`,
  );
  check(
    typeof evidence.integrity === 'string' && /^sha512-[A-Za-z0-9+/]+=*$/.test(evidence.integrity),
    `evidence integrity 非法：${evidence.integrity}`,
  );
  return errors;
}

const fetchWithTimeout = async (url, options = {}, fetchImpl = fetch) => {
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), 20_000);
  try {
    return await fetchImpl(url, { ...options, signal: controller.signal });
  } finally {
    clearTimeout(timer);
  }
};

const fetchWithRetry = async (url, options, fetchImpl) => {
  let lastError;
  for (let attempt = 1; attempt <= 4; attempt += 1) {
    try {
      const res = await fetchWithTimeout(url, options, fetchImpl);
      if (res.status === 429 || (res.status >= 500 && res.status <= 599)) {
        lastError = new Error(`HTTP ${res.status}`);
      } else {
        return res;
      }
    } catch (err) {
      lastError = err;
    }
    if (attempt < 4) await new Promise(resolve => setTimeout(resolve, 1000));
  }
  throw lastError || new Error(`fetch ${url} 失败`);
};

export async function fetchRegistryRelease({ registry = DEFAULT_REGISTRY, packageName, version, tag, fetchImpl = fetch }) {
  const base = registry.replace(/\/+$/, '');
  const encoded = encodeURIComponent(packageName);
  const metaRes = await fetchWithRetry(`${base}/${encoded}/${encodeURIComponent(version)}`, {}, fetchImpl);
  if (metaRes.status !== 200) {
    throw new Error(`registry 上 ${packageName}@${version} 不存在或不可读（HTTP ${metaRes.status}）`);
  }
  const meta = await metaRes.json();
  const integrity = meta?.dist?.integrity;
  const tarballUrl = meta?.dist?.tarball;
  if (!integrity || !tarballUrl) throw new Error(`${packageName}@${version} registry metadata 缺少 dist.integrity/tarball`);
  const tarRes = await fetchWithRetry(tarballUrl, {}, fetchImpl);
  if (tarRes.status !== 200) throw new Error(`下载 ${packageName}@${version} registry 实物失败（HTTP ${tarRes.status}）`);
  const bytes = Buffer.from(await tarRes.arrayBuffer());
  const actualIntegrity = computeIntegrity(bytes);
  if (actualIntegrity !== integrity) {
    throw new Error(`${packageName}@${version} registry 实物摘要与 metadata 不一致（${actualIntegrity} != ${integrity}）`);
  }
  const tagsRes = await fetchWithRetry(`${base}/-/package/${encoded}/dist-tags`, {}, fetchImpl);
  if (tagsRes.status !== 200) throw new Error(`读取 ${packageName} dist-tags 失败（HTTP ${tagsRes.status}）`);
  const tags = await tagsRes.json();
  if (tags?.[tag] !== version) {
    throw new Error(`${packageName} 的 dist-tag ${tag}=${tags?.[tag]}，预期 ${version}`);
  }
  return { integrity, bytes, tags };
}

export function buildWriteRecord({
  packageName,
  version,
  sourceSha,
  tag,
  workflowPath,
  runId,
  writeAttempt,
  artifactId,
  tarballPath,
}) {
  const integrity = computeIntegrity(readFileSync(tarballPath));
  return {
    schema: EVIDENCE_SCHEMA,
    package: packageName,
    version,
    sourceSha,
    tag,
    workflow: workflowPath,
    runId: String(runId),
    writeAttempt: String(writeAttempt),
    artifactId: String(artifactId),
    integrity,
    generatedAt: new Date().toISOString(),
  };
}

export async function emitEvidence({
  packageName,
  version,
  sourceSha,
  tag,
  workflowPath,
  runId,
  evidenceAttempt,
  writeRecordPath,
  tarballPath,
  registry = DEFAULT_REGISTRY,
  fetchImpl = fetch,
}) {
  const writeRecord = JSON.parse(readFileSync(writeRecordPath, 'utf8'));
  const recordErrors = [];
  if (writeRecord.schema !== EVIDENCE_SCHEMA) recordErrors.push('write record schema 非法');
  if (writeRecord.package !== packageName) recordErrors.push('write record package 不匹配');
  if (writeRecord.version !== version) recordErrors.push('write record version 不匹配');
  if (writeRecord.sourceSha !== sourceSha) recordErrors.push('write record sourceSha 不匹配');
  if (writeRecord.tag !== tag) recordErrors.push('write record tag 不匹配');
  if (writeRecord.workflow !== workflowPath) recordErrors.push('write record workflow 不匹配');
  if (String(writeRecord.runId) !== String(runId)) recordErrors.push('write record runId 不匹配');
  const writeAttempt = Number(writeRecord.writeAttempt);
  if (!Number.isInteger(writeAttempt) || writeAttempt < 1 || writeAttempt > Number(evidenceAttempt)) {
    recordErrors.push('write record writeAttempt 非法或晚于当前 attempt');
  }
  if (!writeRecord.artifactId) recordErrors.push('write record artifactId 缺失');
  if (recordErrors.length) throw new Error(`写入记录校验失败：${recordErrors.join('; ')}`);

  const localBytes = readFileSync(tarballPath);
  const localIntegrity = computeIntegrity(localBytes);
  if (writeRecord.integrity !== localIntegrity) {
    throw new Error(`写入记录 integrity ${writeRecord.integrity} 与 build artifact ${localIntegrity} 不一致`);
  }
  const remote = await fetchRegistryRelease({ registry, packageName, version, tag, fetchImpl });
  if (remote.integrity !== localIntegrity) {
    throw new Error(
      `${packageName}@${version} npm 实物 integrity ${remote.integrity} 与本次构建 tarball ${localIntegrity} 不一致`,
    );
  }
  return {
    schema: EVIDENCE_SCHEMA,
    package: packageName,
    version,
    sourceSha,
    tag,
    integrity: remote.integrity,
    workflow: workflowPath,
    runId: String(runId),
    writeAttempt: String(writeAttempt),
    evidenceAttempt: String(evidenceAttempt),
    artifactId: String(writeRecord.artifactId),
    generatedAt: new Date().toISOString(),
  };
}

const ghHeaders = token => ({
  accept: 'application/vnd.github+json',
  authorization: `Bearer ${token}`,
  'x-github-api-version': '2022-11-28',
});

async function ghJson(url, token, fetchImpl) {
  const res = await fetchWithTimeout(url, { headers: ghHeaders(token) }, fetchImpl);
  if (!res.ok) throw new Error(`GitHub API ${url} 失败：HTTP ${res.status} ${await res.text()}`);
  return res.json();
}

export const buildNames = new Map([
  ['@blueking/chat-helper', 'chat-helper-release-build'],
  ['@blueking/chat-x', 'chat-x-release-build'],
  ['@blueking/ai-blueking', 'ai-blueking-release-build'],
  ['ai-blueking-docs', 'ai-blueking-docs-build'],
]);

async function listRunArtifacts(repo, runId, token, fetchImpl) {
  const all = [];
  let total;
  for (let page = 1; ; page++) {
    const url =
      'https://api.github.com/repos/' + repo + '/actions/runs/' + runId + '/artifacts?per_page=100&page=' + page;
    const { artifacts, total_count: count } = await ghJson(url, token, fetchImpl);
    total ??= count;
    if (
      !Number.isSafeInteger(count) ||
      total !== count ||
      !Array.isArray(artifacts) ||
      all.length + artifacts.length > total ||
      (!artifacts.length && total !== all.length)
    ) {
      throw new Error('Incomplete or changing artifact listing');
    }
    all.push(...artifacts);
    if (all.length === total) return all;
  }
}

async function artifactFile({ repo, token, fetchImpl, artifact, filename }) {
  const url = 'https://api.github.com/repos/' + repo + '/actions/artifacts/' + artifact.id + '/zip';
  const res = await fetchWithTimeout(url, { headers: ghHeaders(token) }, fetchImpl);
  if (!res.ok) throw new Error('Artifact download HTTP ' + res.status);
  const bytes = Buffer.from(await res.arrayBuffer());
  return unpackArtifact(artifact, filename, bytes);
}

export function unpackArtifact(artifact, filename, bytes) {
  if (artifact.digest && artifact.digest !== 'sha256:' + createHash('sha256').update(bytes).digest('hex')) {
    throw new Error('Artifact archive digest mismatch');
  }
  const dir = mkdtempSync(path.join(tmpdir(), 'release-evidence-'));
  try {
    const zip = path.join(dir, 'artifact.zip');
    writeFileSync(zip, bytes);
    if (execFileSync('unzip', ['-Z1', zip], { encoding: 'utf8' }) !== filename + '\n') {
      throw new Error('Expected exactly one artifact member: ' + filename);
    }
    return execFileSync('unzip', ['-p', zip, filename], {
      maxBuffer: filename.endsWith('.tgz') ? 128 * 1024 * 1024 : 65536,
    });
  } finally {
    rmSync(dir, { recursive: true, force: true });
  }
}

export async function verifyDependencyEvidence({
  repo,
  token,
  packageName,
  version,
  tag,
  expectedSourceSha,
  workflowPath,
  runId,
  registry = DEFAULT_REGISTRY,
  fetchImpl = fetch,
  readArtifact = artifactFile,
}) {
  const run = await ghJson(`https://api.github.com/repos/${repo}/actions/runs/${runId}`, token, fetchImpl);
  const runErrors = validateRunSource(run, { repo, expectedSourceSha, expectedWorkflowPath: workflowPath });
  if (runErrors.length) throw new Error(runErrors.join('; '));
  if (String(run.id) !== String(runId)) throw new Error(`GitHub API 返回 run id=${run.id}，预期 ${runId}`);

  const allArtifacts = await listRunArtifacts(repo, runId, token, fetchImpl);
  const evidence = await verifyArtifactSet({
    run, allArtifacts, packageName, version, tag, expectedSourceSha, workflowPath, runId,
    read: (artifact, filename) => readArtifact({ repo, token, fetchImpl, artifact, filename }),
  });
  const remote = await fetchRegistryRelease({ registry, packageName, version, tag, fetchImpl });
  if (remote.integrity !== evidence.integrity) {
    throw new Error(
      `${packageName}@${version} registry 实物 integrity ${remote.integrity} 与证据 ${evidence.integrity} 不一致`,
    );
  }
  return evidence;
}

export async function verifyArtifactSet({
  run, allArtifacts, packageName, version, tag, expectedSourceSha, workflowPath, runId, read,
}) {
  function unique(name) {
    const matches = allArtifacts.filter(item => item.name === name);
    if (!matches.length) throw new Error('缺少 ' + name + ' artifact（旧 attempt 证据不采信）');
    if (matches.length !== 1) throw new Error('多个同名 artifact: ' + name);
    const item = matches[0];
    if (item.expired !== false) throw new Error(name + ' artifact 已过期或状态未知');
    if (
      !/^[1-9]\d*$/.test(String(item.id)) ||
      allArtifacts.filter(a => String(a.id) === String(item.id)).length !== 1
    ) {
      throw new Error('Missing or ambiguous artifact ID for ' + name);
    }
    if (
      item.workflow_run &&
      (String(item.workflow_run.id) !== String(runId) || item.workflow_run.head_sha !== expectedSourceSha)
    ) {
      throw new Error('Wrong artifact run or SHA: ' + name);
    }
    return item;
  }
  const proof = unique(evidenceArtifactName(packageName, run.run_attempt));
  const evidence = JSON.parse(await read(proof, 'release-evidence.json'));
  const evidenceErrors = validateEvidence(evidence, {
    packageName,
    version,
    sourceSha: expectedSourceSha,
    tag,
    workflowPath,
    runId,
    evidenceAttempt: run.run_attempt,
  });
  if (evidenceErrors.length) throw new Error(evidenceErrors.join('; '));

  const buildName = buildNames.get(packageName);
  if (!buildName) throw new Error('Unknown release package');
  const build = unique(buildName);
  if (String(build.id) !== evidence.artifactId) throw new Error('Wrong build artifactId for ' + buildName);
  const record = JSON.parse(await read(unique(writeRecordArtifactName(packageName)), 'release-write-record.json'));
  for (const key of [
    'schema',
    'package',
    'version',
    'sourceSha',
    'tag',
    'workflow',
    'runId',
    'writeAttempt',
    'artifactId',
    'integrity',
  ]) {
    if (record[key] !== evidence[key]) throw new Error('Write record mismatch: ' + key);
  }
  const tgz = await read(build, slug(packageName) + '-' + version + '.tgz');
  if (computeIntegrity(tgz) !== evidence.integrity) throw new Error('Build tarball integrity mismatch');
  return evidence;
}

async function main() {
  const command = process.argv[2];
  const registry = process.env.REGISTRY || DEFAULT_REGISTRY;
  if (command === 'record-write') {
    const required = [
      'PACKAGE_NAME',
      'VERSION',
      'SOURCE_SHA',
      'TAG',
      'WORKFLOW_PATH',
      'RUN_ID',
      'RUN_ATTEMPT',
      'ARTIFACT_ID',
      'TARBALL',
    ];
    for (const key of required) {
      if (!process.env[key]) throw new Error(`缺少环境变量 ${key}`);
    }
    const record = buildWriteRecord({
      packageName: process.env.PACKAGE_NAME,
      version: process.env.VERSION,
      sourceSha: process.env.SOURCE_SHA,
      tag: process.env.TAG,
      workflowPath: process.env.WORKFLOW_PATH,
      runId: process.env.RUN_ID,
      writeAttempt: process.env.RUN_ATTEMPT,
      artifactId: process.env.ARTIFACT_ID,
      tarballPath: process.env.TARBALL,
    });
    const outFile = process.env.OUT_FILE || 'release-write-record.json';
    writeFileSync(outFile, `${JSON.stringify(record, null, 2)}\n`);
    console.log(JSON.stringify(record, null, 2));
    console.log(`✓ 已生成写入记录：${outFile}`);
    return;
  }
  if (command === 'emit') {
    const required = [
      'PACKAGE_NAME',
      'VERSION',
      'SOURCE_SHA',
      'TAG',
      'WORKFLOW_PATH',
      'RUN_ID',
      'EVIDENCE_ATTEMPT',
      'WRITE_RECORD_FILE',
      'TARBALL',
    ];
    for (const key of required) {
      if (!process.env[key]) throw new Error(`缺少环境变量 ${key}`);
    }
    const evidence = await emitEvidence({
      packageName: process.env.PACKAGE_NAME,
      version: process.env.VERSION,
      sourceSha: process.env.SOURCE_SHA,
      tag: process.env.TAG,
      workflowPath: process.env.WORKFLOW_PATH,
      runId: process.env.RUN_ID,
      evidenceAttempt: process.env.EVIDENCE_ATTEMPT,
      writeRecordPath: process.env.WRITE_RECORD_FILE,
      tarballPath: process.env.TARBALL,
      registry,
    });
    const outFile = process.env.OUT_FILE || 'release-evidence.json';
    writeFileSync(outFile, `${JSON.stringify(evidence, null, 2)}\n`);
    console.log(JSON.stringify(evidence, null, 2));
    console.log(`✓ 已生成发布证据：${outFile}`);
    return;
  }
  if (command === 'verify-deps') {
    const repo = process.env.GITHUB_REPOSITORY;
    const token = process.env.GITHUB_TOKEN;
    const expectedSourceSha = process.env.EXPECTED_SOURCE_SHA;
    const version = process.env.EXPECTED_VERSION;
    const tag = process.env.EXPECTED_TAG;
    const required = {
      GITHUB_REPOSITORY: repo,
      GITHUB_TOKEN: token,
      EXPECTED_SOURCE_SHA: expectedSourceSha,
      EXPECTED_VERSION: version,
      EXPECTED_TAG: tag,
      HELPER_RUN_ID: process.env.HELPER_RUN_ID,
      CHAT_X_RUN_ID: process.env.CHAT_X_RUN_ID,
    };
    for (const [key, value] of Object.entries(required)) {
      if (!value) throw new Error(`缺少环境变量 ${key}`);
    }
    const deps = [
      {
        packageName: '@blueking/chat-helper',
        workflowPath: '.github/workflows/publish-chat-helper.yml',
        runId: process.env.HELPER_RUN_ID,
      },
      {
        packageName: '@blueking/chat-x',
        workflowPath: '.github/workflows/publish-chat-x.yml',
        runId: process.env.CHAT_X_RUN_ID,
      },
    ];
    for (const dep of deps) {
      const evidence = await verifyDependencyEvidence({
        repo,
        token,
        packageName: dep.packageName,
        version,
        tag,
        expectedSourceSha,
        workflowPath: dep.workflowPath,
        runId: dep.runId,
        registry,
      });
      console.log(
        `✓ ${dep.packageName}@${version} 证据校验通过：run=${dep.runId} writeAttempt=${evidence.writeAttempt} evidenceAttempt=${evidence.evidenceAttempt} sha=${evidence.sourceSha} tag=${tag} integrity=${evidence.integrity}`,
      );
    }
    return;
  }
  console.error('usage: node scripts/release-evidence.mjs <record-write|emit|verify-deps>');
  process.exit(1);
}

if (process.argv[1] === fileURLToPath(import.meta.url)) {
  main().catch(err => {
    console.error(`::error::${err.message}`);
    process.exit(1);
  });
}
