import assert from 'node:assert/strict';
import { execFileSync } from 'node:child_process';
import { mkdirSync, mkdtempSync, readFileSync, rmSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { dirname, join } from 'node:path';
import test from 'node:test';
import { pathToFileURL } from 'node:url';
import { commit, compatible, grants, reserve, resume, waitForTurn } from './frontend-actions.mjs';
import { stages } from './frontend-batch.mjs';
import { PATHS } from './frontend-release-version.mjs';

const repo = 'TencentBlueKing/bk-aidev-agent';
const batch = '1234';
const ids = Object.fromEntries(stages.map((s, i) => [s, String(i + 10)]));
const run = (id, stage, sha) => ({
  id,
  head_sha: sha,
  head_branch: 'develop',
  event: 'workflow_dispatch',
  path: '.github/workflows/publish-' + stage + '.yml',
  repository: { full_name: repo },
  head_repository: { full_name: repo },
  actor: { login: 'github-actions[bot]' },
  status: 'in_progress',
  run_attempt: 1,
});

// Use a truly shallow checkout and an independent upstream, like checkout@v4.
// Mutations go to the fixture's Git history, never to the runner's index.
function history(t) {
  const root = mkdtempSync(join(tmpdir(), 'concurrent-release-'));
  const upstream = join(root, 'origin');
  const checkout = join(root, 'runner');
  const original = { dir: process.cwd(), fetch: globalThis.fetch, env: { ...process.env } };
  t.after(() => {
    process.chdir(original.dir);
    globalThis.fetch = original.fetch;
    for (const key of Object.keys(process.env)) if (!(key in original.env)) delete process.env[key];
    Object.assign(process.env, original.env);
    rmSync(root, { recursive: true, force: true });
  });
  mkdirSync(upstream);
  const git = (...args) => execFileSync('git', args, { cwd: upstream, encoding: 'utf8' }).trim();
  git('init', '-q', '-b', 'develop');
  git('config', 'user.email', 'test@example.org');
  git('config', 'user.name', 'test');
  git('config', 'commit.gpgsign', 'false');
  git('config', 'core.hooksPath', '/dev/null');
  git('config', 'uploadpack.allowFilter', 'true');
  const tip = () => git('rev-parse', 'HEAD');
  const change = (path, value, message = 'change') => {
    mkdirSync(dirname(join(upstream, path)), { recursive: true });
    writeFileSync(join(upstream, path), value);
    git('add', '--', path);
    git('commit', '-qm', message);
    return tip();
  };
  change(PATHS.lockfile, 'original lock');
  const base = change(PATHS.chatHelper, JSON.stringify({ name: '@blueking/chat-helper', version: '1.0.0' }));
  git('clone', '-q', '--depth=1', pathToFileURL(upstream).href, checkout);
  process.chdir(checkout);
  Object.assign(process.env, {
    GITHUB_SHA: base,
    GITHUB_RUN_ID: batch,
    GITHUB_RUN_ATTEMPT: '1',
    RUNNER_TEMP: root,
    GITHUB_OUTPUT: join(root, 'out'),
    GITHUB_STEP_SUMMARY: join(root, 'summary'),
    VERSION: '3.2.0-beta.11',
  });
  writeFileSync(process.env.GITHUB_OUTPUT, '');
  const outputs = () =>
    Object.fromEntries(
      readFileSync(process.env.GITHUB_OUTPUT, 'utf8')
        .trim()
        .split('\n')
        .map((s) => s.split('=')),
    );
  const api = (handle) => {
    globalThis.fetch = async (url, options) => {
      const path = url.replace('https://api.github.com/repos/' + repo + '/', '');
      if (path === 'git/ref/heads/develop') return Response.json({ object: { sha: tip() } });
      if (path.startsWith('git/commits/')) {
        const sha = path.split('/').at(-1);
        return Response.json({
          sha,
          parents: [{ sha: git('rev-parse', sha + '^') }],
          tree: { sha: git('rev-parse', sha + '^{tree}') },
          message: git('show', '-s', '--format=%s', sha),
        });
      }
      if (path.startsWith('compare/')) {
        const [from, to] = path.split('/')[1].split('?')[0].split('...');
        return Response.json({ status: 'ahead', merge_base_commit: { sha: git('merge-base', from, to) } });
      }
      return Response.json(handle(path, options.body && JSON.parse(options.body)));
    };
  };
  return { base, git, change, tip, outputs, api };
}

const adapter = 'src/plugins/aidev_agent_adapter/example.py';
for (const kind of ['prepare', 'lock']) {
  test(kind + ' preserves unrelated commits before and during CAS and recovers a lost response', async (t) => {
    const { base, git, change, tip, api, outputs } = history(t);
    const file = kind === 'lock' ? PATHS.lockfile : PATHS.chatHelper;
    const first = change(adapter, 'first');
    writeFileSync(file, 'new');
    let writes = 0;
    let second;
    api((path, body) => {
      assert.equal(path, 'https://api.github.com/graphql');
      const { expectedHeadOid, fileChanges, message } = body.variables.input;
      assert.equal(expectedHeadOid, tip());
      assert.deepEqual(fileChanges.additions, [{ path: file, contents: Buffer.from('new').toString('base64') }]);
      if (!second) {
        assert.equal(expectedHeadOid, first);
        second = change(adapter, 'second');
        return { errors: ['expectedHeadOid changed'] };
      }
      assert.equal(expectedHeadOid, second);
      writes++;
      change(file, 'new', message.headline);
      change('docs/somewhere.md', 'keep this too');
      throw new Error('response lost after write');
    });
    await commit(kind, base, [file]);
    const written = outputs().sha;
    assert.equal(writes, 1);
    assert.equal(git('rev-parse', written + '^'), second);
    assert.equal(git('rev-parse', 'HEAD^'), written);
    assert.equal(git('diff', '--name-only', second, written), file);
    assert.equal(git('show', 'HEAD:' + adapter), 'second');
    assert.equal(git('show', 'HEAD:' + file), 'new');
    assert.equal(execFileSync('git', ['rev-parse', 'HEAD'], { encoding: 'utf8' }).trim(), base);
  });
}

test('a racing edit to the lock stops before any replacement write', async (t) => {
  const { base, api, change, git } = history(t);
  writeFileSync(PATHS.lockfile, 'verified lock');
  let requests = 0;
  api(() => {
    requests++;
    change(PATHS.lockfile, 'their lock');
    return { errors: ['expectedHeadOid changed'] };
  });
  await assert.rejects(commit('lock', base, [PATHS.lockfile]), /Release inputs changed/);
  assert.equal(requests, 1);
  assert.equal(git('show', 'HEAD:' + PATHS.lockfile), 'their lock');
});

test('ancestry, control files, release inputs and lock inputs are independently guarded', (t) => {
  const { base, change } = history(t);
  const other = change(adapter, 'ok');
  compatible(base, other);
  assert.throws(() => compatible(other, base));
  const source = change('src/frontend/web/src/example.ts', 'new feature');
  assert.throws(() => compatible(other, source), /Release inputs changed/);
  compatible(other, source, true);
  const manifest = change('src/frontend/web/package.json', 'foreign version');
  assert.throws(() => compatible(source, manifest, true), /Release inputs changed/);
  const workflow = change('.github/workflows/publish-chat-helper.yml', 'changed');
  assert.throws(() => compatible(manifest, workflow, true), /Release inputs changed/);
});

test('pack metadata can advance only after pinning, while dependencies are protected', (t) => {
  const { base, change } = history(t);
  const pkg = { name: '@blueking/chat-helper', version: '1.0.0', files: ['dist', 'scripts/check.mjs'] };
  const files = change(PATHS.chatHelper, JSON.stringify(pkg));
  assert.throws(() => compatible(base, files), /Release inputs changed/);
  compatible(base, files, true);
  const deps = change(PATHS.chatHelper, JSON.stringify({ ...pkg, dependencies: { another: '1' } }));
  assert.throws(() => compatible(base, deps, true), /Release inputs changed/);
});

test('only a complete group on one develop SHA is granted after a mid-dispatch merge', async (t) => {
  const { base, change, tip, api, outputs } = history(t);
  const runs = new Map();
  api((path, body) => {
    if (path.endsWith('/artifacts?per_page=100')) return { artifacts: [], total_count: 0 };
    if (path.startsWith('actions/workflows/')) {
      const stage = stages[runs.size % 4];
      assert.equal(path, 'actions/workflows/publish-' + stage + '.yml/dispatches');
      assert.equal(body.ref, 'develop');
      if (runs.size === 1) change(adapter, 'first merge');
      const id = String(10 + runs.size);
      if (runs.size === 6) assert.deepEqual(body.inputs, { batch_id: batch, helper_run_id: '14', chat_x_run_id: '15' });
      runs.set(id, run(id, stage, tip()));
      return { workflow_run_id: id };
    }
    return runs.get(path.split('/').at(-1));
  });
  await reserve(base, batch);
  assert.equal(runs.size, 8);
  const proof = grants([{ name: outputs().grant }], tip());
  assert.deepEqual(Object.values(proof.ids), ['14', '15', '16', '17']);
  assert.equal(proof.prepared, base);
  assert.notEqual(proof.sha, base);
  assert.equal(outputs().sha, tip());
});

test('a foreign child on the expected SHA never receives a grant', async (t) => {
  const { base, api, outputs } = history(t);
  let next = 10;
  api((path) => {
    if (path.endsWith('/artifacts?per_page=100')) return { artifacts: [], total_count: 0 };
    if (path.startsWith('actions/workflows/')) return { workflow_run_id: String(next++) };
    const id = path.split('/').at(-1);
    const child = run(id, stages[Number(id) - 10], base);
    if (id === '13') child.actor.login = 'other';
    return child;
  });
  await assert.rejects(reserve(base, batch), /github-actions/);
  assert.equal(outputs().grant, undefined);
});

test('blocked children recheck the entire predecessor chain and stop if the parent stops', async () => {
  const sha = 'a'.repeat(40);
  const helper = run('10', stages[0], sha);
  const chat = run('11', stages[1], sha);
  const parent = { status: 'in_progress' };
  const request = async (path) => ({ 10: helper, 11: chat, [batch]: parent })[path.split('/').at(-1)];
  const done = { status: 'completed', conclusion: 'success' };
  let pauses = 0;
  await waitForTurn(stages[1], sha, ids, batch, request, async () => {
    pauses++;
    Object.assign(helper, done);
  });
  assert.equal(pauses, 1);
  parent.status = 'completed';
  await assert.rejects(waitForTurn(stages[2], sha, ids, batch, request, assert.fail), /Parent stopped/);
  Object.assign(chat, done);
  helper.conclusion = 'failure';
  await assert.rejects(waitForTurn(stages[2], sha, ids, batch, request, assert.fail), /Incomplete predecessor/);
  assert.deepEqual(await resume(stages[0], sha, { ids, attempt: 1 }, 1, request), { run: '10', attempt: 1 });
});
