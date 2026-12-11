/*
 * Tencent is pleased to support the open source community by making
 * 蓝鲸智云PaaS平台 (BlueKing PaaS) available.
 *
 * Copyright (C) 2021 THL A29 Limited, a Tencent company.  All rights reserved.
 *
 * 蓝鲸智云PaaS平台 (BlueKing PaaS) is licensed under the MIT License.
 */

import { ref } from 'vue';
import { describe, expect, it, vi } from 'vitest';

import { useMessage } from '../message';
import { lookupTranscriptController, runWithStreamTicket } from '../message/transcript-internal';
import { MessageRole, MessageStatus, MessageType } from '../message/type';
import { AGUIProtocol } from './ag-ui';
import { CustomEventName, EventType } from './type';

import type { IMediatorModule } from '../mediator';

describe('AGUIProtocol steer_accepted', () => {
  const createProtocol = () => {
    const mediator = {} as IMediatorModule;
    const messageModule = useMessage(mediator);
    const protocol = new AGUIProtocol();
    protocol.injectMessageModule(messageModule);
    return { protocol, messageModule };
  };

  it('将 steer_accepted 携带的落库用户消息转换并插入会话末尾', () => {
    const { protocol, messageModule } = createProtocol();
    messageModule.plusMessage({
      id: '1',
      role: MessageRole.Assistant,
      content: '正在分析...',
      status: MessageStatus.Streaming,
    });

    protocol.onMessage({
      type: EventType.Custom,
      name: CustomEventName.SteerAccepted,
      value: {
        message: {
          id: 42,
          message_id: 'msg-42',
          role: MessageRole.User,
          content: 'ToB 改成 ToC',
          session_code: 's1',
          status: MessageStatus.Complete,
        },
      },
    });

    expect(messageModule.list.value).toHaveLength(2);
    expect(messageModule.list.value[1]).toMatchObject({
      id: 42,
      messageId: 'msg-42',
      role: MessageRole.User,
      content: 'ToB 改成 ToC',
      sessionCode: 's1',
      status: MessageStatus.Complete,
    });
  });

  it('同 id 或 messageId 已存在时跳过，不重复插入用户消息', () => {
    const { protocol, messageModule } = createProtocol();
    messageModule.plusMessage({
      id: 42,
      messageId: 'msg-42',
      role: MessageRole.User,
      content: 'ToB 改成 ToC',
      status: MessageStatus.Complete,
    });

    protocol.onMessage({
      type: EventType.Custom,
      name: CustomEventName.SteerAccepted,
      value: {
        message: {
          id: 42,
          message_id: 'msg-42',
          role: MessageRole.User,
          content: 'ToB 改成 ToC',
          session_code: 's1',
          status: MessageStatus.Complete,
        },
      },
    });

    expect(messageModule.list.value).toHaveLength(1);
  });

  it('收到 role=user 的 TEXT_MESSAGE_START / CONTENT / END 时应插入用户消息并置为 Complete', () => {
    const { protocol, messageModule } = createProtocol();
    messageModule.plusMessage({
      id: '1',
      role: MessageRole.Assistant,
      content: '上半段回复',
      status: MessageStatus.Complete,
    });

    protocol.onMessage({
      type: EventType.TextMessageStart,
      messageId: '7d58ee7422d55a6d8ae31f1795a6d16a',
      role: MessageRole.User,
    });
    protocol.onMessage({
      type: EventType.TextMessageContent,
      messageId: '7d58ee7422d55a6d8ae31f1795a6d16a',
      delta: '哈哈哈',
    });
    protocol.onMessage({
      type: EventType.TextMessageEnd,
      messageId: '7d58ee7422d55a6d8ae31f1795a6d16a',
    });

    expect(messageModule.list.value).toHaveLength(2);
    expect(messageModule.list.value[1]).toMatchObject({
      messageId: '7d58ee7422d55a6d8ae31f1795a6d16a',
      role: MessageRole.User,
      content: '哈哈哈',
      status: MessageStatus.Complete,
    });
  });

  it('流式助手消息进行中收到 role=user 的 TEXT_MESSAGE_CHUNK 时，应新建用户消息而非拼到助手消息', () => {
    const { protocol, messageModule } = createProtocol();
    messageModule.plusMessage({
      id: '1',
      messageId: 'ai-1',
      role: MessageRole.Assistant,
      content: '正在分析...',
      status: MessageStatus.Streaming,
    });

    protocol.onMessage({
      type: EventType.TextMessageChunk,
      messageId: 'user-steer-1',
      role: MessageRole.User,
      delta: '改个方向',
    });

    expect(messageModule.list.value).toHaveLength(2);
    expect(messageModule.list.value[0].content).toBe('正在分析...');
    expect(messageModule.list.value[1]).toMatchObject({
      messageId: 'user-steer-1',
      role: MessageRole.User,
      content: '改个方向',
      status: MessageStatus.Complete,
    });
  });

  it('P2-2: 快照中已有富内容用户消息（附件数组与 property）时，同 ID 的 TEXT_MESSAGE_START/CONTENT/END 重放不得覆盖为纯文本', () => {
    const { protocol, messageModule } = createProtocol();
    const richContent = [
      {
        type: MessageType.Binary,
        id: 'file-1',
        output_id: 'files/spec.pdf',
        filename: 'spec.pdf',
        mime_type: 'application/pdf',
      },
      { type: MessageType.Text, text: '请按附件改写' },
    ];
    protocol.onMessage({
      type: EventType.MessagesSnapshot,
      messages: [
        {
          id: 101,
          message_id: 'user-rich-1',
          role: MessageRole.User,
          content: richContent,
          property: { extra: { cite: '重要引用' } },
          session_code: 's1',
          status: MessageStatus.Complete,
        },
      ],
    });

    protocol.onMessage({
      type: EventType.TextMessageStart,
      messageId: 'user-rich-1',
      role: MessageRole.User,
    });
    protocol.onMessage({
      type: EventType.TextMessageContent,
      messageId: 'user-rich-1',
      delta: '请按附件改写',
    });
    protocol.onMessage({
      type: EventType.TextMessageEnd,
      messageId: 'user-rich-1',
    });

    expect(messageModule.list.value).toHaveLength(1);
    expect(messageModule.list.value[0]).toMatchObject({
      id: 101,
      messageId: 'user-rich-1',
      role: MessageRole.User,
      property: { extra: { cite: '重要引用' } },
      status: MessageStatus.Complete,
    });
    expect(Array.isArray(messageModule.list.value[0].content)).toBe(true);
    expect(messageModule.list.value[0].content).toHaveLength(2);
  });

  it('P2-2: 快照/规范用户消息遇到同 ID 的 TEXT_MESSAGE_CHUNK 重放时，数组内容不插第二行，纯文本不重复追加', () => {
    const { protocol, messageModule } = createProtocol();
    protocol.onMessage({
      type: EventType.MessagesSnapshot,
      messages: [
        {
          id: 201,
          message_id: 'user-arr-1',
          role: MessageRole.User,
          content: [
            { type: MessageType.Binary, id: 'f1', filename: 'a.png', mime_type: 'image/png' },
            { type: MessageType.Text, text: '看图' },
          ],
          status: MessageStatus.Complete,
        },
        {
          id: 202,
          message_id: 'user-str-1',
          role: MessageRole.User,
          content: 'ToB 改成 ToC',
          status: MessageStatus.Complete,
        },
      ],
    });

    protocol.onMessage({
      type: EventType.TextMessageChunk,
      messageId: 'user-arr-1',
      role: MessageRole.User,
      delta: '看图',
    });
    protocol.onMessage({
      type: EventType.TextMessageChunk,
      messageId: 'user-str-1',
      role: MessageRole.User,
      delta: 'ToB 改成 ToC',
    });

    expect(messageModule.list.value).toHaveLength(2);
    expect(Array.isArray(messageModule.list.value[0].content)).toBe(true);
    expect(messageModule.list.value[1].content).toBe('ToB 改成 ToC');
  });

  it('P2-2: 先收到纯文本 SSE 占位再收到 steer_accepted 时，应原地升级占位为完整规范消息，且后续重放不再破坏它', () => {
    const { protocol, messageModule } = createProtocol();
    protocol.onMessage({
      type: EventType.TextMessageStart,
      messageId: 'user-upgrade-1',
      role: MessageRole.User,
    });
    protocol.onMessage({
      type: EventType.TextMessageContent,
      messageId: 'user-upgrade-1',
      delta: '分析这个文件',
    });
    protocol.onMessage({
      type: EventType.TextMessageEnd,
      messageId: 'user-upgrade-1',
    });

    protocol.onMessage({
      type: EventType.Custom,
      name: CustomEventName.SteerAccepted,
      value: {
        message: {
          id: 303,
          message_id: 'user-upgrade-1',
          role: MessageRole.User,
          content: [
            {
              type: MessageType.Binary,
              id: 'f2',
              output_id: 'files/report.pdf',
              filename: 'report.pdf',
              mime_type: 'application/pdf',
            },
            { type: MessageType.Text, text: '分析这个文件' },
          ],
          property: { extra: { cite: '来源引用' } },
          session_code: 's1',
          created_at: '2026-12-09T05:00:00Z',
          status: MessageStatus.Complete,
        },
      },
    });

    expect(messageModule.list.value).toHaveLength(1);
    expect(messageModule.list.value[0]).toMatchObject({
      id: 303,
      messageId: 'user-upgrade-1',
      property: { extra: { cite: '来源引用' } },
      sessionCode: 's1',
      createdAt: '2026-12-09T05:00:00Z',
      status: MessageStatus.Complete,
    });
    expect(Array.isArray(messageModule.list.value[0].content)).toBe(true);

    // 升级为规范消息后，再重放 START/CONTENT/CHUNK 不得破坏
    protocol.onMessage({
      type: EventType.TextMessageStart,
      messageId: 'user-upgrade-1',
      role: MessageRole.User,
    });
    protocol.onMessage({
      type: EventType.TextMessageChunk,
      messageId: 'user-upgrade-1',
      role: MessageRole.User,
      delta: '重复文本',
    });

    expect(messageModule.list.value).toHaveLength(1);
    expect(Array.isArray(messageModule.list.value[0].content)).toBe(true);
  });
});

describe('AGUIProtocol MESSAGES_SNAPSHOT ownership', () => {
  const snapshotEvent = (messages: Array<Record<string, unknown>>) => ({
    type: EventType.MessagesSnapshot,
    messages,
  });

  it('untagged A-stream snapshot keeps A ownership so a later B clear sends nothing', async () => {
    const batchDeleteMessages = vi.fn().mockResolvedValue(undefined);
    const getMessages = vi.fn().mockResolvedValue([
      { id: 'a-1', messageId: 'ma-1', role: MessageRole.User, status: MessageStatus.Complete, content: 'A' },
    ]);
    const current = ref({ sessionCode: 'session-A' } as { sessionCode: string } | null);
    const mediator = {
      http: { message: { batchDeleteMessages, getMessages } },
      session: { current },
    } as unknown as IMediatorModule;
    const messageModule = useMessage(mediator);
    await messageModule.getMessages('session-A');
    const protocol = new AGUIProtocol();
    protocol.injectMessageModule(messageModule);
    const controller = lookupTranscriptController(messageModule.list)!;
    const ticket = controller.createStreamTicket('session-A', () => true);
    runWithStreamTicket(protocol, ticket, () => {
      protocol.onMessage(
        snapshotEvent([
          { id: 'a-1', message_id: 'ma-1', role: MessageRole.User, content: 'A', status: MessageStatus.Complete },
        ]),
      );
    });
    current.value = { sessionCode: 'session-B' };
    await messageModule.clearMessages();
    expect(batchDeleteMessages).not.toHaveBeenCalled();
    expect(messageModule.clearedMessagesEvent.value.seq).toBe(0);
  });

  it('drops a late A snapshot after switching to B, after A→B→A, and after reset', async () => {
    const current = ref({ sessionCode: 'session-A' } as { sessionCode: string } | null);
    const mediator = {
      http: { message: { getMessages: vi.fn().mockResolvedValue([]), batchDeleteMessages: vi.fn() } },
      session: { current },
    } as unknown as IMediatorModule;
    const messageModule = useMessage(mediator);
    await messageModule.getMessages('session-A');
    const protocol = new AGUIProtocol();
    protocol.injectMessageModule(messageModule);
    const controller = lookupTranscriptController(messageModule.list)!;
    const ticketA = controller.createStreamTicket('session-A', () => false);
    current.value = { sessionCode: 'session-B' };
    messageModule.list.value = [
      {
        id: 'b-1',
        messageId: 'mb-1',
        role: MessageRole.User,
        status: MessageStatus.Complete,
        content: 'B',
        sessionCode: 'session-B',
      },
    ];
    runWithStreamTicket(protocol, ticketA, () => {
      protocol.onMessage(
        snapshotEvent([
          { id: 'a-1', message_id: 'ma-1', role: MessageRole.User, content: 'stale A', status: MessageStatus.Complete },
        ]),
      );
    });
    expect(messageModule.list.value.map(item => item.id)).toEqual(['b-1']);

    current.value = { sessionCode: 'session-A' };
    runWithStreamTicket(protocol, ticketA, () => {
      protocol.onMessage(
        snapshotEvent([
          { id: 'a-late', message_id: 'ma-late', role: MessageRole.User, content: 'late', status: MessageStatus.Complete },
        ]),
      );
    });
    expect(messageModule.list.value.map(item => item.id)).toEqual(['b-1']);

    messageModule.reset();
    runWithStreamTicket(protocol, ticketA, () => {
      protocol.onMessage(
        snapshotEvent([
          { id: 'a-reset', message_id: 'ma-reset', role: MessageRole.User, content: 'reset', status: MessageStatus.Complete },
        ]),
      );
    });
    expect(messageModule.list.value).toEqual([]);
  });

  it('ignores conflicting row codes and empty snapshots; standalone untagged snapshots still render', () => {
    const { protocol, messageModule } = {
      protocol: new AGUIProtocol(),
      messageModule: useMessage({} as IMediatorModule),
    };
    protocol.injectMessageModule(messageModule);
    protocol.onMessage(snapshotEvent([]));
    expect(messageModule.list.value).toEqual([]);
    protocol.onMessage(
      snapshotEvent([
        {
          id: 201,
          message_id: 'user-rich-1',
          role: MessageRole.User,
          content: [
            { type: MessageType.Binary, id: 'f1', filename: 'a.png', mime_type: 'image/png' },
            { type: MessageType.Text, text: '看图' },
          ],
          status: MessageStatus.Complete,
        },
      ]),
    );
    expect(messageModule.list.value).toHaveLength(1);
    expect(Array.isArray(messageModule.list.value[0].content)).toBe(true);
  });

  it('dirty late stream snapshot after a successful subset triggers a guarded GET and does not resurrect deleted rows', async () => {
    const batchDeleteMessages = vi.fn().mockResolvedValue(undefined);
    const getMessages = vi
      .fn()
      .mockResolvedValueOnce([
        { id: 'u1', messageId: 'm-u1', role: MessageRole.User, status: MessageStatus.Complete, content: 'u1' },
        { id: 'u2', messageId: 'm-u2', role: MessageRole.User, status: MessageStatus.Complete, content: 'u2' },
      ])
      .mockResolvedValueOnce([
        { id: 'u2', messageId: 'm-u2', role: MessageRole.User, status: MessageStatus.Complete, content: 'u2' },
        { id: 'u3', messageId: 'm-u3', role: MessageRole.User, status: MessageStatus.Complete, content: 'u3' },
      ]);
    const current = ref({ sessionCode: 'session-A' });
    const mediator = {
      http: { message: { batchDeleteMessages, getMessages } },
      session: { current },
    } as unknown as IMediatorModule;
    const messageModule = useMessage(mediator);
    await messageModule.getMessages('session-A');
    await messageModule.deleteMessages([messageModule.list.value[0]]);
    expect(messageModule.list.value.map(item => item.id)).toEqual(['u2']);

    const protocol = new AGUIProtocol();
    protocol.injectMessageModule(messageModule);
    const controller = lookupTranscriptController(messageModule.list)!;
    const ticket = controller.createStreamTicket('session-A', () => true);
    ticket.dirty = true;
    runWithStreamTicket(protocol, ticket, () => {
      protocol.onMessage(
        snapshotEvent([
          { id: 'u1', message_id: 'm-u1', role: MessageRole.User, content: 'u1', status: MessageStatus.Complete },
          { id: 'u2', message_id: 'm-u2', role: MessageRole.User, content: 'u2', status: MessageStatus.Complete },
        ]),
      );
    });
    await Promise.resolve();
    await Promise.resolve();
    expect(getMessages).toHaveBeenCalledTimes(2);
    expect(messageModule.list.value.map(item => item.id)).toEqual(['u2', 'u3']);
  });
});
