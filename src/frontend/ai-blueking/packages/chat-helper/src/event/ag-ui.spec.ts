/*
 * Tencent is pleased to support the open source community by making
 * 蓝鲸智云PaaS平台 (BlueKing PaaS) available.
 *
 * Copyright (C) 2021 THL A29 Limited, a Tencent company.  All rights reserved.
 *
 * 蓝鲸智云PaaS平台 (BlueKing PaaS) is licensed under the MIT License.
 */

import { describe, expect, it } from 'vitest';

import { useMessage } from '../message';
import { MessageRole, MessageStatus } from '../message/type';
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
});
