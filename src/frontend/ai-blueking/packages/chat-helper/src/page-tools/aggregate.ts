/*
 * Tencent is pleased to support the open source community by making
 * 蓝鲸智云PaaS平台 (BlueKing PaaS) available.
 *
 * Copyright (C) 2021 THL A29 Limited, a Tencent company.  All rights reserved.
 */

import { EventType } from '../event/type';

import type { IEvent, IRunFinishedEvent, IToolCallArgsEvent, IToolCallEndEvent, IToolCallResultEvent, IToolCallStartEvent } from '../event/type';
import type { AggregatedPageToolCall } from './types';

export function opaqueRunId(value: unknown): string {
  if (value === undefined || value === null) {
    return '';
  }
  return String(value);
}

export class PageToolCallAggregator {
  private readonly calls = new Map<string, AggregatedPageToolCall>();
  private threadId = '';
  private runId = '';
  private successfulFinish = false;
  private finishedRunId = '';
  private pendingFromFinished: string[] | null = null;
  private mixedUnsupported = false;

  reset(): void {
    this.calls.clear();
    this.threadId = '';
    this.runId = '';
    this.successfulFinish = false;
    this.finishedRunId = '';
    this.pendingFromFinished = null;
    this.mixedUnsupported = false;
  }

  ingest(event: IEvent): void {
    const typed = event as IEvent & { threadId?: unknown; runId?: unknown };
    if (event.type === EventType.RunStarted) {
      this.threadId = opaqueRunId(typed.threadId);
      this.runId = opaqueRunId(typed.runId);
      this.successfulFinish = false;
      this.finishedRunId = '';
      this.pendingFromFinished = null;
      this.mixedUnsupported = false;
      this.calls.clear();
      return;
    }
    if (event.type === EventType.ToolCallStart) {
      const start = event as IToolCallStartEvent;
      this.calls.set(start.toolCallId, {
        toolCallId: start.toolCallId,
        name: start.toolCallName,
        arguments: '',
        threadId: this.threadId,
        runId: this.runId,
        hasBackendResult: false,
        ended: false,
        executed: false,
      });
      return;
    }
    if (event.type === EventType.ToolCallArgs) {
      const args = event as IToolCallArgsEvent;
      const current = this.calls.get(args.toolCallId);
      if (current) {
        current.arguments += args.delta;
      }
      return;
    }
    if (event.type === EventType.ToolCallEnd) {
      const end = event as IToolCallEndEvent;
      const current = this.calls.get(end.toolCallId);
      if (current) {
        current.ended = true;
      }
      return;
    }
    if (event.type === EventType.ToolCallResult) {
      const result = event as IToolCallResultEvent;
      const current = this.calls.get(result.toolCallId);
      if (current) {
        current.hasBackendResult = true;
      }
      return;
    }
    if (event.type === EventType.RunError) {
      this.successfulFinish = false;
      this.finishedRunId = opaqueRunId(typed.runId) || this.runId;
      return;
    }
    if (event.type === EventType.RunFinished) {
      const finished = event as IRunFinishedEvent;
      const outcomeType = finished.outcome?.type;
      this.finishedRunId = opaqueRunId(finished.runId);
      this.successfulFinish = outcomeType !== 'interrupt';
      const result = finished.result as { kind?: string; pendingCallIds?: string[]; error?: string } | undefined;
      if (result?.kind === 'page_tools') {
        this.pendingFromFinished = (result.pendingCallIds || []).map(opaqueRunId);
        this.mixedUnsupported = result.error === 'MIXED_BATCH_UNSUPPORTED';
      }
    }
  }

  executableCalls(pageNames: Set<string>): AggregatedPageToolCall[] {
    if (!this.successfulFinish || this.mixedUnsupported) {
      return [];
    }
    const allowedIds =
      this.pendingFromFinished && this.pendingFromFinished.length > 0 ? new Set(this.pendingFromFinished) : null;
    return [...this.calls.values()].filter(call => {
      if (!pageNames.has(call.name)) {
        return false;
      }
      if (call.hasBackendResult || call.executed) {
        return false;
      }
      if (!call.ended && !allowedIds) {
        return false;
      }
      if (allowedIds && !allowedIds.has(call.toolCallId)) {
        return false;
      }
      if (this.finishedRunId && call.runId && call.runId !== this.finishedRunId) {
        return false;
      }
      return true;
    });
  }

  markExecuted(toolCallIds: string[]): void {
    for (const id of toolCallIds) {
      const call = this.calls.get(id);
      if (call) {
        call.executed = true;
      }
    }
  }

  hasSuccessfulFinish(): boolean {
    return this.successfulFinish && !this.mixedUnsupported;
  }

  get currentRunId(): string {
    return this.finishedRunId || this.runId;
  }
}
