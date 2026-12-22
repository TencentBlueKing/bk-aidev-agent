import assert from 'node:assert/strict';
import { execFileSync } from 'node:child_process';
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

export function grants(artifacts, sha) {
  const result = {};
  for (const stage of stages) {
    const prefix = 'grant-' + stage + '-';
    const matches = artifacts.filter(
      (a) => a.name.startsWith(prefix) && /^\w{40}-\d+$/.test(a.name.slice(prefix.length)),
    );
    if (!matches.length) continue;
    assert(matches.length === 1 && !matches[0].expired, 'Ambiguous or expired grant');
    assert(matches[0].name.startsWith(prefix + sha + '-'), 'Wrong grant SHA');
    result[stage] = id(matches[0].name.split('-').at(-1));
  }
  return result;
}
async function receipts(batch, sha) {
  const list = await api(runPath(batch) + '/artifacts?per_page=100');
  assert.equal(list.total_count, list.artifacts.length);
  return grants(list.artifacts, sha);
}

// Only the dispatch job can mint the parent artifact naming the returned run.
// A manually dispatched copy cannot choose its run ID, even at the same SHA.
async function authorize(stage) {
  const batch = id(env.BATCH_ID);
  const sha = env.GITHUB_SHA;
  const commit = await api('git/commits/' + sha);
  assert.equal(commit.parents.length, 1);
  assert.equal(
    commit.message.split('\n')[0],
    'chore(release): frontend prepare ' + readJson(PATHS.chatHelper).version + ' batch ' + batch,
  );
  const parent = await api(runPath(batch));
  checkRun(parent, batch, form, commit.parents[0].sha);
  assert.equal(parent.status, 'in_progress');
  await requireWriter(parent.actor.login);
  const child = await api(runPath(env.GITHUB_RUN_ID));
  checkRun(child, env.GITHUB_RUN_ID, workflow(stage), sha);
  for (let i = 0; i < 24; i++) {
    const ids = await receipts(batch, sha);
    if (ids[stage]) {
      assert.equal(ids[stage], env.GITHUB_RUN_ID);
      if (stage === 'ai-blueking') {
        assert.equal(ids['chat-helper'], id(env.HELPER_RUN_ID));
        assert.equal(ids['chat-x'], id(env.CHAT_X_RUN_ID));
      }
      await requireHead(sha);
      return ids;
    }
    await sleep(5000);
  }
  throw new Error('No parent authorization for this run');
}

export async function dispatch(stage, sha, batch, ids, request = api) {
  assert(stages.includes(stage));
  const previous = stages.slice(0, stages.indexOf(stage));
  for (const key of previous) {
    const run = await request(runPath(ids[key]));
    checkRun(run, ids[key], workflow(key), sha);
    assert(run.status === 'completed' && run.conclusion === 'success', 'Incomplete predecessor ' + key);
  }
  if (ids[stage]) {
    const path = runPath(ids[stage]);
    const run = await request(path);
    checkRun(run, ids[stage], workflow(stage), sha);
    let attempt = run.run_attempt;
    if (run.status === 'completed' && run.conclusion !== 'success') {
      assert(['failure', 'timed_out', 'cancelled'].includes(run.conclusion));
      await request(path + '/rerun-failed-jobs', 'POST', {});
      attempt++;
    }
    return { run: ids[stage], attempt, fresh: false };
  }
  const inputs = { batch_id: id(batch) };
  if (stage === 'ai-blueking')
    Object.assign(inputs, { helper_run_id: ids['chat-helper'], chat_x_run_id: ids['chat-x'] });
  const response = await request('actions/workflows/publish-' + stage + '.yml/dispatches', 'POST', {
    ref: 'develop',
    inputs,
  });
  return { run: id(response.workflow_run_id), attempt: 1, fresh: true };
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

async function commit(kind, base, allowed) {
  assert.equal(git('rev-parse', 'HEAD'), base);
  const paths = git('diff', '--name-only').split('\n');
  assert(paths.length && paths.every((path) => allowed.includes(path)), 'Unexpected release diff');
  git('add', '--', ...paths);
  assert.deepEqual(git('diff', '--cached', '--name-only').split('\n'), paths);
  const tree = git('write-tree');
  const title = 'chore(release): frontend ' + kind + ' ' + env.VERSION + ' batch ' + env.GITHUB_RUN_ID;
  const additions = paths.map((path) => ({ path, contents: readFileSync(path).toString('base64') }));
  let tip = await head();
  if (tip === base) {
    try {
      tip = await commitOnBranch('develop', base, title, additions);
    } catch (error) {
      if (!/protected branch|pull request|repository rule|GH006|GH013/i.test(error.message)) throw error;
      await requireHead(base);
      tip = await viaPullRequest(base, title, additions, tree, kind);
    }
  }
  await requireHead(tip);
  checkCommit(await api('git/commits/' + tip), base, tree, title);
  note(kind + ' ' + tip + ' (base ' + base + ')');
  output('sha', tip);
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
      await requireHead(env.GITHUB_SHA);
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
    case 'dispatch': {
      await requireHead(sha);
      const result = await dispatch(stage, sha, batch, await receipts(batch, sha));
      note(stage + ' https://github.com/' + repo + '/actions/runs/' + result.run + ' at ' + sha);
      writeFileSync(env.RUNNER_TEMP + '/grant.json', JSON.stringify({ ...result, batch, stage, sha }));
      for (const [name, value] of Object.entries(result)) output(name, value);
      output('grant', 'grant-' + stage + '-' + sha + '-' + result.run);
      break;
    }
    case 'wait':
      await wait(stage, sha);
      break;
    case 'writeback': {
      const ids = await receipts(batch, sha);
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
