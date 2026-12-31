import assert from 'node:assert/strict';
import { execFileSync } from 'node:child_process';
import { createHash } from 'node:crypto';
import { mkdtempSync, mkdirSync, writeFileSync, rmSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import test from 'node:test';
import { sdk, stages } from './frontend-batch.mjs';
import { buildNames, computeIntegrity, evidenceArtifactName, writeRecordArtifactName } from './release-evidence.mjs';
import { channel, fingerprint, inspect, registryDigest } from './promotion-evidence.mjs';

const batch = '100';
const stage = 'rel-100-stage';
const [base, prepared, sha, tip] = ['a', 'b', 'c', 'd'].map(c => c.repeat(40));
const input = { batch, target: 'beta', tip };
const names = [...sdk, 'ai-blueking-docs'];
const repository = { id: 964301588, full_name: 'TencentBlueKing/bk-aidev-agent' };
const ok = { status: 'completed', conclusion: 'success' };
const time = '2026-01-01T00:00:00Z';
const registry = 'https://registry.npmjs.org/';

function fixture(t) {
  const dir = mkdtempSync(join(tmpdir(), 'promotion-'));
  t.after(() => rmSync(dir, { recursive: true, force: true }));
  mkdirSync(join(dir, 'package'));
  const api = {};
  const packages = [];
  const tags = {};
  const digests = {};
  let next = 1000;
  function run(id, file, head_sha) {
    const path = '.github/workflows/' + file;
    const url = 'actions/runs/' + id;
    const entry = (api[url] = {
      id,
      workflow_id: id + 1,
      path,
      head_sha,
      run_attempt: 2,
      head_branch: 'develop',
      event: 'workflow_dispatch',
      actor: { login: 'github-actions[bot]' },
      repository,
      head_repository: repository,
      created_at: time,
      updated_at: time,
      ...ok,
    });
    api['actions/workflows/' + file] = { id: entry.workflow_id, path, state: 'active' };
    const jobs = [];
    const artifacts = [];
    api[url + '/jobs?per_page=100&filter=all'] = {
      jobs,
      get total_count() {
        return jobs.length;
      },
    };
    api[url + '/artifacts?per_page=100'] = {
      artifacts,
      get total_count() {
        return artifacts.length;
      },
    };
    function job(name, run_attempt, ...steps) {
      jobs.push({
        run_id: id,
        head_sha,
        run_attempt,
        name,
        started_at: time,
        ...ok,
        steps: steps.map(name => ({ name, started_at: time, completed_at: time, ...ok })),
      });
    }
    function upload(name, filename, data) {
      const item = {
        name,
        id: next++,
        expired: false,
        expires_at: '2099-01-01T00:00:00Z',
        created_at: time,
        workflow_run: {
          id,
          head_sha,
          head_branch: 'develop',
          repository_id: repository.id,
          head_repository_id: repository.id,
        },
      };
      artifacts.push(item);
      writeFileSync(join(dir, filename), Buffer.isBuffer(data) ? data : JSON.stringify(data));
      const zip = execFileSync('zip', ['-q', '-', filename], { cwd: dir });
      api['actions/artifacts/' + item.id + '/zip'] = zip;
      item.digest = 'sha256:' + createHash('sha256').update(zip).digest('hex');
      return item;
    }
    return { entry, job, jobs, artifacts, upload };
  }
  const parent = run(100, 'frontend-release.yml', base);
  parent.job('reserve', 1, 'Run actions/upload-artifact@v4');
  parent.job('writeback', 2);
  const ids = Object.fromEntries(stages.map((stage, i) => [stage, String(101 + i)]));
  const grant = { batch, base, prepared, sha, attempt: 1, ids };
  const grantName = ['grant', base, prepared, sha, 1, ...Object.values(ids)].join('-');
  parent.upload(grantName, 'grant.json', grant);
  const children = names.map((name, i) => {
    const version = i === 3 ? '3.2.1-beta.6' : '3.2.0-beta.11';
    const runId = ids[stages[i]];
    const child = run(Number(runId), 'publish-' + stages[i] + '.yml', sha);
    child.job('build', 1, i === 3 ? 'Upload build artifacts' : 'Upload build artifact');
    child.job('publish', 1, 'Publish once and persist receipt before registry polling', 'Upload write record');
    child.job('evidence', 2, 'Upload release evidence');
    packages.push({ name, version });
    tags[name] = { beta: '3.0.0-beta.1', [stage]: version };
    writeFileSync(join(dir, 'package/package.json'), JSON.stringify({ name, version, publishConfig: { registry } }));
    const bytes = execFileSync('tar', ['-czf', '-', 'package/package.json'], { cwd: dir });
    const build = child.upload(
      buildNames.get(name),
      name.replace('@', '').replace('/', '-') + '-' + version + '.tgz',
      bytes,
    );
    const record = {
      schema: 1,
      package: name,
      version,
      sourceSha: sha,
      tag: stage,
      workflow: child.entry.path,
      runId,
      writeAttempt: '1',
      artifactId: String(build.id),
      integrity: computeIntegrity(bytes),
    };
    digests[name] = record.integrity;
    child.upload(writeRecordArtifactName(name), 'release-write-record.json', record);
    child.upload(evidenceArtifactName(name, 2), 'release-evidence.json', { ...record, evidenceAttempt: '2' });
    return child;
  });
  const io = {
    api(path) {
      assert(Object.hasOwn(api, path), path);
      return api[path];
    },
    source(g, id, head) {
      assert.deepEqual([g, id, head], [{ base, prepared, sha, attempt: 1, ids }, batch, tip]);
      return structuredClone(packages);
    },
    digest: ({ name }) => digests[name],
    tags: name => structuredClone(tags[name]),
  };
  return { io, parent, children, api, tags, packages, digests };
}

test('different B, P and S, write attempt 1 and evidence 2, independent docs, no archives in writer', async t => {
  const { io, tags, children, digests } = fixture(t);
  const plan = await inspect(input, io);
  assert.equal(plan.packages[3].version, '3.2.1-beta.6');
  const approved = fingerprint(plan);
  const { api } = io;
  io.api = path => {
    assert(!path.endsWith('/zip'));
    return api(path);
  };
  const recheck = () => inspect({ ...input, approved }, io);
  assert.deepEqual(await recheck(), plan);
  const old = tags[sdk[0]].beta;
  tags[sdk[0]].beta = '3.1.0-beta.2';
  await assert.rejects(recheck(), /changed/);
  tags[sdk[0]].beta = old;
  const digest = digests[sdk[1]];
  digests[sdk[1]] = 'other';
  await assert.rejects(recheck(), /changed/);
  digests[sdk[1]] = digest;
  children[3].artifacts[2].digest = 'sha256:' + '0'.repeat(64);
  await assert.rejects(recheck(), /changed/);
});

test('reject other sources, old workflows, ambiguous or forged records and stage drift', async t => {
  const { io, parent, children, api, tags, packages } = fixture(t);
  const [child] = children;
  const grant = parent.artifacts[0];
  const [build, record, evidence] = child.artifacts;
  const reject = async (obj, key, bad) => {
    const original = obj[key];
    obj[key] = bad;
    await assert.rejects(inspect(input, io), 'accepted ' + key + '=' + bad);
    obj[key] = original;
  };
  for (const run of [parent.entry, child.entry]) {
    for (const [key, bad] of Object.entries({
      id: 99,
      workflow_id: 0,
      path: 'other',
      head_sha: tip,
      head_branch: 'main',
      event: 'push',
      run_attempt: 0,
      repository: { ...repository, full_name: 'fork/repo' },
      head_repository: { ...repository, id: 1 },
      status: 'queued',
      conclusion: 'failure',
    }))
      await reject(run, key, bad);
  }
  await reject(child.entry.actor, 'login', 'someone');
  await reject(child.entry, 'updated_at', '2026-01-02T00:00:00Z');
  await reject(grant, 'name', 'grant-chat-helper-' + sha + '-101');
  await reject(grant, 'name', grant.name.replace(prepared, tip));
  await reject(grant, 'name', grant.name.replace('-101-', '-102-'));
  await reject(parent.artifacts, 1, grant);
  parent.artifacts.pop();
  await reject(build.workflow_run, 'id', 999);
  await reject(build, 'digest', undefined);
  await reject(record, 'id', build.id);
  await reject(record, 'expired', true);
  await reject(record, 'created_at', '2026-01-02T00:00:00Z');
  await reject(record, 'expires_at', '2020-01-01T00:00:00Z');
  await reject(evidence, 'name', evidence.name.replace('-2', '-1'));
  await reject(child.jobs[1], 'run_attempt', 2);
  await reject(child.jobs[1].steps[0], 'conclusion', 'skipped');
  await reject(api, 'actions/artifacts/' + record.id + '/zip', Buffer.from('forged archive'));
  await reject(child.artifacts, 3, build);
  child.artifacts.pop();
  await reject(packages[3], 'version', '3.2.1-rc.6');
  await reject(packages[0], 'version', '3.2.0-beta.10');
  await reject(tags[sdk[1]], stage, undefined);
  await reject(tags[sdk[1]], stage, '3.2.0-beta.10');
  await reject(tags[sdk[1]], 'beta', 'not-a-version');
  for (const batch of ['pv-stage', '12-stage', '01', '0', '1\n', '1/attempts/2']) {
    await assert.rejects(inspect({ ...input, batch }, io));
  }
});

test('registry pins actual package, version, URL and bytes', async () => {
  const pkg = { name: sdk[0], version: '1.0.0' };
  const bytes = Buffer.from('bytes');
  const dist = { tarball: registry + pkg.name + '/-/chat-helper-1.0.0.tgz', integrity: computeIntegrity(bytes) };
  const check = overrides =>
    registryDigest(pkg, async path =>
      path.endsWith('.tgz') ? new Response(bytes) : Response.json({ ...pkg, dist, ...overrides }),
    );
  assert.equal(await check({}), dist.integrity);
  for (const change of [
    { name: 'fake' },
    { version: '2.0.0' },
    { dist: { ...dist, integrity: 'other' } },
    { dist: { ...dist, tarball: 'https://example.org/other' } },
  ])
    await assert.rejects(check(change));
});

test('partial cleanup after cancellation and completed batches cannot be replayed', async t => {
  const { io, tags, packages } = fixture(t);
  for (const { name, version } of packages) tags[name].beta = version;
  for (const name of names) {
    delete tags[name][stage];
    await assert.rejects(inspect(input, io), /Wrong or missing/);
  }
});

test('only strict stable, beta.N or rc.N in the matching channel', () => {
  for (const target of ['beta', 'rc', 'latest']) {
    const version = '1.2.3' + (target === 'latest' ? '' : '-' + target + '.2');
    channel(version, target);
    for (const other of ['beta', 'rc', 'latest', 'dev', 'pv-stage', 'preview']) {
      if (other !== target) assert.throws(() => channel(version, other));
    }
    for (const invalid of ['v1.2.3', '1.2.3-beta.01', '1.2.3-alpha.1', '1.2.3-preview.2', '1.2.3+meta']) {
      assert.throws(() => channel(invalid, target));
    }
  }
});
