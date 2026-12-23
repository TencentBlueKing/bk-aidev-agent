/*
 * Tencent is pleased to support the open source community by making
 * 蓝鲸智云PaaS平台 (BlueKing PaaS) available.
 *
 * Copyright (C) 2021 THL A29 Limited, a Tencent company.  All rights reserved.
 *
 * 蓝鲸智云PaaS平台 (BlueKing PaaS) is licensed under the MIT License.
 */
// 一次性只读检查，可单独复制到接入项目运行。动态绑定只能提示来源，不能据此自动改写权限。
import { lstatSync, readdirSync, readFileSync } from 'node:fs';
import { basename, join, relative } from 'node:path';

const props = {
  sendWhileStreaming: 'sessionSteer',
  enableMessageCollapse: 'messageCollapse',
  enableMessageMinimap: 'messageMinimap',
  supportUpload: 'fileUpload',
};
const tools = {
  edit: 'messageEdit',
  delete: 'messageDelete',
  copy: 'messageCopy',
  rebuild: 'messageRebuild',
  fork: 'sessionFork',
  share: 'messageShare',
  like: 'messageFeedback.like',
  unlike: 'messageFeedback.unlike',
};
const skipped = new Set(['node_modules', 'dist', 'build', 'coverage', 'vendor', '.git', '.vite', '.cache']);
const names = Object.keys(props).flatMap(name => [name, name.replace(/[A-Z]/g, ch => `-${ch.toLowerCase()}`)]);
const oldName = new RegExp(`\\b(${names.join('|')})\\b`, 'g');
const tags = /<(?:[a-z]+-)?(?:chat-?container|chat-?input|message-?container)\b(?:[^"'>]|"[^"]*"|'[^']*')*>/gi;

function check(path) {
  const text = readFileSync(path, 'utf8');
  const findings = [];
  for (const match of text.matchAll(oldName)) {
    const raw = match[1];
    const key = raw.replace(/-([a-z])/g, (_, ch) => ch.toUpperCase());
    // 快捷指令和 promptSetting 的 supportUpload 是接口数据，保留其对象类型与 vision 访问。
    if (key === 'supportUpload') {
      const rest = text.slice(match.index + raw.length, match.index + raw.length + 100);
      if (/^\s*(?:\??\.vision\b|\??:\s*(?:\{|ISupportUpload\b|[\w?.]+\.support_upload\b))/.test(rest)) continue;
    }
    findings.push([match.index, `${raw} → features.${props[key]}`]);
  }

  for (const match of text.matchAll(/\bhidden\b(?=["']?\s*[?:=,}])/g)) {
    const prefix = text.slice(Math.max(0, match.index - 100), match.index);
    // 对象外的赋值不复用上一个工具对象的 id。
    if (/tool\??\.$/i.test(prefix)) {
      findings.push([match.index, 'hidden → 核查工具 ID，自定义按钮按条件加入数组']);
      continue;
    }
    const start = text.lastIndexOf('{', match.index);
    if (start < 0 || start < text.lastIndexOf('}', match.index)) continue;
    const end = text.indexOf('}', match.index);
    const item = text.slice(
      Math.max(start, match.index - 500),
      end === -1 ? match.index + 500 : Math.min(end, match.index + 500),
    );
    const id = item.match(/\bid["']?\s*:\s*['"](\w+)['"]/i)?.[1];
    if (!/\bid\b|\.\.\.\s*\w*tool\b/i.test(item)) continue;
    const name = Object.hasOwn(tools, id)
      ? `features.${tools[id]}（取反）`
      : '核查工具 ID，自定义按钮按条件加入数组';
    findings.push([match.index, `hidden → ${name}`]);
  }

  for (const match of text.matchAll(tags)) {
    if (/\bv-bind\s*=|\{\s*\.\.\./.test(match[0])) {
      findings.push([match.index, '请核查对象透传的来源（v-bind 或 JSX 展开）']);
    }
  }
  const lines = text.split('\n');
  let line = 0;
  let offset = 0;
  for (const [index, note] of findings.sort((a, b) => a[0] - b[0])) {
    while (offset + lines[line].length < index) offset += lines[line++].length + 1;
    console.log(`${relative(process.cwd(), path) || path}:${line + 1}  ${note}`);
  }
  return findings.length;
}

function* files(path) {
  const stats = lstatSync(path);
  if (stats.isSymbolicLink() || skipped.has(basename(path))) return;
  if (stats.isDirectory()) {
    for (const name of readdirSync(path)) yield* files(join(path, name));
  } else if (/\.(?:vue|[cm]?[tj]sx?|html?)$/i.test(path) && !/check-features-migration(?:\.test)?\.mjs$/.test(path)) {
    yield path;
  }
}

const roots = process.argv.slice(2);
if (roots.includes('--help')) {
  console.log(
    'node check-features-migration.mjs [目录或文件 ...]，默认检查当前目录。发现候选项时返回 1，读取失败返回 2。',
  );
} else {
  let count = 0;
  try {
    for (const root of roots.length ? roots : ['.']) {
      for (const path of files(root)) count += check(path);
    }
    console.log(`发现 ${count} 处待核查项。扫描使用文本匹配，不会修改文件。`);
    process.exitCode = count ? 1 : 0;
  } catch (error) {
    console.error(error.message);
    process.exitCode = 2;
  }
}
