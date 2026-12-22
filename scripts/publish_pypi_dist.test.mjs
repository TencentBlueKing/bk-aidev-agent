#!/usr/bin/env node
import assert from 'node:assert/strict';
import test from 'node:test';

import { planPypiPublish, publishPypiDist } from './publish_pypi_dist.mjs';
import { createHash } from 'node:crypto';
import { mkdtempSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import path from 'node:path';

const sha = data => createHash('sha256').update(data).digest('hex');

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
  assert.deepEqual(partial.toUpload.map(f => f.filename), [localFiles[1].filename]);

  const mismatch = planPypiPublish({
    localFiles,
    remoteFiles: [{ filename: localFiles[0].filename, sha256: 'bad' }],
  });
  assert.match(mismatch.errors.join('; '), /sha256 不一致/);
});

test('publishPypiDist：已存在全部匹配时不上传；缺失时只上传缺失文件并轮询校验', async () => {
  const dir = mkdtempSync(path.join(tmpdir(), 'pypi-dist-'));
  const whl = 'aidev_ai_blueking-3.2.0b9-py3-none-any.whl';
  const tar = 'aidev_ai_blueking-3.2.0b9.tar.gz';
  writeFileSync(path.join(dir, whl), 'whl');
  writeFileSync(path.join(dir, tar), 'tar');
  let remote = [{ filename: whl, digests: { sha256: sha('whl') } }];
  const fetchImpl = async () => ({
    status: 200,
    ok: true,
    json: async () => ({ urls: remote }),
  });
  const uploaded = [];
  const res = await publishPypiDist({
    version: '3.2.0b9',
    distDir: dir,
    token: 't',
    fetchImpl,
    verifyWaitSeconds: 5,
    retryIntervalSeconds: 0,
    spawnPublish: args => {
      uploaded.push(...args.slice(1));
      remote = [
        { filename: whl, digests: { sha256: sha('whl') } },
        { filename: tar, digests: { sha256: sha('tar') } },
      ];
    },
  });
  assert.equal(res.uploaded, true);
  assert.equal(uploaded.length, 1);
  assert.match(uploaded[0], /\.tar\.gz$/);
});

test('publishPypiDist：部分上传中断后重试只补缺失文件（复用同一 dist 目录与清单）', async () => {
  const dir = mkdtempSync(path.join(tmpdir(), 'pypi-dist-partial-'));
  const whl = 'aidev_ai_blueking-3.2.0b9-py3-none-any.whl';
  const tar = 'aidev_ai_blueking-3.2.0b9.tar.gz';
  writeFileSync(path.join(dir, whl), 'whl');
  writeFileSync(path.join(dir, tar), 'tar');
  const manifestPath = path.join(dir, 'manifest.json');
  writeFileSync(
    manifestPath,
    JSON.stringify({
      files: [
        { filename: whl, sha256: sha('whl') },
        { filename: tar, sha256: sha('tar') },
      ],
    }),
  );
  let remote = [];
  const fetchImpl = async () => ({ status: 200, ok: true, json: async () => ({ urls: remote }) });
  const uploads = [];
  // 第一次：只写入了 whl 就失败/超时
  await assert.rejects(
    publishPypiDist({
      version: '3.2.0b9',
      distDir: dir,
      manifestPath,
      token: 't',
      fetchImpl,
      verifyWaitSeconds: 0,
      retryIntervalSeconds: 0,
      spawnPublish: args => {
        uploads.push([...args.slice(1)]);
        remote = [{ filename: whl, digests: { sha256: sha('whl') } }];
      },
    }),
    /仍缺少\/不一致/,
  );
  // 重试：只上传 tar
  const res = await publishPypiDist({
    version: '3.2.0b9',
    distDir: dir,
    manifestPath,
    token: 't',
    fetchImpl,
    verifyWaitSeconds: 1,
    retryIntervalSeconds: 0,
    spawnPublish: args => {
      uploads.push([...args.slice(1)]);
      remote = [
        { filename: whl, digests: { sha256: sha('whl') } },
        { filename: tar, digests: { sha256: sha('tar') } },
      ];
    },
  });
  assert.equal(res.uploaded, true);
  assert.equal(uploads.length, 2);
  assert.equal(uploads[1].length, 1);
  assert.match(uploads[1][0], /\.tar\.gz$/);
});

test('publishPypiDist：全量上传后回读超时，重试复用原产物且不重复上传', async () => {
  const dir = mkdtempSync(path.join(tmpdir(), 'pypi-dist-readback-'));
  const whl = 'aidev_ai_blueking-3.2.0b9-py3-none-any.whl';
  const tar = 'aidev_ai_blueking-3.2.0b9.tar.gz';
  writeFileSync(path.join(dir, whl), 'whl');
  writeFileSync(path.join(dir, tar), 'tar');
  let remote = [];
  let readbackVisible = false;
  let spawnCount = 0;
  const fetchImpl = async () => ({
    status: 200,
    ok: true,
    json: async () => ({ urls: readbackVisible ? remote : [] }),
  });
  await assert.rejects(
    publishPypiDist({
      version: '3.2.0b9',
      distDir: dir,
      token: 't',
      fetchImpl,
      verifyWaitSeconds: 0,
      retryIntervalSeconds: 0,
      spawnPublish: () => {
        spawnCount += 1;
        remote = [
          { filename: whl, digests: { sha256: sha('whl') } },
          { filename: tar, digests: { sha256: sha('tar') } },
        ];
      },
    }),
    /仍缺少\/不一致/,
  );
  readbackVisible = true;
  const res = await publishPypiDist({
    version: '3.2.0b9',
    distDir: dir,
    token: 't',
    fetchImpl,
    verifyWaitSeconds: 1,
    retryIntervalSeconds: 0,
    spawnPublish: () => {
      throw new Error('重试不应重新上传或重新构建');
    },
  });
  assert.equal(res.uploaded, false);
  assert.equal(spawnCount, 1);
});

test('publishPypiDist：构建清单 sha256 不一致拒绝（候选/产物被替换）', async () => {
  const dir = mkdtempSync(path.join(tmpdir(), 'pypi-dist-manifest-'));
  const whl = 'aidev_ai_blueking-3.2.0b9-py3-none-any.whl';
  writeFileSync(path.join(dir, whl), 'whl');
  const manifestPath = path.join(dir, 'manifest.json');
  writeFileSync(manifestPath, JSON.stringify({ files: [{ filename: whl, sha256: 'bad' }] }));
  await assert.rejects(
    publishPypiDist({
      version: '3.2.0b9',
      distDir: dir,
      manifestPath,
      token: 't',
      fetchImpl: async () => ({ status: 200, ok: true, json: async () => ({ urls: [] }) }),
    }),
    /与构建清单不一致/,
  );
});
