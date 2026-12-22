#!/usr/bin/env node
import assert from 'node:assert/strict';
import test from 'node:test';

import { planPypiPublish, publishPypiDist } from './publish_pypi_dist.mjs';
import { createHash } from 'node:crypto';
import { mkdirSync, mkdtempSync, readFileSync, readdirSync, renameSync, rmSync, writeFileSync } from 'node:fs';
import { execFileSync } from 'node:child_process';
import { tmpdir } from 'node:os';
import path from 'node:path';

const sha = (data) => createHash('sha256').update(data).digest('hex');

test('planPypiPublish：已存在同摘要跳过、缺失补齐、不同摘要拒绝', () => {
  const localFiles = [
    { filename: 'aidev_ai_blueking-3.2.0b9-py3-none-any.whl', sha256: sha('whl') },
    { filename: 'aidev_ai_blueking-3.2.0b9.tar.gz', sha256: sha('tar') },
  ];
  const all = planPypiPublish({
    localFiles,
    remoteFiles: [
      { filename: localFiles[0].filename, digests: { sha256: localFiles[0].sha256 } },
      { filename: localFiles[1].filename, digests: { sha256: localFiles[1].sha256 } },
    ],
  });
  assert.deepEqual(all.errors, []);
  assert.equal(all.toUpload.length, 0);

  const partial = planPypiPublish({
    localFiles,
    remoteFiles: [{ filename: localFiles[0].filename, sha256: localFiles[0].sha256 }],
  });
  assert.deepEqual(partial.errors, []);
  assert.deepEqual(
    partial.toUpload.map((f) => f.filename),
    [localFiles[1].filename],
  );

  const mismatch = planPypiPublish({
    localFiles,
    remoteFiles: [{ filename: localFiles[0].filename, sha256: 'bad' }],
  });
  assert.match(mismatch.errors.join('; '), /sha256 不一致/);
});

const version = '3.2.0b9';
const prefix = 'aidev_ai_blueking-' + version;
const whl = prefix + '-py3-none-any.whl';
const tar = prefix + '.tar.gz';
const token = 'mock-credential';

function fixture(t) {
  const root = mkdtempSync(path.join(tmpdir(), 'pypi-dist-'));
  t.after(() => rmSync(root, { recursive: true, force: true }));
  const receipts = { dir: path.join(root, 'receipts'), sha: 'a'.repeat(40), run: '12', batch: '1234' };
  const current = path.join(receipts.dir, 'current');
  const manifestPath = path.join(root, 'manifest.json');
  for (const name of [prefix + '.dist-info/METADATA', prefix + '/PKG-INFO']) {
    mkdirSync(path.dirname(path.join(root, name)), { recursive: true });
    writeFileSync(
      path.join(root, name),
      [
        'Metadata-Version: 2.1',
        'Name: aidev-ai-blueking',
        'Version: ' + version,
        'Summary: 小鲸静态资源包',
        'Requires-Python: <4,>=3.11.9',
        'Requires-Dist: django<5',
        'Requires-Dist: aidev-agent>=3',
        'Description-Content-Type: text/markdown',
        '',
        '# readme',
      ].join('\n'),
    );
  }
  execFileSync('zip', ['-q', whl, prefix + '.dist-info/METADATA'], { cwd: root });
  execFileSync('tar', ['-czf', tar, prefix + '/PKG-INFO'], { cwd: root });
  const files = [whl, tar].map((filename) => ({ filename, sha256: sha(readFileSync(path.join(root, filename))) }));
  writeFileSync(manifestPath, JSON.stringify({ version, files }));
  const requests = [];
  const remote = [];
  const submit = async (item) => {
    remote.push(item);
    return new Response('');
  };
  const publish = (post = submit, extra = {}) =>
    publishPypiDist({
      version,
      distDir: root,
      manifestPath,
      receipts,
      token,
      verifyWaitSeconds: 0,
      fetchImpl: async (url, opts) => {
        if (opts.method !== 'POST') {
          assert.equal(url, 'https://pypi.org/pypi/aidev-ai-blueking/3.2.0b9/json');
          assert.equal(opts.headers, undefined);
          return Response.json({ urls: remote });
        }
        assert.equal(url, 'https://upload.pypi.org/legacy/');
        assert.equal(opts.redirect, 'error');
        assert.equal(opts.headers.authorization, 'Basic ' + Buffer.from('__token__:' + token).toString('base64'));
        const form = opts.body;
        const content = form.get('content');
        const digest = sha(Buffer.from(await content.arrayBuffer()));
        assert.equal(digest, form.get('sha256_digest'));
        assert.equal(form.get(':action'), 'file_upload');
        assert.equal(form.get('version'), version);
        assert.deepEqual(form.getAll('requires_dist'), ['django<5', 'aidev-agent>=3']);
        assert.equal(form.get('description'), '# readme');
        assert.equal(form.get('filetype'), content.name === whl ? 'bdist_wheel' : 'sdist');
        assert.equal(form.get('pyversion'), content.name === whl ? 'py3' : 'source');
        const item = { filename: content.name, digests: { sha256: digest }, comment_text: form.get('comment') };
        requests.push(item);
        return post(item);
      },
      ...extra,
    });
  const restore = (attempt) => renameSync(current, path.join(receipts.dir, 'pypi-receipts-' + attempt));
  const records = () => readdirSync(current).filter((name) => name.endsWith('.json'));
  return { root, receipts, files, requests, remote, publish, restore, records, submit };
}

test('multipart upload confirms unique per-file markers and never resends proven files', async (t) => {
  const { publish, restore, requests, records, remote } = fixture(t);
  assert.equal((await publish()).uploaded, true);
  assert.deepEqual(
    requests.map((r) => r.filename),
    [whl, tar],
  );
  assert.equal(new Set(requests.map((r) => r.comment_text)).size, 2);
  assert.deepEqual(records(), [whl + '.json', tar + '.json']);
  restore(1);
  assert.equal((await publish()).uploaded, false);
  remote[0].comment_text = 'other';
  await assert.rejects(publish(), /Unproven/);
  assert.equal(requests.length, 2);
});

test('partial failure only retries the missing file from this run and original manifest', async (t) => {
  const { publish, restore, requests, records, remote, submit, receipts, root } = fixture(t);
  await assert.rejects(
    publish((item) => (item.filename === whl ? submit(item) : new Response('denied', { status: 403 }))),
    /403/,
  );
  assert.deepEqual(records(), [whl + '.json']);
  restore(1);
  await assert.rejects(publish(submit, { receipts: { ...receipts, run: '999' } }), /Invalid PyPI receipt/);
  const digest = remote[0].digests.sha256;
  remote[0].digests.sha256 = 'bad';
  await assert.rejects(publish(), /sha256 不一致/);
  remote[0].digests.sha256 = digest;
  await publish();
  assert.deepEqual(
    requests.map((r) => r.filename),
    [whl, tar, tar],
  );
  writeFileSync(path.join(root, tar), 'replacement');
  await assert.rejects(publish(), /与构建清单不一致/);
});

test('a 200 duplicate in the gap after preflight never issues a receipt', async (t) => {
  const { publish, restore, requests, records, remote } = fixture(t);
  await assert.rejects(
    publish((item) => {
      remote.push({ ...item, comment_text: 'other-upload' });
      return new Response('', { status: 200 });
    }),
    /Unproven/,
  );
  assert.deepEqual(records(), []);
  restore(1);
  await assert.rejects(publish(), /Unproven/);
  assert.equal(requests.length, 1);
});

test('lost response blocks replay even on stale registry reads, with no credential disclosure', async (t) => {
  const { publish, restore, requests, records, remote } = fixture(t);
  await assert.rejects(
    publish((item) => {
      remote.push(item);
      throw new Error(token);
    }),
    (error) => !error.message.includes(token) && /response lost/.test(error.message),
  );
  assert.deepEqual(records(), []);
  restore(1);
  remote.length = 0;
  await assert.rejects(publish(), /Unconfirmed/);
  assert.equal(requests.length, 1);
});

test('confirmed response plus delayed visibility resumes verification before the next POST', async (t) => {
  const { publish, restore, requests, records, remote } = fixture(t);
  await assert.rejects(
    publish(() => new Response('')),
    /timed out/,
  );
  assert.deepEqual(records(), []);
  restore(1);
  remote.push(requests[0]);
  await publish();
  assert.deepEqual(
    requests.map((r) => r.filename),
    [whl, tar],
  );
  assert.deepEqual(records(), [whl + '.json', tar + '.json']);
  restore(2);
  assert.equal((await publish()).uploaded, false);
});

test('reject existing files without receipts, extra remote files, redirects and explicit duplicate errors', async (t) => {
  const { publish, requests, remote, files, records } = fixture(t);
  remote.push(files[0]);
  await assert.rejects(publish(), /Unproven/);
  remote.push({ filename: 'other' });
  await assert.rejects(publish(), /Unexpected/);
  assert.equal(requests.length, 0);
  remote.length = 0;
  for (const status of [400, 302]) {
    await assert.rejects(
      publish(() => new Response(token, { status })),
      new RegExp('HTTP ' + status),
    );
    assert.deepEqual(records(), []);
  }
});
