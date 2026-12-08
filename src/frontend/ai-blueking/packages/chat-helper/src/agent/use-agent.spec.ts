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

import { CustomEventName, EventType } from '../event';
import { useMessage } from '../message';
import { MessageRole, MessageStatus, UserOperation } from '../message/type';
import { SessionStatus } from '../session/type';
import { STEER_RUN_ENDED_CODE, isSteerRunEndedError, useAgent } from './use-agent';

import type { IMediatorModule } from '../mediator';
import type { IMessage } from '../message/type';
import type { ILlmItem } from './type';

const sampleLlm: ILlmItem = {
  id: 1,
  llm_code: 'hy3-preview',
  llm_name: '混元3',
  llm_type: 'chat.completion',
  max_token_size: 0,
  property: {},
  space_auth_mode: '',
  user_auth_mode: '',
};

const flush = async () => {
  await Promise.resolve();
  await new Promise(resolve => setTimeout(resolve, 0));
};

function createHarness() {
  const streamRequest = vi.fn().mockResolvedValue(undefined);
  const stopChatHttp = vi.fn().mockResolvedValue(undefined);
  const plusMessageHttp = vi.fn().mockImplementation(async (msg: IMessage) => ({ ...msg, id: 'saved-user-id' }));
  const getMessages = vi.fn().mockResolvedValue([]);
  const getSession = vi.fn().mockResolvedValue(undefined);
  const getLlmsHttp = vi.fn();
  const steerHttp = vi.fn().mockResolvedValue({});
  const protocol = {
    onDone: vi.fn(),
    onError: vi.fn(),
    onMessage: vi.fn(),
    onStart: vi.fn(),
  };
  const mediator = {
    agent: null,
    http: {
      fetchClient: { streamRequest },
      message: { stopChat: stopChatHttp, getMessages, plusMessage: plusMessageHttp },
      session: { isResumeSession: vi.fn().mockResolvedValue(false) },
      agent: { getLlms: getLlmsHttp, getAgentInfo: vi.fn(), steer: steerHttp },
    },
    session: {
      current: ref({ sessionCode: 's1', status: SessionStatus.Running }),
      getSession,
    },
    message: null,
  } as unknown as IMediatorModule;
  (mediator as { message: unknown }).message = useMessage(mediator);
  const agent = useAgent(mediator, protocol);
  const lastStreamCallbacks = () => streamRequest.mock.calls.at(-1)?.[0];
  return {
    agent,
    mediator,
    protocol,
    streamRequest,
    stopChatHttp,
    plusMessageHttp,
    getMessages,
    getSession,
    getLlmsHttp,
    steerHttp,
    lastStreamCallbacks,
  };
}

const pushUserAndStreamingAssistant = (harness: ReturnType<typeof createHarness>) => {
  const userMessage: IMessage = {
    role: MessageRole.User,
    content: 'hi',
    status: MessageStatus.Complete,
    sessionCode: 's1',
  };
  const assistantMessage: IMessage = {
    role: MessageRole.Assistant,
    content: 'partial',
    status: MessageStatus.Streaming,
    sessionCode: 's1',
  };
  harness.mediator.message!.list.value.push(userMessage, assistantMessage);
};

describe('useAgent stop seal', () => {
  it('封口后同步停止，且后续事件与关流都不再进入协议层', async () => {
    const harness = createHarness();
    pushUserAndStreamingAssistant(harness);
    await harness.agent.streamRequest({ sessionCode: 's1' });
    const callbacks = harness.lastStreamCallbacks();
    callbacks.onStart();
    expect(harness.agent.isChatting.value).toBe(true);

    const stopPromise = harness.agent.stopChat('s1');
    // 同步封口：不等停止请求返回
    expect(harness.agent.isChatting.value).toBe(false);
    expect(harness.mediator.message!.list.value.at(-1)?.status).toBe(MessageStatus.Stop);
    expect(harness.protocol.onDone).toHaveBeenCalledTimes(1);
    await stopPromise;

    harness.protocol.onMessage.mockClear();
    callbacks.onMessage({ type: EventType.TextMessageContent, messageId: 'm1', delta: 'more' });
    callbacks.onMessage({ type: EventType.MessagesSnapshot, messages: [] });
    callbacks.onMessage({ type: EventType.RunError, message: '用户已取消' });
    expect(harness.protocol.onMessage).not.toHaveBeenCalled();
    expect(harness.mediator.message!.list.value.at(-1)?.content).toBe('partial');

    callbacks.onDone();
    await flush();
    expect(harness.protocol.onDone).toHaveBeenCalledTimes(1);
    // 封口后关流不触发静默重连
    expect(harness.getSession).not.toHaveBeenCalled();
    expect(harness.streamRequest).toHaveBeenCalledTimes(1);
  });

  it('尾段为空时补一条与后端一致的用户已取消（error），列表不再以 User 结尾', async () => {
    const harness = createHarness();
    const userMessage: IMessage = {
      role: MessageRole.User,
      content: 'hi',
      status: MessageStatus.Complete,
      sessionCode: 's1',
    };
    harness.mediator.message!.list.value.push(userMessage);
    await harness.agent.streamRequest({ sessionCode: 's1' });

    await harness.agent.stopChat('s1');

    const last = harness.mediator.message!.list.value.at(-1);
    expect(last?.role).toBe(MessageRole.Assistant);
    expect(last?.content).toBe('用户已取消');
    expect(last?.status).toBe(MessageStatus.Error);
  });

  it('结算时跳过 Interrupt 中断消息', async () => {
    const harness = createHarness();
    pushUserAndStreamingAssistant(harness);
    const interruptMessage: IMessage = {
      role: MessageRole.Interrupt,
      content: { type: EventType.RunFinished, runId: 1, threadId: 't1' },
      status: MessageStatus.Pending,
      sessionCode: 's1',
    };
    harness.mediator.message!.list.value.push(interruptMessage);
    await harness.agent.streamRequest({ sessionCode: 's1' });

    await harness.agent.stopChat('s1');

    const list = harness.mediator.message!.list.value;
    expect(list[1]?.status).toBe(MessageStatus.Stop);
    expect(list[2]?.status).toBe(MessageStatus.Pending);
  });

  it('会话不匹配时不封口', async () => {
    const harness = createHarness();
    pushUserAndStreamingAssistant(harness);
    await harness.agent.streamRequest({ sessionCode: 's1' });
    harness.lastStreamCallbacks().onStart();

    await harness.agent.stopChat('other-session');

    expect(harness.agent.isChatting.value).toBe(true);
    expect(harness.protocol.onDone).not.toHaveBeenCalled();
    expect(harness.mediator.message!.list.value.at(-1)?.status).toBe(MessageStatus.Streaming);
  });

  it('先 abortChat 再 stopChat 时封口不做任何事', async () => {
    const harness = createHarness();
    pushUserAndStreamingAssistant(harness);
    await harness.agent.streamRequest({ sessionCode: 's1' });
    harness.agent.abortChat();

    await harness.agent.stopChat('s1');

    expect(harness.protocol.onDone).not.toHaveBeenCalled();
    expect(harness.mediator.message!.list.value.at(-1)?.status).toBe(MessageStatus.Streaming);
  });

  it('同会话 start 新流等待在途 stop 落定，attach 不等待', async () => {
    const harness = createHarness();
    pushUserAndStreamingAssistant(harness);
    await harness.agent.streamRequest({ sessionCode: 's1' });

    let resolveStop!: () => void;
    harness.stopChatHttp.mockImplementationOnce(
      () =>
        new Promise<void>(resolve => {
          resolveStop = resolve;
        }),
    );
    const stopPromise = harness.agent.stopChat('s1');

    const attachPromise = harness.agent.streamRequest({ sessionCode: 's1', streamMode: 'attach' });
    await attachPromise;
    expect(harness.streamRequest).toHaveBeenCalledTimes(2);

    const startPromise = harness.agent.streamRequest({ sessionCode: 's1' });
    await flush();
    // start 仍在等 stop，不应开第三条流
    expect(harness.streamRequest).toHaveBeenCalledTimes(2);

    resolveStop();
    await stopPromise;
    await startPromise;
    expect(harness.streamRequest).toHaveBeenCalledTimes(3);
  });

  describe('排队等待在途 stop 的 start', () => {
    const queueStartBehindPendingStop = async (harness: ReturnType<typeof createHarness>) => {
      pushUserAndStreamingAssistant(harness);
      await harness.agent.streamRequest({ sessionCode: 's1' });
      let resolveStop!: () => void;
      harness.stopChatHttp.mockImplementationOnce(
        () =>
          new Promise<void>(resolve => {
            resolveStop = resolve;
          }),
      );
      const stopPromise = harness.agent.stopChat('s1');
      harness.mediator.message!.list.value.push({
        role: MessageRole.User,
        content: 'next',
        status: MessageStatus.Complete,
        sessionCode: 's1',
      });
      const startPromise = harness.agent.streamRequest({ sessionCode: 's1' });
      await flush();
      return { resolveStop: () => resolveStop(), stopPromise, startPromise };
    };

    it('等待期间保持生成中，以便界面展示停止按钮', async () => {
      const harness = createHarness();
      const { resolveStop, stopPromise, startPromise } = await queueStartBehindPendingStop(harness);

      expect(harness.agent.isChatting.value).toBe(true);

      resolveStop();
      await stopPromise;
      await startPromise;
      expect(harness.streamRequest).toHaveBeenCalledTimes(2);
    });

    it('等待期间 abortChat 后不再开流', async () => {
      const harness = createHarness();
      const { resolveStop, stopPromise, startPromise } = await queueStartBehindPendingStop(harness);

      harness.agent.abortChat();
      resolveStop();
      await stopPromise;
      await startPromise;

      expect(harness.streamRequest).toHaveBeenCalledTimes(1);
      expect(harness.agent.isChatting.value).toBe(false);
    });

    it('等待期间切走会话后不再开流，并退出生成态', async () => {
      const harness = createHarness();
      const { resolveStop, stopPromise, startPromise } = await queueStartBehindPendingStop(harness);

      harness.mediator.session!.current.value = { sessionCode: 's2', status: SessionStatus.Finished } as never;
      resolveStop();
      await stopPromise;
      await startPromise;

      expect(harness.streamRequest).toHaveBeenCalledTimes(1);
      expect(harness.agent.isChatting.value).toBe(false);
    });

    it('等待期间再次 stopChat 只取消排队的 start，不重复发停止请求', async () => {
      const harness = createHarness();
      const { resolveStop, stopPromise, startPromise } = await queueStartBehindPendingStop(harness);

      const secondStop = harness.agent.stopChat('s1');
      expect(harness.agent.isChatting.value).toBe(false);
      resolveStop();
      await stopPromise;
      await secondStop;
      await startPromise;

      expect(harness.stopChatHttp).toHaveBeenCalledTimes(1);
      expect(harness.streamRequest).toHaveBeenCalledTimes(1);
      const last = harness.mediator.message!.list.value.at(-1);
      expect(last?.content).toBe('用户已取消');
    });
  });

  describe('settleStoppedTurn 与后端取消回写对齐', () => {
    it('尾段只有思考/工具、无助手正文时补用户已取消', async () => {
      const harness = createHarness();
      harness.mediator.message!.list.value.push(
        { role: MessageRole.User, content: 'hi', status: MessageStatus.Complete, sessionCode: 's1' },
        { role: MessageRole.Reasoning, content: ['thinking'], status: MessageStatus.Streaming, sessionCode: 's1' },
        {
          role: MessageRole.Assistant,
          content: '',
          toolCalls: [],
          status: MessageStatus.Pending,
          sessionCode: 's1',
        },
      );
      await harness.agent.streamRequest({ sessionCode: 's1' });

      await harness.agent.stopChat('s1');

      const list = harness.mediator.message!.list.value;
      expect(list[1]?.status).toBe(MessageStatus.Stop);
      expect(list.at(-1)?.content).toBe('用户已取消');
      expect(list.at(-1)?.status).toBe(MessageStatus.Error);
    });

    it('尾段已有助手正文时不补用户已取消', async () => {
      const harness = createHarness();
      pushUserAndStreamingAssistant(harness);
      await harness.agent.streamRequest({ sessionCode: 's1' });

      await harness.agent.stopChat('s1');

      const list = harness.mediator.message!.list.value;
      expect(list).toHaveLength(2);
      expect(list.at(-1)?.content).toBe('partial');
    });
  });

  it('停止请求失败时仍 reject，且后续 start 照常开流', async () => {
    const harness = createHarness();
    pushUserAndStreamingAssistant(harness);
    await harness.agent.streamRequest({ sessionCode: 's1' });
    harness.stopChatHttp.mockRejectedValueOnce(new Error('stop failed'));

    await expect(harness.agent.stopChat('s1')).rejects.toThrow('stop failed');
    // 失败不解除封口
    expect(harness.agent.isChatting.value).toBe(false);
    expect(harness.mediator.message!.list.value.at(-1)?.status).toBe(MessageStatus.Stop);

    await harness.agent.streamRequest({ sessionCode: 's1' });
    expect(harness.streamRequest).toHaveBeenCalledTimes(2);
  });

  it('input 型流封口时只回填最后一条用户消息 id', async () => {
    const harness = createHarness();
    harness.getMessages.mockResolvedValue([
      { role: MessageRole.User, content: 'hello', status: MessageStatus.Complete, id: 'real-1' },
    ]);
    await harness.agent.streamRequest({ sessionCode: 's1', input: 'hello' });
    const pushedUser = harness.mediator.message!.list.value.find(item => item.role === MessageRole.User);
    expect(pushedUser?.id).toBeUndefined();

    await harness.agent.stopChat('s1');
    await flush();

    expect(pushedUser?.id).toBe('real-1');
    expect(harness.getMessages).toHaveBeenCalledWith('s1');
  });
});

describe('reasoning effort on chat_completion', () => {
  it('sends reasoning_effort when starting a turn, including null', async () => {
    const harness = createHarness();

    await harness.agent.streamRequest({ model: 'hy3', reasoningEffort: 'high', sessionCode: 's1' });
    expect(harness.lastStreamCallbacks().data.reasoning_effort).toBe('high');

    await harness.agent.streamRequest({ reasoningEffort: null, sessionCode: 's1' });
    expect(harness.lastStreamCallbacks().data.reasoning_effort).toBeNull();
  });

  it('falls back to the current session effective reasoning effort', async () => {
    const harness = createHarness();
    harness.mediator.session!.current.value = {
      effectiveReasoningEffort: 'medium',
      sessionCode: 's1',
      status: SessionStatus.Running,
    } as typeof harness.mediator.session.current.value;

    await harness.agent.streamRequest({ sessionCode: 's1' });

    expect(harness.lastStreamCallbacks().data.reasoning_effort).toBe('medium');
  });

  it('forwards reasoning_effort from userOperationStreamRequest and resendMessage', async () => {
    const harness = createHarness();
    (harness.mediator.http as unknown as { message: { userOperation: unknown } }).message.userOperation = vi
      .fn()
      .mockResolvedValue(undefined);

    await harness.agent.userOperationStreamRequest(
      's1',
      UserOperation.FlowNodeRetry,
      { node_id: 'n1', task_id: '1' },
      undefined,
      undefined,
      'high',
    );
    expect(harness.lastStreamCallbacks().data.reasoning_effort).toBe('high');

    harness.mediator.message!.list.value.push({
      content: 'hi',
      id: 'u1',
      role: MessageRole.User,
      sessionCode: 's1',
      status: MessageStatus.Complete,
    });
    (harness.mediator.message as unknown as { createAndPlusMessage: unknown }).createAndPlusMessage = vi
      .fn()
      .mockResolvedValue(undefined);
    (harness.mediator.message as unknown as { deleteMessages: unknown }).deleteMessages = vi
      .fn()
      .mockResolvedValue(undefined);
    await harness.agent.resendMessage('u1', 's1', undefined, undefined, undefined, 'hy3', 'low');
    expect(harness.lastStreamCallbacks().data.reasoning_effort).toBe('low');
  });

  it('omits reasoning_effort when attaching to an existing stream', async () => {
    const harness = createHarness();

    await harness.agent.streamRequest({ reasoningEffort: 'high', sessionCode: 's1', streamMode: 'attach' });

    expect(harness.lastStreamCallbacks().data).not.toHaveProperty('reasoning_effort');
  });
});

describe('getLlms', () => {
  it('joins concurrent calls with the same query into one HTTP request', async () => {
    const harness = createHarness();
    let resolveList: (value: ILlmItem[]) => void = () => {};
    harness.getLlmsHttp.mockImplementation(
      () =>
        new Promise<ILlmItem[]>(resolve => {
          resolveList = resolve;
        }),
    );

    const first = harness.agent.getLlms();
    const second = harness.agent.getLlms();

    expect(harness.getLlmsHttp).toHaveBeenCalledTimes(1);
    expect(second).toBe(first);

    resolveList([sampleLlm]);
    await expect(first).resolves.toEqual([sampleLlm]);
    await expect(second).resolves.toEqual([sampleLlm]);
    expect(harness.agent.models.value).toEqual([sampleLlm]);
    expect(harness.agent.isModelsLoading.value).toBe(false);
  });

  it('starts a new request after the in-flight one settles', async () => {
    const harness = createHarness();
    harness.getLlmsHttp.mockResolvedValue([sampleLlm]);

    await harness.agent.getLlms();
    await harness.agent.getLlms();

    expect(harness.getLlmsHttp).toHaveBeenCalledTimes(2);
  });

  it('does not join calls that use different query params', async () => {
    const harness = createHarness();
    harness.getLlmsHttp.mockResolvedValue([sampleLlm]);

    await Promise.all([
      harness.agent.getLlms({ llm_type: 'chat.completion' }),
      harness.agent.getLlms({ fuzzy: 'hunyuan' }),
    ]);

    expect(harness.getLlmsHttp).toHaveBeenCalledTimes(2);
  });

  it('lets a later call retry after a shared in-flight request fails', async () => {
    const harness = createHarness();
    harness.getLlmsHttp.mockRejectedValueOnce(new Error('network'));
    harness.getLlmsHttp.mockResolvedValueOnce([sampleLlm]);

    const first = harness.agent.getLlms();
    const second = harness.agent.getLlms();

    await expect(first).rejects.toThrow('network');
    await expect(second).rejects.toThrow('network');
    expect(harness.agent.models.value).toEqual([]);

    await expect(harness.agent.getLlms()).resolves.toEqual([sampleLlm]);
    expect(harness.getLlmsHttp).toHaveBeenCalledTimes(2);
  });
});

describe('agent.steer & pendingSteers', () => {
  const startRunningStream = async (harness: ReturnType<typeof createHarness>, sessionCode = 's1') => {
    await harness.agent.streamRequest({ sessionCode });
    const callbacks = harness.lastStreamCallbacks();
    callbacks.onStart();
    callbacks.onMessage({ type: EventType.RunStarted, runId: 1, threadId: sessionCode });
    return callbacks;
  };

  it('RUN_STARTED 尚未到来时先进入 pendingSteers 展示，收到 RUN_STARTED 后再发 chat_steer 请求', async () => {
    const harness = createHarness();
    await harness.agent.streamRequest({ sessionCode: 's1' });
    const callbacks = harness.lastStreamCallbacks();
    callbacks.onStart();
    callbacks.onMessage({ type: EventType.MessagesSnapshot, messages: [] });

    const firstPromise = harness.agent.steer({ sessionCode: 's1', content: '第一条' });
    const secondPromise = harness.agent.steer({ sessionCode: 's1', content: '第二条' });

    // UI 立即可见，但 chat_steer 请求尚未发出
    expect(harness.agent.pendingSteers.value.map(item => item.content)).toEqual(['第一条', '第二条']);
    await flush();
    expect(harness.steerHttp).not.toHaveBeenCalled();

    // 收到 RUN_STARTED 后按顺序补发 chat_steer/
    callbacks.onMessage({ type: EventType.RunStarted, runId: 1, threadId: 's1' });
    const [first, second] = await Promise.all([firstPromise, secondPromise]);

    expect(harness.steerHttp).toHaveBeenCalledTimes(2);
    expect((harness.steerHttp.mock.calls[0][0] as { message_id: string }).message_id).toBe(first.messageId);
    expect((harness.steerHttp.mock.calls[1][0] as { message_id: string }).message_id).toBe(second.messageId);
  });

  it('chat() 仍在 createAndPlusMessage（请求中）阶段即置 isChatting=true，发起 steer 先入 pendingSteers 并等 RUN_STARTED 后再发请求', async () => {
    const harness = createHarness();
    let resolvePlusMessage!: (value: unknown) => void;
    harness.plusMessageHttp.mockImplementationOnce(
      () =>
        new Promise(resolve => {
          resolvePlusMessage = resolve;
        }),
    );

    const chatPromise = harness.agent.chat('主问题', 's1');
    expect(harness.agent.isChatting.value).toBe(true);
    const steerPromise = harness.agent.steer({ sessionCode: 's1', content: '补充条件' });

    expect(harness.agent.pendingSteers.value).toHaveLength(1);
    expect(harness.agent.pendingSteers.value[0].content).toBe('补充条件');
    await flush();
    expect(harness.steerHttp).not.toHaveBeenCalled();

    resolvePlusMessage({ id: 'u1', role: MessageRole.User, content: '主问题', status: MessageStatus.Complete });
    await chatPromise;
    await flush();
    // streamRequest 已发出，但 RUN_STARTED 仍未到来，依然不发 chat_steer
    expect(harness.streamRequest).toHaveBeenCalledTimes(1);
    expect(harness.steerHttp).not.toHaveBeenCalled();

    const callbacks = harness.lastStreamCallbacks();
    callbacks.onStart();
    callbacks.onMessage({ type: EventType.RunStarted, runId: 1, threadId: 's1' });
    await steerPromise;

    expect(harness.steerHttp).toHaveBeenCalledTimes(1);
  });

  it('首条消息仍在 createAndPlusMessage 保存期间调用 stopChat / abortChat，保存完成后不开流且不发排队 steer', async () => {
    for (const cancelMode of ['stop', 'abort'] as const) {
      const harness = createHarness();
      let resolvePlusMessage!: (value: unknown) => void;
      harness.plusMessageHttp.mockImplementationOnce(
        () =>
          new Promise(resolve => {
            resolvePlusMessage = resolve;
          }),
      );

      const chatPromise = harness.agent.chat('主问题', 's1');
      const steerPromise = harness.agent.steer({ sessionCode: 's1', content: '补充条件' });
      expect(harness.agent.isChatting.value).toBe(true);
      expect(harness.agent.pendingSteers.value).toHaveLength(1);

      if (cancelMode === 'stop') {
        await harness.agent.stopChat('s1');
        expect(harness.stopChatHttp).not.toHaveBeenCalled();
      } else {
        harness.agent.abortChat();
      }
      expect(harness.agent.isChatting.value).toBe(false);
      expect(harness.agent.pendingSteers.value).toEqual([]);

      resolvePlusMessage({ id: 'u1', role: MessageRole.User, content: '主问题', status: MessageStatus.Complete });
      await chatPromise;
      await steerPromise;

      expect(harness.streamRequest).not.toHaveBeenCalled();
      expect(harness.steerHttp).not.toHaveBeenCalled();
    }
  });

  it('等待 RUN_STARTED 期间若调用 stopChat 或 abortChat，清空 pendingSteers 且不发 chat_steer 请求', async () => {
    const harness = createHarness();
    await harness.agent.streamRequest({ sessionCode: 's1' });
    const callbacks = harness.lastStreamCallbacks();
    callbacks.onStart();

    const steerPromise = harness.agent.steer({ sessionCode: 's1', content: '取消掉的改道' });
    expect(harness.agent.pendingSteers.value).toHaveLength(1);
    await flush();
    expect(harness.steerHttp).not.toHaveBeenCalled();

    await harness.agent.stopChat('s1');
    await steerPromise;

    expect(harness.agent.pendingSteers.value).toEqual([]);
    expect(harness.steerHttp).not.toHaveBeenCalled();
  });

  it('steer 只发 chat_steer 请求，不新开 streamRequest，并在顶层携带 message_id 及与 chat_completion 一致的字段', async () => {
    const harness = createHarness();
    await startRunningStream(harness);

    const item = await harness.agent.steer({
      sessionCode: 's1',
      content: 'ToB 改成 ToC',
      model: 'hy3-preview',
      reasoningEffort: 'medium',
      property: { extra: { cite: 'ref' } },
    });

    expect(harness.streamRequest).toHaveBeenCalledTimes(1);
    expect(harness.steerHttp).toHaveBeenCalledTimes(1);
    const [sentData] = harness.steerHttp.mock.calls[0];
    expect(sentData).toMatchObject({
      session_code: 's1',
      input: 'ToB 改成 ToC',
      message_id: item.messageId,
      model: 'hy3-preview',
      reasoning_effort: 'medium',
      property: { extra: { cite: 'ref' } },
      execute_kwargs: {
        stream: true,
        stream_mode: 'start',
        persist_input: true,
      },
    });
    expect((sentData as { execute_kwargs: Record<string, unknown> }).execute_kwargs).not.toHaveProperty('steer_id');
    expect(harness.agent.isChatting.value).toBe(true);
    expect(harness.agent.pendingSteers.value).toEqual([item]);
  });

  it('收到 role=user 的 TEXT_MESSAGE_START 且命中 messageId 时移除对应 pendingSteers 条目，不影响 assistant 消息', async () => {
    const harness = createHarness();
    const callbacks = await startRunningStream(harness);

    const first = await harness.agent.steer({ sessionCode: 's1', content: '第一条' });
    const second = await harness.agent.steer({ sessionCode: 's1', content: '第二条' });

    callbacks.onMessage({
      type: EventType.TextMessageStart,
      messageId: first.messageId,
      role: MessageRole.Assistant,
    });
    expect(harness.agent.pendingSteers.value).toEqual([first, second]);

    callbacks.onMessage({
      type: EventType.TextMessageStart,
      messageId: first.messageId,
      role: MessageRole.User,
    });
    expect(harness.agent.pendingSteers.value).toEqual([second]);
  });

  it('后端为 userMessage 重新分配 messageId 并透出 input_id 时，按 rawEvent.data.input_id 与 run_input_status 映射精确消重', async () => {
    const harness = createHarness();
    const callbacks = await startRunningStream(harness);

    const first = await harness.agent.steer({ sessionCode: 's1', content: '第一条' });
    const second = await harness.agent.steer({ sessionCode: 's1', content: '第二条' });

    // 场景 1：rawEvent.data.input_id 携带前端生成的 messageId
    callbacks.onMessage({
      type: EventType.TextMessageStart,
      messageId: '7d58ee7422d55a6d8ae31f1795a6d16a',
      role: MessageRole.User,
      rawEvent: {
        event: 'on_custom_event',
        name: 'on_user_message',
        data: {
          message: { id: '7d58ee7422d55a6d8ae31f1795a6d16a', role: 'user', content: '第一条' },
          input_id: first.messageId,
        },
      },
    });
    expect(harness.agent.pendingSteers.value).toEqual([second]);

    // 场景 2：无 rawEvent 时，先经 run_input_status 建立映射，等 userMessage 到来再移除
    callbacks.onMessage({
      type: EventType.Custom,
      name: CustomEventName.RunInputStatus,
      value: {
        status: 'received',
        message_id: 'backend-msg-2',
        input_id: second.messageId,
      },
    });
    expect(harness.agent.pendingSteers.value).toEqual([second]);

    callbacks.onMessage({
      type: EventType.TextMessageStart,
      messageId: 'backend-msg-2',
      role: MessageRole.User,
    });
    expect(harness.agent.pendingSteers.value).toEqual([]);
  });

  it('收到 role=user 的 TEXT_MESSAGE_CHUNK 且命中 messageId 时移除对应 pendingSteers 条目', async () => {
    const harness = createHarness();
    const callbacks = await startRunningStream(harness);

    const first = await harness.agent.steer({ sessionCode: 's1', content: '第一条' });
    const second = await harness.agent.steer({ sessionCode: 's1', content: '第二条' });

    callbacks.onMessage({
      type: EventType.TextMessageChunk,
      messageId: first.messageId,
      role: MessageRole.User,
      delta: '第一条',
    });

    expect(harness.agent.pendingSteers.value).toEqual([second]);
  });

  it('收到 CUSTOM steer_accepted 后按 message.message_id 移除对应条目', async () => {
    const harness = createHarness();
    const callbacks = await startRunningStream(harness);

    const first = await harness.agent.steer({ sessionCode: 's1', content: '第一条' });
    const second = await harness.agent.steer({ sessionCode: 's1', content: '第二条' });
    expect(harness.agent.pendingSteers.value).toHaveLength(2);

    callbacks.onMessage({
      type: EventType.Custom,
      name: CustomEventName.SteerAccepted,
      value: {
        message: {
          id: 101,
          message_id: first.messageId,
          role: MessageRole.User,
          content: '第一条',
          status: MessageStatus.Complete,
        },
      },
    });

    expect(harness.agent.pendingSteers.value).toEqual([second]);
  });

  it('收到 MESSAGES_SNAPSHOT 且已包含同 message_id 消息时同步移除对应 pendingSteers 条目', async () => {
    const harness = createHarness();
    const callbacks = await startRunningStream(harness);

    const first = await harness.agent.steer({ sessionCode: 's1', content: '第一条' });
    const second = await harness.agent.steer({ sessionCode: 's1', content: '第二条' });

    callbacks.onMessage({
      type: EventType.MessagesSnapshot,
      messages: [
        {
          id: 101,
          message_id: first.messageId,
          role: MessageRole.User,
          content: '第一条',
          status: MessageStatus.Complete,
        },
      ],
    });

    expect(harness.agent.pendingSteers.value).toEqual([second]);
  });

  it('steer 请求失败时移除该条目并向上抛出', async () => {
    const harness = createHarness();
    harness.steerHttp.mockRejectedValueOnce(new Error('steer rejected'));

    await expect(harness.agent.steer({ sessionCode: 's1', content: '改道' })).rejects.toThrow('steer rejected');
    expect(harness.agent.pendingSteers.value).toEqual([]);
  });

  it('steer 遇到 409 STEER_RUN_ENDED 且旧流仍在接收时，等待旧流完整结束后再降级为新一轮 chat_completion', async () => {
    const harness = createHarness();
    const oldCallbacks = await startRunningStream(harness);
    pushUserAndStreamingAssistant(harness);

    const steerRunEndedError = Object.assign(new Error('{"code":"STEER_RUN_ENDED","message":"当前运行已结束"}'), {
      code: '409',
      isAxiosError: true,
      response: {
        status: 409,
        data: {
          result: false,
          data: null,
          code: '409',
          message: {
            code: STEER_RUN_ENDED_CODE,
            message: '当前运行已结束',
          },
        },
      },
    });
    harness.steerHttp.mockRejectedValueOnce(steerRunEndedError);

    const steerPromise = harness.agent.steer({
      sessionCode: 's1',
      content: '顺便把标题改成英文',
      model: 'hy3-preview',
      reasoningEffort: 'medium',
      property: { extra: { cite: 'ref' } },
    });

    await flush();

    // 旧流尚未结束：绝不提前掐断旧流，也绝不提前发 chat_completion，待插入条目继续保留展示
    expect(harness.agent.pendingSteers.value).toHaveLength(1);
    expect(harness.plusMessageHttp).not.toHaveBeenCalled();
    expect(harness.streamRequest).toHaveBeenCalledTimes(1);

    // 旧流继续正常接收剩余尾帧，直至 RUN_FINISHED + onDone
    oldCallbacks.onMessage({ type: EventType.TextMessageContent, messageId: 'm1', delta: '尾段正文' });
    expect(harness.protocol.onMessage).toHaveBeenCalledWith(
      expect.objectContaining({ type: EventType.TextMessageContent, delta: '尾段正文' }),
    );
    oldCallbacks.onMessage({ type: EventType.RunFinished, runId: 1, threadId: 's1' });
    oldCallbacks.onDone();

    await steerPromise;

    // 旧流完整收尾后，才自动落库用户消息并重新发起 chat_completion（stream_mode: start）
    expect(harness.protocol.onDone).toHaveBeenCalledTimes(1);
    expect(harness.agent.pendingSteers.value).toEqual([]);
    expect(harness.plusMessageHttp).toHaveBeenCalledTimes(1);
    expect(harness.streamRequest).toHaveBeenCalledTimes(2);
    const newStreamCall = harness.streamRequest.mock.calls[1][0];
    expect(newStreamCall.url).toBe('chat_completion/');
    expect(newStreamCall.data).toMatchObject({
      session_code: 's1',
      model: 'hy3-preview',
      reasoning_effort: 'medium',
      execute_kwargs: {
        stream: true,
        stream_mode: 'start',
      },
    });

    // steerHttp 配置的 skipGlobalErrorHandler 仅跳过 STEER_RUN_ENDED，不吞其它 409
    const steerConfig = harness.steerHttp.mock.calls[0][2];
    expect(steerConfig.skipGlobalErrorHandler(steerRunEndedError)).toBe(true);
    expect(
      steerConfig.skipGlobalErrorHandler({
        code: '409',
        response: { status: 409, data: { code: '409', message: { code: 'NO_ACTIVE_RUN' } } },
      }),
    ).toBe(false);
    expect(isSteerRunEndedError(steerRunEndedError)).toBe(true);
  });

  it('steer 遇到 409 STEER_RUN_ENDED 且旧流已结束时，立即降级发起 chat_completion', async () => {
    const harness = createHarness();
    const oldCallbacks = await startRunningStream(harness);
    oldCallbacks.onMessage({ type: EventType.RunFinished, runId: 1, threadId: 's1' });
    oldCallbacks.onDone();

    harness.steerHttp.mockRejectedValueOnce(
      Object.assign(new Error('run ended'), {
        code: '409',
        response: { status: 409, data: { message: { code: STEER_RUN_ENDED_CODE } } },
      }),
    );

    await harness.agent.steer({ sessionCode: 's1', content: '补充一句' });

    expect(harness.agent.pendingSteers.value).toEqual([]);
    expect(harness.plusMessageHttp).toHaveBeenCalledTimes(1);
    expect(harness.streamRequest).toHaveBeenCalledTimes(2);
  });

  it('steer 等待旧流结束期间若用户点击 stopChat 或 abortChat，取消降级不发 chat_completion', async () => {
    const harness = createHarness();
    await startRunningStream(harness);

    harness.steerHttp.mockRejectedValueOnce(
      Object.assign(new Error('run ended'), {
        code: '409',
        response: { status: 409, data: { message: { code: STEER_RUN_ENDED_CODE } } },
      }),
    );

    const steerPromise = harness.agent.steer({ sessionCode: 's1', content: '等待中取消' });
    await flush();
    expect(harness.streamRequest).toHaveBeenCalledTimes(1);

    await harness.agent.stopChat('s1');
    await steerPromise;

    expect(harness.agent.pendingSteers.value).toEqual([]);
    expect(harness.plusMessageHttp).not.toHaveBeenCalled();
    expect(harness.streamRequest).toHaveBeenCalledTimes(1);
  });

  it('先 stopChat 或 abortChat，后收到迟到的 409 STEER_RUN_ENDED，已取消的改道不会重开新流', async () => {
    for (const cancelMode of ['stop', 'abort'] as const) {
      const harness = createHarness();
      await startRunningStream(harness);

      let rejectSteer!: (reason?: unknown) => void;
      harness.steerHttp.mockImplementationOnce(
        () =>
          new Promise((_, reject) => {
            rejectSteer = reject;
          }),
      );

      const steerPromise = harness.agent.steer({ sessionCode: 's1', content: '在途改道' });
      await flush();

      if (cancelMode === 'stop') {
        await harness.agent.stopChat('s1');
      } else {
        harness.agent.abortChat();
      }

      rejectSteer(
        Object.assign(new Error('run ended'), {
          code: '409',
          response: { status: 409, data: { message: { code: STEER_RUN_ENDED_CODE } } },
        }),
      );
      await steerPromise;

      expect(harness.agent.pendingSteers.value).toEqual([]);
      expect(harness.plusMessageHttp).not.toHaveBeenCalled();
      expect(harness.streamRequest).toHaveBeenCalledTimes(1);
    }
  });

  it('多条 steer 并发遇到 409 STEER_RUN_ENDED（且后发先回包）时按提交顺序 FIFO 降级，只开一条新流且不截断', async () => {
    const harness = createHarness();
    const oldCallbacks = await startRunningStream(harness);

    let rejectA!: (reason?: unknown) => void;
    let rejectB!: (reason?: unknown) => void;
    harness.steerHttp
      .mockImplementationOnce(
        () =>
          new Promise((_, reject) => {
            rejectA = reject;
          }),
      )
      .mockImplementationOnce(
        () =>
          new Promise((_, reject) => {
            rejectB = reject;
          }),
      )
      .mockResolvedValueOnce({});

    const steerAPromise = harness.agent.steer({ sessionCode: 's1', content: '消息A' });
    const steerBPromise = harness.agent.steer({ sessionCode: 's1', content: '消息B' });
    await flush();

    const make409 = () =>
      Object.assign(new Error('run ended'), {
        code: '409',
        response: { status: 409, data: { message: { code: STEER_RUN_ENDED_CODE } } },
      });

    // B 的 409 先于 A 返回
    rejectB(make409());
    await flush();
    rejectA(make409());
    await flush();

    // 旧流仍未结束，尚未开新流
    expect(harness.plusMessageHttp).not.toHaveBeenCalled();
    expect(harness.streamRequest).toHaveBeenCalledTimes(1);

    // 旧流完整结束
    oldCallbacks.onMessage({ type: EventType.RunFinished, runId: 1, threadId: 's1' });
    oldCallbacks.onDone();
    await steerAPromise;
    await flush();

    // 只有消息 A 落库并开启唯一一条新 chat_completion 流（总共 2 次 streamRequest，不会开第 3 条流截断 A）
    expect(harness.plusMessageHttp).toHaveBeenCalledTimes(1);
    expect((harness.plusMessageHttp.mock.calls[0][0] as IMessage).content).toBe('消息A');
    expect(harness.streamRequest).toHaveBeenCalledTimes(2);

    // 消息 B 挂载到新轮次上，等待新轮 RUN_STARTED 后再发 chat_steer/
    expect(harness.agent.pendingSteers.value.map(item => item.content)).toEqual(['消息B']);
    expect(harness.steerHttp).toHaveBeenCalledTimes(2);

    const newCallbacks = harness.lastStreamCallbacks();
    newCallbacks.onStart();
    newCallbacks.onMessage({ type: EventType.RunStarted, runId: 2, threadId: 's1' });
    await steerBPromise;

    expect(harness.steerHttp).toHaveBeenCalledTimes(3);
    expect((harness.steerHttp.mock.calls[2][0] as { input: string }).input).toBe('消息B');
    expect(harness.streamRequest).toHaveBeenCalledTimes(2);
  });

  it('非 409 状态码（如 500）即使携带 STEER_RUN_ENDED 也不降级且不跳过全局错误提示', async () => {
    const harness = createHarness();
    await startRunningStream(harness);

    const server500Error = Object.assign(new Error('internal error'), {
      code: '500',
      isAxiosError: true,
      response: {
        status: 500,
        data: {
          result: false,
          code: '500',
          message: { code: STEER_RUN_ENDED_CODE, message: '服务端异常' },
        },
      },
    });
    harness.steerHttp.mockRejectedValueOnce(server500Error);

    expect(isSteerRunEndedError(server500Error)).toBe(false);
    await expect(harness.agent.steer({ sessionCode: 's1', content: '改道' })).rejects.toThrow('internal error');
    expect(harness.agent.pendingSteers.value).toEqual([]);
    expect(harness.streamRequest).toHaveBeenCalledTimes(1);
    const steerConfig = harness.steerHttp.mock.calls[0][2];
    expect(steerConfig.skipGlobalErrorHandler(server500Error)).toBe(false);
  });

  it('steer 遇到其它 409 错误码时不降级，直接向上抛出', async () => {
    const harness = createHarness();
    await startRunningStream(harness);

    const other409Error = Object.assign(new Error('conflict'), {
      code: '409',
      isAxiosError: true,
      response: {
        status: 409,
        data: {
          result: false,
          code: '409',
          message: { code: 'NO_ACTIVE_RUN', message: '当前运行无法接收引导消息' },
        },
      },
    });
    harness.steerHttp.mockRejectedValueOnce(other409Error);

    await expect(harness.agent.steer({ sessionCode: 's1', content: '改道' })).rejects.toThrow('conflict');
    expect(harness.agent.pendingSteers.value).toEqual([]);
    expect(harness.streamRequest).toHaveBeenCalledTimes(1);
  });

  it('steer 遇到 409 STEER_RUN_ENDED 但已切走会话时，不回退触发 chat_completion', async () => {
    const harness = createHarness();
    const callbacks = await startRunningStream(harness);

    harness.steerHttp.mockImplementationOnce(async () => {
      callbacks.onMessage({ type: EventType.RunFinished, runId: 1, threadId: 's1' });
      callbacks.onDone();
      harness.mediator.session!.current.value = { sessionCode: 's2', status: SessionStatus.Default };
      throw Object.assign(new Error('run ended'), {
        code: '409',
        response: { status: 409, data: { message: { code: STEER_RUN_ENDED_CODE } } },
      });
    });

    await harness.agent.steer({ sessionCode: 's1', content: '旧会话改道' });
    expect(harness.agent.pendingSteers.value).toEqual([]);
    expect(harness.plusMessageHttp).not.toHaveBeenCalled();
    expect(harness.streamRequest).toHaveBeenCalledTimes(1);
  });

  it('steer 等待旧流结束后降级 chat() 失败时向上抛出', async () => {
    const harness = createHarness();
    const callbacks = await startRunningStream(harness);

    harness.steerHttp.mockRejectedValueOnce(
      Object.assign(new Error('run ended'), {
        code: '409',
        response: { status: 409, data: { message: { code: STEER_RUN_ENDED_CODE } } },
      }),
    );
    harness.plusMessageHttp.mockRejectedValueOnce(new Error('save user message failed'));

    const steerPromise = harness.agent.steer({ sessionCode: 's1', content: '改道' });
    await flush();
    callbacks.onMessage({ type: EventType.RunFinished, runId: 1, threadId: 's1' });
    callbacks.onDone();

    await expect(steerPromise).rejects.toThrow('save user message failed');
    expect(harness.agent.isChatting.value).toBe(false);
    expect(harness.protocol.onDone).toHaveBeenCalledTimes(1);
  });

  it('本轮结束（RUN_FINISHED）、停止（stopChat）或 abortChat 后清空 pendingSteers', async () => {
    const harness = createHarness();
    let callbacks = await startRunningStream(harness);

    await harness.agent.steer({ sessionCode: 's1', content: '指令1' });
    expect(harness.agent.pendingSteers.value).toHaveLength(1);
    callbacks.onMessage({ type: EventType.RunFinished, runId: 1, threadId: 's1' });
    callbacks.onDone();
    expect(harness.agent.pendingSteers.value).toEqual([]);

    callbacks = await startRunningStream(harness);
    await harness.agent.steer({ sessionCode: 's1', content: '指令2' });
    expect(harness.agent.pendingSteers.value).toHaveLength(1);
    await harness.agent.stopChat('s1');
    expect(harness.agent.pendingSteers.value).toEqual([]);

    await startRunningStream(harness);
    await harness.agent.steer({ sessionCode: 's1', content: '指令3' });
    expect(harness.agent.pendingSteers.value).toHaveLength(1);
    harness.agent.abortChat();
    expect(harness.agent.pendingSteers.value).toEqual([]);
  });
});
