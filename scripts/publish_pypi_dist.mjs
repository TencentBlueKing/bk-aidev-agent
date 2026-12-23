#!/usr/bin/env node
// Warehouse can respond HTTP 200 even for identical duplicate uploads.
// A receipt additionally requires the per-request random comment to be
// persisted on that exact file. Never infer authorship from matching bytes.
import { randomBytes, createHash } from 'node:crypto';
import { execFileSync } from 'node:child_process';
import { mkdirSync, readdirSync, readFileSync, renameSync, unlinkSync, writeFileSync } from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import assert from 'node:assert/strict';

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

const fetchPypiUrls = async ({ packageName, version, fetchImpl }) => {
  const url = 'https://pypi.org/pypi/' + packageName + '/' + version + '/json';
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

// PDM builds this project as one pure Python wheel and one sdist.
// Only forward known core metadata, never upload control fields from an archive.
function metadata(file, prefix, packageName, version) {
  const options = { encoding: 'utf8', maxBuffer: 1024 * 1024, env: { PATH: '/usr/bin:/bin' } };
  const raw = file.wheel
    ? execFileSync('unzip', ['-p', file.path, prefix + '.dist-info/METADATA'], options)
    : execFileSync('tar', ['-xzOf', file.path, prefix + '/PKG-INFO'], options);
  const [headers, ...body] = raw.replaceAll('\r\n', '\n').split('\n\n');
  const fields = new FormData();
  for (const header of headers.replace(/\n[ \t]+/g, ' ').split('\n')) {
    const [key, ...value] = header.split(': ');
    const name = key.toLowerCase().replaceAll('-', '_');
    assert(
      [
        'name',
        'version',
        'metadata_version',
        'summary',
        'requires_python',
        'requires_dist',
        'description_content_type',
      ].includes(name),
      'Unexpected distribution metadata field',
    );
    assert(value.length && (name === 'requires_dist' || !fields.has(name)), 'Invalid distribution metadata');
    fields.append(name, value.join(': '));
  }
  assert.equal(fields.get('name'), packageName);
  assert.equal(fields.get('version'), version);
  assert(fields.has('metadata_version') && fields.has('requires_python') && fields.has('requires_dist'));
  fields.set('description', body.join('\n\n'));
  return fields;
}

async function postFile(file, token, comment, fetchImpl) {
  const form = file.metadata;
  form.set(':action', 'file_upload');
  form.set('protocol_version', '1');
  form.set('filetype', file.wheel ? 'bdist_wheel' : 'sdist');
  form.set('pyversion', file.wheel ? 'py3' : 'source');
  form.set('sha256_digest', file.sha256);
  form.set('comment', comment);
  form.set('content', new Blob([file.bytes], { type: 'application/octet-stream' }), file.filename);
  let res;
  try {
    res = await fetchImpl('https://upload.pypi.org/legacy/', {
      method: 'POST',
      body: form,
      redirect: 'error',
      signal: AbortSignal.timeout(120_000),
      headers: {
        'user-agent': 'bk-aidev-agent-frontend-release/1.0',
        authorization: 'Basic ' + Buffer.from('__token__:' + token).toString('base64'),
      },
    });
    await res.arrayBuffer();
  } catch {
    throw new Error('PyPI upload response lost or incomplete. Stop and investigate');
  }
  if (res.redirected || res.status !== 200) {
    const error = new Error('PyPI upload not confirmed, HTTP ' + res.status);
    error.rejected = !res.redirected && [400, 401, 403, 413, 429].includes(res.status);
    throw error;
  }
}

export async function publishPypiDist({
  packageName = 'aidev-ai-blueking',
  version,
  distDir,
  manifestPath,
  receipts,
  token,
  verifyWaitSeconds = 300,
  retryIntervalSeconds = 5,
  fetchImpl = fetch,
}) {
  assert.equal(packageName, 'aidev-ai-blueking');
  assert.match(version, /^\d+\.\d+\.\d+(?:(?:a|b|rc)\d+)?$/);
  const prefix = 'aidev_ai_blueking-' + version;
  const manifest = JSON.parse(readFileSync(manifestPath, 'utf8'));
  assert.equal(manifest.version, version);
  const expected = new Map(manifest.files.map((f) => [f.filename, f.sha256]));
  const names = [prefix + '-py3-none-any.whl', prefix + '.tar.gz'];
  assert.equal(manifest.files.length, 2);
  assert.deepEqual(
    readdirSync(distDir)
      .filter((name) => /\.(whl|tar\.gz)$/.test(name))
      .sort(),
    names,
  );
  const files = names.map((filename) => {
    const full = path.resolve(distDir, filename);
    const bytes = readFileSync(full);
    const sha256 = createHash('sha256').update(bytes).digest('hex');
    if (expected.get(filename) !== sha256) throw new Error('构建产物 sha256 与构建清单不一致');
    return { filename, sha256, path: full, bytes, wheel: filename.endsWith('.whl') };
  });
  for (const file of files) file.metadata = metadata(file, prefix, packageName, version);

  const { dir, run, sha, batch } = receipts;
  assert(dir && run && sha && batch, 'Missing Actions receipt context');
  const known = new Map();
  const journals = new Map();
  const confirmed = new Set();
  const current = path.join(dir, 'current');
  mkdirSync(current, { recursive: true });
  for (const item of readdirSync(dir).filter((name) => /^pypi-receipts-\d+$/.test(name))) {
    for (const name of readdirSync(path.join(dir, item))) {
      if (name.endsWith('.unknown')) throw new Error('Unconfirmed PyPI upload. Do not resend');
      const record = JSON.parse(readFileSync(path.join(dir, item, name), 'utf8'));
      if (
        record.run !== run ||
        record.sha !== sha ||
        record.batch !== batch ||
        !files.some((f) => f.filename === record.filename && f.sha256 === record.sha256) ||
        (known.has(record.filename) && known.get(record.filename) !== record.comment) ||
        ![record.filename + '.json', record.filename + '.pending'].includes(name) ||
        !/^bk-release-[a-f0-9]{64}$/.test(record.comment)
      )
        throw new Error('Invalid PyPI receipt');
      known.set(record.filename, record.comment);
      if (name.endsWith('.pending')) journals.set(record.filename, record);
      else confirmed.add(record.filename);
    }
  }

  // An accepted request is not sufficient. Confirm the server stored our
  // unique marker before signing a receipt or starting the next file.
  async function verifyVisible() {
    const deadline = Date.now() + verifyWaitSeconds * 1000;
    for (;;) {
      const remote = await fetchPypiUrls({ packageName, version, fetchImpl });
      const plan = planPypiPublish({ localFiles: files, remoteFiles: remote });
      if (plan.errors.length) throw new Error(plan.errors.join('; '));
      for (const item of remote) {
        if (!known.has(item.filename) || item.comment_text !== known.get(item.filename)) {
          throw new Error('Unproven PyPI version or mismatched upload marker');
        }
      }
      if (remote.length === known.size) return;
      if (Date.now() >= deadline) throw new Error('PyPI receipt verification timed out');
      await sleep(retryIntervalSeconds);
    }
  }
  await verifyVisible();
  for (const [filename, record] of journals) {
    if (!confirmed.has(filename))
      writeFileSync(path.join(current, filename + '.json'), JSON.stringify(record), { flag: 'wx' });
  }
  let uploaded = false;
  for (const file of files) {
    if (known.has(file.filename)) continue;
    assert(token, '缺少 PYPI_TOKEN');
    const comment = 'bk-release-' + randomBytes(32).toString('hex');
    const output = path.join(current, file.filename);
    // Save an explicit stop marker even if a POST loses its response.
    // The workflow archives it on failure, never as a successful receipt.
    const pending = output + '.unknown';
    writeFileSync(pending, JSON.stringify({ run, sha, batch, filename: file.filename, sha256: file.sha256, comment }), {
      flag: 'wx',
    });
    try {
      await postFile(file, token, comment, fetchImpl);
    } catch (error) {
      if (error.rejected) unlinkSync(pending);
      throw error;
    }
    renameSync(pending, output + '.pending');
    known.set(file.filename, comment);
    await verifyVisible();
    renameSync(output + '.pending', output + '.json');
    uploaded = true;
  }
  return { uploaded, files: files.map(({ filename, sha256 }) => ({ filename, sha256 })) };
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
