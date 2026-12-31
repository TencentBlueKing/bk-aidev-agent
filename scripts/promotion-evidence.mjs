// The only user-selected coordinates are a form run ID and a channel.
// Never check out the release source or install/execute a candidate.
import assert from 'node:assert/strict';
import { execFileSync } from 'node:child_process';
import { createHash } from 'node:crypto';
import { checkRun, compatible, grants } from './frontend-actions.mjs';
import { sdk, stages, versionKey } from './frontend-batch.mjs';
import { PATHS } from './frontend-release-version.mjs';
import { NPMJS_REGISTRY as registry, STRICT_SEMVER_RE } from './npm-release-utils.mjs';
import {
  buildNames,
  computeIntegrity,
  evidenceArtifactName,
  unpackArtifact,
  verifyArtifactSet,
  writeRecordArtifactName,
} from './release-evidence.mjs';

const repo = 'TencentBlueKing/bk-aidev-agent';
const form = '.github/workflows/frontend-release.yml';
const git = (...args) => execFileSync('git', args, { encoding: 'utf8' }).trim();
export const fingerprint = value => createHash('sha256').update(JSON.stringify(value)).digest('hex');

export function github(path) {
  const bytes = execFileSync('gh', ['api', '--hostname', 'github.com', 'repos/' + repo + '/' + path], {
    timeout: 90000,
    maxBuffer: 128 * 1024 * 1024,
    stdio: ['ignore', 'pipe', 'pipe'],
  });
  return path.endsWith('/zip') ? bytes : JSON.parse(bytes);
}

export function channel(version, target) {
  assert(['latest', 'beta', 'rc'].includes(target), 'Unsupported channel');
  const kind = versionKey(version)[3];
  assert.equal(['alpha', 'beta', 'rc', 'latest'][kind], target, version + ' incompatible with ' + target);
}

export function releaseSource({ base, prepared, sha }, batch, tip) {
  // First common-S grant protocol. Full history is available on the trusted checkout.
  git('merge-base', '--is-ancestor', 'd7b0ff420066e37c1d2ed356fc87650d9fb2e79b', base);
  git('merge-base', '--is-ancestor', sha, tip);
  const parent = git('show', '-s', '--format=%P', prepared);
  assert.match(parent, /^[a-f0-9]{40}$/);
  compatible(base, parent);
  compatible(prepared, sha);
  const paths = git('diff', '--no-renames', '--name-only', parent, prepared).split('\n');
  assert(
    paths.every(path => Object.values(PATHS).includes(path)),
    'Unexpected preparation change',
  );
  const packages = [PATHS.chatHelper, PATHS.chatX, PATHS.aiBlueking, PATHS.web].map((path, i) => {
    assert(paths.includes(path));
    const { name, version, publishConfig } = JSON.parse(git('show', sha + ':' + path));
    assert.equal(name, sdk[i] ?? 'ai-blueking-docs');
    assert.equal(publishConfig.registry, registry + '/');
    versionKey(version);
    return { name, version };
  });
  const version = packages[0].version;
  assert(packages.slice(0, 3).every(pkg => pkg.version === version));
  const title = kind => 'chore(release): frontend ' + kind + ' ' + version + ' batch ' + batch;
  assert.equal(git('show', '-s', '--format=%s', prepared), title('prepare'));
  const lock = git(
    'log',
    '--first-parent',
    '--format=%H',
    '--fixed-strings',
    '--grep=' + title('lock'),
    sha + '..' + tip,
  );
  assert.match(lock, /^[a-f0-9]{40}$/, 'Missing or ambiguous batch writeback');
  assert.equal(git('show', '-s', '--format=%s', lock), title('lock'));
  assert.equal(git('diff', '--name-only', lock + '^', lock), PATHS.lockfile);
  return packages;
}

function only(items, name) {
  const matches = items.filter(item => item.name === name);
  assert.equal(matches.length, 1, 'Missing or ambiguous ' + name);
  return matches[0];
}

function success(item) {
  assert(item.status === 'completed' && item.conclusion === 'success', 'Unsuccessful ' + item.name);
  return item;
}

function job(run, jobs, name, attempt = run.run_attempt) {
  assert(Number.isSafeInteger(attempt) && attempt >= 1 && attempt <= run.run_attempt, 'Invalid attempt for ' + name);
  const match = success(
    only(
      jobs.filter(j => j.run_attempt === attempt),
      name,
    ),
  );
  assert.equal(match.run_id, run.id);
  assert.equal(match.head_sha, run.head_sha);
  return match;
}

function upload(artifact, job, step) {
  const { started_at, completed_at } = success(only(job.steps, step));
  const created = Date.parse(artifact.created_at);
  assert(Date.parse(started_at) <= created && created <= Date.parse(completed_at), 'Outside upload step: ' + step);
}

function runRecords(api, id, path, sha) {
  const url = 'actions/runs/' + id;
  const run = success(api(url));
  checkRun(run, id, path, sha ?? run.head_sha);
  assert.match(run.head_sha, /^[0-9a-f]{40}$/);
  assert(Number.isSafeInteger(run.run_attempt) && run.run_attempt > 0);
  assert.equal(run.repository.id, 964301588);
  assert.equal(run.head_repository.id, run.repository.id);
  const workflow = api('actions/workflows/' + path.split('/').pop());
  assert.equal(workflow.path, path);
  assert.equal(workflow.state, 'active');
  assert(Number.isSafeInteger(workflow.id) && workflow.id === run.workflow_id);
  const list = key => {
    const result = api(url + '/' + key + '?per_page=100' + (key === 'jobs' ? '&filter=all' : ''));
    assert.equal(result.total_count, result[key].length, 'Incomplete ' + key);
    return result[key];
  };
  return { run, jobs: list('jobs'), artifacts: list('artifacts') };
}

async function get(path) {
  const response = await fetch(registry + path, {
    redirect: 'error',
    signal: AbortSignal.timeout(60000),
    headers: { 'Cache-Control': 'no-cache' },
  });
  assert.equal(response.status, 200, 'Registry HTTP ' + response.status + ' ' + path);
  return response;
}

export async function readTags(name) {
  const tags = await (await get('/-/package/' + encodeURIComponent(name) + '/dist-tags')).json();
  assert(tags && typeof tags === 'object' && !Array.isArray(tags) && Object.keys(tags).length);
  assert(
    Object.values(tags).every(v => typeof v === 'string' && STRICT_SEMVER_RE.test(v)),
    'Invalid dist-tags',
  );
  return Object.fromEntries(Object.entries(tags).sort(([a], [b]) => (a < b ? -1 : a > b ? 1 : 0)));
}

export async function registryDigest({ name, version }, request = get) {
  const meta = await (await request('/' + encodeURIComponent(name) + '/' + version)).json();
  assert.equal(meta.name, name);
  assert.equal(meta.version, version);
  const path = '/' + name + '/-/' + name.split('/').pop() + '-' + version + '.tgz';
  assert.equal(meta.dist.tarball, registry + path);
  const digest = computeIntegrity(Buffer.from(await (await request(path)).arrayBuffer()));
  assert.equal(meta.dist.integrity, digest);
  return digest;
}

function manifest(tgz, pkg) {
  const data = execFileSync('tar', ['-xzOf', '-', 'package/package.json'], {
    input: tgz,
    maxBuffer: 65536,
    env: { PATH: process.env.PATH },
  });
  const { name, version, publishConfig } = JSON.parse(data);
  assert.equal(name, pkg.name);
  assert.equal(version, pkg.version);
  assert.equal(publishConfig.registry, registry + '/');
}

// Only the read-only job opens archives. After approval, re-derive the entire
// fingerprint including GitHub's immutable artifact IDs and SHA-256s and the
// SHA-512s of fresh registry bytes. Missing plan output can never authorize a write.
export async function inspect(
  { batch, target, tip, approved },
  { api = github, source = releaseSource, digest = registryDigest, tags = readTags } = {},
) {
  assert.match(batch, /^[1-9]\d{0,15}$/);
  assert(Number.isSafeInteger(Number(batch)));
  assert(['beta', 'rc', 'latest'].includes(target));
  const stage = 'rel-' + batch + '-stage';
  const parent = runRecords(api, batch, form);
  const grant = grants(parent.artifacts);
  assert(grant && grant.base === parent.run.head_sha && grant.attempt <= parent.run.run_attempt, 'Invalid batch grant');
  const archives = [];
  function bind({ run }, artifact) {
    const ref = artifact.workflow_run;
    assert.equal(ref.id, run.id);
    assert.equal(ref.head_sha, run.head_sha);
    assert.equal(ref.head_branch, 'develop');
    assert.equal(ref.repository_id, run.repository.id);
    assert.equal(ref.head_repository_id, run.repository.id);
    assert(artifact.expired === false && Date.parse(artifact.expires_at) > Date.now(), 'Expired ' + artifact.name);
    assert.match(artifact.digest, /^sha256:[a-f0-9]{64}$/);
    assert(Number.isSafeInteger(artifact.id) && artifact.id > 0 && !archives.some(a => a.id === artifact.id));
    archives.push({ id: artifact.id, digest: artifact.digest, name: artifact.name, expires: artifact.expires_at });
  }
  const read = (item, file) => unpackArtifact(item, file, api('actions/artifacts/' + item.id + '/zip'));
  const authorization = parent.artifacts.find(a => a.name.startsWith('grant-'));
  bind(parent, authorization);
  const reserve = job(parent.run, parent.jobs, 'reserve', grant.attempt);
  upload(authorization, reserve, 'Run actions/upload-artifact@v4');
  if (!approved) assert.deepEqual(JSON.parse(read(authorization, 'grant.json')), { batch, ...grant });
  const writeback = job(parent.run, parent.jobs, 'writeback');
  const packages = source(grant, batch, tip);
  assert.equal(packages.length, 4);
  const runs = [parent.run];
  for (const [i, pkg] of packages.entries()) {
    const { name, version } = pkg;
    channel(version, target);
    const workflowPath = '.github/workflows/publish-' + stages[i] + '.yml';
    const runId = grant.ids[stages[i]];
    const child = runRecords(api, runId, workflowPath, grant.sha);
    const { run, jobs, artifacts } = child;
    runs.push(run);
    assert(Date.parse(reserve.started_at) <= Date.parse(run.created_at));
    assert(Date.parse(run.created_at) <= Date.parse(authorization.created_at));
    assert(Date.parse(run.updated_at) <= Date.parse(writeback.started_at), 'Child changed after batch acceptance');
    const build = only(artifacts, buildNames.get(name));
    const record = only(artifacts, writeRecordArtifactName(name));
    const proof = only(artifacts, evidenceArtifactName(name, run.run_attempt));
    for (const item of [build, record, proof]) bind(child, item);
    // Re-run failed jobs can report successful steps again on later attempts.
    // The original success anchors each immutable upload.
    const first = key =>
      job(
        run,
        jobs,
        key,
        Math.min(...jobs.filter(j => j.name === key && j.conclusion === 'success').map(j => j.run_attempt)),
      );
    const built = first('build');
    const publish = first('publish');
    assert(built.run_attempt <= publish.run_attempt);
    upload(build, built, i === 3 ? 'Upload build artifacts' : 'Upload build artifact');
    upload(record, publish, 'Upload write record');
    success(only(publish.steps, 'Publish once and persist receipt before registry polling'));
    upload(proof, job(run, jobs, 'evidence'), 'Upload release evidence');
    pkg.integrity = await digest(pkg);
    pkg.buildAttempt = built.run_attempt;
    pkg.writeAttempt = publish.run_attempt;
    pkg.attempt = run.run_attempt;
    if (!approved) {
      const evidence = await verifyArtifactSet({
        run,
        allArtifacts: artifacts,
        packageName: name,
        version,
        tag: stage,
        expectedSourceSha: grant.sha,
        workflowPath,
        runId,
        read(item, filename) {
          const bytes = read(item, filename);
          if (item === build) manifest(bytes, pkg);
          return bytes;
        },
      });
      assert.equal(evidence.runId, runId);
      assert.equal(evidence.writeAttempt, String(publish.run_attempt));
      assert.equal(evidence.evidenceAttempt, String(run.run_attempt));
      assert.equal(evidence.integrity, pkg.integrity);
    }
  }
  // Late snapshot and recheck after potentially slow downloads.
  for (const run of runs) {
    const fresh = success(api('actions/runs/' + run.id));
    checkRun(fresh, run.id, run.path, run.head_sha);
    assert.equal(fresh.run_attempt, run.run_attempt);
    assert.equal(fresh.workflow_id, run.workflow_id);
  }
  for (const pkg of packages) {
    pkg.before = await tags(pkg.name);
    assert.equal(pkg.before[stage], pkg.version, 'Wrong or missing ' + pkg.name + ' ' + stage);
    const old = pkg.before[target];
    if (old !== undefined) assert(typeof old === 'string' && STRICT_SEMVER_RE.test(old), 'Unsafe rollback version');
  }
  for (const item of archives) assert(Date.parse(item.expires) > Date.now(), 'Expired ' + item.name);
  const plan = { batch, target, tip, stage, attempt: parent.run.run_attempt, grant, archives, packages };
  if (approved) assert.equal(fingerprint(plan), approved, 'Approved promotion changed');
  return plan;
}
