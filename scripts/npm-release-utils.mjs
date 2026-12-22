/**
 * 小鲸前端 npm 发布共用校验工具（validate-release-tarball / publish_npm_tarball / 测试共用）。
 */
export const STRICT_SEMVER_RE =
  /^(0|[1-9]\d*)\.(0|[1-9]\d*)\.(0|[1-9]\d*)(?:-(?:0|[1-9]\d*|\d*[A-Za-z-][0-9A-Za-z-]*)(?:\.(?:0|[1-9]\d*|\d*[A-Za-z-][0-9A-Za-z-]*))*)?(?:\+(?:[0-9A-Za-z-]+(?:\.[0-9A-Za-z-]+)*))?$/;

export const NPMJS_REGISTRY = 'https://registry.npmjs.org';

export const DEP_FIELDS = ['dependencies', 'devDependencies', 'optionalDependencies', 'peerDependencies'];

export const normalizeRegistry = value => String(value || '').trim().replace(/\/+$/, '');

export const isNpmjsRegistry = value => normalizeRegistry(value) === NPMJS_REGISTRY;

const escapeRegex = text => text.replace(/[.*+?^${}()|[\]\\]/g, '\\$&');

const targetExists = (files, target) => {
  if (typeof target !== 'string' || !target.startsWith('./')) return false;
  const rel = target.slice(2);
  if (!rel.includes('*')) return files.has(rel);
  const pattern = new RegExp(`^${escapeRegex(rel).split('\\*').join('.*')}$`);
  for (const file of files) {
    if (pattern.test(file)) return true;
  }
  return false;
};

export function validateManifestDeclaration({
  manifest,
  packageName,
  version,
  files,
  expectedRegistry = NPMJS_REGISTRY,
  expectedDeps = {},
  expectedDevDeps = {},
  expectedPeers = {},
}) {
  const errors = [];
  const fail = message => errors.push(message);
  if (!manifest || typeof manifest !== 'object') return ['package.json 不是合法对象'];
  if (manifest.name !== packageName) fail(`package name 不一致：${manifest.name} != ${packageName}`);
  if (manifest.version !== version) fail(`package version 不一致：${manifest.version} != ${version}`);
  if (!STRICT_SEMVER_RE.test(String(manifest.version || ''))) {
    fail(`tarball 内版本号不合法：${manifest.version}`);
  }
  for (const field of DEP_FIELDS) {
    for (const [name, spec] of Object.entries(manifest[field] || {})) {
      if (typeof spec === 'string' && /^(workspace:|file:|link:)/.test(spec)) {
        fail(`${field}['${name}'] 残留本地协议：${spec}`);
      }
    }
  }
  const publishConfig = manifest.publishConfig || {};
  if (!isNpmjsRegistry(publishConfig.registry)) {
    fail(`publishConfig.registry 必须指向 npmjs（当前：${publishConfig.registry}）`);
  }
  if (normalizeRegistry(publishConfig.registry) !== normalizeRegistry(expectedRegistry)) {
    fail(`publishConfig.registry=${publishConfig.registry}，必须为 ${normalizeRegistry(expectedRegistry)}`);
  }
  if (publishConfig.access !== 'public') {
    fail(`publishConfig.access 必须是 public（当前：${publishConfig.access}）`);
  }

  if (files) {
    for (const key of ['main', 'module', 'types']) {
      if (manifest[key] && !targetExists(files, `./${String(manifest[key]).replace(/^\.\//, '')}`)) {
        fail(`${key} 指向的文件不在 tarball 中：${manifest[key]}`);
      }
    }
    const checkExports = (value, label) => {
      if (typeof value === 'string') {
        if (!targetExists(files, value)) fail(`${label} 指向的文件不在 tarball 中（或通配符无命中）：${value}`);
        return;
      }
      if (value && typeof value === 'object' && !Array.isArray(value)) {
        for (const [cond, target] of Object.entries(value)) checkExports(target, `${label}.${cond}`);
        return;
      }
      fail(`${label} 不是合法的 exports 目标`);
    };
    if (manifest.exports) {
      for (const [key, value] of Object.entries(manifest.exports)) checkExports(value, `exports.${key}`);
    }
    if (typeof manifest.bin === 'string') {
      if (!targetExists(files, `./${manifest.bin.replace(/^\.\//, '')}`)) {
        fail(`bin 指向的文件不在 tarball 中：${manifest.bin}`);
      }
    } else if (manifest.bin && typeof manifest.bin === 'object') {
      for (const [name, target] of Object.entries(manifest.bin)) {
        if (!targetExists(files, `./${String(target).replace(/^\.\//, '')}`)) {
          fail(`bin.${name} 指向的文件不在 tarball 中：${target}`);
        }
      }
    }
  }

  for (const [name, expected] of Object.entries(expectedDeps)) {
    if (manifest.dependencies?.[name] !== expected) {
      fail(`dependencies['${name}']=${manifest.dependencies?.[name]}，预期 ${expected}`);
    }
  }
  for (const [name, expected] of Object.entries(expectedDevDeps)) {
    if (manifest.devDependencies?.[name] !== expected) {
      fail(`devDependencies['${name}']=${manifest.devDependencies?.[name]}，预期 ${expected}`);
    }
  }
  for (const [name, expected] of Object.entries(expectedPeers)) {
    if (manifest.peerDependencies?.[name] !== expected) {
      fail(`peerDependencies['${name}']=${manifest.peerDependencies?.[name]}，预期 ${expected}`);
    }
  }
  return errors;
}

/**
 * 写入 job 遇到已存在版本一律拒绝（即使字节、tag 相同），
 * 禁止把其他 run/提交的旧产物认领成本 run 证据或自动恢复。
 */
export function existingVersionDecision({ existingIntegrity, expectedIntegrity, existingTagValue, version }) {
  if (existingIntegrity !== expectedIntegrity) {
    return {
      action: 'reject',
      reason: `npm 上已存在该版本但 integrity 不一致（线上 ${existingIntegrity}，本地 ${expectedIntegrity}）；禁止覆盖，请换新版本号`,
    };
  }
  if (existingTagValue !== version) {
    return {
      action: 'reject',
      reason: `npm 上已存在该版本但候选 tag 当前指向 ${existingTagValue}，不是 ${version}；请人工核对后再处理`,
    };
  }
  return {
    action: 'reject',
    reason:
      '目标版本已存在；写入 job 遇到占版一律拒绝（即使字节/tag 相同），禁止把其他 run 或提交的旧产物记成本 run 证据。请换新版本，或只重跑原 run 中失败的后续验收任务',
  };
}
