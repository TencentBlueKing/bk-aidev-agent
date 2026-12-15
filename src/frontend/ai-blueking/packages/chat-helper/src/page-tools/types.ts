/*
 * Tencent is pleased to support the open source community by making
 * 蓝鲸智云PaaS平台 (BlueKing PaaS) available.
 *
 * Copyright (C) 2021 THL A29 Limited, a Tencent company.  All rights reserved.
 */

import type { JSONSchema4 } from 'json-schema';

export type PageToolEffect = 'read' | 'ui' | 'write';

export interface FieldDiff {
  field: string;
  from?: unknown;
  to?: unknown;
}

export interface SafeResult {
  ok: boolean;
  data?: Record<string, unknown>;
  error?: string;
  hint?: string;
}

export interface PageContext {
  origin: string;
  path: string;
  sessionCode?: string;
  runId?: string;
}

export interface PageTool<T = Record<string, unknown>> {
  name: string;
  description: string;
  parameters: JSONSchema4;
  effect: PageToolEffect;
  canRun: (ctx: PageContext) => boolean;
  preview?: (args: T, ctx: PageContext) => FieldDiff[];
  execute: (args: T, ctx: PageContext) => Promise<SafeResult>;
}

export interface PageToolDeclaration {
  name: string;
  description: string;
  parameters: JSONSchema4;
}

export interface PageToolWireResult {
  role: 'tool';
  toolCallId: string;
  content: string;
  name?: string;
}

export interface PageToolConfirmState {
  title: string;
  target: string;
  diffs: FieldDiff[];
  scope: string;
  status: 'pending' | 'confirmed' | 'denied';
}

export interface AggregatedPageToolCall {
  toolCallId: string;
  name: string;
  arguments: string;
  threadId: string;
  runId: string;
  hasBackendResult: boolean;
  ended: boolean;
  executed: boolean;
}
