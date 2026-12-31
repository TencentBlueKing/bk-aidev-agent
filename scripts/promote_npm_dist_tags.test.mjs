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

for (const [tag, stopAfter] of [
  ['beta', 1],
  [stage, 5],
]) {
  for (const fault of ['timeout', 'stale', 'recover', 'external', 'lost rollback', 'audit timeout', 'late drift']) {
    test('verified ' + tag + ' interrupted at next package, rollback: ' + fault, async () => {
      const { io, run, logs, tags, initial, writes } = rehearsal();
      const { read, change } = io;
      // Also exercise a rollback add restoring a previously present beta.
      tags[helper].beta = initial[helper].beta = old;
      let stopped = false;
      let reads = 0;
      let compensations = 0;
      let after = 0;
      io.read = name => {
        if (!stopped && name === chat && writes.length === stopAfter) {
          stopped = true;
          throw new Error('Next package unavailable');
        }
        if (!stopped || name !== helper) return read(name);
        const stale = { ...read(name), [tag]: initial[name][tag] };
        if (!compensations) {
          reads++;
          if (reads === 1 || fault === 'stale') return stale;
          if (fault === 'timeout' || (fault === 'recover' && reads === 2)) throw new Error('Timeout');
          if (fault === 'external') tags[name][tag] = '9.0.0';
        } else {
          after++;
          if (fault === 'lost rollback' && after === 1) return stale;
          if (fault === 'audit timeout' && after > 1) throw new Error('No second confirmation');
          if (fault === 'late drift' && after > 1) tags[name][tag] = '9.0.0';
        }
        return read(name);
      };
      io.change = (name, key, version) => {
        if (stopped && name === helper && key === tag) {
          compensations++;
          if (fault === 'lost rollback') throw new Error('No mutation, lost response');
          change(name, key, version);
          throw new Error('Lost response after mutation');
        }
        change(name, key, version);
      };
      await assert.rejects(run(), /Next package unavailable/);
      const entries = prefix =>
        logs
          .filter(line => line.startsWith(prefix + ' '))
          .map(line => JSON.parse(line.slice(prefix.length + 1)))
          .filter(op => op.name === helper && op.tag === tag);
      assert(reads > 1);
      assert.equal(compensations, ['timeout', 'stale', 'external'].includes(fault) ? 0 : 1);
      for (const other of [chat, ai, docs]) assert.deepEqual(tags[other], initial[other]);
      if (fault === 'recover') {
        assert.deepEqual(tags, initial);
        assert.equal(entries('RESTORED').length, 1);
        assert.equal(entries('UNRESOLVED').length, 0);
      } else {
        assert.equal(entries('RESTORED').length, 0);
        assert.equal(entries('UNRESOLVED').length, 1);
        assert(!logs.at(-1).includes('0 unresolved'));
        if (['external', 'late drift'].includes(fault)) assert.equal(tags[helper][tag], '9.0.0');
      }
    });
  }
}

for (const fault of ['ai drift', 'docs drift', 'missing target', 'stage drift', 'missing stage', 'timeout']) {
  test('whole batch checked before any stage removal: ' + fault, async () => {
    const { plan, io, run, tags, writes, initial } = rehearsal();
    const { change, read } = io;
    const skipDocs = fault !== 'ai drift';
    if (skipDocs) tags[docs].beta = initial[docs].beta = plan.packages[3].version;
    const adds = skipDocs ? 3 : 4;
    io.change = (...args) => {
      change(...args);
      if (writes.length !== adds) return;
      if (fault === 'ai drift') tags[ai].beta = '9.0.0';
      if (fault === 'docs drift') tags[docs].beta = '9.0.0';
      if (fault === 'missing target') delete tags[docs].beta;
      if (fault === 'stage drift') tags[docs][stage] = '9.0.0';
      if (fault === 'missing stage') delete tags[docs][stage];
    };
    io.read = name => {
      if (fault === 'timeout' && name === docs && writes.length >= adds) throw new Error('Timeout');
      return read(name);
    };
    await assert.rejects(run());
    assert(!writes.some(([, key]) => key === stage));
    assert.deepEqual(tags[helper], initial[helper]);
    assert.deepEqual(tags[chat], initial[chat]);
    if (fault === 'ai drift') assert.equal(tags[ai].beta, '9.0.0');
    if (skipDocs) assert(!writes.some(([name]) => name === docs));
  });
}

test('a conflict seen at the batch check survives stale rollback reads', async () => {
  const { io, run, writes, logs, tags, plan } = rehearsal();
  const { change, read } = io;
  let seen = false;
  io.change = (...args) => {
    change(...args);
    if (writes.length === 4) tags[ai].beta = '9.0.0';
  };
  io.read = name => {
    if (name === ai && writes.length >= 4) {
      if (seen) return { ...read(ai), beta: plan.packages[2].version };
      seen = true;
    }
    return read(name);
  };
  await assert.rejects(run(), /Target drift/);
  assert.equal(tags[ai].beta, '9.0.0');
  assert.equal(writes.filter(([name]) => name === ai).length, 1);
  assert(logs.some(line => line.startsWith('UNRESOLVED') && line.includes(ai) && line.includes('9.0.0')));
});

test('target drift during first removal stops cleanup and restores only the removed stage', async () => {
  const { io, run, tags, writes, initial } = rehearsal();
  const { change } = io;
  io.change = (...args) => {
    change(...args);
    if (writes.length === 5) tags[helper].beta = '9.0.0';
  };
  await assert.rejects(run(), /Target drift during cleanup/);
  assert.deepEqual(
    writes.filter(([, tag]) => tag === stage),
    [
      [helper, stage, null],
      [helper, stage, initial[helper][stage]],
    ],
  );
  assert.equal(tags[helper].beta, '9.0.0');
  for (const name of [chat, ai, docs]) assert.deepEqual(tags[name], initial[name]);
});

test('all targets skipped: batch gate and immediate per-package check both precede cleanup', async () => {
  const { io, run, writes, tags, plan } = rehearsal();
  for (const p of plan.packages) tags[p.name].beta = p.before.beta = p.version;
  const { read } = io;
  const reads = [];
  io.read = name => {
    const current = read(name);
    reads.push(name);
    if (reads.length === 8) delete tags[helper][stage];
    return current;
  };
  await assert.rejects(run(), /Stage drift/);
  assert.deepEqual(reads, [...names, ...names, helper]);
  assert.deepEqual(writes, []);
});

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

function assertConflicts(logs, expected) {
  const events = label =>
    logs.filter(line => line.startsWith(label + ' ')).map(line => JSON.parse(line.slice(label.length + 1)));
  const pending = events('UNRESOLVED');
  assert.deepEqual(
    pending.map(op => [op.name, op.tag, op.conflict]),
    expected,
  );
  for (const [name, tag] of expected) {
    assert(!events('RESTORED').some(op => op.name === name && op.tag === tag));
  }
  assert(!logs.at(-1).includes('0 unresolved'));
}

const foreign = '3.2.0-beta.9';

for (const lag of [false, true]) {
  test('add sees a foreign stage before stale clean reads, target visibility lag=' + lag, async () => {
    const { io, tags, initial, writes, logs, run } = rehearsal();
    const { read, change } = io;
    let seen = false;
    io.change = (...args) => {
      change(...args);
      if (writes.length === 1) tags[helper][stage] = foreign;
    };
    io.read = name => {
      if (name !== helper || !writes.length) return read(name);
      if (seen) return { ...read(name), [stage]: initial[name][stage] };
      seen = true;
      return lag ? { ...initial[name], [stage]: foreign } : read(name);
    };
    await assert.rejects(run(), /Stage drift/);
    assert.deepEqual(writes, [
      [helper, 'beta', initial[helper][stage]],
      [helper, 'beta', null],
    ]);
    assert.deepEqual(tags, { ...initial, [helper]: { ...initial[helper], [stage]: foreign } });
    assertConflicts(logs, [[helper, stage, foreign]]);
  });
}

for (const tag of ['beta', stage]) {
  test('skipped docs ' + tag + ' drift survives stale final audit', async () => {
    const { io, tags, initial, writes, logs, run } = rehearsal();
    tags[docs].beta = initial[docs].beta = initial[docs][stage];
    const { read, change } = io;
    io.change = (...args) => {
      change(...args);
      if (writes.length === 2) tags[docs][tag] = '3.2.1-beta.4';
    };
    io.read = name => (name === docs && writes.length > 3 ? initial[name] : read(name));
    await assert.rejects(run(), /drift/);
    assert(!writes.some(([name, key]) => name === docs || key === stage));
    assert.deepEqual(tags, { ...initial, [docs]: { ...initial[docs], [tag]: '3.2.1-beta.4' } });
    assertConflicts(logs, [[docs, tag, '3.2.1-beta.4']]);
  });
}

test('rm awaiting visibility stops on the first target conflict and only restores owned tags', async () => {
  const { io, tags, initial, writes, logs, run } = rehearsal();
  const { read, change } = io;
  let seen = false;
  io.change = (...args) => {
    change(...args);
    if (writes.length === 5) tags[helper].beta = foreign;
  };
  io.read = name => {
    if (name !== helper || writes.length < 5) return read(name);
    if (seen) return { ...read(name), beta: initial[name][stage] };
    seen = true;
    return { ...read(name), [stage]: initial[name][stage] };
  };
  await assert.rejects(run(), /Target drift during cleanup/);
  assert.deepEqual(
    writes.filter(([, key]) => key === stage),
    [
      [helper, stage, null],
      [helper, stage, initial[helper][stage]],
    ],
  );
  assert.deepEqual(tags, { ...initial, [helper]: { ...initial[helper], beta: foreign } });
  assertConflicts(logs, [[helper, 'beta', foreign]]);
});

test('a missing unissued stage seen only during compensation stays unresolved', async () => {
  const { io, tags, initial, writes, logs, run } = rehearsal();
  const { read } = io;
  let stopped = false;
  io.read = name => {
    if (writes.length === 1 && name === chat) {
      stopped = true;
      delete tags[helper][stage];
      throw new Error('Stop before chat');
    }
    if (stopped && name === helper && writes.length > 1) return initial[name];
    return read(name);
  };
  await assert.rejects(run(), /Stop before chat/);
  assert.deepEqual(writes, [
    [helper, 'beta', initial[helper][stage]],
    [helper, 'beta', null],
  ]);
  const expected = structuredClone(initial);
  delete expected[helper][stage];
  assert.deepEqual(tags, expected);
  assertConflicts(logs, [[helper, stage, null]]);
});

for (const phase of ['preflight', 'final verification']) {
  test(phase + ' records both conflicts even with no target add', async () => {
    const { io, tags, initial, writes, logs, run } = rehearsal();
    for (const name of names) tags[name].beta = initial[name].beta = initial[name][stage];
    const { read } = io;
    let seen = false;
    io.read = name => {
      if (name !== helper || (phase === 'final verification' && writes.length < 4)) return read(name);
      if (seen) return { beta: initial[name].beta };
      seen = true;
      tags[name].beta = foreign;
      tags[name][stage] = old;
      return read(name);
    };
    await assert.rejects(run());
    assert.equal(writes.length, phase === 'preflight' ? 0 : 7);
    assert.deepEqual(tags, { ...initial, [helper]: { ...initial[helper], beta: foreign, [stage]: old } });
    assertConflicts(logs, [
      [helper, 'beta', foreign],
      [helper, stage, old],
    ]);
  });
}

test('old values of the in-flight tag alone do not block normal add or cleanup', async () => {
  const { io, tags, initial, writes, logs, run, plan } = rehearsal();
  const { read, change } = io;
  let prior;
  io.change = (...args) => {
    prior = read(args[0]);
    change(...args);
  };
  io.read = name => {
    const snapshot = prior ?? read(name);
    prior = undefined;
    return snapshot;
  };
  await run();
  assert.deepEqual(
    writes,
    operations(plan).map(op => [op.name, op.tag, op.to]),
  );
  assert(!logs.some(line => line.startsWith('UNRESOLVED')));
  for (const name of names) {
    const expected = { ...initial[name], beta: initial[name][stage] };
    delete expected[stage];
    assert.deepEqual(tags[name], expected);
  }
});
