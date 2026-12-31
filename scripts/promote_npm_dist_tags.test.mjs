import assert from 'node:assert/strict';
import test from 'node:test';
import { sdk } from './frontend-batch.mjs';
import { execute, guard, oidcWriter, operations } from './promote_npm_dist_tags.mjs';

const batch = '12345';
const stage = 'rel-' + batch + '-stage';
const old = '3.2.0-beta.8';
const names = [...sdk, 'ai-blueking-docs'];
const [helper, chat, ai, docs] = names;

test('pinned CLI receives only isolated OIDC settings and exact add/rm arguments', () => {
  const e = {
    RUNNER_TEMP: '/mock',
    PATH: '/mock/bin',
    ACTIONS_ID_TOKEN_REQUEST_URL: 'mock',
    ACTIONS_ID_TOKEN_REQUEST_TOKEN: 'mock',
    GH_TOKEN: 'ignored',
    NODE_AUTH_TOKEN: 'ignored',
    NPM_ID_TOKEN: 'ignored',
    npm_config_registry: 'ignored',
    NPM_BIN: 'ignored',
  };
  assert.throws(() => oidcWriter(e, () => '11.21.2'));
  const calls = [];
  const change = oidcWriter(e, (file, args, options) => {
    assert.equal(file, 'npm');
    assert.equal(options.cwd, '/mock/promotion');
    assert(!Object.values(options.env).includes('ignored'));
    assert.equal(options.env.npm_config_registry, 'https://registry.npmjs.org/');
    assert.equal(options.env.npm_config_fetch_retries, '0');
    assert.equal(options.env.ACTIONS_ID_TOKEN_REQUEST_TOKEN, 'mock');
    calls.push(args);
    return '11.21.3';
  });
  change(helper, 'beta', old);
  change(docs, stage, null);
  assert.deepEqual(calls, [
    ['--version'],
    ['dist-tag', 'add', helper + '@' + old, 'beta'],
    ['dist-tag', 'rm', docs, stage],
  ]);
});

function rehearsal() {
  const packages = names.map(name => {
    const version = name === docs ? '3.2.1-beta.6' : '3.2.0-beta.11';
    return {
      name,
      version,
      before: {
        ...(name === helper ? {} : { beta: old }),
        latest: '3.1.4',
        dev: '3.3.1',
        'rel-987-stage': old,
        [stage]: version,
      },
    };
  });
  const plan = { packages, target: 'beta', stage };
  const initial = Object.fromEntries(packages.map(p => [p.name, p.before]));
  const tags = structuredClone(initial);
  const writes = [];
  const logs = [];
  const io = {
    pause: async () => {},
    log: message => logs.push(message),
    read(name) {
      return { ...tags[name] };
    },
    change(name, tag, version) {
      writes.push([name, tag, version]);
      if (version === null) delete tags[name][tag];
      else tags[name][tag] = version;
    },
  };
  return { plan, initial, tags, writes, io, logs, run: () => execute(plan, io) };
}

test('write requires exact confirmation, upstream context, fresh attempt, plan and OIDC job', () => {
  const repo = 'TencentBlueKing/bk-aidev-agent';
  const e = {
    GITHUB_REPOSITORY: repo,
    GITHUB_REF: 'refs/heads/develop',
    GITHUB_EVENT_NAME: 'workflow_dispatch',
    GITHUB_WORKFLOW_REF: repo + '/.github/workflows/promote-npm-dist-tag.yml@refs/heads/develop',
    GITHUB_SHA: 'a'.repeat(40),
    GITHUB_WORKFLOW_SHA: 'a'.repeat(40),
    GITHUB_RUN_ATTEMPT: '1',
    BATCH_ID: batch,
    TARGET_TAG: 'beta',
    CONFIRM: 'PROMOTE ' + batch + ' TO beta',
    GITHUB_JOB: 'write',
    GITHUB_ACTIONS: 'true',
    APPROVED: 'b'.repeat(64),
    ACTIONS_ID_TOKEN_REQUEST_URL: 'mock',
    ACTIONS_ID_TOKEN_REQUEST_TOKEN: 'mock',
  };
  guard(e, 'write', 'write');
  guard({ ...e, GITHUB_JOB: 'plan', CONFIRM: '', APPROVED: '' }, 'plan', 'plan');
  assert.throws(() => guard(e, 'plan', 'write'));
  for (const key of Object.keys(e)) assert.throws(() => guard({ ...e, [key]: '' }, 'write', 'write'), key);
  assert.throws(() => guard({ ...e, GITHUB_RUN_ATTEMPT: '2' }, 'write', 'write'));
});

test('plan order matches all adds, then all removes. Preserve preexisting targets and external tags', async () => {
  const { plan, tags, io, run, writes, logs } = rehearsal();
  tags[helper].beta = plan.packages[0].before.beta = plan.packages[0].version;
  const expected = operations(plan);
  assert.deepEqual(writes, []);
  const change = io.change;
  io.change = (...args) => {
    change(...args);
    tags[chat].dev = '3.3.2';
  };
  await run();
  assert.deepEqual(
    writes,
    expected.map(op => [op.name, op.tag, op.to]),
  );
  assert.deepEqual(
    writes.map(w => w[1]),
    ['beta', 'beta', 'beta', stage, stage, stage, stage],
  );
  for (const { name, version } of plan.packages) {
    assert.equal(tags[name].beta, version);
    assert.equal(tags[name][stage], undefined);
    assert.equal(tags[name]['rel-987-stage'], old);
  }
  assert.equal(tags[chat].dev, '3.3.2');
  assert(logs.some(line => line.includes('externally')));
});

for (const [operation, index] of [
  ['add', 2],
  ['rm', 6],
]) {
  test(operation + ' response lost after mutation and transient read errors: verify without reissuing', async () => {
    const { run, writes, io, logs } = rehearsal();
    const { read, change } = io;
    let failures = 0;
    io.change = (...args) => {
      change(...args);
      if (writes.length === index) {
        failures = 2;
        throw new Error('Lost response');
      }
    };
    io.read = name => {
      if (failures-- > 0) throw new Error('Timeout');
      return read(name);
    };
    await run();
    assert.equal(writes.length, 8);
    assert(logs.some(line => line.includes('No success response')));
  });

  for (const fault of ['recover', 'unreadable', 'old', 'foreign', 'rollback timeout', 'rollback response lost']) {
    test(operation + ' applied, stale read then consecutive timeouts, rollback: ' + fault, async () => {
      const { run, tags, writes, io, logs, initial } = rehearsal();
      const { read, change } = io;
      let count = 0;
      let stale;
      let reverted = false;
      io.change = (...args) => {
        const before = read(args[0]);
        change(...args);
        if (writes.length === index) {
          stale = before;
          throw new Error('Lost response');
        }
        if (writes.length === index + 1 && args[0] === chat) {
          reverted = true;
          throw new Error('Rollback response lost');
        }
      };
      io.read = name => {
        if (!stale || name !== chat) return read(name);
        count++;
        if (count === 1) return stale;
        if (count <= 6 || fault === 'unreadable' || (fault === 'rollback timeout' && reverted))
          throw new Error('Timeout');
        if (fault === 'old') return stale;
        if (fault === 'foreign') tags[chat][operation === 'add' ? 'beta' : stage] = '8.0.0';
        return read(name);
      };
      await assert.rejects(run(), /Unconfirmed/);
      const unresolved = logs.filter(line => line.startsWith('UNRESOLVED'));
      assert.deepEqual(tags[helper], initial[helper]);
      assert.deepEqual(tags[ai], initial[ai]);
      assert.deepEqual(tags[docs], initial[docs]);
      if (['recover', 'rollback response lost'].includes(fault)) {
        assert.deepEqual(tags, initial);
        assert.deepEqual(unresolved, []);
        assert(reverted);
      } else {
        assert(unresolved.some(line => line.includes(chat) && line.includes(operation === 'add' ? 'beta' : stage)));
        if (fault === 'foreign') assert.equal(tags[chat][operation === 'add' ? 'beta' : stage], '8.0.0');
      }
    });
  }

  test(operation + ' failure before mutation: reverse completed items and keep uncertain item open', async () => {
    const { run, io, tags, initial, logs, writes } = rehearsal();
    const { change } = io;
    let issued = 0;
    io.change = (...args) => {
      if (++issued === index) throw new Error('Timeout');
      change(...args);
    };
    await assert.rejects(run(), /Unconfirmed/);
    assert.deepEqual(tags, initial);
    assert.deepEqual(
      writes.slice(index - 1).map(w => w.slice(0, 2)),
      writes
        .slice(0, index - 1)
        .reverse()
        .map(w => w.slice(0, 2)),
    );
    assert.equal(logs.filter(line => line.startsWith('UNRESOLVED')).length, 1);
  });
}

test('cancellation after each add: fresh plan skips existing targets and never rolls them back', async () => {
  for (let count = 1; count <= 4; count++) {
    const { plan, io, run, writes, tags } = rehearsal();
    for (const op of operations(plan).slice(0, count)) tags[op.name][op.tag] = op.to;
    const snapshot = structuredClone(tags);
    for (const pkg of plan.packages) pkg.before = { ...snapshot[pkg.name] };
    const { change } = io;
    io.change = (name, tag, version) => {
      if (name === docs && tag === stage) throw new Error('Stop cleanup');
      change(name, tag, version);
    };
    await assert.rejects(run());
    assert.deepEqual(tags, snapshot);
    assert(!writes.some(([name, tag]) => tag === 'beta' && names.indexOf(name) < count));
  }
});

test('changed snapshots and post-write drift never overwrite external values', async () => {
  const a = rehearsal();
  delete a.tags[docs][stage];
  await assert.rejects(a.run(), /Snapshot changed/);
  assert.deepEqual(a.writes, []);
  const b = rehearsal();
  const { change } = b.io;
  b.io.change = (...args) => {
    change(...args);
    if (b.writes.length === 2) {
      b.tags[helper].beta = '9.0.0';
      b.tags[ai][stage] = '7.0.0';
    }
  };
  await assert.rejects(b.run(), /Stage drift/);
  assert.equal(b.tags[helper].beta, '9.0.0');
  assert.equal(b.tags[ai][stage], '7.0.0');
  assert.deepEqual(b.tags[chat], b.initial[chat]);
  assert(b.logs.some(line => line.startsWith('UNRESOLVED') && line.includes(helper)));
  const c = rehearsal();
  const mutate = c.io.change;
  c.io.change = (...args) => {
    mutate(...args);
    if (c.writes.length === 8) c.tags[helper].beta = '9.0.0';
  };
  await assert.rejects(c.run());
  assert.equal(c.tags[helper].beta, '9.0.0');
  assert(c.logs.some(line => line.startsWith('UNRESOLVED') && line.includes(helper)));
});
