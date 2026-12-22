#!/usr/bin/env node
/**
 * 幂等地发布 aidev-ai-blueking 到 PyPI：
 * - 计算本地 dist 下 wheel / sdist 的 sha256；
 * - 查询 PyPI 上该版本已存在的文件：同名同摘要视为已上传，同名不同摘要直接失败（不覆盖、不复用同版本号）；
 * - 只上传缺失文件（`uv publish <missing...>`，token 走 UV_PUBLISH_TOKEN 环境变量）；
 * - 上传后轮询 PyPI JSON API，直到本地所有文件都存在且 sha256 一致。
 *
 * 环境变量：PACKAGE_NAME（默认 aidev-ai-blueking）PYPI_VERSION DIST_DIR PYPI_TOKEN
 *          [PYPI_API_URL=https://pypi.org] [VERIFY_WAIT_SECONDS=300] [RETRY_INTERVAL_SECONDS=5]
 */
import { execFileSync } from 'node:child_process';
import { createHash } from 'node:crypto';
import { existsSync, mkdirSync, readdirSync, readFileSync, writeFileSync } from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

export function planPypiPublish({ localFiles, remoteFiles }) {
  const errors = [];
  const remoteByName = new Map((remoteFiles || []).map((file) => [file.filename, file]));
  const toUpload = [];
  if (
    remoteByName.size !== remoteFiles?.length ||
    [...remoteByName.keys()].some((name) => !localFiles.some((f) => f.filename === name))
  ) {
    errors.push('Unexpected or duplicate files on PyPI');
  }
  for (const local of localFiles) {
    const remote = remoteByName.get(local.filename);
    if (!remote) {
      toUpload.push(local);
      continue;
    }
    const remoteSha = remote.sha256 || remote.digests?.sha256;
    if (remoteSha !== local.sha256) {
      errors.push(
        `${local.filename} 已存在于 PyPI 但 sha256 不一致（线上 ${remoteSha}，本地 ${local.sha256}）；禁止覆盖，请换新版本号`,
      );
    }
  }
  return { errors, toUpload };
}

const sleep = (seconds) =>
  new Promise((resolve) => {
    setTimeout(resolve, Math.max(0, seconds) * 1000);
  });

const fetchPypiUrls = async ({ apiUrl, packageName, version, fetchImpl = fetch }) => {
  const url = `${apiUrl.replace(/\/+$/, '')}/pypi/${encodeURIComponent(packageName)}/${encodeURIComponent(version)}/json`;
  for (let attempt = 1; attempt <= 4; attempt += 1) {
    try {
      const res = await fetchImpl(url, { signal: AbortSignal.timeout(20_000) });
      if (res.status === 404) return [];
      if (res.ok) {
        const json = await res.json();
        if (!Array.isArray(json.urls)) throw new Error('Invalid PyPI response');
        return json.urls;
      }
      if (res.status === 429 || (res.status >= 500 && res.status <= 599)) {
        if (attempt < 4) {
          await sleep(2);
          continue;
        }
      }
      throw new Error(`GET ${url} HTTP ${res.status}`);
    } catch (err) {
      if (attempt >= 4) throw err;
      await sleep(2);
    }
  }
  return [];
};

export async function publishPypiDist({
  packageName = 'aidev-ai-blueking',
  version,
  distDir,
  manifestPath,
  receipts,
  token,
  apiUrl = 'https://pypi.org',
  verifyWaitSeconds = 300,
  retryIntervalSeconds = 5,
  fetchImpl = fetch,
  spawnPublish = (args) => {
    execFileSync('uv', args, {
      stdio: 'inherit',
      env: { ...process.env, UV_PUBLISH_TOKEN: token },
    });
  },
}) {
  if (!version) throw new Error('缺少 PYPI_VERSION');
  if (!distDir || !existsSync(distDir)) throw new Error(`DIST_DIR 不存在：${distDir}`);
  const localFiles = readdirSync(distDir)
    .filter((name) => /\.(whl|tar\.gz)$/.test(name))
    .map((filename) => {
      const full = path.join(distDir, filename);
      return {
        filename,
        path: full,
        sha256: createHash('sha256').update(readFileSync(full)).digest('hex'),
      };
    });
  if (localFiles.length === 0) throw new Error(`DIST_DIR 中没有 wheel/sdist：${distDir}`);
  for (const file of localFiles) {
    if (!file.filename.includes(version)) {
      throw new Error(`构建产物文件名 ${file.filename} 不包含预期版本 ${version}`);
    }
  }
  if (manifestPath) {
    const manifest = JSON.parse(readFileSync(manifestPath, 'utf8'));
    const expected = new Map((manifest.files || []).map((file) => [file.filename, file.sha256]));
    if (expected.size !== localFiles.length) {
      throw new Error(`dist 目录文件数量与构建清单不一致（manifest=${expected.size}, dist=${localFiles.length}）`);
    }
    for (const file of localFiles) {
      if (expected.get(file.filename) !== file.sha256) {
        throw new Error(`构建产物 ${file.filename} sha256 与构建清单不一致（未复用原构建产物或被替换）`);
      }
    }
  }

  // In Actions only a successful upload from this run can explain a pre-existing file.
  const known = new Set();
  if (receipts) {
    const { dir, run, sha, batch } = receipts;
    const manifest = JSON.parse(readFileSync(manifestPath, 'utf8'));
    const prefix = 'aidev_ai_blueking-' + version;
    if (
      !run ||
      !sha ||
      !batch ||
      manifest.version !== version ||
      manifest.files.length !== 2 ||
      localFiles.length !== 2 ||
      !localFiles.some((f) => f.filename === prefix + '.tar.gz') ||
      !localFiles.some((f) => f.filename.startsWith(prefix + '-') && f.filename.endsWith('.whl'))
    ) {
      throw new Error('Expected original wheel and sdist for this version');
    }
    mkdirSync(path.join(dir, 'current'), { recursive: true });
    for (const item of readdirSync(dir).filter((name) => /^pypi-receipts-\d+$/.test(name))) {
      for (const file of readdirSync(path.join(dir, item))) {
        const record = JSON.parse(readFileSync(path.join(dir, item, file), 'utf8'));
        if (
          record.run !== run ||
          record.sha !== sha ||
          record.batch !== batch ||
          !localFiles.some((f) => f.filename === record.filename && f.sha256 === record.sha256)
        ) {
          throw new Error('Invalid PyPI receipt');
        }
        known.add(record.filename);
      }
    }
  }
  const remote0 = await fetchPypiUrls({ apiUrl, packageName, version, fetchImpl });
  const plan = planPypiPublish({ localFiles, remoteFiles: remote0 });
  if (plan.errors.length) throw new Error(plan.errors.join('; '));
  if (receipts && remote0.some((file) => !known.has(file.filename))) throw new Error('Unproven PyPI version');
  const missing = plan.toUpload.filter((file) => !known.has(file.filename));
  if (plan.toUpload.length === 0) {
    console.log(`✓ PyPI ${packageName}==${version} wheel/sdist 已存在且 sha256 一致，跳过上传`);
    return { uploaded: false, files: localFiles };
  }
  if (!token) throw new Error('缺少 PYPI_TOKEN');
  console.log(`上传缺失的 PyPI 文件：${plan.toUpload.map((file) => file.filename).join(', ')}`);
  if (receipts) {
    for (const file of missing) {
      spawnPublish(['publish', file.path]);
      const { dir, run, sha, batch } = receipts;
      writeFileSync(
        path.join(dir, 'current', file.filename + '.json'),
        JSON.stringify({ run, sha, batch, filename: file.filename, sha256: file.sha256 }),
      );
    }
  } else {
    spawnPublish(['publish', ...missing.map((file) => file.path)]);
  }

  const deadline = Date.now() + verifyWaitSeconds * 1000;
  let lastPlan = null;
  while (Date.now() <= deadline) {
    const remote = await fetchPypiUrls({ apiUrl, packageName, version, fetchImpl });
    lastPlan = planPypiPublish({ localFiles, remoteFiles: remote });
    if (lastPlan.errors.length) throw new Error(lastPlan.errors.join('; '));
    if (lastPlan.toUpload.length === 0) {
      console.log(`✓ PyPI ${packageName}==${version} wheel/sdist 已上传且 sha256 校验通过`);
      return { uploaded: true, files: localFiles };
    }
    const remain = deadline - Date.now();
    if (remain <= 0) break;
    await sleep(Math.min(retryIntervalSeconds, Math.max(1, Math.ceil(remain / 1000))));
  }
  throw new Error(
    `PyPI ${packageName}==${version} 上传后校验超时，仍缺少/不一致：${(lastPlan?.toUpload || []).map((f) => f.filename).join(', ')}`,
  );
}

async function main() {
  await publishPypiDist({
    packageName: process.env.PACKAGE_NAME || 'aidev-ai-blueking',
    version: process.env.PYPI_VERSION,
    distDir: process.env.DIST_DIR,
    manifestPath: process.env.DIST_MANIFEST,
    token: process.env.PYPI_TOKEN,
    receipts: process.env.PYPI_RECEIPTS
      ? {
          dir: process.env.PYPI_RECEIPTS,
          run: process.env.GITHUB_RUN_ID,
          sha: process.env.GITHUB_SHA,
          batch: process.env.BATCH_ID,
        }
      : undefined,
    apiUrl: process.env.PYPI_API_URL || 'https://pypi.org',
    verifyWaitSeconds: Number(process.env.VERIFY_WAIT_SECONDS || 300),
    retryIntervalSeconds: Number(process.env.RETRY_INTERVAL_SECONDS || 5),
  });
}

if (process.argv[1] === fileURLToPath(import.meta.url)) {
  main().catch((err) => {
    console.error(`::error::${err.message}`);
    process.exit(1);
  });
}
