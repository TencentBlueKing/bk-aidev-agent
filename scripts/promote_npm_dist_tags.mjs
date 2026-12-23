#!/usr/bin/env node
/**
 * 校验已发布的 npm 包版本，把指定版本的 dist-tag 提升到目标 tag（beta / latest / rc），
 * 并可清理发布阶段使用的临时 tag（必须形如 *-next / *-stage / *-canary，如 steer-next）。
 *
 * 通过环境变量传参（避免 workflow 中 shell 注入）：
 * - TARGET_TAG: 目标 dist-tag（必填：beta / latest / rc）
 * - STAGE_TAG: 提升后要清理的临时 tag（可选）
 * - REGISTRY: npm registry（默认 https://registry.npmjs.org/）
 * - DRY_RUN: true/1 时只做完整预检并打印计划，不改动任何 tag，也不需要写权限
 * - VERSION_WAIT_SECONDS: 版本尚未可见时的最长等待秒数（默认 0；workflow 默认 900）
 * - RETRY_INTERVAL_SECONDS: 轮询间隔秒数（默认 10）
 * - WRITE_VERIFY_SECONDS: 写入后轮询确认 tag 生效 / 读标签的最长秒数（默认 60）
 * - INPUT_CHAT_HELPER_VERSION / INPUT_CHAT_X_VERSION / INPUT_AI_BLUEKING_VERSION / INPUT_DOCS_VERSION:
 *   各包要提升的版本号，留空表示跳过
 *
 * 认证：npm 自身处理（Trusted Publishing OIDC 优先；未配置时可用 NODE_AUTH_TOKEN 兼容）。
 */
import { execFileSync } from 'node:child_process';

const REGISTRY = (process.env.REGISTRY || 'https://registry.npmjs.org/').replace(/\/+$/, '');
const TARGET_TAG = (process.env.TARGET_TAG || '').trim();
const STAGE_TAG = (process.env.STAGE_TAG || '').trim();
const DRY_RUN = /^(1|true|yes)$/i.test(process.env.DRY_RUN || '');
const NPM_BIN = process.env.NPM_BIN || 'npm';

const TARGET_TAG_WHITELIST = new Set(['beta', 'latest', 'rc']);
const PROTECTED_TAGS = new Set(['latest', 'beta', 'rc', 'alpha', 'dev', 'tui', 'next']);
const STAGE_TAG_RE = /^[a-z][a-z0-9._-]*-(?:next|stage|canary)$/;
// 严格 semver：不允许 v 前缀，也不允许 prerelease 数字段带前导 0（如 1.2.3-01）
const VERSION_RE =
  /^(0|[1-9]\d*)\.(0|[1-9]\d*)\.(0|[1-9]\d*)(?:-(?:0|[1-9]\d*|\d*[A-Za-z-][0-9A-Za-z-]*)(?:\.(?:0|[1-9]\d*|\d*[A-Za-z-][0-9A-Za-z-]*))*)?(?:\+(?:[0-9A-Za-z-]+(?:\.[0-9A-Za-z-]+)*))?$/;

const PACKAGE_INPUTS = [
  ['@blueking/chat-helper', 'INPUT_CHAT_HELPER_VERSION'],
  ['@blueking/chat-x', 'INPUT_CHAT_X_VERSION'],
  ['@blueking/ai-blueking', 'INPUT_AI_BLUEKING_VERSION'],
  ['ai-blueking-docs', 'INPUT_DOCS_VERSION'],
];

const fail = message => {
  console.error(`::error::${message}`);
  process.exit(1);
};

const parseNonNegativeInt = (raw, name, fallback) => {
  if (raw === undefined || raw === '') return fallback;
  if (!/^\d+$/.test(String(raw).trim())) {
    fail(`${name} 必须是非负整数秒数，当前为 "${raw}"`);
  }
  return Number(String(raw).trim());
};

const versionWaitSeconds = parseNonNegativeInt(process.env.VERSION_WAIT_SECONDS, 'VERSION_WAIT_SECONDS', 0);
const retryIntervalSeconds = parseNonNegativeInt(process.env.RETRY_INTERVAL_SECONDS, 'RETRY_INTERVAL_SECONDS', 10);
const writeVerifySeconds = parseNonNegativeInt(process.env.WRITE_VERIFY_SECONDS, 'WRITE_VERIFY_SECONDS', 60);

if (!TARGET_TAG) fail('缺少 TARGET_TAG');
if (!TARGET_TAG_WHITELIST.has(TARGET_TAG)) {
  fail(`TARGET_TAG 仅支持 ${[...TARGET_TAG_WHITELIST].join(' / ')}，当前为 "${TARGET_TAG}"`);
}
if (STAGE_TAG) {
  if (PROTECTED_TAGS.has(STAGE_TAG)) {
    fail(`STAGE_TAG 不能使用受保护的正式 tag："${STAGE_TAG}"`);
  }
  if (/^pv-/i.test(STAGE_TAG) || /preview/i.test(STAGE_TAG)) {
    fail(`STAGE_TAG "${STAGE_TAG}" 是预览 tag，正式提升流程默认拒绝预览批次`);
  }
  if (!STAGE_TAG_RE.test(STAGE_TAG)) {
    fail(`STAGE_TAG 必须是 [a-z]*-next / *-stage / *-canary 形式的临时 tag，当前为 "${STAGE_TAG}"`);
  }
  if (STAGE_TAG === TARGET_TAG) fail('STAGE_TAG 不能与 TARGET_TAG 相同');
}

const packages = [];
for (const [name, envKey] of PACKAGE_INPUTS) {
  const version = (process.env[envKey] || '').trim();
  if (!version) continue;
  if (!VERSION_RE.test(version)) fail(`${name} 的版本号 "${version}" 不合法（需要严格 semver，不含 v 前缀）`);
  if (/preview/i.test(version)) {
    fail(`${name} 的版本号 "${version}" 是预览版本；正式提升必须从 develop 重建正式版本，禁止直接提升预览版本`);
  }
  const hasPrerelease = version.includes('-');
  if (TARGET_TAG === 'latest' && hasPrerelease) {
    fail(`${name} 的版本号 "${version}" 是预发布版本，latest 仅允许稳定版`);
  }
  if ((TARGET_TAG === 'beta' || TARGET_TAG === 'rc') && !hasPrerelease) {
    fail(`${name} 的版本号 "${version}" 是正式版，${TARGET_TAG} 仅允许预发布版本`);
  }
  packages.push({ name, version });
}
if (packages.length === 0) fail('至少需要填写一个包的版本号');

const sleep = seconds => {
  if (seconds <= 0) return;
  execFileSync('sleep', [String(seconds)]);
};

const classifyNpmError = text => {
  const s = String(text || '');
  if (/\bE401\b|\bE403\b|Unauthorized|Forbidden/i.test(s)) return 'auth';
  if (/\bE404\b|404 Not Found/i.test(s)) return 'not-found';
  if (/\bE429\b|\bE5\d\d\b|ETIMEDOUT|ECONNRESET|ENOTFOUND|EAI_AGAIN|network|fetch failed|timeout/i.test(s)) {
    return 'retryable';
  }
  return 'unknown';
};

const runNpm = (args, { allowFailure = false } = {}) => {
  try {
    const stdout = execFileSync(NPM_BIN, [...args, '--registry', REGISTRY], {
      encoding: 'utf8',
      stdio: ['ignore', 'pipe', 'pipe'],
      env: { ...process.env, npm_config_registry: REGISTRY },
    }).trim();
    return { ok: true, stdout, stderr: '' };
  } catch (err) {
    const stdout = err.stdout ? String(err.stdout).trim() : '';
    const stderr = err.stderr ? String(err.stderr).trim() : '';
    if (allowFailure) return { ok: false, stdout, stderr, status: err.status, error: err };
    throw new Error(`npm ${args.join(' ')} 失败: ${stderr || stdout || err.message}`);
  }
};

const viewVersionState = (name, version) => {
  const res = runNpm(['view', `${name}@${version}`, 'version'], { allowFailure: true });
  if (res.ok) {
    return res.stdout === version
      ? { state: 'exists' }
      : { state: 'unknown', detail: `npm view 输出 "${res.stdout}" 与预期版本不符` };
  }
  const kind = classifyNpmError(`${res.stderr}\n${res.stdout}`);
  if (kind === 'not-found') return { state: 'missing' };
  if (kind === 'auth') {
    throw new Error(`npm 认证失败，无法查询 ${name}@${version}：${res.stderr || res.stdout}`);
  }
  if (kind === 'retryable') return { state: 'retryable', detail: res.stderr || res.stdout };
  return { state: 'unknown', detail: res.stderr || res.stdout };
};

// 先等齐所有目标版本可见，再开始任何快照/写入。
const waitForAllVersions = () => {
  const deadline = Date.now() + versionWaitSeconds * 1000;
  const pending = new Map(packages.map(pkg => [pkg.name, pkg]));
  let logged = false;
  while (pending.size > 0) {
    for (const [name, pkg] of [...pending.entries()]) {
      const result = viewVersionState(name, pkg.version);
      if (result.state === 'exists') {
        pending.delete(name);
        console.log(`✓ ${name}@${pkg.version} 在 ${REGISTRY} 可见`);
        continue;
      }
      if (result.state === 'unknown') {
        throw new Error(`${name}@${pkg.version} 状态未知：${result.detail}`);
      }
      const remainMs = deadline - Date.now();
      if (remainMs <= 0) {
        throw new Error(
          `${name}@${pkg.version} 在 ${REGISTRY} 不可见（已等待 ${versionWaitSeconds}s）：${result.detail || '版本不存在'}`,
        );
      }
      if (!logged) {
        console.log(
          `等待目标版本在 npm 变为可见（最长 ${versionWaitSeconds}s，间隔 ${retryIntervalSeconds}s）...`,
        );
        logged = true;
      }
    }
    if (pending.size === 0) break;
    const remainMs = deadline - Date.now();
    if (remainMs <= 0) continue;
    sleep(Math.min(retryIntervalSeconds, Math.max(1, Math.ceil(remainMs / 1000))));
  }
};

const getDistTags = (name, version) => {
  const res = runNpm(['view', `${name}@${version}`, 'dist-tags', '--json'], { allowFailure: true });
  if (!res.ok) {
    const kind = classifyNpmError(`${res.stderr}\n${res.stdout}`);
    const err = new Error(
      kind === 'auth'
        ? `npm 认证失败，无法读取 ${name} 的 dist-tags：${res.stderr || res.stdout}`
        : `读取 ${name}@${version} 的 dist-tags 失败：${res.stderr || res.stdout || res.error?.message}`,
    );
    err.kind = kind;
    throw err;
  }
  if (!res.stdout) throw new Error(`读取 ${name}@${version} 的 dist-tags 返回空输出`);
  let tags;
  try {
    tags = JSON.parse(res.stdout);
  } catch {
    throw new Error(`解析 ${name}@${version} 的 dist-tags JSON 失败：${res.stdout.slice(0, 200)}`);
  }
  if (!tags || typeof tags !== 'object' || Array.isArray(tags)) {
    throw new Error(`${name}@${version} 的 dist-tags 不是合法对象`);
  }
  return tags;
};

/**
 * 轮询读取 tags 直到 predicate 成立或超时；读失败（非认证）会限时重试，不直接抛出。
 * 返回 { ok, tags (最后一次成功读取的 tags), error (最后一次错误), authError }。
 */
const pollTags = (name, version, predicate, { timeoutSeconds = writeVerifySeconds } = {}) => {
  const deadline = Date.now() + timeoutSeconds * 1000;
  let lastTags = null;
  let lastError = null;
  while (true) {
    try {
      const tags = getDistTags(name, version);
      lastTags = tags;
      lastError = null;
      if (predicate(tags)) return { ok: true, tags };
    } catch (err) {
      if (err.kind === 'auth') {
        return { ok: false, tags: lastTags, error: err, authError: true };
      }
      lastError = err;
    }
    if (Date.now() >= deadline) {
      return { ok: false, tags: lastTags, error: lastError, authError: false };
    }
    const remainMs = deadline - Date.now();
    sleep(Math.min(retryIntervalSeconds, Math.max(1, Math.ceil(remainMs / 1000))));
  }
};

const hasTag = (tags, tag) => Object.prototype.hasOwnProperty.call(tags, tag);

const state = [];
const ops = [];

const describeValue = value => (value === undefined ? '不存在' : value);

const rollback = () => {
  console.error('检测到失败，开始只回滚本次确认写入的 dist-tag 改动...');
  const unresolved = [];
  for (const op of [...ops].reverse()) {
    if (!['applied', 'uncertain'].includes(op.status)) continue;
    const read = pollTags(op.name, op.version, () => true, { timeoutSeconds: writeVerifySeconds });
    if (!read.ok || !read.tags) {
      console.error(`  ⚠️ ${op.name} ${op.tag} 当前状态无法确认：${read.error?.message || '未知错误'}`);
      unresolved.push({ op, current: '未知（读取失败）' });
      continue;
    }
    const current = read.tags;
    if (current[op.tag] === op.from) {
      op.status = 'restored';
      console.error(`  ✓ ${op.name}: ${op.tag} 已是原值 ${describeValue(op.from)}，无需恢复`);
      continue;
    }
    if (current[op.tag] !== op.to) {
      console.error(
        `  ⚠️ ${op.name} 的 ${op.tag} 当前为 ${describeValue(current[op.tag])}，既不是本次写入值 ${describeValue(op.to)} 也不是原值 ${describeValue(op.from)}，跳过回滚（不覆盖他人改动）`,
      );
      unresolved.push({ op, current: describeValue(current[op.tag]) });
      continue;
    }
    try {
      if (op.from === undefined) {
        runNpm(['dist-tag', 'rm', op.name, op.tag], { allowFailure: true });
        const after = pollTags(op.name, op.version, tags => !hasTag(tags, op.tag), {
          timeoutSeconds: writeVerifySeconds,
        });
        if (!after.ok || !after.tags) {
          throw new Error(after.error?.message || '确认移除失败');
        }
        if (hasTag(after.tags, op.tag)) throw new Error(`${op.tag} 仍存在 (${after.tags[op.tag]})`);
        console.error(`  ✓ ${op.name}: 已移除 ${op.tag}`);
      } else {
        runNpm(['dist-tag', 'add', `${op.name}@${op.from}`, op.tag], { allowFailure: true });
        const after = pollTags(op.name, op.version, tags => tags[op.tag] === op.from, {
          timeoutSeconds: writeVerifySeconds,
        });
        if (!after.ok || !after.tags) {
          throw new Error(after.error?.message || '确认恢复失败');
        }
        if (after.tags[op.tag] !== op.from) {
          throw new Error(`${op.tag} 当前为 ${describeValue(after.tags[op.tag])}，预期恢复为 ${op.from}`);
        }
        console.error(`  ✓ ${op.name}: ${op.tag} 已恢复为 ${op.from}`);
      }
      op.status = 'restored';
    } catch (rollbackError) {
      console.error(`  ⚠️ ${op.name} ${op.tag} 回滚失败：${rollbackError.message}`);
      unresolved.push({ op, current: '未知/恢复失败' });
    }
  }
  if (unresolved.length > 0) {
    console.error('\n以下改动未能确认恢复，请人工核对：');
    for (const { op, current } of unresolved) {
      console.error(
        `  - ${op.name}: tag=${op.tag}，原值=${describeValue(op.from)}，本次写入=${describeValue(op.to)}，当前=${current}`,
      );
      if (op.from === undefined) {
        console.error(`    恢复建议：npm dist-tag rm ${op.name} ${op.tag} --registry ${REGISTRY}`);
      } else {
        console.error(`    恢复建议：npm dist-tag add ${op.name}@${op.from} ${op.tag} --registry ${REGISTRY}`);
      }
    }
  } else {
    console.error('本次已确认的改动均已恢复（或已处于原值）。');
  }
};

const executeOp = (op, preStatePredicate, desiredPredicate, commandArgs, description) => {
  // 写前读取确认状态；此阶段命令尚未发出，失败时 op 仍为 planned，无需回滚
  const beforeRead = pollTags(op.name, op.version, () => true, {
    timeoutSeconds: writeVerifySeconds,
  });
  if (!beforeRead.ok || !beforeRead.tags) {
    throw new Error(`${op.name} ${description} 写前读取 tags 失败：${beforeRead.error?.message || '未知错误'}`);
  }
  const current = beforeRead.tags;
  if (desiredPredicate(current)) {
    op.status = 'skipped';
    console.log(`  ${op.name} ${description} 已是目标状态，跳过`);
    return;
  }
  if (!preStatePredicate(current)) {
    throw new Error(
      `${op.name} ${description} 前置状态已变化（当前 tags=${JSON.stringify(current)}），中止，避免影响其他批次`,
    );
  }

  // 从发出写命令起标记为 uncertain；若后续读失败/超时，按 uncertain 纳入核对与恢复清单
  op.status = 'uncertain';
  op.commandIssued = true;
  let commandError = null;
  try {
    const res = runNpm(commandArgs);
    if (res.stdout) console.log(`  ${res.stdout.replaceAll('\n', '\n  ')}`);
  } catch (err) {
    commandError = err;
  }

  const verified = pollTags(op.name, op.version, desiredPredicate, { timeoutSeconds: writeVerifySeconds });
  if (verified.ok && verified.tags) {
    op.status = 'applied';
    if (commandError) {
      console.log(`  ⚠️ ${op.name} ${description} 命令报错但复核已生效：${commandError.message}`);
    }
    return;
  }

  // 已发出写命令但未能确认达到目标状态：一律保持 uncertain，统一进入回滚重新取证。
  // 不能用本轮 pollTags 返回的历史 lastTags（可能来自写前，且同时伴随 error/timeout）判定 not-applied。
  op.status = 'uncertain';
  console.error(
    `  ${op.name} ${description} 写后未能确认目标状态（${verified.authError ? '认证错误' : verified.error?.message || '超时'}${verified.tags ? `，最后可读 tags=${JSON.stringify(verified.tags)}` : ''}）`,
  );
  throw new Error(
    `${op.name} ${description} 未确认生效（${commandError ? commandError.message : verified.error?.message || '超时或状态异常'}）`,
  );
};

try {
  // 1. 等齐所有版本，再集中取快照并做完整预检
  waitForAllVersions();

  console.log('\n预检与计划：');
  const pendingAdds = [];
  const pendingRemoves = [];
  for (const pkg of packages) {
    const before = getDistTags(pkg.name, pkg.version);
    state.push({ ...pkg, before });
    console.log(`${pkg.name}@${pkg.version} 当前 dist-tags: ${JSON.stringify(before)}`);

    if (STAGE_TAG) {
      const stageExists = hasTag(before, STAGE_TAG);
      if (stageExists) {
        if (before[STAGE_TAG] !== pkg.version) {
          throw new Error(
            `${pkg.name} 的 ${STAGE_TAG}=${before[STAGE_TAG]} 不是目标版本 ${pkg.version}，拒绝操作（避免删错另一批次）`,
          );
        }
        if (before[TARGET_TAG] !== pkg.version) {
          pendingAdds.push({
            name: pkg.name,
            version: pkg.version,
            tag: TARGET_TAG,
            from: before[TARGET_TAG],
            to: pkg.version,
            status: 'planned',
          });
        }
        pendingRemoves.push({
          name: pkg.name,
          version: pkg.version,
          tag: STAGE_TAG,
          from: pkg.version,
          to: undefined,
          status: 'planned',
        });
      } else if (before[TARGET_TAG] === pkg.version) {
        console.log(`  ${pkg.name} 已提升到 ${TARGET_TAG}=${pkg.version} 且无 ${STAGE_TAG}，幂等跳过`);
      } else {
        throw new Error(
          `${pkg.name} 缺少临时 tag ${STAGE_TAG}，且 ${TARGET_TAG}=${before[TARGET_TAG]} 不是 ${pkg.version}，中止`,
        );
      }
    } else if (before[TARGET_TAG] !== pkg.version) {
      pendingAdds.push({
        name: pkg.name,
        version: pkg.version,
        tag: TARGET_TAG,
        from: before[TARGET_TAG],
        to: pkg.version,
        status: 'planned',
      });
    } else {
      console.log(`  ${pkg.name} ${TARGET_TAG}=${pkg.version} 已对齐，幂等跳过`);
    }
  }
  // 统一操作顺序：先全部 add 目标 tag，再全部清理 stage tag；计划、执行、逆序恢复共用
  ops.push(...pendingAdds, ...pendingRemoves);

  if (DRY_RUN) {
    console.log('\n[dry-run] 将执行以下操作：');
    if (ops.length === 0) console.log('  （无需改动）');
    for (const op of ops) {
      if (op.to === undefined) {
        console.log(`  npm dist-tag rm ${op.name} ${op.tag}`);
      } else {
        console.log(`  npm dist-tag add ${op.name}@${op.to} ${op.tag}`);
      }
    }
    console.log('[dry-run] 未改动任何 dist-tag');
    process.exit(0);
  }

  // 2. 按统一操作序列执行
  for (const op of ops) {
    if (op.tag === TARGET_TAG) {
      console.log(`\n提升 ${op.name}: ${TARGET_TAG} ${describeValue(op.from)} -> ${op.version}`);
      executeOp(
        op,
        current => current[TARGET_TAG] === op.from && (!STAGE_TAG || current[STAGE_TAG] === op.version),
        current => current[TARGET_TAG] === op.version,
        ['dist-tag', 'add', `${op.name}@${op.version}`, TARGET_TAG],
        `提升 ${TARGET_TAG}`,
      );
      console.log(`  ✓ ${op.name}: ${TARGET_TAG}=${op.version}`);
    } else {
      console.log(`\n清理 ${op.name} 的临时 tag ${STAGE_TAG}`);
      executeOp(
        op,
        current => current[TARGET_TAG] === op.version && current[STAGE_TAG] === op.version,
        current => !hasTag(current, STAGE_TAG),
        ['dist-tag', 'rm', op.name, STAGE_TAG],
        `清理 ${STAGE_TAG}`,
      );
      console.log(`  ✓ ${op.name}: 已移除 ${STAGE_TAG}`);
    }
  }

  // 3. 最终校验：目标 tag 与临时 tag；其它 tag 若被外部并发改动只告警、不回滚他人内容
  for (const item of state) {
    const read = pollTags(item.name, item.version, () => true, { timeoutSeconds: writeVerifySeconds });
    if (!read.ok || !read.tags) {
      throw new Error(`${item.name}: 最终校验读取 dist-tags 失败：${read.error?.message || '未知错误'}`);
    }
    const tags = read.tags;
    if (tags[TARGET_TAG] !== item.version) {
      throw new Error(`${item.name}: 最终 ${TARGET_TAG}=${tags[TARGET_TAG]}，预期 ${item.version}`);
    }
    if (STAGE_TAG && hasTag(tags, STAGE_TAG)) {
      throw new Error(`${item.name}: 最终仍存在临时 tag ${STAGE_TAG}=${tags[STAGE_TAG]}`);
    }
    for (const [tag, value] of Object.entries(item.before)) {
      if (tag === TARGET_TAG || tag === STAGE_TAG) continue;
      if (tags[tag] !== value) {
        console.warn(
          `::warning::${item.name} 的非本次目标 tag "${tag}" 发生变化：${value} -> ${JSON.stringify(tags[tag])}（未改动，请确认是否并发发布导致）`,
        );
      }
    }
    for (const tag of Object.keys(tags)) {
      if (tag === TARGET_TAG || tag === STAGE_TAG) continue;
      if (!hasTag(item.before, tag)) {
        console.warn(
          `::warning::${item.name} 出现非本次目标的新 tag "${tag}"=${tags[tag]}（未改动，请确认是否并发发布导致）`,
        );
      }
    }
    console.log(`✓ ${item.name}: ${JSON.stringify(tags)}`);
  }
  console.log('\n全部 dist-tag 提升完成');
} catch (err) {
  console.error(`::error::${err.message}`);
  if (!DRY_RUN) rollback();
  process.exit(1);
}
