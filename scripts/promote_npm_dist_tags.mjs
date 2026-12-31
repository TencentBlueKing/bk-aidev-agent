#!/usr/bin/env node
import assert from 'node:assert/strict';
import { execFileSync } from 'node:child_process';
import { appendFileSync } from 'node:fs';
import { setTimeout as sleep } from 'node:timers/promises';
import { fileURLToPath } from 'node:url';
import { isDeepStrictEqual } from 'node:util';
import { context } from './frontend-actions.mjs';
import { NPMJS_REGISTRY } from './npm-release-utils.mjs';
import { fingerprint, github, inspect, readTags } from './promotion-evidence.mjs';

const env = process.env;
const value = (tags, tag) => tags[tag] ?? null; // null means absent, including in the recovery journal
const note = message => {
  console.log(message);
  if (env.GITHUB_STEP_SUMMARY) appendFileSync(env.GITHUB_STEP_SUMMARY, message + '\n\n');
};

export function operations({ packages, target, stage }) {
  return [
    ...packages
      .filter(p => p.before[target] !== p.version)
      .map(p => ({
        name: p.name,
        tag: target,
        from: value(p.before, target),
        to: p.version,
      })),
    ...packages.map(p => ({ name: p.name, tag: stage, from: p.version, to: null })),
  ];
}

// A failed request can already have taken effect. Never retry a write or
// decide from a cached read. Reconcile the current operation too, in reverse.
export async function execute(plan, { read, change, log, pause = sleep }) {
  const { packages, target, stage } = plan;
  const journal = [];
  async function readCurrent(name) {
    const tags = await read(name);
    // A later stale read must not erase a conflict already seen in a batch
    // check or while checking the other tag of the same package.
    for (const op of journal) {
      if (op.name !== name) continue;
      const current = value(tags, op.tag);
      if (current !== op.from && (current !== op.to || op.status === 'compensated')) {
        op.conflict = current;
        op.reason = 'Concurrent change: ' + name + ' ' + op.tag;
      }
    }
    return tags;
  }
  async function observe(op, desired, confirmations = 1) {
    let consecutive = 0;
    for (let i = 0; i < 6; i++) {
      if (i) await pause(3000);
      let tags;
      try {
        tags = await readCurrent(op.name);
      } catch {
        consecutive = 0;
        continue;
      }
      if ('conflict' in op) throw new Error(op.reason);
      consecutive = value(tags, op.tag) === desired ? consecutive + 1 : 0;
      if (consecutive === confirmations) return tags;
    }
    throw new Error('Unconfirmed: ' + op.name + ' ' + op.tag);
  }
  async function issue(op, desired) {
    log('ISSUE ' + JSON.stringify({ ...op, desired }));
    try {
      await change(op.name, op.tag, desired);
    } catch {
      log('No success response. Checking registry for ' + op.name + ' ' + op.tag);
    }
    return observe(op, desired);
  }
  async function requireTags(name, version, expectedTarget) {
    const current = await readCurrent(name);
    assert.equal(current[stage], version, 'Stage drift: ' + name);
    assert.equal(value(current, target), expectedTarget, 'Target drift: ' + name);
  }
  try {
    for (const p of packages) assert.deepEqual(await read(p.name), p.before, 'Snapshot changed: ' + p.name);
    let cleaning = false;
    for (const op of operations(plan)) {
      if (op.tag === stage && !cleaning) {
        // Include targets already aligned at plan time. Keep the per-write
        // check below: this batch read is not a registry transaction.
        for (const p of packages) await requireTags(p.name, p.version, p.version);
        cleaning = true;
      }
      const version = packages.find(p => p.name === op.name).version;
      await requireTags(op.name, version, op.tag === target ? op.from : version);
      op.status = 'uncertain';
      journal.push(op);
      const after = await issue(op, op.to);
      op.status = 'applied';
      log('VERIFIED ' + JSON.stringify(op));
      if (op.tag === stage) assert.equal(after[target], version, 'Target drift during cleanup: ' + op.name);
    }
    for (const p of packages) {
      const current = await readCurrent(p.name);
      assert.equal(current[target], p.version);
      assert(!Object.hasOwn(current, stage));
      const other = tags => Object.fromEntries(Object.entries(tags).filter(([tag]) => ![target, stage].includes(tag)));
      if (!isDeepStrictEqual(other(current), other(p.before))) log('Other tags changed externally: ' + p.name);
    }
    log('Verified all four targets and stage removals.');
  } catch (error) {
    log('STOP ' + error.message);
    if (!journal.length) throw error;
    for (const op of journal.reverse()) {
      if ('conflict' in op) continue;
      try {
        // A pre-write view cannot prove restoration, even for a VERIFIED
        // operation. Only compensate a stable observation of our own value.
        await observe(op, op.to, 2);
        await issue(op, op.from);
        op.status = 'compensated';
      } catch (failure) {
        op.reason = failure.message;
      }
    }
    // Independently confirm the original snapshot after the reverse pass.
    // A late read never clears an earlier conflict or an uncertain write.
    await pause(3000);
    const unresolved = [];
    for (const p of packages) {
      let current;
      try {
        current = await read(p.name);
      } catch {
        // Keep auditing other packages even when this one is unreadable.
      }
      for (const tag of [target, stage]) {
        const op = journal.find(item => item.name === p.name && item.tag === tag);
        const from = value(p.before, tag);
        const observed = current ? value(current, tag) : 'unreadable';
        if (op?.reason || observed !== from) {
          unresolved.push({
            ...(op ?? { name: p.name, tag, from, status: 'untouched' }),
            observed,
            reason: op?.reason ?? 'Final snapshot not confirmed',
          });
        } else if (op) {
          log('RESTORED ' + JSON.stringify({ ...op, status: 'restored' }));
        }
      }
    }
    for (const op of unresolved) log('UNRESOLVED ' + JSON.stringify(op));
    log(
      `Recovery checks: ${unresolved.length} unresolved across four packages (${journal.length} issued). Audit all four packages.`,
    );
    throw error;
  }
}

export function guard(e, mode, command) {
  context(e, '.github/workflows/promote-npm-dist-tag.yml');
  assert(['plan', 'write'].includes(mode) && ['plan', 'write'].includes(command));
  assert.equal(e.GITHUB_JOB, command);
  if (mode === 'write') {
    assert.equal(e.GITHUB_RUN_ATTEMPT, '1', 'Use a fresh dispatch and approval');
    assert.equal(e.CONFIRM, 'PROMOTE ' + e.BATCH_ID + ' TO ' + e.TARGET_TAG);
  } else {
    assert.equal(command, 'plan');
    assert(!e.CONFIRM);
  }
  if (command === 'write') {
    assert.match(e.APPROVED, /^[0-9a-f]{64}$/);
    assert(e.GITHUB_ACTIONS === 'true' && e.ACTIONS_ID_TOKEN_REQUEST_URL && e.ACTIONS_ID_TOKEN_REQUEST_TOKEN);
  }
}

export function oidcWriter(e, exec) {
  // Empty directory and allowlisted environment. No project, user or global npm credentials.
  const { PATH, RUNNER_TEMP, ACTIONS_ID_TOKEN_REQUEST_URL, ACTIONS_ID_TOKEN_REQUEST_TOKEN } = e;
  const cwd = RUNNER_TEMP + '/promotion';
  const npm = args =>
    exec('npm', args, {
      cwd,
      timeout: 90000,
      encoding: 'utf8',
      stdio: ['ignore', 'pipe', 'pipe'],
      env: {
        PATH,
        HOME: cwd,
        CI: 'true',
        GITHUB_ACTIONS: 'true',
        ACTIONS_ID_TOKEN_REQUEST_URL,
        ACTIONS_ID_TOKEN_REQUEST_TOKEN,
        npm_config_userconfig: cwd + '/user.npmrc',
        npm_config_globalconfig: cwd + '/global.npmrc',
        npm_config_fetch_retries: '0',
        npm_config_registry: NPMJS_REGISTRY + '/',
      },
    });
  assert.equal(npm(['--version']).trim(), '11.21.3');
  return (name, tag, version) =>
    npm(['dist-tag', ...(version === null ? ['rm', name] : ['add', name + '@' + version]), tag]);
}

async function main(command) {
  const { BATCH_ID: batch, TARGET_TAG: target, GITHUB_SHA: tip } = env;
  const local = command === 'plan' && !env.GITHUB_ACTIONS;
  if (!local) {
    guard(env, env.MODE, command);
    assert.equal(execFileSync('git', ['rev-parse', 'HEAD'], { encoding: 'utf8' }).trim(), tip);
    for (const actor of new Set([env.GITHUB_ACTOR, env.GITHUB_TRIGGERING_ACTOR])) {
      const { permission } = github('collaborators/' + encodeURIComponent(actor) + '/permission');
      assert(['write', 'admin', 'maintain'].includes(permission));
    }
  }
  const head = () => github('git/ref/heads/develop').object.sha;
  const baseline = local ? head() : tip;
  const approved = command === 'write' ? env.APPROVED : undefined;
  const plan = await inspect({ batch, target, tip: baseline, approved });
  assert.equal(head(), baseline, 'develop changed. Review a fresh plan.');
  const hash = fingerprint(plan);
  note('Plan SHA-256 ' + hash + '\n\n```json\n' + JSON.stringify(plan, null, 2) + '\n```');
  for (const op of operations(plan)) note('PLAN ' + JSON.stringify(op));
  if (command === 'plan') {
    if (!local) appendFileSync(env.GITHUB_OUTPUT, 'digest=' + hash + '\n');
    return;
  }
  await execute(plan, { read: readTags, change: oidcWriter(env, execFileSync), log: note });
}

if (process.argv[1] === fileURLToPath(import.meta.url)) {
  main(process.argv[2]).catch(error => {
    console.error(error.message);
    process.exitCode = 1;
  });
}
