/*
 * Tencent is pleased to support the open source community by making
 * 蓝鲸智云PaaS平台 (BlueKing PaaS) available.
 *
 * Copyright (C) 2021 THL A29 Limited, a Tencent company.  All rights reserved.
 *
 * 蓝鲸智云PaaS平台 (BlueKing PaaS) is licensed under the MIT License.
 */
import { describe, expect, it } from 'vitest';

import { resolveAssistantTraceId, stampTraceIdIfEmpty } from './trace-id';
import { MessageRole, MessageStatus } from './type';

import type { IAssistantMessage, IMessage } from './type';

const assistant = (overrides: Partial<IAssistantMessage> = {}): IAssistantMessage => ({
  role: MessageRole.Assistant,
  content: 'ok',
  status: MessageStatus.Complete,
  ...overrides,
});

describe('resolveAssistantTraceId', () => {
  it('returns the last non-empty assistant trace_id', () => {
    const messages: IMessage[] = [
      assistant({ property: { trace_id: 'T1' } }),
      { role: MessageRole.User, content: 'hi', status: MessageStatus.Complete },
      assistant({ property: { trace_id: 'T2' } }),
    ];
    expect(resolveAssistantTraceId(messages)).toBe('T2');
  });

  it('does not fill from adjacent messages when assistants have no trace_id', () => {
    const messages: IMessage[] = [
      assistant({ property: { trace_id: 'T1' } }),
      { role: MessageRole.User, content: 'hi', status: MessageStatus.Complete, property: { trace_id: 'USER' } },
      assistant({ content: 'later' }),
    ];
    expect(resolveAssistantTraceId(messages)).toBe('T1');
  });

  it('returns empty when no assistant carries a non-empty trace_id', () => {
    expect(resolveAssistantTraceId([assistant(), assistant({ property: { extra: { pause: true } } })])).toBe('');
  });
});

describe('stampTraceIdIfEmpty', () => {
  it('stamps empty current-run assistants and does not overwrite existing ids', () => {
    const t1 = assistant({ property: { trace_id: 'T1' } });
    const next = assistant({ content: 'new' });
    const history = assistant({ content: 'old', createdAt: '2026-01-01T00:00:00.000Z' });
    const messages: IMessage[] = [history, t1, next];
    stampTraceIdIfEmpty(messages, 'T2');
    expect(t1.property?.trace_id).toBe('T1');
    expect(next.property?.trace_id).toBe('T2');
    expect(history.property?.trace_id).toBeUndefined();
  });

  it('does not stamp when the incoming id is empty', () => {
    const message = assistant();
    stampTraceIdIfEmpty([message], '  ');
    expect(message.property?.trace_id).toBeUndefined();
  });
});
