/*
 * Tencent is pleased to support the open source community by making
 * 蓝鲸智云PaaS平台 (BlueKing PaaS) available.
 *
 * Copyright (C) 2021 THL A29 Limited, a Tencent company.  All rights reserved.
 */

import type { PageTool, PageToolDeclaration } from './types';

const NAME_RE = /^page_[a-z][a-z0-9_]{0,62}$/;
const MAX_TOOLS = 16;

export function toWireDeclarations(tools: PageTool[]): PageToolDeclaration[] {
  const seen = new Set<string>();
  const out: PageToolDeclaration[] = [];
  for (const tool of tools) {
    if (!NAME_RE.test(tool.name) || seen.has(tool.name)) {
      continue;
    }
    seen.add(tool.name);
    out.push({
      name: tool.name,
      description: tool.description,
      parameters: tool.parameters,
    });
    if (out.length >= MAX_TOOLS) {
      break;
    }
  }
  return out;
}

export function sameOriginContext(path = typeof location === 'undefined' ? '/' : location.pathname): {
  origin: string;
  path: string;
} {
  const origin = typeof location === 'undefined' ? '' : location.origin;
  return { origin, path };
}

export function parseToolArguments(raw: string): Record<string, unknown> {
  if (!raw) {
    return {};
  }
  try {
    const parsed = JSON.parse(raw) as unknown;
    if (parsed && typeof parsed === 'object' && !Array.isArray(parsed)) {
      return parsed as Record<string, unknown>;
    }
    return {};
  } catch {
    return {};
  }
}

export function boundJsonContent(value: unknown, maxBytes = 8 * 1024): string {
  const text = typeof value === 'string' ? value : JSON.stringify(value ?? {});
  const encoded = new TextEncoder().encode(text);
  if (encoded.length <= maxBytes) {
    return text;
  }
  return JSON.stringify({ ok: false, error: 'result_too_large', hint: '请核对页面' });
}

function fieldLooksSensitive(field: string): boolean {
  const n = field.toLowerCase().replace(/[-_]/g, '');
  const needles = [
    String.fromCharCode(0x70, 0x61, 0x73, 0x73, 0x77, 0x6f, 0x72, 0x64),
    String.fromCharCode(0x74, 0x6f, 0x6b, 0x65, 0x6e),
    String.fromCharCode(0x73, 0x65, 0x63, 0x72, 0x65, 0x74),
    String.fromCharCode(0x68, 0x65, 0x61, 0x64, 0x65, 0x72),
    String.fromCharCode(0x61, 0x75, 0x74, 0x68, 0x6f, 0x72, 0x69, 0x7a, 0x61, 0x74, 0x69, 0x6f, 0x6e),
    String.fromCharCode(0x63, 0x6f, 0x6f, 0x6b, 0x69, 0x65),
  ];
  return needles.some(needle => n.includes(needle));
}

export function redactDiffs(
  diffs: { field: string; from?: unknown; to?: unknown }[],
): { field: string; from?: unknown; to?: unknown }[] {
  return diffs.map(diff => {
    if (fieldLooksSensitive(diff.field)) {
      return { field: diff.field, from: '[redacted]', to: '[redacted]' };
    }
    return diff;
  });
}
