import assert from 'node:assert/strict';
import { copyFileSync, mkdirSync, mkdtempSync, readFileSync, rmSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { dirname, join } from 'node:path';
import test from 'node:test';
import { plan, prepare, sdk, versionKey } from './frontend-batch.mjs';
import { PATHS, checkReleaseConfig, readJson } from './frontend-release-version.mjs';
import { aiBluekingVersion, resolveSdkVersion } from '../src/frontend/web/docs/.vitepress/utils/resolve-sdk-version.js';

test('VitePress reads one exact SDK version from the demo dependencies', () => {
  const web = readJson(PATHS.web);
  assert.equal(aiBluekingVersion, readJson(PATHS.aiBlueking).version);
  for (const name of sdk) {
    assert.throws(() => resolveSdkVersion({ ...web.devDependencies, [name]: '0.0.0' }), /同一精确版本/);
  }
  assert.throws(() => resolveSdkVersion(Object.fromEntries(sdk.map(name => [name, '^3.2.0']))), /同一精确版本/);
});

test('beta and stable releases update manifests without rewriting installation examples or history', async t => {
  const root = mkdtempSync(join(tmpdir(), 'frontend-docs-'));
  t.after(() => rmSync(root, { recursive: true, force: true }));
  const packages = 'src/frontend/ai-blueking/packages';
  const site = 'src/frontend/web/docs';
  const pages = [
    ...sdk.map(name => packages + '/' + name.split('/')[1] + '/README.md'),
    packages + '/chat-x/wikis/README.md',
    packages + '/chat-x/wikis/getting-started.md',
    'src/frontend/web/README.md',
    site + '/guide/quick-start.md',
    site + '/guide/integration-modes/standalone-bundle.md',
    site + '/demos/side-render.md',
    site + '/faq.md',
  ];
  for (const page of pages) {
    const commands = readFileSync(page, 'utf8').match(/^(?:npm (?:i|install)|pnpm add|yarn add) .+$/gm) ?? [];
    for (const command of commands) {
      for (const name of [...sdk, 'ai-blueking-docs']) assert(!command.includes(name + '@'), command);
    }
  }
  pages.push(site + '/changelog.md', site + '/guide/migration-2.0.md');
  const files = Object.values(PATHS);
  assert(!files.some(path => /\.mdx?$/i.test(path)));
  for (const path of [...files, ...pages]) {
    mkdirSync(dirname(join(root, path)), { recursive: true });
    copyFileSync(path, join(root, path));
  }
  const read = path => readFileSync(join(root, path), 'utf8');
  const [major, minor, patch, kind, serial] = versionKey(aiBluekingVersion);
  const stable = [major, minor, kind > 1 ? patch + 1 : patch].join('.');
  const beta = stable + '-beta.' + (kind === 1 ? serial + 1 : 1);
  for (const version of [beta, stable]) {
    const release = await plan(root, version, async () => ({ status: 404 }));
    prepare(root, release);
    const result = checkReleaseConfig(root);
    assert(result.ok, result.errors.join('\n'));
    const web = readJson(join(root, PATHS.web));
    assert.equal(web.version, release.docs);
    assert.equal(resolveSdkVersion(web.devDependencies), version);
    for (const page of pages) assert.equal(read(page), readFileSync(page, 'utf8'));
    const before = files.map(read);
    prepare(root, release);
    assert.deepEqual(files.map(read), before);
  }

  const remote = PATHS.remoteRequirements;
  writeFileSync(join(root, remote), read(remote).replace(/^aidev-ai-blueking==.+$/m, 'aidev-ai-blueking==0.0.0'));
  assert(!checkReleaseConfig(root).ok);
  assert.throws(() => prepare(root, { version: stable, docs: readJson(join(root, PATHS.web)).version }));
});
