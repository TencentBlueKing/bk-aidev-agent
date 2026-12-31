import assert from 'node:assert/strict';
import { execFileSync, spawnSync } from 'node:child_process';
import { appendFileSync, readFileSync, writeFileSync } from 'node:fs';
import { setTimeout as sleep } from 'node:timers/promises';
import { fileURLToPath } from 'node:url';
import { PATHS, readJson } from './frontend-release-version.mjs';
import { stages, sdk, plan, prepare, refresh, preflightGraph } from './frontend-batch.mjs';
import { verifyDependencyEvidence } from './release-evidence.mjs';

const repo = 'TencentBlueKing/bk-aidev-agent';
const form = '.github/workflows/frontend-release.yml';
const workflow = (stage) => '.github/workflows/publish-' + stage + '.yml';
const env = process.env;
const git = (...args) => execFileSync('git', args, { encoding: 'utf8' }).trim();
const output = (name, value) => appendFileSync(env.GITHUB_OUTPUT, name + '=' + value + '\n');
function note(message) {
  console.log(message);
  if (env.GITHUB_STEP_SUMMARY) appendFileSync(env.GITHUB_STEP_SUMMARY, message + '\n\n');
}
const id = (value) => {
  assert.match(String(value), /^[1-9]\d{0,18}$/);
  return String(value);
};

async function api(path, method = 'GET', data) {
  const url = 'https://api.github.com/' + (path === 'graphql' ? path : 'repos/' + repo + '/' + path);
  const response = await fetch(url, {
    method,
    headers: {
      Authorization: 'Bearer ' + env.GH_TOKEN,
      'X-GitHub-Api-Version': '2026-03-10',
      Accept: 'application/vnd.github+json',
      'Content-Type': 'application/json',
    },
    body: JSON.stringify(data),
    signal: AbortSignal.timeout(30000),
    redirect: 'error',
  });
  const raw = await response.text();
  const result = raw ? JSON.parse(raw) : {};
  if (!response.ok || result.errors)
    throw Object.assign(
      new Error(method + ' ' + path + ' ' + response.status + ' ' + (result.message || JSON.stringify(result.errors))),
      { status: response.status },
    );
  return result;
}

export function context(e, path) {
  assert.equal(e.GITHUB_REPOSITORY, repo);
  assert.equal(e.GITHUB_EVENT_NAME, 'workflow_dispatch');
  assert.equal(e.GITHUB_REF, 'refs/heads/develop');
  assert.equal(e.GITHUB_WORKFLOW_REF, repo + '/' + path + '@' + e.GITHUB_REF);
  assert.equal(e.GITHUB_WORKFLOW_SHA, e.GITHUB_SHA);
  assert.match(e.GITHUB_SHA, /^[0-9a-f]{40}$/);
}

async function requireWriter(actor) {
  assert(actor);
  const { permission } = await api('collaborators/' + encodeURIComponent(actor) + '/permission');
  assert(['admin', 'write', 'maintain'].includes(permission), 'Release requires repository write access');
}

const runPath = (run) => 'actions/runs/' + id(run);
const head = async () => (await api('git/ref/heads/develop')).object.sha;
async function requireHead(sha) {
  assert.equal(await head(), sha, 'develop moved. Stop this batch');
}

export function checkRun(run, expectedId, path, sha) {
  assert.equal(id(run.id), id(expectedId));
  assert.equal(run.repository.full_name, repo);
  assert.equal(run.head_repository.full_name, repo);
  assert.equal(run.event, 'workflow_dispatch');
  assert.equal(run.path, path);
  assert.equal(run.head_branch, 'develop');
  assert.equal(run.head_sha, sha);
  if (path !== form) assert.equal(run.actor.login, 'github-actions[bot]');
}

// One immutable artifact authorizes all four exact run IDs, in stages order.
// No child can start a build while another dispatch is still unverified.
const oid = (value) => {
  assert.match(value, /^[0-9a-f]{40}$/);
  return value;
};

export function grants(artifacts, expectedSha) {
  const matches = artifacts.filter((a) => a.name.startsWith('grant-'));
  if (!matches.length) return null;
  assert(matches.length === 1 && !matches[0].expired, 'Ambiguous or expired grant');
  const [, base, prepared, sha, attempt, ...runs] = matches[0].name.split('-');
  [base, prepared, sha].forEach(oid);
  if (expectedSha) assert.equal(sha, expectedSha, 'Wrong grant SHA');
  assert.equal(runs.length, stages.length, 'Incomplete grant');
  assert.equal(new Set(runs).size, stages.length, 'Duplicate child ID');
  return {
    base,
    prepared,
    sha,
    attempt: Number(id(attempt)),
    ids: Object.fromEntries(stages.map((stage, i) => [stage, id(runs[i])])),
  };
}
async function receipts(batch, sha) {
  const list = await api(runPath(batch) + '/artifacts?per_page=100');
  assert.equal(list.total_count, list.artifacts.length);
  return grants(list.artifacts, sha);
}

// Compare exact Git objects, not a potentially truncated REST files list. Never
// switch the working tree or run code from a moving branch in a privileged job.
const controls = [
  form,
  '.github/workflows/publish-*.yml',
  '.github/actions',
  'scripts',
  'Makefile',
  'pyproject.toml',
  'uv.lock',
  'requirements.txt',
  '.npmrc',
  '.gitattributes',
  'package.json',
  'pnpm-workspace.yaml',
  'pnpm-lock.yaml',
];
const inputs = [...controls, 'src/frontend', 'src/plugins/aidev_ai_blueking', 'template'];
const writeInputs = [
  ...controls,
  ...Object.values(PATHS),
  'src/plugins/aidev_ai_blueking/uv.lock',
  ...['package.json', 'pnpm-lock.yaml', 'pnpm-workspace.yaml', '.npmrc'].map(
    (file) => ':(glob)src/frontend/**/' + file,
  ),
];

function fetchCommit(sha) {
  oid(sha);
  if (spawnSync('git', ['cat-file', '-e', sha + '^{commit}']).status !== 0)
    git('fetch', '--no-tags', '--no-recurse-submodules', '--depth=256', '--filter=blob:none', 'origin', sha);
}

// A later SDK may ship extra files (e.g. #1162). Only S is packed. This
// metadata has no effect on pnpm's resolution and must survive lock writeback.
function sameManifest(base, tip, file) {
  const read = (rev) => {
    assert.match(git('ls-tree', rev, '--', file), /^100644 blob /);
    const manifest = JSON.parse(git('show', rev + ':' + file));
    assert(manifest.name && manifest.version);
    delete manifest.files;
    return manifest;
  };
  assert.deepEqual(read(tip), read(base), 'Release inputs changed: ' + file);
}

export function compatible(base, tip, afterPin = false) {
  if (oid(base) === oid(tip)) return;
  fetchCommit(tip);
  git('merge-base', '--is-ancestor', base, tip);
  const delta = git('diff', '--no-renames', '--name-only', base, tip, '--', ...(afterPin ? writeInputs : inputs));
  if (!delta) return;
  for (const file of delta.split('\n')) {
    assert(
      afterPin && [PATHS.chatHelper, PATHS.chatX, PATHS.aiBlueking].includes(file),
      'Release inputs changed since ' + base + ': ' + file,
    );
    sameManifest(base, tip, file);
  }
}

async function descendant(base, tip) {
  if (oid(base) === oid(tip)) return;
  const result = await api('compare/' + base + '...' + tip + '?per_page=1');
  assert(result.status === 'ahead' && result.merge_base_commit.sha === base, 'Unexpected release ancestry');
}

async function predecessors(stage, sha, ids, request = api) {
  assert(stages.includes(stage));
  for (const key of stages.slice(0, stages.indexOf(stage))) {
    const run = await request(runPath(ids[key]));
    checkRun(run, ids[key], workflow(key), sha);
    assert(run.status === 'completed' && run.conclusion === 'success', 'Incomplete predecessor ' + key);
  }
}

// Waiting happens only in the initial read-only job, outside npm-release-write.
// Check the previous run's identity as well as the complete chain on success.
export async function waitForTurn(stage, sha, ids, batch, request = api, pause = sleep) {
  const previous = stages[stages.indexOf(stage) - 1];
  if (previous) {
    for (let i = 0; i < 600; i++) {
      const run = await request(runPath(ids[previous]));
      checkRun(run, ids[previous], workflow(previous), sha);
      if (run.status === 'completed') break;
      if (i % 4 === 0) assert.equal((await request(runPath(batch))).status, 'in_progress', 'Parent stopped');
      await pause(30000);
    }
  }
  await predecessors(stage, sha, ids, request);
}

async function authorize(stage) {
  const batch = id(env.BATCH_ID);
  const sha = env.GITHUB_SHA;
  const child = await api(runPath(env.GITHUB_RUN_ID));
  checkRun(child, env.GITHUB_RUN_ID, workflow(stage), sha);
  for (let i = 0; i < 36; i++) {
    const grant = await receipts(batch, sha);
    if (!grant) {
      await sleep(5000);
      continue;
    }
    const { ids, base, prepared } = grant;
    assert.equal(ids[stage], env.GITHUB_RUN_ID);
    if (stage === 'ai-blueking') {
      assert.equal(ids['chat-helper'], id(env.HELPER_RUN_ID));
      assert.equal(ids['chat-x'], id(env.CHAT_X_RUN_ID));
    }
    const commit = await api('git/commits/' + prepared);
    assert.equal(commit.parents.length, 1);
    assert.equal(
      commit.message.split('\n')[0],
      'chore(release): frontend prepare ' + readJson(PATHS.chatHelper).version + ' batch ' + batch,
    );
    await descendant(base, commit.parents[0].sha);
    await descendant(prepared, sha);
    if (['plan', 'build'].includes(env.GITHUB_JOB)) {
      await waitForTurn(stage, sha, ids, batch);
      assert.deepEqual(await receipts(batch, sha), grant, 'Grant changed while waiting');
    } else {
      // A write job already holds npm-release-write. Never wait on another writer here.
      await predecessors(stage, sha, ids);
    }
    let parent;
    for (let j = 0; j < 24; j++) {
      parent = await api(runPath(batch));
      checkRun(parent, batch, form, base);
      if (parent.status === 'in_progress') break;
      assert.equal(parent.status, 'queued', 'Parent stopped');
      await sleep(5000);
    }
    assert.equal(parent.status, 'in_progress');
    await requireWriter(parent.actor.login);
    compatible(sha, await head(), true);
    return ids;
  }
  throw new Error('No parent authorization for this run');
}

// GitHub dispatch accepts a branch/tag, not a raw SHA. Reserve all runs before
// granting any. If develop advances mid-dispatch, no mixed set gets a grant.
export async function reserve(prepared, batch) {
  const saved = await receipts(batch);
  if (saved) {
    assert.equal(saved.base, env.GITHUB_SHA);
    assert.equal(saved.prepared, prepared);
    compatible(prepared, saved.sha);
    output('sha', saved.sha);
    return;
  }
  for (let attempt = 0; attempt < 3; attempt++) {
    const sha = await head();
    compatible(prepared, sha);
    const ids = await dispatchGroup(batch);
    let moved = false;
    for (const stage of stages) {
      const run = await api(runPath(ids[stage]));
      if (run.head_sha !== sha) {
        await descendant(sha, run.head_sha);
        moved = true;
        continue;
      }
      checkRun(run, ids[stage], workflow(stage), sha);
      assert.equal(run.run_attempt, 1);
      assert.notEqual(run.status, 'completed', 'Reservation already finished');
    }
    if (moved) {
      const latest = await head();
      assert.notEqual(latest, sha, 'Child SHA does not match develop');
      compatible(sha, latest);
      note('develop advanced during dispatch. No grant for these runs.');
      continue;
    }
    const name = ['grant', env.GITHUB_SHA, prepared, sha, id(env.GITHUB_RUN_ATTEMPT), ...Object.values(ids)].join('-');
    const grant = grants([{ name }], sha);
    note('Prepared ' + prepared + ', pinned release source ' + sha);
    writeFileSync(env.RUNNER_TEMP + '/grant.json', JSON.stringify({ batch, ...grant }));
    output('sha', sha);
    output('grant', name);
    return;
  }
  throw new Error('No common develop SHA after three dispatches. No grant issued.');
}

async function dispatchGroup(batch) {
  const ids = {};
  for (const stage of stages) {
    const args = { batch_id: id(batch) };
    if (stage === 'ai-blueking')
      Object.assign(args, { helper_run_id: ids['chat-helper'], chat_x_run_id: ids['chat-x'] });
    const response = await api('actions/workflows/publish-' + stage + '.yml/dispatches', 'POST', {
      ref: 'develop',
      inputs: args,
    });
    ids[stage] = id(response.workflow_run_id);
    note(stage + ' https://github.com/' + repo + '/actions/runs/' + ids[stage]);
  }
  return ids;
}

export async function resume(stage, sha, grant, attempt, request = api) {
  const { ids } = grant;
  await predecessors(stage, sha, ids, request);
  const path = runPath(ids[stage]);
  const run = await request(path);
  checkRun(run, ids[stage], workflow(stage), sha);
  let target = run.run_attempt;
  if (
    run.status === 'completed' &&
    run.conclusion !== 'success' &&
    Number(attempt) >= grant.attempt + run.run_attempt
  ) {
    assert(['failure', 'timed_out', 'cancelled'].includes(run.conclusion));
    await request(path + '/rerun-failed-jobs', 'POST', {});
    target++;
  }
  return { run: ids[stage], attempt: target };
}

async function wait(stage, sha) {
  const child = id(env.CHILD);
  for (let i = 0; i < 650; i++) {
    const run = await api(runPath(child));
    checkRun(run, child, workflow(stage), sha);
    if (run.run_attempt >= Number(env.ATTEMPT) && run.status === 'completed') {
      assert.equal(run.conclusion, 'success', 'Child ' + child + ' failed. Re-run failed jobs of the original form');
      return;
    }
    await sleep(15000);
  }
  throw new Error('Child still pending. Resume from the original form');
}

async function lock(batch, sha, ids) {
  const version = readJson(PATHS.chatHelper).version;
  const evidence = {};
  for (const name of sdk) {
    const stage = name.split('/')[1];
    const proof = await verifyDependencyEvidence({
      repo,
      token: env.GH_TOKEN,
      packageName: name,
      version,
      tag: 'rel-' + batch + '-stage',
      expectedSourceSha: sha,
      workflowPath: workflow(stage),
      runId: id(ids[stage]),
    });
    evidence[name] = proof.integrity;
  }
  await refresh('.', evidence);
}

export function checkCommit(commit, base, tree, title) {
  assert.deepEqual(
    commit.parents.map((p) => p.sha),
    [base],
    'Unexpected commit parent',
  );
  assert.equal(commit.tree.sha, tree, 'Unexpected release tree');
  assert.equal(commit.message.split('\n')[0], title, 'Unexpected batch');
  return commit.sha;
}

async function commitOnBranch(branchName, base, title, additions) {
  const query = 'mutation($input:CreateCommitOnBranchInput!){createCommitOnBranch(input:$input){commit{oid}}}';
  const input = {
    branch: { repositoryNameWithOwner: repo, branchName },
    expectedHeadOid: base,
    message: { headline: title },
    fileChanges: { additions },
  };
  return (await api('graphql', 'POST', { query, variables: { input } })).data.createCommitOnBranch.commit.oid;
}

// PUT /merge only compares the PR head. A strict server-side status check
// also requires develop to be an ancestor of that pinned, one-commit PR.
// With rewinds/deletions forbidden, no later develop tip can satisfy it.
async function requireStrictProtection(base) {
  const query = `query {
    repository(owner: "TencentBlueKing", name: "bk-aidev-agent") {
      ref(qualifiedName: "refs/heads/develop") {
        target { oid }
        branchProtectionRule {
          allowsForcePushes allowsDeletions isAdminEnforced
          requiresStatusChecks requiresStrictStatusChecks requiredStatusCheckContexts
          bypassPullRequestAllowances(first: 1) { totalCount }
        }
      }
    }
  }`;
  const help =
    'Cannot prove strict develop protection. Require up-to-date checks, no bypass, deletion or force pushes. See docs/frontend-release.md.';
  let ref;
  try {
    ref = (await api('graphql', 'POST', { query })).data.repository.ref;
  } catch (error) {
    throw new Error(help, { cause: error });
  }
  assert.equal(ref?.target?.oid, base, 'develop moved before PR merge');
  const rule = ref.branchProtectionRule;
  assert(
    rule?.allowsForcePushes === false &&
      rule.allowsDeletions === false &&
      rule.isAdminEnforced === true &&
      rule.bypassPullRequestAllowances?.totalCount === 0 &&
      rule.requiresStatusChecks === true &&
      rule.requiresStrictStatusChecks === true &&
      rule.requiredStatusCheckContexts?.some((name) => name?.trim()),
    help,
  );
}

export async function viaPullRequest(base, title, additions, tree, kind) {
  await requireStrictProtection(base);
  const branch = 'frontend-release/' + env.GITHUB_RUN_ID + '-' + kind;
  const query = 'pulls?state=all&base=develop&head=TencentBlueKing:' + branch;
  let [pr] = await api(query);
  if (!pr) {
    try {
      await api('git/refs', 'POST', { ref: 'refs/heads/' + branch, sha: base });
    } catch (error) {
      if (error.status !== 422) throw error;
    }
    const tip = (await api('git/ref/heads/' + branch)).object.sha;
    if (tip === base) await commitOnBranch(branch, base, title, additions);
    else checkCommit(await api('git/commits/' + tip), base, tree, title);
    pr = await api('pulls', 'POST', {
      head: branch,
      base: 'develop',
      title,
      body: 'Automated frontend release from ' + base + '. Required checks and reviews apply.',
    });
  }
  note('Release PR ' + pr.html_url);
  checkCommit(await api('git/commits/' + pr.head.sha), base, tree, title);
  for (let i = 0; i < 300; i++) {
    const current = await api('pulls/' + pr.number);
    assert(current.head.sha === pr.head.sha && current.head.ref === branch && current.head.repo.full_name === repo);
    assert(current.base.ref === 'develop' && current.base.repo.full_name === repo);
    if (current.merged) return current.merge_commit_sha;
    assert(current.state === 'open' && current.base.sha === base, 'PR closed or develop moved');
    await requireHead(base);
    if (current.mergeable && current.mergeable_state === 'clean') {
      await requireStrictProtection(base);
      try {
        const merged = await api('pulls/' + pr.number + '/merge', 'PUT', {
          sha: pr.head.sha,
          merge_method: 'squash',
          commit_title: title,
        });
        if (merged.merged) return merged.sha;
      } catch (error) {
        if (error.status !== 405) throw error;
        await requireHead(base);
      }
    }
    await sleep(30000);
  }
  throw new Error('Pending approvals/checks. Re-run failed jobs on the original form');
}

// Overlay only the reviewed blobs onto the current compatible tree. Keep the
// existing expectedHeadOid and strict PR checks, even on a retry.
export async function commit(kind, base, allowed) {
  assert.equal(git('rev-parse', 'HEAD'), base);
  const paths = git('diff', '--name-only').split('\n');
  assert(paths.length && paths.every((path) => allowed.includes(path)), 'Unexpected release diff');
  git('add', '--', ...paths);
  assert.deepEqual(git('diff', '--cached', '--name-only').split('\n'), paths);
  const overlay = git('write-tree');
  const title = 'chore(release): frontend ' + kind + ' ' + env.VERSION + ' batch ' + env.GITHUB_RUN_ID;
  const additions = paths.map((path) => ({ path, contents: readFileSync(path).toString('base64') }));
  let current = await head();
  for (let attempt = 0; attempt < 3; attempt++) {
    oid(current);
    if (current !== base) {
      fetchCommit(current);
      git('merge-base', '--is-ancestor', base, current);
      // A successful mutation can lose its HTTP response. Only accept an exact
      // match for this batch, including the tree rebuilt on its actual parent.
      const prior = git(
        'log',
        '--first-parent',
        '--format=%H',
        '--fixed-strings',
        '--grep=' + title,
        base + '..' + current,
      )
        .split('\n')
        .filter((c) => c && git('show', '-s', '--format=%s', c) === title);
      assert(prior.length <= 1, 'Duplicate release commit');
      if (prior.length) {
        const parent = git('rev-parse', prior[0] + '^');
        compatible(base, parent, kind === 'lock');
        const tree = overlayTree(parent, overlay, paths);
        checkCommit(await api('git/commits/' + prior[0]), parent, tree, title);
        compatible(prior[0], current, kind === 'lock');
        note('Recovered ' + kind + ' ' + prior[0] + ' (base ' + parent + ')');
        output('sha', prior[0]);
        return;
      }
    }
    compatible(base, current, kind === 'lock');
    const tree = overlayTree(current, overlay, paths);
    let tip;
    try {
      tip = await commitOnBranch('develop', current, title, additions);
    } catch (error) {
      const latest = await head();
      if (latest !== current && /^[0-9a-f]{40}$/.test(latest) && attempt < 2) {
        current = latest;
        continue;
      }
      if (!/protected branch|pull request|repository rule|GH006|GH013/i.test(error.message)) throw error;
      await requireHead(current);
      tip = await viaPullRequest(current, title, additions, tree, kind);
    }
    checkCommit(await api('git/commits/' + tip), current, tree, title);
    await descendant(tip, await head());
    note(kind + ' ' + tip + ' (base ' + current + ')');
    output('sha', tip);
    return;
  }
}

function overlayTree(current, overlay, paths) {
  git('read-tree', current);
  git('restore', '--staged', '--source=' + overlay, '--', ...paths);
  assert.deepEqual(git('diff', '--cached', '--name-only', current).split('\n'), paths);
  return git('write-tree');
}

export async function main(command) {
  const stage = env.STAGE;
  const child = ['authorize', 'refresh'].includes(command);
  context(env, child ? workflow(stage) : form);
  const batch = id(env.GITHUB_RUN_ID);
  const sha = env.SOURCE_SHA;
  if (child) {
    assert.equal(git('rev-parse', 'HEAD'), env.GITHUB_SHA);
    assert(stages.includes(stage));
    const ids = await authorize(stage);
    if (command === 'refresh') await lock(env.BATCH_ID, env.GITHUB_SHA, ids);
    return;
  }
  await requireWriter(env.GITHUB_ACTOR);
  if (env.GITHUB_TRIGGERING_ACTOR !== env.GITHUB_ACTOR) await requireWriter(env.GITHUB_TRIGGERING_ACTOR);
  switch (command) {
    case 'plan': {
      compatible(env.GITHUB_SHA, await head());
      for (const name of stages)
        assert.equal((await api('actions/workflows/publish-' + name + '.yml')).state, 'active');
      const release = await plan('.', env.VERSION);
      prepare('.', release);
      await preflightGraph('.');
      note('Batch ' + batch + ' from ' + env.GITHUB_SHA + ' ' + JSON.stringify(release));
      output('docs', release.docs);
      break;
    }
    case 'prepare':
      prepare('.', { version: env.VERSION, docs: env.DOCS });
      await commit('prepare', env.GITHUB_SHA, Object.values(PATHS));
      break;
    case 'reserve':
      assert.equal(git('rev-parse', 'HEAD'), env.PREPARED_SHA);
      await reserve(env.PREPARED_SHA, batch);
      break;
    case 'resume': {
      const grant = await receipts(batch, sha);
      assert(grant && grant.base === env.GITHUB_SHA, 'Missing or foreign batch grant');
      const result = await resume(stage, sha, grant, env.GITHUB_RUN_ATTEMPT);
      for (const [name, value] of Object.entries(result)) output(name, value);
      break;
    }
    case 'wait':
      await wait(stage, sha);
      break;
    case 'writeback': {
      const grant = await receipts(batch, sha);
      assert(grant && grant.base === env.GITHUB_SHA, 'Missing or foreign batch grant');
      const { ids } = grant;
      const docs = await api(runPath(ids[stages[3]]));
      checkRun(docs, ids[stages[3]], workflow(stages[3]), sha);
      assert(docs.status === 'completed' && docs.conclusion === 'success');
      await verifyDependencyEvidence({
        repo,
        token: env.GH_TOKEN,
        packageName: stages[3],
        version: readJson(PATHS.web).version,
        tag: 'rel-' + batch + '-stage',
        expectedSourceSha: sha,
        workflowPath: workflow(stages[3]),
        runId: ids[stages[3]],
      });
      await lock(batch, sha, ids);
      await commit('lock', sha, [PATHS.lockfile]);
      break;
    }
    default:
      throw new Error('Unknown command');
  }
}

if (process.argv[1] === fileURLToPath(import.meta.url)) await main(process.argv[2]);
