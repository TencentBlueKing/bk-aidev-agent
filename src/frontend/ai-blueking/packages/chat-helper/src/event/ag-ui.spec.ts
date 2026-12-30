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

import { resolveAssistantTraceId, useMessage } from '../message';
import { lookupTranscriptController, runWithStreamTicket } from '../message/transcript-internal';
import { ActivityType, MessageRole, MessageStatus, MessageType } from '../message/type';
import { AGUIProtocol } from './ag-ui';
import {
  CustomEventName,
  EventType,
  RunInitializationOperation,
  RunInitializationStatus,
  type IRunErrorEvent,
  type IRunFinishedEvent,
} from './type';

import type { IMediatorModule } from '../mediator';

describe('AGUIProtocol steer_accepted', () => {
  const createProtocol = () => {
    const mediator = {} as IMediatorModule;
    const messageModule = useMessage(mediator);
    const protocol = new AGUIProtocol();
    protocol.injectMessageModule(messageModule);
    return { protocol, messageModule };
  };

  it('工具 END 后停止，保留 RESULT、正文和后续同 ID 调用', () => {
    const { protocol, messageModule } = createProtocol();
    const rows = messageModule.list.value;
    const start = (toolCallId: string) => {
      protocol.onMessage({ type: EventType.ToolCallStart, toolCallId, toolCallName: 'search' });
      protocol.onMessage({ type: EventType.ToolCallEnd, toolCallId });
    };
    messageModule.plusMessage({ role: MessageRole.Assistant, content: 'partial', status: MessageStatus.Complete });
    start('done');
    protocol.onMessage({ type: EventType.ToolCallResult, toolCallId: 'done', content: 'ok' });
    start('open');
    expect(rows.at(-1)?.status).toBe(MessageStatus.Pending);
    protocol.onMessage({ type: EventType.RunError, code: 'CANCELLED', message: '用户已取消' });
    expect(rows.map(row => row.status)).toEqual([
      MessageStatus.Stop,
      MessageStatus.Complete,
      MessageStatus.Complete,
      MessageStatus.Stop,
    ]);
    expect(rows[2].content).toBe('ok');
    messageModule.plusMessage({ role: MessageRole.User, content: 'next', status: MessageStatus.Complete });
    start('open');
    protocol.onMessage({ type: EventType.ToolCallResult, toolCallId: 'open', content: 'next result' });
    expect(rows[3].status).toBe(MessageStatus.Stop);
    expect(rows.at(-2)?.status).toBe(MessageStatus.Complete);
  });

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

describe('AGUIProtocol run.initialization', () => {
  const createProtocol = () => {
    const mediator = {} as IMediatorModule;
    const messageModule = useMessage(mediator);
    const protocol = new AGUIProtocol();
    protocol.injectMessageModule(messageModule);
    return { protocol, messageModule };
  };

  const runInitEvent = (value: unknown, name: string = CustomEventName.RunInitialization) => ({
    type: EventType.Custom,
    name,
    value,
  });

  it('最新消息不是 run.initialization 时新增 activity 消息，最新消息已是时原地覆盖更新', () => {
    const { protocol, messageModule } = createProtocol();
    messageModule.plusMessage({
      id: 'u1',
      role: MessageRole.User,
      content: '帮我查一下日志',
      status: MessageStatus.Complete,
    });

    protocol.onMessage(
      runInitEvent({
        threadId: 's1',
        runId: 'r1',
        operation: RunInitializationOperation.ColdStart,
        status: RunInitializationStatus.Started,
        message: '正在启动沙箱…',
      }),
    );

    expect(messageModule.list.value).toHaveLength(2);
    const activityRef = messageModule.list.value[1];
    expect(activityRef).toEqual({
      role: MessageRole.Activity,
      activityType: ActivityType.RunInitialization,
      content: {
        threadId: 's1',
        runId: 'r1',
        operation: RunInitializationOperation.ColdStart,
        status: RunInitializationStatus.Started,
        message: '正在启动沙箱…',
      },
      status: MessageStatus.Streaming,
    });

    // 同操作进入 succeeded：原地覆盖，不新增、不拼接
    protocol.onMessage(
      runInitEvent({
        threadId: 's1',
        runId: 'r1',
        operation: RunInitializationOperation.ColdStart,
        status: RunInitializationStatus.Succeeded,
        message: '沙箱已就绪',
      }),
    );

    expect(messageModule.list.value).toHaveLength(2);
    expect(messageModule.list.value[1]).toBe(activityRef);
    expect(messageModule.list.value[1]).toEqual({
      role: MessageRole.Activity,
      activityType: ActivityType.RunInitialization,
      content: {
        threadId: 's1',
        runId: 'r1',
        operation: RunInitializationOperation.ColdStart,
        status: RunInitializationStatus.Succeeded,
        message: '沙箱已就绪',
      },
      status: MessageStatus.Complete,
    });

    // 紧接着下一个操作 adapter_upgrade（started -> failed）：仍原地覆盖最新 run.initialization 消息
    protocol.onMessage(
      runInitEvent({
        threadId: 's1',
        runId: 'r1',
        operation: RunInitializationOperation.AdapterUpgrade,
        status: RunInitializationStatus.Started,
        message: '正在升级运行适配器…',
      }),
    );
    expect(messageModule.list.value).toHaveLength(2);
    expect(messageModule.list.value[1].status).toBe(MessageStatus.Streaming);

    protocol.onMessage(
      runInitEvent({
        threadId: 's1',
        runId: 'r1',
        operation: RunInitializationOperation.AdapterUpgrade,
        status: RunInitializationStatus.Failed,
        message: '运行适配器升级未完成',
      }),
    );

    expect(messageModule.list.value).toHaveLength(2);
    expect(messageModule.list.value[1]).toBe(activityRef);
    expect(messageModule.list.value[1]).toEqual({
      role: MessageRole.Activity,
      activityType: ActivityType.RunInitialization,
      content: {
        threadId: 's1',
        runId: 'r1',
        operation: RunInitializationOperation.AdapterUpgrade,
        status: RunInitializationStatus.Failed,
        message: '运行适配器升级未完成',
      },
      status: MessageStatus.Error,
    });
  });

  it('空列表或最新消息为其他 activity 类型时均新增，且其他 CUSTOM 事件仍走原处理器', () => {
    const { protocol, messageModule } = createProtocol();

    const rawText = '  <b>Starting</b> **sandbox**…  ';
    protocol.onMessage(
      runInitEvent({
        threadId: 'debug-thread',
        runId: 'run-1',
        operation: RunInitializationOperation.ColdStart,
        status: RunInitializationStatus.Started,
        message: rawText,
      }),
    );

    expect(messageModule.list.value).toHaveLength(1);
    expect(messageModule.list.value[0]).toEqual({
      role: MessageRole.Activity,
      activityType: ActivityType.RunInitialization,
      content: {
        threadId: 'debug-thread',
        runId: 'run-1',
        operation: RunInitializationOperation.ColdStart,
        status: RunInitializationStatus.Started,
        message: rawText,
      },
      status: MessageStatus.Streaming,
    });

    // 非精确匹配名称不会触发 run.initialization
    protocol.onMessage(
      runInitEvent(
        {
          threadId: 'debug-thread',
          runId: 'run-1',
          operation: RunInitializationOperation.ColdStart,
          status: RunInitializationStatus.Succeeded,
          message: 'ignored',
        },
        'run.initialization.extra',
      ),
    );
    expect(messageModule.list.value).toHaveLength(1);
    expect(messageModule.list.value[0].status).toBe(MessageStatus.Streaming);

    // 其他 CUSTOM 事件仍交给原处理器；插入其他 activity 后，再收到 run.initialization 应新增
    protocol.onMessage({
      type: EventType.Custom,
      name: CustomEventName.ReferenceDocument,
      value: [{ name: 'doc.md', url: 'https://example.com/doc.md' }],
    });
    expect(messageModule.list.value).toHaveLength(2);
    expect(messageModule.list.value[1]).toMatchObject({
      role: MessageRole.Activity,
      activityType: ActivityType.ReferenceDocument,
    });

    protocol.onMessage(
      runInitEvent({
        threadId: 'debug-thread',
        runId: 'run-1',
        operation: RunInitializationOperation.ConfigReload,
        status: RunInitializationStatus.Succeeded,
        message: 'The agent configuration has been updated.',
      }),
    );
    expect(messageModule.list.value).toHaveLength(3);
    expect(messageModule.list.value[2]).toEqual({
      role: MessageRole.Activity,
      activityType: ActivityType.RunInitialization,
      content: {
        threadId: 'debug-thread',
        runId: 'run-1',
        operation: RunInitializationOperation.ConfigReload,
        status: RunInitializationStatus.Succeeded,
        message: 'The agent configuration has been updated.',
      },
      status: MessageStatus.Complete,
    });
  });

  it('初始化流式状态下收到 TEXT_MESSAGE_CHUNK 不会破坏 activity.content，failed 后收到 RUN_ERROR 保留失败态', () => {
    const { protocol, messageModule } = createProtocol();
    protocol.onMessage(
      runInitEvent({
        threadId: 's1',
        runId: 'r1',
        operation: RunInitializationOperation.ColdStart,
        status: RunInitializationStatus.Started,
        message: '正在启动沙箱…',
      }),
    );

    protocol.onMessage({
      type: EventType.TextMessageChunk,
      messageId: 'ai-1',
      role: MessageRole.Assistant,
      delta: '你好',
    });

    expect(messageModule.list.value).toHaveLength(2);
    expect(messageModule.list.value[0]).toMatchObject({
      role: MessageRole.Activity,
      activityType: ActivityType.RunInitialization,
      content: {
        operation: RunInitializationOperation.ColdStart,
        status: RunInitializationStatus.Started,
        message: '正在启动沙箱…',
      },
    });
    expect(messageModule.list.value[1]).toMatchObject({
      role: MessageRole.Assistant,
      content: '你好',
      status: MessageStatus.Complete,
    });

    protocol.onMessage(
      runInitEvent({
        threadId: 's1',
        runId: 'r2',
        operation: RunInitializationOperation.ColdStart,
        status: RunInitializationStatus.Failed,
        message: '沙箱启动失败',
      }),
    );
    protocol.onMessage({
      type: EventType.RunError,
      message: '启动沙箱超时',
    });

    expect(messageModule.list.value).toHaveLength(4);
    expect(messageModule.list.value[2]).toMatchObject({
      role: MessageRole.Activity,
      activityType: ActivityType.RunInitialization,
      status: MessageStatus.Error,
    });
    expect(messageModule.list.value[3]).toMatchObject({
      role: MessageRole.Assistant,
      content: '启动沙箱超时',
      status: MessageStatus.Error,
    });
  });
});

describe('AGUIProtocol RUN_STARTED traceId', () => {
  const createProtocol = () => {
    const mediator = {} as IMediatorModule;
    const messageModule = useMessage(mediator);
    const protocol = new AGUIProtocol();
    protocol.injectMessageModule(messageModule);
    return { protocol, messageModule };
  };

  const startAssistant = (protocol: AGUIProtocol, messageId: string, content: string) => {
    protocol.onMessage({
      type: EventType.TextMessageStart,
      messageId,
      role: MessageRole.Assistant,
    });
    protocol.onMessage({
      type: EventType.TextMessageContent,
      messageId,
      delta: content,
    });
    protocol.onMessage({
      type: EventType.TextMessageEnd,
      messageId,
    });
  };

  it('stamps subsequent assistants with RUN_STARTED.traceId', () => {
    const { protocol, messageModule } = createProtocol();
    protocol.onMessage({
      type: EventType.RunStarted,
      threadId: 's1',
      runId: 'r1',
      traceId: 'T1',
    });
    startAssistant(protocol, 'a1', 'hello');

    expect(messageModule.list.value[0].property?.trace_id).toBe('T1');
  });

  it('does not backfill from RUN_FINISHED or RUN_ERROR even when they carry traceId', () => {
    const { protocol, messageModule } = createProtocol();
    protocol.onMessage({
      type: EventType.RunStarted,
      threadId: 's1',
      runId: 'r1',
    });
    startAssistant(protocol, 'a1', 'hello');
    protocol.onMessage({
      type: EventType.RunFinished,
      threadId: 's1',
      runId: 'r1',
      timestamp: Date.now(),
      traceId: 'T-finished',
    } as IRunFinishedEvent & { traceId: string });
    protocol.onMessage({
      type: EventType.RunError,
      message: 'boom',
      traceId: 'T-error',
    } as IRunErrorEvent & { traceId: string });

    expect(messageModule.list.value[0].property?.trace_id).toBeUndefined();
    expect(messageModule.list.value[1].property?.trace_id).toBeUndefined();
  });

  it('ignores resume_replay RUN_STARTED and keeps the previous run id', () => {
    const { protocol, messageModule } = createProtocol();
    protocol.onMessage({
      type: EventType.RunStarted,
      threadId: 's1',
      runId: 'r1',
      traceId: 'T1',
    });
    startAssistant(protocol, 'a1', 'first');
    protocol.onMessage({
      type: EventType.RunStarted,
      threadId: 's1',
      runId: 'r1',
      traceId: 'T-replay',
      resume_replay: true,
    });
    startAssistant(protocol, 'a2', 'second');

    expect(messageModule.list.value[0].property?.trace_id).toBe('T1');
    expect(messageModule.list.value[1].property?.trace_id).toBe('T1');
  });

  it('keeps T1 on earlier assistants and stamps T2 on the next run after interrupt resume', () => {
    const { protocol, messageModule } = createProtocol();
    protocol.onMessage({
      type: EventType.RunStarted,
      threadId: 's1',
      runId: 'r1',
      traceId: 'T1',
    });
    startAssistant(protocol, 'a1', 'before interrupt');
    protocol.onMessage({
      type: EventType.RunFinished,
      threadId: 's1',
      runId: 'r1',
      timestamp: Date.now(),
    });
    protocol.onMessage({
      type: EventType.RunStarted,
      threadId: 's1',
      runId: 'r2',
      traceId: 'T2',
    });
    startAssistant(protocol, 'a2', 'after resume');

    expect(messageModule.list.value[0].property?.trace_id).toBe('T1');
    expect(messageModule.list.value[1].property?.trace_id).toBe('T2');
    expect(resolveAssistantTraceId(messageModule.list.value)).toBe('T2');
  });

  it('does not wipe snapshot trace_id when a later RUN_STARTED is empty', () => {
    const { protocol, messageModule } = createProtocol();
    protocol.onMessage({
      type: EventType.MessagesSnapshot,
      messages: [
        {
          id: '1',
          message_id: 'hist-1',
          role: MessageRole.Assistant,
          content: 'history',
          status: MessageStatus.Complete,
          created_at: '2026-01-01T00:00:00.000Z',
          property: { trace_id: 'T-history' },
        },
      ],
    });
    protocol.onMessage({
      type: EventType.RunStarted,
      threadId: 's1',
      runId: 'r2',
    });

    expect(messageModule.list.value[0].property?.trace_id).toBe('T-history');
  });
});

describe('AGUIProtocol 取消与并行工具', () => {
  const setup = () => {
    const current = ref({ sessionCode: 'a' });
    const messages = useMessage({ session: { current } } as unknown as IMediatorModule);
    const protocol = new AGUIProtocol();
    protocol.injectMessageModule(messages);
    const ticket = lookupTranscriptController(messages.list)!.createStreamTicket('a', () => true);
    const emit = (event: unknown) => runWithStreamTicket(protocol, ticket, () => protocol.onMessage(event));
    const tool = (toolCallId: string) => {
      emit({ type: EventType.ToolCallStart, toolCallId, toolCallName: 'search' });
      emit({ type: EventType.ToolCallEnd, toolCallId });
    };
    return { current, emit, messages, tool };
  };

  it.each(['CANCELLED', 'CANCELLED_BEFORE_DISPATCH', undefined])('首条消息前取消 %s 绑定流会话', code => {
    const { emit, messages } = setup();
    emit({ type: EventType.RunError, code, message: code ? 'cancelled' : '用户已取消' });
    expect(messages.list.value).toMatchObject([
      { sessionCode: 'a', status: MessageStatus.Stop, content: '用户已取消' },
    ]);
  });

  it('旧会话取消不能写入新会话', () => {
    const { current, emit, messages } = setup();
    current.value = { sessionCode: 'b' };
    emit({ type: EventType.RunError, code: 'CANCELLED' });
    expect(messages.list.value).toHaveLength(0);
  });

  it('无正文停止保留已完成结果，收口仅有 END 的工具', () => {
    const { emit, messages, tool } = setup();
    tool('done');
    emit({ type: EventType.ToolCallResult, toolCallId: 'done', content: 'ok' });
    tool('waiting');
    messages.list.value.at(-1)!.status = MessageStatus.Complete;
    emit({ type: EventType.RunError, code: 'CANCELLED' });
    expect(messages.list.value).toMatchObject([
      { status: MessageStatus.Complete },
      { status: MessageStatus.Complete, content: 'ok' },
      { status: MessageStatus.Stop },
      { status: MessageStatus.Stop, sessionCode: 'a' },
    ]);
  });

  it.each(['success', 'interrupt', 'error'])('并行工具与正文分离，终态 %s 不遗留待执行工具', outcome => {
    const { emit, messages, tool } = setup();
    tool('a');
    tool('b');
    emit({ type: EventType.TextMessageChunk, role: MessageRole.Assistant, messageId: 'text', delta: 'answer' });
    if (outcome === 'error') {
      emit({ type: EventType.RunError, code: 'TIMEOUT', message: 'timeout' });
    } else {
      emit({ type: EventType.RunFinished, outcome: { type: outcome, interrupts: [] } });
    }
    const rows = messages.list.value;
    expect(rows.slice(0, 3)).toMatchObject([
      { status: MessageStatus.Complete, content: '' },
      { status: MessageStatus.Complete, content: '' },
      { messageId: 'text', content: 'answer' },
    ]);
    if (outcome === 'error') expect(rows.at(-1)?.status).toBe(MessageStatus.Error);
    if (outcome === 'interrupt') expect(rows.at(-1)?.role).toBe(MessageRole.Interrupt);
  });
});
