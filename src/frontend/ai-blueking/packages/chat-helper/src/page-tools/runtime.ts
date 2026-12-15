/*
 * Tencent is pleased to support the open source community by making
 * 蓝鲸智云PaaS平台 (BlueKing PaaS) available.
 *
 * Copyright (C) 2021 THL A29 Limited, a Tencent company.  All rights reserved.
 */

import { PageToolCallAggregator, opaqueRunId } from './aggregate';
import { createPageToolRegistry } from './registry';
import { boundJsonContent, parseToolArguments, redactDiffs, sameOriginContext } from './wire';

import type { IEvent } from '../event/type';
import type {
  AggregatedPageToolCall,
  PageContext,
  PageTool,
  PageToolConfirmState,
  PageToolDeclaration,
  PageToolWireResult,
  SafeResult,
} from './types';

const EXECUTE_TIMEOUT_MS = 10_000;
const CONFIRM_TIMEOUT_MS = 60_000;
const MAX_CONTINUES = 6;

type AttachConfirm = (toolCallId: string, confirm: PageToolConfirmState | undefined) => void;

export interface PageToolRuntime {
  aggregator: PageToolCallAggregator;
  confirm: (toolCallId: string) => void;
  readonly continueCount: number;
  deny: (toolCallId: string) => void;
  dispose: () => void;
  freezeDeclarations: () => PageToolDeclaration[];
  getConfirm: (toolCallId: string) => PageToolConfirmState | undefined;
  ingestEvent: (event: IEvent) => void;
  register: (tools: PageTool[]) => () => void;
  resetBatch: () => void;
  resetContinueCount: () => void;
  revoke: () => void;
  runPending: (params: {
    sessionCode: string;
    isActive: () => boolean;
    attachConfirm: AttachConfirm;
    abortSignal?: AbortSignal;
  }) => Promise<PageToolWireResult[]>;
}

function resultOk(content: string): boolean {
  try {
    const parsed = JSON.parse(content) as { ok?: boolean };
    return parsed?.ok === true;
  } catch {
    return false;
  }
}

export function createPageToolRuntime(): PageToolRuntime {
  const registry = createPageToolRegistry();
  const aggregator = new PageToolCallAggregator();
  const confirms = new Map<string, PageToolConfirmState>();
  const confirmWaiters = new Map<string, { resolve: (ok: boolean) => void }>();
  let continueCount = 0;
  let disposed = false;

  const pageContext = (sessionCode?: string, runId?: string): PageContext => ({
    ...sameOriginContext(),
    sessionCode,
    runId,
  });

  const resetBatch = () => {
    aggregator.reset();
    confirms.clear();
    for (const waiter of confirmWaiters.values()) {
      waiter.resolve(false);
    }
    confirmWaiters.clear();
  };

  const dispose = () => {
    disposed = true;
    registry.dispose();
    resetBatch();
    continueCount = 0;
  };

  const waitConfirm = (toolCallId: string, timeoutMs: number, abortSignal?: AbortSignal): Promise<boolean> =>
    new Promise(resolve => {
      const timer = setTimeout(() => {
        confirmWaiters.delete(toolCallId);
        resolve(false);
      }, timeoutMs);
      const onAbort = () => {
        clearTimeout(timer);
        confirmWaiters.delete(toolCallId);
        resolve(false);
      };
      abortSignal?.addEventListener('abort', onAbort, { once: true });
      confirmWaiters.set(toolCallId, {
        resolve: ok => {
          clearTimeout(timer);
          abortSignal?.removeEventListener('abort', onAbort);
          confirmWaiters.delete(toolCallId);
          resolve(ok);
        },
      });
    });

  const confirm = (toolCallId: string) => {
    const state = confirms.get(toolCallId);
    if (state) {
      state.status = 'confirmed';
    }
    confirmWaiters.get(toolCallId)?.resolve(true);
  };

  const deny = (toolCallId: string) => {
    const state = confirms.get(toolCallId);
    if (state) {
      state.status = 'denied';
    }
    confirmWaiters.get(toolCallId)?.resolve(false);
  };

  const shouldAutoRun = (tool: PageTool): boolean => tool.effect === 'read' || tool.effect === 'ui';

  const failResult = (call: AggregatedPageToolCall, error: string): PageToolWireResult => ({
    role: 'tool',
    toolCallId: call.toolCallId,
    name: call.name,
    content: boundJsonContent({ ok: false, error, hint: '请核对页面' }),
  });

  const executeOne = async (
    call: AggregatedPageToolCall,
    ctx: PageContext,
    attachConfirm: AttachConfirm,
    abortSignal?: AbortSignal,
  ): Promise<PageToolWireResult> => {
    const tool = registry.get(call.name);
    if (!tool) {
      return failResult(call, 'unknown_tool');
    }
    if (!tool.canRun(ctx)) {
      return failResult(call, 'denied');
    }
    const args = parseToolArguments(call.arguments);
    if (tool.effect === 'write' || !shouldAutoRun(tool)) {
      const diffs = redactDiffs(tool.preview?.(args, ctx) ?? []);
      const confirmState: PageToolConfirmState = {
        title: tool.description || tool.name,
        target: tool.name,
        diffs,
        scope: ctx.path,
        status: 'pending',
      };
      confirms.set(call.toolCallId, confirmState);
      attachConfirm(call.toolCallId, confirmState);
      const ok = await waitConfirm(call.toolCallId, CONFIRM_TIMEOUT_MS, abortSignal);
      attachConfirm(call.toolCallId, confirms.get(call.toolCallId));
      if (!ok) {
        return failResult(call, 'denied');
      }
    }
    if (abortSignal?.aborted || disposed) {
      return failResult(call, 'cancelled');
    }
    try {
      const result = await Promise.race([
        tool.execute(args, ctx),
        new Promise<SafeResult>((_, reject) => {
          const timer = setTimeout(() => reject(new Error('timeout')), EXECUTE_TIMEOUT_MS);
          abortSignal?.addEventListener(
            'abort',
            () => {
              clearTimeout(timer);
              reject(new Error('cancelled'));
            },
            { once: true },
          );
        }),
      ]);
      return {
        role: 'tool',
        toolCallId: call.toolCallId,
        name: call.name,
        content: boundJsonContent(result),
      };
    } catch (error) {
      const message = error instanceof Error ? error.message : 'execute_failed';
      return failResult(call, message === 'timeout' ? 'timeout' : message);
    }
  };

  const runPending: PageToolRuntime['runPending'] = async ({ sessionCode, isActive, attachConfirm, abortSignal }) => {
    if (disposed || !isActive() || continueCount >= MAX_CONTINUES) {
      return [];
    }
    const names = new Set(registry.list().map(tool => tool.name));
    const calls = aggregator.executableCalls(names);
    if (!calls.length) {
      return [];
    }
    const ctx = pageContext(sessionCode, aggregator.currentRunId);
    const results: PageToolWireResult[] = [];
    for (const call of calls) {
      if (!isActive() || disposed || abortSignal?.aborted) {
        results.push(failResult(call, 'cancelled'));
        continue;
      }
      const result = await executeOne(call, ctx, attachConfirm, abortSignal);
      results.push(result);
      if (!resultOk(result.content)) {
        const skipRest = calls.slice(calls.indexOf(call) + 1);
        for (const rest of skipRest) {
          results.push(failResult(rest, 'skipped_dependent'));
        }
        break;
      }
    }
    aggregator.markExecuted(results.map(item => item.toolCallId));
    continueCount += 1;
    return results;
  };

  return {
    aggregator,
    get continueCount() {
      return continueCount;
    },
    register: tools => {
      continueCount = 0;
      return registry.register(tools);
    },
    dispose,
    revoke: () => {
      registry.revoke();
      resetBatch();
      continueCount = 0;
    },
    freezeDeclarations: () => registry.freezeDeclarations(),
    ingestEvent: event => aggregator.ingest(event),
    resetBatch,
    resetContinueCount: () => {
      continueCount = 0;
    },
    runPending,
    confirm,
    deny,
    getConfirm: id => confirms.get(id),
  };
}

export { opaqueRunId };
