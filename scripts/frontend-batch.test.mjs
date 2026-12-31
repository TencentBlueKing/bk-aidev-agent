import assert from 'node:assert/strict';
import { execFileSync, spawnSync } from 'node:child_process';
import { copyFileSync, mkdirSync, mkdtempSync, readFileSync, rmSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { dirname, join } from 'node:path';
import test from 'node:test';
import { checkCommit, context, grants, main, resume, viaPullRequest } from './frontend-actions.mjs';
import { plan, refresh, sdk, stages, versionKey } from './frontend-batch.mjs';
import { checkReleaseConfig, PATHS, readJson, prepareReleaseConfig, writeJson } from './frontend-release-version.mjs';
import {
  buildWriteRecord,
  computeIntegrity,
  emitEvidence,
  evidenceArtifactName,
  writeRecordArtifactName,
} from './release-evidence.mjs';

const repo = 'TencentBlueKing/bk-aidev-agent';
const version = '3.2.0-beta.9';
const docs = '3.2.1-beta.4';
const sha = 'c'.repeat(40);
const strict = {
  allowsForcePushes: false,
  allowsDeletions: false,
  isAdminEnforced: true,
  requiresStatusChecks: true,
  requiresStrictStatusChecks: true,
  requiredStatusCheckContexts: ['ci'],
  bypassPullRequestAllowances: { totalCount: 0 },
};
const protection = (oid, branchProtectionRule = strict) =>
  Response.json({
    data: { repository: { ref: { target: { oid }, branchProtectionRule } } },
  });
const batch = '1234';
const tag = 'rel-' + batch + '-stage';
const file = (stage) => '.github/workflows/' + (stage ? 'publish-' + stage : 'frontend-release') + '.yml';
const source = (id, stage, head_sha) => ({
  id,
  head_sha,
  head_branch: 'develop',
  path: file(stage),
  event: 'workflow_dispatch',
  repository: { full_name: repo },
  head_repository: { full_name: repo },
  actor: { login: stage ? 'github-actions[bot]' : 'writer' },
  status: 'in_progress',
  run_attempt: 1,
});
const read = (path) => readFileSync(path, 'utf8');
const absent = async () => ({ status: 404 });

function fixture(t) {
  const root = mkdtempSync(join(tmpdir(), 'frontend-batch-'));
  t.after(() => rmSync(root, { force: true, recursive: true }));
  for (const path of Object.values(PATHS)) {
    mkdirSync(dirname(join(root, path)), { recursive: true });
    copyFileSync(path, join(root, path));
  }
  // Replay the original drift even after the release commits land.
  const old = '3.2.0-beta.7';
  const webFile = join(root, PATHS.web);
  const aiFile = join(root, PATHS.aiBlueking);
  const lockFile = join(root, PATHS.lockfile);
  const web = readJson(webFile);
  if (web.version !== '3.2.1-beta.3' || web.devDependencies[sdk[0]] !== old) {
    prepareReleaseConfig(root, '3.2.0-beta.8');
    const ai = readJson(aiFile);
    ai.peerDependencies[sdk[1]] = old;
    writeJson(aiFile, ai);
    web.version = '3.2.1-beta.3';
    for (const name of sdk) web.devDependencies[name] = old;
    writeJson(webFile, web);
    const rows = ['importers:', '  web:', '    devDependencies:'];
    for (const name of sdk) rows.push("      '" + name + "':", '        specifier: ' + old, '        version: ' + old);
    rows.push('', 'packages:');
    for (const name of sdk) {
      rows.push(
        '',
        "  '" + name + '@' + old + "':",
        '    resolution: {integrity: ' + computeIntegrity(name + 'old') + '}',
      );
      if (name === sdk[2]) rows.push('    peerDependencies:', "      '@blueking/chat-x': " + old);
    }
    rows.push('', 'snapshots:');
    for (const name of sdk) {
      rows.push('', "  '" + name + '@' + old + "(vue@3.5.27)':", '    dependencies:');
      if (name === sdk[2]) for (const dep of sdk.slice(0, 2)) rows.push("      '" + dep + "': " + old);
      rows.push('      vue: 3.5.27');
    }
    writeFileSync(lockFile, rows.join('\n') + '\n');
  }
  return root;
}

test('form rejects malformed, non-increasing, unavailable and occupied versions', async (t) => {
  const root = fixture(t);
  for (const bad of [
    '3.2.0-beta.09',
    '3.2.0-preview.1',
    '3.2.0+build',
    ' 3.2.0',
    '3.2.0\n',
    '3.2.0-rc.99999999999999999',
  ]) {
    assert.throws(() => versionKey(bad));
  }
  await assert.rejects(plan(root, '3.2.0-beta.8', absent), /increase/);
  for (const status of [200, 403, 429, 503]) {
    await assert.rejects(plan(root, version, async () => ({ status })));
  }
  await assert.rejects(
    plan(root, version, async (url) => ({ status: url.includes('pypi.org') ? 200 : 404 })),
    /occupied/,
  );
  const release = await plan(root, version, async (url) => ({ status: url.endsWith(docs) ? 200 : 404 }));
  assert.deepEqual(release, { version, python: '3.2.0b9', docs: '3.2.1-beta.5' });
  const web = join(root, PATHS.web);
  writeFileSync(web, JSON.stringify({ ...readJson(web), version: '3.2.1' }));
  await assert.rejects(plan(root, version, absent), /正式版/);
});

test('reject wrong ref, identity, drift, missing predecessor, expired/duplicate and mixed grants', async () => {
  const e = {
    GITHUB_REPOSITORY: repo,
    GITHUB_REF: 'refs/heads/develop',
    GITHUB_SHA: sha,
    GITHUB_WORKFLOW_SHA: sha,
    GITHUB_WORKFLOW_REF: repo + '/' + file() + '@refs/heads/develop',
    GITHUB_EVENT_NAME: 'workflow_dispatch',
  };
  context(e, file());
  for (const key of Object.keys(e)) assert.throws(() => context({ ...e, [key]: 'wrong' }, file()));
  const grant = { name: ['grant', sha, sha, sha, 1, 10, 11, 12, 13].join('-') };
  for (const bad of [
    [grant, grant],
    [{ ...grant, expired: true }],
    [{ name: grant.name.replaceAll(sha, 'b'.repeat(40)) }],
    [{ name: grant.name.replace('-12-', '-11-') }],
    [{ name: grant.name.slice(0, -3) }],
  ]) {
    assert.throws(() => grants(bad, sha));
  }
  await assert.rejects(resume('chat-x', sha, { ids: {} }, 1, async () => assert.fail()));
  const proof = grants([grant], sha);
  for (const change of [
    { head_sha: 'a'.repeat(40) },
    { actor: { login: 'writer' } },
    { status: 'in_progress' },
    { path: file('chat-x') },
  ]) {
    await assert.rejects(
      resume('chat-x', sha, proof, 1, async () => ({
        ...source(10, 'chat-helper', sha),
        status: 'completed',
        conclusion: 'success',
        ...change,
      })),
    );
  }
  const valid = { sha, parents: [{ sha: 'base' }], tree: { sha: 'tree' }, message: 'batch' };
  assert.equal(checkCommit(valid, 'base', 'tree', 'batch'), sha);
  for (const key of ['parents', 'tree', 'message'])
    assert.throws(() => checkCommit({ ...valid, [key]: [] }, 'base', 'tree', 'batch'));
});

test('beta.9 rehearsal with isolated git, Actions, npm and evidence, failed smoke/docs and lock-only recovery', async (t) => {
  const root = fixture(t);
  const cwd = process.cwd();
  const saved = { ...process.env };
  const get = globalThis.fetch;
  t.after(() => {
    process.chdir(cwd);
    globalThis.fetch = get;
    for (const key of Object.keys(process.env)) if (!(key in saved)) delete process.env[key];
    Object.assign(process.env, saved);
  });
  process.chdir(root);
  const git = (...args) => execFileSync('git', args, { encoding: 'utf8' }).trim();
  git('init', '-q');
  git('add', '.');
  const commit = (title) => {
    git(
      '-c',
      'user.name=mock',
      '-c',
      'user.email=mock@example.org',
      '-c',
      'commit.gpgsign=false',
      '-c',
      'core.hooksPath=/dev/null',
      'commit',
      '-qm',
      title,
    );
    return git('rev-parse', 'HEAD');
  };
  const base = commit('baseline');
  let tip = base;
  let pinned;
  let attempt = 1;
  const original = read(PATHS.lockfile);
  const runs = { [batch]: source(batch, null, base) };
  const artifacts = [];
  const commits = {};
  const evidence = {};
  const packages = {};
  const writes = [];
  const dispatches = [];
  let driftBeforeCommit = true;
  let denyLock = true;
  let protectedBranch = true;
  let branchTip;
  let permission = 'write';
  const json = (value) => Response.json(value);
  globalThis.fetch = async (url, options = {}) => {
    const body = options.body && JSON.parse(options.body);
    const path = url.replace('https://api.github.com/repos/' + repo + '/', '');
    if (path.startsWith('collaborators/')) return json({ permission });
    if (path === 'git/ref/heads/develop') return json({ object: { sha: tip } });
    if (path.startsWith('git/commits/')) return json(commits[path.split('/').at(-1)]);
    if (path.startsWith('compare/')) {
      const [a, b] = path.split('/')[1].split('?')[0].split('...');
      return json({ status: 'ahead', merge_base_commit: { sha: git('merge-base', a, b) } });
    }
    if (path === 'https://api.github.com/graphql') {
      if (!body.variables) return protection(tip);
      const { expectedHeadOid, branch, message, fileChanges } = body.variables.input;
      if (driftBeforeCommit) tip = 'concurrent-commit';
      if (expectedHeadOid !== tip) return json({ errors: ['expectedHeadOid changed'] });
      const lock = tip !== base;
      assert.deepEqual(
        fileChanges.additions.map((a) => a.path).sort(),
        lock ? [PATHS.lockfile] : Object.values(PATHS).sort(),
      );
      if (lock && denyLock) return json({ errors: ['deny lock'] });
      if (protectedBranch && branch.branchName === 'develop') return json({ errors: ['GH013 protected branch'] });
      // The API writes on expectedHeadOid, even when the runner has S checked out.
      if (tip !== git('rev-parse', 'HEAD')) git('update-ref', 'HEAD', tip);
      const oid = commit(message.headline);
      commits[oid] = { sha: oid, message: message.headline, parents: [{ sha: tip }], tree: { sha: git('write-tree') } };
      if (branch.branchName === 'develop') tip = oid;
      else branchTip = oid;
      return json({ data: { createCommitOnBranch: { commit: { oid } } } });
    }
    if (path.startsWith('pulls?')) return json([]);
    if (path === 'git/refs') return json({});
    if (path.startsWith('git/ref/heads/frontend-release/')) return json({ object: { sha: base } });
    if (path === 'pulls' || path === 'pulls/1')
      return json({
        number: 1,
        html_url: 'mock-pr',
        head: { sha: branchTip, ref: 'frontend-release/' + batch + '-prepare', repo: { full_name: repo } },
        base: { ref: 'develop', sha: base, repo: { full_name: repo } },
        state: 'open',
        mergeable: true,
        mergeable_state: 'clean',
      });
    if (path === 'pulls/1/merge') {
      assert.equal(body.sha, branchTip);
      assert.equal(body.merge_method, 'squash');
      protectedBranch = false;
      tip = branchTip;
      return json({ merged: true, sha: tip });
    }
    if (path.startsWith('actions/workflows/')) {
      if (!body) return json({ state: 'active' });
      const stage = stages[dispatches.length];
      assert.equal(path, 'actions/workflows/publish-' + stage + '.yml/dispatches');
      assert.equal(body.ref, 'develop');
      assert.equal(body.inputs.batch_id, batch);
      const run = 10 + dispatches.length;
      runs[run] = source(run, stage, tip);
      dispatches.push(body.inputs);
      return json({ workflow_run_id: run });
    }
    if (path.startsWith('actions/runs/')) {
      const [, , run, action] = path.split('/');
      if (!action) return json(runs[run]);
      if (action === 'rerun-failed-jobs') {
        runs[run].run_attempt++;
        runs[run].status = 'in_progress';
        return json({});
      }
      if (run === batch) return json({ artifacts, total_count: artifacts.length });
      const proof = evidence[run];
      return json({
        total_count: 3,
        artifacts: [
          {
            id: proof.artifactId,
            name:
              proof.package === 'ai-blueking-docs'
                ? 'ai-blueking-docs-build'
                : proof.package.split('/')[1] + '-release-build',
            expired: false,
          },
          { id: '2' + run, name: writeRecordArtifactName(proof.package), expired: false },
          { id: run, name: evidenceArtifactName(proof.package, runs[run].run_attempt), expired: false },
        ],
      });
    }
    if (path.startsWith('actions/artifacts/')) {
      const id = path.split('/')[2];
      const proof = evidence[id.slice(-2)];
      const build = id === proof.artifactId;
      const filename = build
        ? proof.package.replace('@', '').replace('/', '-') + '-' + proof.version + '.tgz'
        : id === proof.runId
          ? 'release-evidence.json'
          : 'release-write-record.json';
      writeFileSync(filename, build ? proof.package : JSON.stringify(proof));
      return new Response(execFileSync('zip', ['-q', '-', filename]));
    }
    if (url.startsWith('https://mock/')) return new Response(url.slice(13));
    if (url.startsWith('https://pypi.org/')) return absent();
    assert(url.startsWith('https://registry.npmjs.org/'), url);
    const [, name, v] = decodeURIComponent(url).match(/(@blueking\/[\w-]+|ai-blueking-docs)\/([^/]+)$/);
    if (v === 'dist-tags') return json({ [tag]: packages[name]?.version });
    if (v === '3.2.0-beta.7') {
      const pkg = readJson([PATHS.chatHelper, PATHS.chatX, PATHS.aiBlueking][sdk.indexOf(name)]);
      const { dependencies, peerDependencies } = pkg;
      for (const dep of sdk) {
        if (dependencies?.[dep]) dependencies[dep] = v;
        if (peerDependencies?.[dep]) peerDependencies[dep] = v;
      }
      const integrity = original.split("  '" + name + '@' + v + "':\n    resolution: {integrity: ")[1].split('}')[0];
      return json({ name, version: v, dependencies, peerDependencies, dist: { integrity } });
    }
    return packages[name] ? json(packages[name]) : absent();
  };
  const execute = async (command, stage, child = false) => {
    const inputs = dispatches[stages.indexOf(stage)];
    Object.assign(process.env, {
      GITHUB_REPOSITORY: repo,
      GITHUB_EVENT_NAME: 'workflow_dispatch',
      GITHUB_REF: 'refs/heads/develop',
      GITHUB_ACTOR: 'writer',
      GITHUB_TRIGGERING_ACTOR: 'writer',
      GITHUB_RUN_ID: child ? String(10 + stages.indexOf(stage)) : batch,
      GITHUB_JOB: child ? (stage === 'ai-blueking' ? 'plan' : 'build') : command,
      GITHUB_SHA: child ? pinned : base,
      GITHUB_WORKFLOW_SHA: child ? pinned : base,
      GITHUB_RUN_ATTEMPT: String(attempt),
      PREPARED_SHA: pinned,
      GH_TOKEN: 'mock',
      GITHUB_WORKFLOW_REF: repo + '/' + file(child ? stage : null) + '@refs/heads/develop',
      VERSION: version,
      DOCS: docs,
      STAGE: stage || '',
      BATCH_ID: batch,
      RUNNER_TEMP: root,
      GITHUB_OUTPUT: join(root, 'out'),
      HELPER_RUN_ID: inputs?.helper_run_id || '',
      CHAT_X_RUN_ID: inputs?.chat_x_run_id || '',
      SOURCE_SHA: pinned,
      GITHUB_STEP_SUMMARY: join(root, 'summary'),
    });
    writeFileSync('out', '');
    await main(command);
    return Object.fromEntries(
      read('out')
        .trim()
        .split('\n')
        .map((row) => row.split('=')),
    );
  };
  permission = 'read';
  await assert.rejects(execute('plan'), /write access/);
  permission = 'write';
  assert.equal((await execute('plan')).docs, docs);
  assert.equal(checkReleaseConfig('.').version, version);
  git('restore', '.');
  await assert.rejects(execute('prepare'), /expectedHeadOid changed/);
  assert.equal(tip, 'concurrent-commit');
  assert.equal(branchTip, undefined);
  assert.equal(dispatches.length, 0);
  git('restore', '--staged', '.');
  git('restore', '.');
  driftBeforeCommit = false;
  tip = base;
  const P = (await execute('prepare')).sha;
  assert.notEqual(P, base);
  assert.equal(tip, P);
  assert.equal(readJson(PATHS.web).version, docs);
  assert.match(read(PATHS.lockfile), /link:\.\.\/ai-blueking\/packages\/chat-x/);
  const prepared = read(PATHS.lockfile);
  // Another PR can merge while the job to reserve children is queued.
  writeFileSync('unrelated.txt', 'first');
  git('add', 'unrelated.txt');
  const S = commit('unrelated');
  git('checkout', '-q', '--detach', P);
  tip = S;
  pinned = P;
  const reservation = await execute('reserve');
  assert.equal(reservation.sha, S);
  assert.equal(dispatches.length, 4);
  artifacts.push({ name: reservation.grant });
  assert.equal((await execute('reserve')).sha, S);
  assert.equal(dispatches.length, 4);
  pinned = S;
  git('checkout', '-q', '--detach', S);
  // Match beta.10: an unrelated PR merges while helper is queued. Keep
  // every checkout on S; the eventual lock commit must include the new file.
  writeFileSync('adapter.txt', 'preserve me');
  git('add', 'adapter.txt');
  const concurrent = commit('adapter change');
  git('checkout', '-q', '--detach', S);
  tip = concurrent;
  for (const [i, stage] of stages.entries()) {
    const result = await execute('resume', stage);
    const run = runs[result.run];
    await execute('authorize', stage, true);
    if (i === 2 || i === 3) {
      // Failed pre-write smoke or docs build. No completed package can be dispatched again.
      run.status = 'completed';
      run.conclusion = 'failure';
      Object.assign(process.env, { CHILD: result.run, ATTEMPT: '1' });
      await assert.rejects(execute('wait', stage), /Child/);
      attempt++;
      const retry = await execute('resume', stage);
      assert.equal(retry.run, result.run);
      assert.equal(retry.attempt, '2');
      assert.equal(writes.length, i);
      await execute('authorize', stage, true);
    }
    if (i === 3) {
      await assert.rejects(refresh('.', {}));
      await execute('refresh', stage, true);
      assert.doesNotMatch(read(PATHS.lockfile), /3\.2\.0-beta\.7/);
      writeFileSync(PATHS.lockfile, prepared);
    }
    const name = sdk[i] || stage;
    const v = i === 3 ? docs : version;
    const { dependencies, peerDependencies } = readJson(
      [PATHS.chatHelper, PATHS.chatX, PATHS.aiBlueking, PATHS.web][i],
    );
    for (const dep of sdk) if (dependencies?.[dep]) dependencies[dep] = v;
    packages[name] = {
      name,
      version: v,
      dependencies,
      peerDependencies,
      dist: { integrity: computeIntegrity(name), tarball: 'https://mock/' + name },
    };
    writes.push(name);
    const args = {
      packageName: name,
      version: v,
      sourceSha: S,
      tag,
      workflowPath: file(stage),
      runId: result.run,
      tarballPath: 'tgz',
    };
    writeFileSync('tgz', name);
    writeFileSync(
      'record',
      JSON.stringify(buildWriteRecord({ ...args, writeAttempt: run.run_attempt, artifactId: '1' + result.run })),
    );
    evidence[result.run] = await emitEvidence({ ...args, evidenceAttempt: run.run_attempt, writeRecordPath: 'record' });
    run.status = 'completed';
    run.conclusion = 'success';
    Object.assign(process.env, { CHILD: result.run, ATTEMPT: String(run.run_attempt) });
    await execute('wait', stage);
  }
  assert.deepEqual(dispatches[2], { batch_id: batch, helper_run_id: '10', chat_x_run_id: '11' });
  assert.equal(dispatches.length, 4);
  assert.deepEqual(writes, [...sdk, 'ai-blueking-docs']);
  await assert.rejects(execute('writeback'), /deny lock/);
  git('restore', '--staged', '.');
  git('restore', PATHS.lockfile);
  denyLock = false;
  driftBeforeCommit = true;
  await assert.rejects(execute('writeback'), /expectedHeadOid changed/);
  assert.equal(tip, 'concurrent-commit');
  git('restore', '--staged', '.');
  git('restore', PATHS.lockfile);
  driftBeforeCommit = false;
  tip = concurrent;
  await execute('writeback');
  assert.notEqual(tip, S);
  assert.equal(git('rev-parse', tip + '^'), concurrent);
  assert.equal(git('show', tip + ':adapter.txt'), 'preserve me');
  assert.equal(git('show', tip + ':unrelated.txt'), 'first');
  assert.equal(git('diff', '--name-only', concurrent, tip), PATHS.lockfile);
  for (const name of sdk) assert(read(PATHS.lockfile).includes(packages[name].dist.integrity));
  assert.equal(dispatches.length, 4);
});

test('workflow contracts isolate OIDC, candidate smoke, PyPI and approved promotion', () => {
  const form = read(file());
  assert.deepEqual(
    [...form.matchAll(/^      (\w+):\n        description:/gm)].map((m) => m[1]),
    ['version'],
  );
  assert.match(form, /cancel-in-progress: false/);
  assert.match(form, /reserve:[\s\S]*frontend-actions.mjs reserve[\s\S]*actions\/upload-artifact/);
  assert.equal(form.match(/SOURCE_SHA: \$\{\{ needs.reserve.outputs.sha \}\}/g)?.length, 5);
  assert.doesNotMatch(form, /frontend-actions.mjs dispatch/);
  assert.doesNotMatch(form, /id-token: write|workflow_call|npm publish/);
  for (const stage of stages) {
    const yml = read(file(stage));
    assert.equal(yml.match(/id-token: write/g)?.length, 1);
    assert.match(yml, /environment: npm-release/);
    assert.match(yml, /WRITE_ONLY: "true"/);
    assert.match(yml, /VERIFY_ONLY: "true"/);
    assert.match(yml, /frontend-actions.mjs authorize[\s\S]+frontend-actions.mjs authorize[\s\S]+publish_npm_tarball/);
    assert.doesNotMatch(yml, /contents: write|actions: write|NPM_TOKEN|workflow_call|--tag (beta|latest)/);
  }
  const ai = read(file(stages[2]));
  assert.match(ai, /publish:\n    needs: \[plan, build, smoke-candidate\]/);
  assert.match(ai, /publish-pypi:\n    needs: \[plan, build, publish, smoke-registry, build-pypi\]/);
  assert.equal(ai.match(/ai-blueking-consumer-smoke.mjs/g)?.length, 2);
  const promote = read('.github/workflows/promote-npm-dist-tag.yml');
  const [plan, write] = promote.split('\n  write:\n');
  assert.match(plan, /default: plan/);
  assert.match(plan, /promote_npm_dist_tags.mjs plan/);
  assert.doesNotMatch(plan, /id-token|environment:|stage_tag|_version/);
  assert.match(write, /needs: plan[\s\S]+inputs.mode == 'write'[\s\S]+inputs.confirm == format/);
  assert.match(write, /environment: npm-release[\s\S]+id-token: write/);
  assert.match(write, /npm@11\.21\.3[\s\S]+needs.plan.outputs.digest[\s\S]+promote_npm_dist_tags.mjs write/);
  assert.doesNotMatch(promote, /contents: write|actions: write|NPM_TOKEN|NODE_AUTH_TOKEN|workflow_call|download-artifact/);
  for (const yml of [form, promote, ...stages.map(stage => read(file(stage)))]) {
    const queues = yml.match(/^ *queue:.*$/gm) ?? [];
    assert.equal(queues.length, yml.match(/group: npm-release-write/g)?.length ?? 0);
    for (const queue of queues) assert.equal(queue, '      queue: max');
    assert.doesNotMatch(yml, /cancel-in-progress: true|group: npm-release-write\n(?!      queue: max\n)/);
  }
});

test('CLI smoke install fails closed without touching npm or credentials', (t) => {
  const root = fixture(t);
  writeFileSync(join(root, 'npm'), '#!/bin/sh\necho simulated-install-failure >&2\nexit 1\n', { mode: 0o755 });
  const result = spawnSync(process.execPath, ['scripts/ai-blueking-consumer-smoke.mjs'], {
    env: { PATH: root, VERSION: version, TMPDIR: root },
    encoding: 'utf8',
  });
  assert.equal(result.status, 1);
  assert.match(result.stderr, /simulated-install-failure/);
});

for (const kind of ['prepare', 'lock']) {
  test(kind + ' PR never writes on unproven protection, waiting drift or final PUT race', async (t) => {
    const original = globalThis.fetch;
    t.after(() => {
      globalThis.fetch = original;
    });
    const title = 'release';
    const head = 'f'.repeat(40);
    const ref = 'frontend-release/' + process.env.GITHUB_RUN_ID + '-' + kind;
    let merges = 0,
      writes = 0;
    for (const change of [
      null,
      { requiresStrictStatusChecks: false },
      { requiresStatusChecks: false },
      { requiredStatusCheckContexts: [] },
      { allowsForcePushes: true },
      { allowsDeletions: true },
      { isAdminEnforced: false },
      { bypassPullRequestAllowances: { totalCount: 1 } },
    ]) {
      globalThis.fetch = async (url) => {
        assert(url.endsWith('/graphql'));
        return protection(sha, change && { ...strict, ...change });
      };
      await assert.rejects(viaPullRequest(sha, title, [], 'tree', kind), /strict develop protection/);
    }
    for (const race of ['wait', 'lost-protection', 'base', 'head']) {
      let base = sha,
        currentHead = head,
        checks = 0;
      const pr = {
        head: { sha: head, ref, repo: { full_name: repo } },
        base: { sha, ref: 'develop', repo: { full_name: repo } },
        state: 'open',
        mergeable: true,
        mergeable_state: 'clean',
        number: 2,
        html_url: 'mock-pr',
      };
      globalThis.fetch = async (url, opts) => {
        if (url.endsWith('/graphql')) {
          checks++;
          return protection(base, checks === 2 && race === 'lost-protection' ? null : strict);
        }
        if (url.includes('/pulls?')) return Response.json([pr]);
        if (url.endsWith('/git/commits/' + head))
          return Response.json({ parents: [{ sha }], tree: { sha: 'tree' }, message: title, sha: head });
        if (url.endsWith('/pulls/2')) {
          if (race === 'wait') base = 'moved';
          return Response.json(pr);
        }
        if (url.endsWith('/git/ref/heads/develop')) return Response.json({ object: { sha: base } });
        assert(url.endsWith('/pulls/2/merge'));
        assert.equal(opts.method, 'PUT');
        assert.equal(checks, 2);
        merges++;
        // Between the last read and PUT: GitHub enforces both predicates.
        if (race === 'base') base = 'moved';
        if (race === 'head') currentHead = 'new-head';
        if (JSON.parse(opts.body).sha !== currentHead)
          return Response.json({ message: 'head changed' }, { status: 409 });
        if (base !== sha) return Response.json({ message: 'behind base' }, { status: 405 });
        writes++;
        return Response.json({ merged: true, sha: head });
      };
      await assert.rejects(
        viaPullRequest(sha, title, [], 'tree', kind),
        /develop moved|head changed|strict develop protection/,
      );
    }
    assert.equal(merges, 2);
    assert.equal(writes, 0);
  });
}
