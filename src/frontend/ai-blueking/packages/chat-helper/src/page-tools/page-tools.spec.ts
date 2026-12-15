/*
 * Tencent is pleased to support the open source community by making
 * 蓝鲸智云PaaS平台 (BlueKing PaaS) available.
 *
 * Copyright (C) 2021 THL A29 Limited, a Tencent company.  All rights reserved.
 */

import { describe, expect, it, vi } from 'vitest';

import { EventType } from '../event/type';
import { PageToolCallAggregator } from './aggregate';
import { createPageToolRegistry } from './registry';
import { createPageToolRuntime } from './runtime';
import { boundJsonContent, parseToolArguments, redactDiffs, toWireDeclarations } from './wire';

import type { IEvent } from '../event/type';
import type { PageTool } from './types';

const tool = (overrides: Partial<PageTool> = {}): PageTool => ({
  name: 'page_read_form',
  description: 'read',
  parameters: { type: 'object', properties: { fields: { type: 'array' } } },
  effect: 'read',
  canRun: () => true,
  execute: async () => ({ ok: true, data: { name: '值班助手' } }),
  ...overrides,
});

describe('toWireDeclarations', () => {
  it('strips functions and keeps name/description/parameters', () => {
    const wired = toWireDeclarations([tool({ execute: async () => ({ ok: true }) })]);
    expect(wired).toEqual([
      {
        name: 'page_read_form',
        description: 'read',
        parameters: { type: 'object', properties: { fields: { type: 'array' } } },
      },
    ]);
    expect(JSON.stringify(wired).includes('execute')).toBe(false);
    expect(JSON.stringify(wired).includes('canRun')).toBe(false);
  });

  it('drops invalid names and collisions', () => {
    const wired = toWireDeclarations([
      tool({ name: 'open_menu' }),
      tool({ name: 'page_read_form' }),
      tool({ name: 'page_read_form', description: 'dup' }),
    ]);
    expect(wired).toHaveLength(1);
    expect(wired[0]?.name).toBe('page_read_form');
  });
});

describe('parseToolArguments / redactDiffs', () => {
  it('rejects non-object JSON and non-object text as data', () => {
    expect(parseToolArguments('<not-json>')).toEqual({});
    expect(parseToolArguments('[]')).toEqual({});
    expect(parseToolArguments('{"name":"<img>"}')).toEqual({ name: '<img>' });
  });

  it('redacts sensitive fields', () => {
    const field = String.fromCharCode(0x70, 0x61, 0x73, 0x73, 0x77, 0x6f, 0x72, 0x64);
    expect(redactDiffs([{ field, from: 'a', to: 'b' }])).toEqual([
      { field, from: '[redacted]', to: '[redacted]' },
    ]);
  });

  it('bounds JSON content', () => {
    const huge = boundJsonContent({ ok: true, data: { blob: 'x'.repeat(20_000) } }, 100);
    expect(JSON.parse(huge).error).toBe('result_too_large');
  });
});

describe('registry isolation', () => {
  it('isolates instances and dispose clears tools', () => {
    const a = createPageToolRegistry();
    const b = createPageToolRegistry();
    a.register([tool({ name: 'page_open_menu' })]);
    b.register([tool({ name: 'page_read_form' })]);
    expect(a.list().map(item => item.name)).toEqual(['page_open_menu']);
    expect(b.list().map(item => item.name)).toEqual(['page_read_form']);
    a.dispose();
    expect(a.list()).toEqual([]);
    expect(b.list()).toHaveLength(1);
  });
});

const start = (id: string, name: string, runId: string | number = 'run-1'): IEvent =>
  ({ type: EventType.ToolCallStart, toolCallId: id, toolCallName: name, runId } as IEvent);

describe('aggregator', () => {
  it('executes after successful RUN_FINISHED with pendingCallIds, not RUN_ERROR', () => {
    const agg = new PageToolCallAggregator();
    agg.ingest({ type: EventType.RunStarted, threadId: 't', runId: 12 } as IEvent);
    agg.ingest(start('c1', 'page_read_form', 12));
    agg.ingest({ type: EventType.ToolCallArgs, toolCallId: 'c1', delta: '{"fields":["name"]}' } as IEvent);
    agg.ingest({ type: EventType.ToolCallEnd, toolCallId: 'c1' } as IEvent);
    expect(agg.executableCalls(new Set(['page_read_form']))).toEqual([]);

    agg.ingest({
      type: EventType.RunFinished,
      runId: 12,
      threadId: 't',
      result: { kind: 'page_tools', pendingCallIds: ['c1'] },
    } as IEvent);
    expect(agg.hasSuccessfulFinish()).toBe(true);
    expect(agg.executableCalls(new Set(['page_read_form'])).map(item => item.toolCallId)).toEqual(['c1']);

    const errorAgg = new PageToolCallAggregator();
    errorAgg.ingest({ type: EventType.RunStarted, threadId: 't', runId: 'r' } as IEvent);
    errorAgg.ingest(start('c1', 'page_read_form'));
    errorAgg.ingest({ type: EventType.RunError, runId: 'r' } as IEvent);
    expect(errorAgg.hasSuccessfulFinish()).toBe(false);
    expect(errorAgg.executableCalls(new Set(['page_read_form']))).toEqual([]);
  });

  it('handles fragment args, duplicate END, missing frames via pendingCallIds, and backend RESULT skip', () => {
    const agg = new PageToolCallAggregator();
    agg.ingest({ type: EventType.RunStarted, threadId: 't', runId: 'r1' } as IEvent);
    agg.ingest(start('c1', 'page_patch_form'));
    agg.ingest({ type: EventType.ToolCallArgs, toolCallId: 'c1', delta: '{"na' } as IEvent);
    agg.ingest({ type: EventType.ToolCallArgs, toolCallId: 'c1', delta: 'me":"值班助手"}' } as IEvent);
    agg.ingest({ type: EventType.ToolCallEnd, toolCallId: 'c1' } as IEvent);
    agg.ingest({ type: EventType.ToolCallEnd, toolCallId: 'c1' } as IEvent);
    agg.ingest(start('c2', 'page_read_form'));
    agg.ingest({
      type: EventType.RunFinished,
      runId: 'r1',
      threadId: 't',
      result: { kind: 'page_tools', pendingCallIds: ['c1', 'c2'] },
    } as IEvent);
    const calls = agg.executableCalls(new Set(['page_patch_form', 'page_read_form']));
    expect(calls.map(item => item.toolCallId)).toEqual(['c1', 'c2']);
    expect(calls[0]?.arguments).toBe('{"name":"值班助手"}');

    const withResult = new PageToolCallAggregator();
    withResult.ingest({ type: EventType.RunStarted, threadId: 't', runId: 'r' } as IEvent);
    withResult.ingest(start('c1', 'page_read_form'));
    withResult.ingest({ type: EventType.ToolCallEnd, toolCallId: 'c1' } as IEvent);
    withResult.ingest({ type: EventType.ToolCallResult, toolCallId: 'c1', content: '{}' } as IEvent);
    withResult.ingest({ type: EventType.RunFinished, runId: 'r', threadId: 't' } as IEvent);
    expect(withResult.executableCalls(new Set(['page_read_form']))).toEqual([]);
  });

  it('normalizes runId as an opaque string and skips mixed batches', () => {
    const agg = new PageToolCallAggregator();
    agg.ingest({ type: EventType.RunStarted, threadId: 't', runId: 99 } as IEvent);
    expect(agg.currentRunId).toBe('99');
    agg.ingest(start('c1', 'page_read_form', 99));
    agg.ingest({
      type: EventType.RunFinished,
      runId: 99,
      threadId: 't',
      result: { kind: 'page_tools', pendingCallIds: [], error: 'MIXED_BATCH_UNSUPPORTED' },
    } as IEvent);
    expect(agg.hasSuccessfulFinish()).toBe(false);
    expect(agg.currentRunId).toBe('99');
  });
});

describe('runtime execute / confirm', () => {
  it('does not write before confirm and deny leaves execute uncalled', async () => {
    const execute = vi.fn(async () => ({ ok: true, data: { name: 'x' } }));
    const runtime = createPageToolRuntime();
    runtime.register([
      tool({
        name: 'page_patch_form',
        effect: 'write',
        execute,
      }),
    ]);
    runtime.ingestEvent({ type: EventType.RunStarted, threadId: 't', runId: 'r' } as IEvent);
    runtime.ingestEvent(start('c1', 'page_patch_form'));
    runtime.ingestEvent({ type: EventType.ToolCallArgs, toolCallId: 'c1', delta: '{"name":"值班助手"}' } as IEvent);
    runtime.ingestEvent({ type: EventType.ToolCallEnd, toolCallId: 'c1' } as IEvent);
    runtime.ingestEvent({
      type: EventType.RunFinished,
      runId: 'r',
      threadId: 't',
      result: { kind: 'page_tools', pendingCallIds: ['c1'] },
    } as IEvent);

    const pending = runtime.runPending({
      sessionCode: 's1',
      isActive: () => true,
      attachConfirm: () => undefined,
    });
    await Promise.resolve();
    expect(execute).not.toHaveBeenCalled();
    runtime.deny('c1');
    const results = await pending;
    expect(execute).not.toHaveBeenCalled();
    expect(JSON.parse(results[0]?.content || '{}').error).toBe('denied');
  });

  it('auto-runs reads and skips dependents after failure', async () => {
    const read = vi.fn(async () => ({ ok: false, error: 'boom' }));
    const write = vi.fn(async () => ({ ok: true }));
    const runtime = createPageToolRuntime();
    runtime.register([
      tool({ name: 'page_read_form', effect: 'read', execute: read }),
      tool({ name: 'page_patch_form', effect: 'write', execute: write }),
    ]);
    runtime.ingestEvent({ type: EventType.RunStarted, threadId: 't', runId: 'r' } as IEvent);
    runtime.ingestEvent(start('c1', 'page_read_form'));
    runtime.ingestEvent({ type: EventType.ToolCallEnd, toolCallId: 'c1' } as IEvent);
    runtime.ingestEvent(start('c2', 'page_patch_form'));
    runtime.ingestEvent({ type: EventType.ToolCallEnd, toolCallId: 'c2' } as IEvent);
    runtime.ingestEvent({
      type: EventType.RunFinished,
      runId: 'r',
      threadId: 't',
      result: { kind: 'page_tools', pendingCallIds: ['c1', 'c2'] },
    } as IEvent);
    const results = await runtime.runPending({
      sessionCode: 's1',
      isActive: () => true,
      attachConfirm: () => undefined,
    });
    expect(read).toHaveBeenCalledTimes(1);
    expect(write).not.toHaveBeenCalled();
    expect(results).toHaveLength(2);
    expect(JSON.parse(results[1]?.content || '{}').error).toBe('skipped_dependent');
  });

  it('resetBatch on leave prevents re-exec', async () => {
    const execute = vi.fn(async () => ({ ok: true }));
    const runtime = createPageToolRuntime();
    runtime.register([tool({ execute })]);
    runtime.ingestEvent({ type: EventType.RunStarted, threadId: 't', runId: 'r' } as IEvent);
    runtime.ingestEvent(start('c1', 'page_read_form'));
    runtime.ingestEvent({ type: EventType.ToolCallEnd, toolCallId: 'c1' } as IEvent);
    runtime.ingestEvent({ type: EventType.RunFinished, runId: 'r', threadId: 't' } as IEvent);
    runtime.resetBatch();
    const results = await runtime.runPending({
      sessionCode: 's1',
      isActive: () => true,
      attachConfirm: () => undefined,
    });
    expect(results).toEqual([]);
    expect(execute).not.toHaveBeenCalled();
  });
});
