import assert from 'node:assert/strict';
import { readFileSync, writeFileSync } from 'node:fs';
import { dirname, join } from 'node:path';
import { computeNextVersion } from '../src/frontend/ai-blueking/scripts/bump-version.mjs';
import {
  PATHS,
  RELEASE_VERSION_RE,
  checkReleaseConfig,
  prepareReleaseConfig,
  readJson,
  writeJson,
  toPythonVersion,
} from './frontend-release-version.mjs';

export const stages = ['chat-helper', 'chat-x', 'ai-blueking', 'ai-blueking-docs'];
export const sdk = stages.slice(0, 3).map((name) => '@blueking/' + name);
const registry = 'https://registry.npmjs.org/';
const link = (name) => 'link:../ai-blueking/packages/' + name.split('/')[1];

export function versionKey(version) {
  const match = typeof version === 'string' && version.length <= 64 && RELEASE_VERSION_RE.exec(version);
  assert(match && match[0] === version, 'Invalid release version');
  const [, major, minor, patch, kind, serial] = match;
  const key = [major, minor, patch, ['alpha', 'beta', 'rc', undefined].indexOf(kind), serial || 0].map(Number);
  assert(key.every(Number.isSafeInteger), 'Unsafe version component');
  return key;
}

async function available(url, get) {
  const response = await get(url, { signal: AbortSignal.timeout(20000), redirect: 'error' });
  if (response.status === 404) return true;
  assert.equal(response.status, 200, 'Registry lookup failed: ' + url + ' HTTP ' + response.status);
  return false;
}

export async function plan(root, version, get = fetch) {
  const next = versionKey(version);
  const current = versionKey(readJson(join(root, PATHS.chatHelper)).version);
  const index = next.findIndex((v, i) => current[i] !== v);
  assert(index >= 0 && next[index] > current[index], 'Version must increase');
  const python = toPythonVersion(version);
  for (const url of [
    ...sdk.map((name) => registry + encodeURIComponent(name) + '/' + version),
    'https://pypi.org/pypi/aidev-ai-blueking/' + python + '/json',
  ]) {
    assert(await available(url, get), 'Version occupied: ' + url);
  }
  let docs = readJson(join(root, PATHS.web)).version;
  versionKey(docs);
  for (let i = 0; i < 100; i++) {
    docs = computeNextVersion(docs);
    versionKey(docs);
    if (await available(registry + 'ai-blueking-docs/' + docs, get)) return { version, python, docs };
  }
  throw new Error('No free docs version within 100 increments');
}

// The registry version does not exist yet. Keep exact specifiers and resolve
// the three web dependencies to this checkout until their evidence is ready.
function webResolutions(lock, version, resolve) {
  const rows = lock.split('\n');
  const start = rows.indexOf('  web:');
  assert(start > 0);
  for (const name of sdk) {
    const i = rows.indexOf("      '" + name + "':", start);
    assert(i > start && !rows.slice(start + 1, i).some((row) => /^  \S|^\S/.test(row)));
    assert.equal(rows[i + 1], '        specifier: ' + version);
    assert(rows[i + 2].startsWith('        version: '));
    rows[i + 2] = '        version: ' + resolve(name, rows[i + 2].slice(17));
  }
  return rows.join('\n');
}

export function prepare(root, { version, docs }) {
  versionKey(version);
  versionKey(docs);
  const files = Object.fromEntries(Object.entries(PATHS).map(([key, path]) => [key, join(root, path)]));
  const packages = [files.chatHelper, files.chatX, files.aiBlueking].map(readJson);
  assert.deepEqual(
    packages.map((pkg) => pkg.name),
    sdk,
  );
  const previous = packages[0].version;
  for (const pkg of [...packages, readJson(files.web)]) {
    assert.equal(pkg.repository.url, 'https://github.com/TencentBlueKing/bk-aidev-agent.git');
    assert.deepEqual(pkg.publishConfig, { access: 'public', registry });
  }
  assert(packages.every((pkg) => pkg.version === previous));
  const web = readJson(files.web);
  assert.equal(web.name, 'ai-blueking-docs');
  const peer = packages[2].peerDependencies?.['@blueking/chat-x'];
  assert(
    peer === undefined || peer === previous || (previous === '3.2.0-beta.8' && peer === '3.2.0-beta.7'),
    'Unexpected peer drift',
  );
  const webVersion = peer ?? previous;
  for (const name of sdk) assert.equal(web.devDependencies[name], webVersion);
  for (const name of sdk.slice(0, 2)) assert.equal(packages[2].dependencies[name], 'workspace:*');
  const py = toPythonVersion(previous);
  for (const [file, pattern] of [
    [files.pyproject, /^version = "([^"]+)"$/gm],
    [files.templateRequirements, /^aidev-ai-blueking==(.+)$/gm],
    [files.remoteRequirements, /^aidev-ai-blueking==(.+)$/gm],
    [files.templatePyproject, /"aidev-ai-blueking==([^"]+)"/g],
    [files.remotePyproject, /"aidev-ai-blueking==([^"]+)"/g],
  ])
    assert.deepEqual(
      [...readFileSync(file, 'utf8').matchAll(pattern)].map((m) => m[1]),
      [py],
    );
  const before = readFileSync(files.lockfile, 'utf8');
  webResolutions(before, webVersion, (name, value) => {
    assert(value.split('(')[0] === webVersion || value === link(name), 'Unexpected web resolution');
    return value;
  });
  const result = prepareReleaseConfig(root, version);
  assert(result.ok, result.errors.join('\n'));
  writeJson(files.web, { ...readJson(files.web), version: docs });
  writeFileSync(files.lockfile, webResolutions(readFileSync(files.lockfile, 'utf8'), version, link));
}

async function metadata(get, name, version) {
  const res = await get(registry + encodeURIComponent(name) + '/' + version, { signal: AbortSignal.timeout(20000) });
  assert.equal(res.status, 200);
  const meta = await res.json();
  assert.equal(meta.name, name);
  assert.equal(meta.version, version);
  return meta;
}

function expectedManifest(pkg) {
  const expected = {};
  for (const field of ['dependencies', 'peerDependencies', 'optionalDependencies', 'peerDependenciesMeta']) {
    const deps = { ...pkg[field] };
    for (const dep of sdk) if (deps[dep] === 'workspace:*') deps[dep] = pkg.version;
    expected[field] = deps;
  }
  return expected;
}

function checkReleasedManifest(pkg, released) {
  const expected = expectedManifest(pkg);
  for (const field of ['dependencies', 'peerDependencies', 'optionalDependencies', 'peerDependenciesMeta']) {
    assert.deepEqual(released[field] || {}, expected[field], pkg.name + ' changed ' + field);
  }
}

function importerDependencies(lock, importer) {
  const rows = lock.split('\n');
  const start = rows.indexOf('  ' + importer + ':');
  if (start < 0) return null;
  let end = rows.length;
  for (let i = start + 1; i < rows.length; i += 1) {
    if (/^  \S/.test(rows[i])) {
      end = i;
      break;
    }
  }
  const result = {};
  let section = '';
  for (let i = start + 1; i < end; i += 1) {
    const line = rows[i];
    if (/^    \S/.test(line)) {
      section = line.trim().replace(/:$/, '');
      continue;
    }
    if (!['dependencies', 'optionalDependencies'].includes(section)) continue;
    const match = /^      ('[^']+'|[^:]+):\s*$/.exec(line);
    if (!match) continue;
    const name = match[1].replace(/^'|'$/g, '');
    const versionLine = rows[i + 2];
    assert(versionLine?.startsWith('        version: '), 'Missing importer version for ' + name);
    result[name] = versionLine.slice('        version: '.length);
  }
  return result;
}

function replaceSnapshotDependencies(lines, dependencies, resolutions) {
  const entries = Object.entries(dependencies)
    .map(([name, value]) => [name, value.startsWith('link:') ? resolutions[name] || value : value])
    .sort(([a], [b]) => (a < b ? -1 : a > b ? 1 : 0))
    .map(([name, value]) => `      ${name.startsWith('@') ? `'${name}'` : name}: ${value}`);
  const start = lines.findIndex((line) => line === '    dependencies:');
  if (start < 0) {
    lines.splice(1, 0, '    dependencies:', ...entries);
  } else {
    let end = start + 1;
    while (end < lines.length && (lines[end].startsWith('      ') || lines[end] === '')) end += 1;
    lines.splice(start, end - start, '    dependencies:', ...entries);
  }
  return lines;
}

export async function preflightGraph(root, get = fetch) {
  const lock = readFileSync(join(root, PATHS.lockfile), 'utf8').split('\nsnapshots:\n')[0];
  for (const path of [PATHS.chatHelper, PATHS.chatX, PATHS.aiBlueking]) {
    const pkg = readJson(join(root, path));
    const prefix = "  '" + pkg.name + '@';
    const entries = lock.split('\n').filter((line) => line.startsWith(prefix));
    assert.equal(entries.length, 1);
    const old = entries[0].slice(prefix.length, -2);
    versionKey(old);
    const prior = await metadata(get, pkg.name, old);
    assert(lock.includes(entries[0] + '\n    resolution: {integrity: ' + prior.dist.integrity + '}'));
  }
}

// Preserve the resolved external graph from the lockfile updated in normal
// development PRs; only SDK versions and registry digests change here.
export async function refresh(root, evidence, get = fetch) {
  const { ok, version } = checkReleaseConfig(root);
  assert(ok);
  const file = join(root, PATHS.lockfile);
  const original = readFileSync(file, 'utf8');
  const snapshots = original.split('\nsnapshots:\n');
  assert.equal(snapshots.length, 2);
  const resolutions = {};
  const packages = {};
  for (const [name, path] of [
    [sdk[0], PATHS.chatHelper],
    [sdk[1], PATHS.chatX],
    [sdk[2], PATHS.aiBlueking],
  ]) {
    packages[name] = readJson(join(root, path));
    const prefix = "  '" + name + '@';
    const entries = snapshots[0].split('\n').filter((line) => line.startsWith(prefix));
    assert.equal(entries.length, 1);
    const old = entries[0].slice(prefix.length, -2);
    versionKey(old);
    const ids = snapshots[1].split('\n').filter((line) => line.startsWith(prefix));
    assert.equal(ids.length, 1);
    const id = ids[0].slice(prefix.length, -2);
    assert.equal(id.split('(')[0], old);
    const update = (line) => line.replaceAll(old, version);
    resolutions[name] = update(id);
  }
  const importers = Object.fromEntries(
    [
      [sdk[0], PATHS.chatHelper],
      [sdk[1], PATHS.chatX],
      [sdk[2], PATHS.aiBlueking],
    ].map(([name, path]) => [name, importerDependencies(original, dirname(path).replace(/^src\/frontend\//, ''))]),
  );
  let lock = original;
  for (const name of sdk) {
    const prefix = "  '" + name + '@';
    const entries = snapshots[0].split('\n').filter((line) => line.startsWith(prefix));
    const old = entries[0].slice(prefix.length, -2);
    const ids = snapshots[1].split('\n').filter((line) => line.startsWith(prefix));
    const id = ids[0].slice(prefix.length, -2);
    const update = (line) => line.replaceAll(old, version);
    const [prior, released] = await Promise.all([metadata(get, name, old), metadata(get, name, version)]);
    const digest = evidence[name];
    assert.match(digest, /^sha512-[A-Za-z0-9+/]{86}==$/);
    assert.equal(released.dist.integrity, digest);
    checkReleasedManifest(packages[name], released);
    const entry = entries[0] + '\n    resolution: {integrity: ' + prior.dist.integrity + '}';
    assert(lock.includes(entry), 'Previous integrity mismatch: ' + name);
    for (const header of [entries[0], ids[0]]) {
      const start = lock.indexOf(header);
      assert(start >= 0, 'Missing lock block ' + header);
      const block = lock.slice(start).split('\n\n')[0];
      let lines = block.split('\n');
      if (header === ids[0] && importers[name]) lines = replaceSnapshotDependencies(lines, importers[name], resolutions);
      lines[0] = update(header);
      if (header === entries[0]) lines[1] = '    resolution: {integrity: ' + digest + '}';
      if (name === '@blueking/ai-blueking') {
        for (const dep of header === entries[0] ? [sdk[1]] : sdk.slice(0, 2)) {
          const i = lines.findIndex((line) => line.startsWith("      '" + dep + "': " + old));
          if (importers[name] && header === ids[0]) continue;
          assert(i > 0, 'Missing SDK reference in ' + header);
          lines[i] = update(lines[i]);
        }
      }
      lock = lock.slice(0, start) + lines.join('\n') + lock.slice(start + block.length);
    }
  }
  const result = webResolutions(lock, version, (name, value) => {
    assert.equal(value, link(name));
    return resolutions[name];
  });
  writeFileSync(file, result);
}
