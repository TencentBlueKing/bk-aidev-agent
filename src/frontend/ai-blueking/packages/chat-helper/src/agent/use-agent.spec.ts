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

import {
  AGUIProtocol,
  CustomEventName,
  EventType,
  GoalStatus,
  GoalStepStatus,
  InterruptReason,
  RunFinishedOutcomeType,
  RunInitializationOperation,
  RunInitializationStatus,
  ApprovalInterruptTicketStatus,
} from '../event';
import { transferAgentInfoApi2AgentInfo } from '../http/transform/agent';
import { useMessage } from '../message';
import { ActivityType, MessageRole, MessageStatus, UserOperation } from '../message/type';
import { SessionStatus } from '../session/type';
import {
  STEER_HITL_BLOCKED_MESSAGE,
  STEER_RUN_ENDED_CODE,
  isSteerRunEndedError,
  useAgent,
} from './use-agent';

import type { IMediatorModule } from '../mediator';
import type { IMessage } from '../message/type';
import type { ILlmItem, IStreamRequestOptions } from './type';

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
      agent: { getLlms: getLlmsHttp, getAgentInfo: vi.fn(), getObservability: vi.fn(), steer: steerHttp },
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

  it('streamRequest tickets snapshots through the live protocol callback and ignores a late A snapshot after switching to B', async () => {
    const harness = createHarness();
    const protocol = new AGUIProtocol();
    protocol.injectMessageModule(harness.mediator.message!);
    const agent = useAgent(harness.mediator, protocol);
    await agent.streamRequest({ sessionCode: 's1' });
    const onMessage = harness.streamRequest.mock.calls.at(-1)?.[0].onMessage as (event: unknown) => void;
    onMessage({
      type: EventType.MessagesSnapshot,
      messages: [
        { id: 'a-1', message_id: 'ma-1', role: MessageRole.User, content: 'A', status: MessageStatus.Complete },
      ],
    });
    expect(harness.mediator.message!.list.value.map(item => item.id)).toEqual(['a-1']);

    (harness.mediator.session!.current as { value: { sessionCode: string } }).value = {
      sessionCode: 's2',
      status: SessionStatus.Running,
    } as { sessionCode: string; status: typeof SessionStatus.Running };
    onMessage({
      type: EventType.MessagesSnapshot,
      messages: [
        { id: 'stale', message_id: 'stale', role: MessageRole.User, content: 'stale', status: MessageStatus.Complete },
      ],
    });
    expect(harness.mediator.message!.list.value.map(item => item.id)).toEqual(['a-1']);
  });

  it('does not backfill an A input id into a later B list or a newly appended A user', async () => {
    const harness = createHarness();
    harness.getMessages.mockImplementation(
      () =>
        new Promise(resolve => {
          setTimeout(() => {
            resolve([{ role: MessageRole.User, content: 'hello', status: MessageStatus.Complete, id: 'real-a' }]);
          }, 0);
        }),
    );
    await harness.agent.streamRequest({ sessionCode: 's1', input: 'hello' });
    const firstUser = harness.mediator.message!.list.value.find(item => item.role === MessageRole.User);
    (harness.mediator.session!.current as { value: { sessionCode: string } }).value = {
      sessionCode: 's2',
      status: SessionStatus.Running,
    } as { sessionCode: string; status: typeof SessionStatus.Running };
    harness.mediator.message!.list.value = [
      { role: MessageRole.User, content: 'B', status: MessageStatus.Complete, sessionCode: 's2' },
    ];
    await harness.agent.stopChat('s1');
    await flush();
    expect(harness.mediator.message!.list.value[0].id).toBeUndefined();
    expect(firstUser?.id).toBeUndefined();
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

  it('agent_type 为 flow 时直接调用 steer 也不会入队或发请求', async () => {
    const harness = createHarness();
    await startRunningStream(harness);
    harness.agent.info.value = transferAgentInfoApi2AgentInfo({ agent_name: '流程', agent_type: 'flow' });

    await expect(harness.agent.steer({ sessionCode: 's1', content: '补充' })).rejects.toThrow(/steer/i);
    expect(harness.agent.pendingSteers.value).toEqual([]);
    expect(harness.steerHttp).not.toHaveBeenCalled();
  });

  it('session_steer 为 false 时即使不是 flow 也不入队或发请求', async () => {
    const harness = createHarness();
    await startRunningStream(harness);
    harness.agent.info.value = transferAgentInfoApi2AgentInfo({
      agent_name: '普通',
      agent_type: 'single',
      capabilities: { session_steer: false },
    });

    await expect(harness.agent.steer({ sessionCode: 's1', content: '补充' })).rejects.toThrow(/steer/i);
    expect(harness.agent.pendingSteers.value).toEqual([]);
    expect(harness.steerHttp).not.toHaveBeenCalled();
  });

  it('flow 且 session_steer 为 true 时允许发送改道', async () => {
    const harness = createHarness();
    await startRunningStream(harness);
    harness.agent.info.value = transferAgentInfoApi2AgentInfo({
      agent_name: '流程',
      agent_type: 'flow',
      capabilities: { session_steer: true },
    });

    await harness.agent.steer({ sessionCode: 's1', content: '补充' });
    expect(harness.steerHttp).toHaveBeenCalledTimes(1);
  });

  it.each([EventType.RunStarted, EventType.RunFinished])(
    '排队后才确认是 flow，收到 %s 不发改道也不另起一轮',
    async type => {
      const harness = createHarness();
      await harness.agent.streamRequest({ sessionCode: 's1' });
      const callbacks = harness.lastStreamCallbacks();
      callbacks.onStart();
      const queued = harness.agent.steer({ sessionCode: 's1', content: '排队中' });
      expect(harness.agent.pendingSteers.value).toHaveLength(1);
      harness.agent.info.value = { agentType: 'flow' };
      callbacks.onMessage({ type, runId: 1, threadId: 's1' });
      if (type === EventType.RunFinished) callbacks.onDone();

      await expect(queued).rejects.toThrow(/steer/i);
      expect(harness.agent.pendingSteers.value).toEqual([]);
      expect(harness.steerHttp).not.toHaveBeenCalled();
      expect(harness.plusMessageHttp).not.toHaveBeenCalled();
      expect(harness.streamRequest).toHaveBeenCalledTimes(1);
    },
  );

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

  it.each(['继续', '停止'])('第二条 409 在第一条开启新轮后才返回：%s', async action => {
    const harness = createHarness();
    const oldCallbacks = await startRunningStream(harness);
    const ended = Object.assign(new Error('run ended'), {
      response: { status: 409, data: { message: { code: STEER_RUN_ENDED_CODE } } },
    });
    let rejectSecond!: (error: unknown) => void;
    harness.steerHttp.mockRejectedValueOnce(ended).mockImplementationOnce(
      () => new Promise((_, reject) => { rejectSecond = reject; }),
    );

    const first = harness.agent.steer({ sessionCode: 's1', content: 'A' });
    const second = harness.agent.steer({ sessionCode: 's1', content: 'B' });
    oldCallbacks.onMessage({ type: EventType.RunFinished, runId: 1, threadId: 's1' });
    oldCallbacks.onDone();
    await first;
    expect(harness.streamRequest).toHaveBeenCalledTimes(2);

    if (action === '停止') {
      await harness.agent.stopChat('s1');
    }
    rejectSecond(ended);
    await flush();
    expect(harness.steerHttp).toHaveBeenCalledTimes(2);
    harness.lastStreamCallbacks().onMessage({ type: EventType.RunStarted, runId: 2, threadId: 's1' });
    await second;
    expect(harness.streamRequest).toHaveBeenCalledTimes(2);
    expect(harness.steerHttp.mock.calls.map(([data]) => data.input)).toEqual(
      action === '继续' ? ['A', 'B', 'B'] : ['A', 'B'],
    );
  });

  it.each([false, true])('新轮保存期间迟到的 409 保持顺序（停止：%s）', async stop => {
    const harness = createHarness();
    const old = await startRunningStream(harness);
    const ended = Object.assign(new Error('run ended'), {
      response: { status: 409, data: { message: { code: STEER_RUN_ENDED_CODE } } },
    });
    let rejectC!: (error: Error) => void;
    let finishSaving!: () => void;
    harness.steerHttp.mockRejectedValueOnce(ended).mockRejectedValueOnce(ended).mockImplementationOnce(
      () => new Promise((_, reject) => { rejectC = reject; }),
    );
    harness.plusMessageHttp.mockImplementationOnce(
      () => new Promise<void>(resolve => { finishSaving = resolve; }),
    );

    const settled: string[] = [];
    const requests = ['A', 'B', 'C'].map(content =>
      harness.agent.steer({ sessionCode: 's1', content }).then(() => settled.push(content)),
    );
    await flush();
    old.onMessage({ type: EventType.RunFinished, runId: 1, threadId: 's1' });
    old.onDone();
    await flush();
    expect(harness.plusMessageHttp).toHaveBeenCalledTimes(1);

    rejectC(ended);
    await flush();
    if (stop) {
      await harness.agent.stopChat('s1');
      await flush();
      expect(settled).toEqual(['B', 'C', 'A']);
    }
    finishSaving();
    await requests[0];
    expect(harness.streamRequest).toHaveBeenCalledTimes(stop ? 1 : 2);
    if (!stop) {
      harness.lastStreamCallbacks().onMessage({ type: EventType.RunStarted, runId: 2, threadId: 's1' });
    }
    await Promise.all(requests);
    expect(harness.steerHttp.mock.calls.map(([data]) => data.input)).toEqual(
      stop ? ['A', 'B', 'C'] : ['A', 'B', 'C', 'B', 'C'],
    );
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

  it('P1-1: 公开 chat() 接受 reasoningEffort=null 并透传到 chat_completion 请求体', async () => {
    const harness = createHarness();
    await harness.agent.chat('你好', 's1', undefined, undefined, undefined, 'hy3-preview', null);
    expect(harness.streamRequest).toHaveBeenCalledTimes(1);
    expect(harness.streamRequest.mock.calls[0][0].data).toMatchObject({
      session_code: 's1',
      model: 'hy3-preview',
      reasoning_effort: null,
    });
  });

  it('Nit-3: 公开 streamRequest 类型不暴露内部 turnId 字段', async () => {
    const harness = createHarness();
    const opts: IStreamRequestOptions = { sessionCode: 's1' };
    // @ts-expect-error turnId 为内部字段，不应暴露到公开 IStreamRequestOptions
    const _forbidden: keyof IStreamRequestOptions = 'turnId';
    void _forbidden;
    await harness.agent.streamRequest(opts);
    expect(harness.streamRequest).toHaveBeenCalledTimes(1);
  });

  it('P1-2: A 与 B 均返回 409 后降级保存 A 失败时，B 必须以同一错误 reject 而非静默 fulfilled 丢失', async () => {
    const harness = createHarness();
    const oldCallbacks = await startRunningStream(harness);
    const ended = Object.assign(new Error('run ended'), {
      response: { status: 409, data: { message: { code: STEER_RUN_ENDED_CODE } } },
    });
    harness.steerHttp.mockRejectedValueOnce(ended).mockRejectedValueOnce(ended);
    const saveError = new Error('transient 500 save failed');
    harness.plusMessageHttp.mockRejectedValueOnce(saveError);

    const steerA = harness.agent.steer({ sessionCode: 's1', content: '消息A' });
    const steerB = harness.agent.steer({ sessionCode: 's1', content: '消息B' });
    await flush();

    oldCallbacks.onMessage({ type: EventType.RunFinished, runId: 1, threadId: 's1' });
    oldCallbacks.onDone();

    const results = await Promise.allSettled([steerA, steerB]);
    expect(results.map(item => item.status)).toEqual(['rejected', 'rejected']);
    expect((results[0] as PromiseRejectedResult).reason).toBe(saveError);
    expect((results[1] as PromiseRejectedResult).reason).toBe(saveError);
    expect(harness.agent.pendingSteers.value).toEqual([]);
    expect(harness.agent.isChatting.value).toBe(false);
    expect(harness.streamRequest).toHaveBeenCalledTimes(1);
  });

  it('P2-1: 降级 A 保存期间提交的新改道 C 必须排在同轮 409 重放 B 之后（顺序 A, B, B, C），且保存期停止能干净结算全部条目', async () => {
    for (const stopDuringSave of [false, true]) {
      const harness = createHarness();
      const oldCallbacks = await startRunningStream(harness);
      const ended = Object.assign(new Error('run ended'), {
        response: { status: 409, data: { message: { code: STEER_RUN_ENDED_CODE } } },
      });
      harness.steerHttp
        .mockRejectedValueOnce(ended)
        .mockRejectedValueOnce(ended)
        .mockResolvedValue({});

      let finishSaving!: () => void;
      harness.plusMessageHttp.mockImplementationOnce(
        () =>
          new Promise<void>(resolve => {
            finishSaving = resolve;
          }),
      );

      const steerA = harness.agent.steer({ sessionCode: 's1', content: 'A' });
      const steerB = harness.agent.steer({ sessionCode: 's1', content: 'B' });
      await flush();

      oldCallbacks.onMessage({ type: EventType.RunFinished, runId: 1, threadId: 's1' });
      oldCallbacks.onDone();
      await flush();
      expect(harness.plusMessageHttp).toHaveBeenCalledTimes(1);

      // A 正在保存期间提交全新的 C
      const steerC = harness.agent.steer({ sessionCode: 's1', content: 'C' });
      await flush();

      if (stopDuringSave) {
        await harness.agent.stopChat('s1');
        finishSaving();
        await Promise.all([steerA, steerB, steerC]);
        expect(harness.streamRequest).toHaveBeenCalledTimes(1);
        expect(harness.steerHttp.mock.calls.map(([data]) => data.input)).toEqual(['A', 'B']);
        expect(harness.agent.pendingSteers.value).toEqual([]);
      } else {
        finishSaving();
        await steerA;
        expect(harness.streamRequest).toHaveBeenCalledTimes(2);
        harness.lastStreamCallbacks().onMessage({ type: EventType.RunStarted, runId: 2, threadId: 's1' });
        await Promise.all([steerB, steerC]);
        expect(harness.steerHttp.mock.calls.map(([data]) => data.input)).toEqual(['A', 'B', 'B', 'C']);
      }
    }
  });

  it('P2-3: A 的 steer HTTP 挂起、B 返回 409 等待 A 时，abortChat/stopChat/reset 立即结算 B 而不等待 A 返回', async () => {
    for (const cancelMode of ['abort', 'stop', 'reset'] as const) {
      const harness = createHarness();
      await startRunningStream(harness);
      const ended = Object.assign(new Error('run ended'), {
        response: { status: 409, data: { message: { code: STEER_RUN_ENDED_CODE } } },
      });
      let resolveA!: (value: unknown) => void;
      harness.steerHttp
        .mockImplementationOnce(
          () =>
            new Promise(resolve => {
              resolveA = resolve;
            }),
        )
        .mockRejectedValueOnce(ended);

      const steerA = harness.agent.steer({ sessionCode: 's1', content: 'A' });
      const steerB = harness.agent.steer({ sessionCode: 's1', content: 'B' });
      await flush();

      let bSettled = false;
      void steerB.then(() => {
        bSettled = true;
      });
      await flush();
      expect(bSettled).toBe(false);

      if (cancelMode === 'abort') {
        harness.agent.abortChat();
      } else if (cancelMode === 'stop') {
        await harness.agent.stopChat('s1');
      } else {
        harness.agent.reset(harness.protocol);
      }

      await flush();
      expect(bSettled).toBe(true);
      expect(harness.agent.pendingSteers.value).toEqual([]);

      // 清理挂起的 A，避免泄漏
      resolveA({});
      await steerA;
    }
  });

  it('P2-4: chat() 保存消息期间活跃会话被静默替换（未调 abortChat）时，释放 isChatting 并唤醒排队的 steer；若新轮已接管则不误伤新轮', async () => {
    // 场景 1：仅替换 session ref，没有新轮接管
    const harness = createHarness();
    let finishSaving!: () => void;
    harness.plusMessageHttp.mockImplementationOnce(
      () =>
        new Promise<void>(resolve => {
          finishSaving = resolve;
        }),
    );

    const chatPromise = harness.agent.chat('首条问题', 's1');
    const steerPromise = harness.agent.steer({ sessionCode: 's1', content: '排队改道' });
    expect(harness.agent.isChatting.value).toBe(true);

    // 模拟 getSession / 外部 ref 直接切换活跃会话，未调用 abortChat
    harness.mediator.session!.current.value = { sessionCode: 's2', status: SessionStatus.Default };
    finishSaving();
    await chatPromise;
    await steerPromise;

    expect(harness.streamRequest).not.toHaveBeenCalled();
    expect(harness.steerHttp).not.toHaveBeenCalled();
    expect(harness.agent.isChatting.value).toBe(false);
    expect(harness.agent.pendingSteers.value).toEqual([]);

    // 场景 2：s1 保存期间已切换到 s2 且开启了新轮，s1 保存落定后绝不把 s2 的 isChatting 置回 false
    const harness2 = createHarness();
    let finishS1Save!: () => void;
    harness2.plusMessageHttp
      .mockImplementationOnce(
        () =>
          new Promise<void>(resolve => {
            finishS1Save = resolve;
          }),
      )
      .mockResolvedValueOnce({ id: 'u2', role: MessageRole.User, content: 's2 问题', status: MessageStatus.Complete });

    const s1Chat = harness2.agent.chat('s1 问题', 's1');
    harness2.mediator.session!.current.value = { sessionCode: 's2', status: SessionStatus.Default };
    await harness2.agent.chat('s2 问题', 's2');
    expect(harness2.agent.isChatting.value).toBe(true);
    expect(harness2.streamRequest).toHaveBeenCalledTimes(1);

    finishS1Save();
    await s1Chat;

    expect(harness2.agent.isChatting.value).toBe(true);
    expect(harness2.streamRequest).toHaveBeenCalledTimes(1);
  });

  it('P2-5: 旧轮以活跃 UserQuestion 或待审批 HITL 中断结束时，409 自动降级不得绕过门控开新流，并应 reject 保持可恢复', async () => {
    const scenarios = [
      {
        name: 'UserQuestion',
        outcome: {
          type: RunFinishedOutcomeType.Interrupt as const,
          interrupts: [
            {
              id: 'uq-1',
              reason: InterruptReason.UserQuestion,
              metadata: { questions: [{ header: 'Q', question: '请选择' }] },
            },
          ],
        },
      },
      {
        name: 'PendingApproval',
        outcome: {
          type: RunFinishedOutcomeType.Interrupt as const,
          interrupts: [
            {
              id: 'ap-1',
              reason: InterruptReason.AIDevToolApproval,
              metadata: {
                ticket: {
                  approvers: ['admin'],
                  sn: 'SN-1',
                  status: ApprovalInterruptTicketStatus.Pending,
                  submit_time: '2026-12-09',
                  title: '审批',
                  url: 'https://example.com',
                },
              },
            },
          ],
        },
      },
    ];

    for (const scenario of scenarios) {
      const harness = createHarness();
      const oldCallbacks = await startRunningStream(harness);
      const ended = Object.assign(new Error('run ended'), {
        response: { status: 409, data: { message: { code: STEER_RUN_ENDED_CODE } } },
      });
      harness.steerHttp.mockRejectedValueOnce(ended).mockRejectedValueOnce(ended);

      const steerA = harness.agent.steer({ sessionCode: 's1', content: `A-${scenario.name}` });
      const steerB = harness.agent.steer({ sessionCode: 's1', content: `B-${scenario.name}` });
      await flush();

      oldCallbacks.onMessage({
        type: EventType.RunFinished,
        runId: 1,
        threadId: 's1',
        outcome: scenario.outcome,
      });
      oldCallbacks.onDone();

      const results = await Promise.allSettled([steerA, steerB]);
      expect(results.map(item => item.status)).toEqual(['rejected', 'rejected']);
      expect((results[0] as PromiseRejectedResult).reason).toBeInstanceOf(Error);
      expect(((results[0] as PromiseRejectedResult).reason as Error).message).toBe(STEER_HITL_BLOCKED_MESSAGE);
      expect(((results[1] as PromiseRejectedResult).reason as Error).message).toBe(STEER_HITL_BLOCKED_MESSAGE);
      expect(harness.plusMessageHttp).not.toHaveBeenCalled();
      expect(harness.streamRequest).toHaveBeenCalledTimes(1);
      expect(harness.agent.pendingSteers.value).toEqual([]);
      expect(harness.agent.isChatting.value).toBe(false);
    }
  });

  it('R2 P2-2: B 的旧轮 409 在 A 保存完成后、后继 RUN_STARTED 前到达时，C 必须等待 B 归类占座，保持 A, B, B, C 顺序；期间 abort 立即结算 C', async () => {
    const harness = createHarness();
    const oldCallbacks = await startRunningStream(harness);
    const ended = Object.assign(new Error('run ended'), {
      response: { status: 409, data: { message: { code: STEER_RUN_ENDED_CODE } } },
    });

    let rejectA!: (error: Error) => void;
    let rejectB!: (error: Error) => void;
    let resolveSaveA!: (value: unknown) => void;
    const sentInputs: string[] = [];

    harness.steerHttp
      .mockImplementationOnce(data => {
        sentInputs.push(String(data.input));
        return new Promise((_, reject) => {
          rejectA = reject;
        });
      })
      .mockImplementationOnce(data => {
        sentInputs.push(String(data.input));
        return new Promise((_, reject) => {
          rejectB = reject;
        });
      })
      .mockImplementation(data => {
        sentInputs.push(String(data.input));
        return Promise.resolve({ message_id: data.message_id });
      });

    harness.plusMessageHttp.mockImplementationOnce(
      () =>
        new Promise(resolve => {
          resolveSaveA = resolve;
        }),
    );

    // 1. A 与 B 并发发往旧轮
    const steerA = harness.agent.steer({ sessionCode: 's1', content: 'A' });
    const steerB = harness.agent.steer({ sessionCode: 's1', content: 'B' });
    await flush();
    expect(sentInputs).toEqual(['A', 'B']);

    // 2. A 先收到 409 且旧流结束 -> A 开始降级保存（此时 B 的首次 HTTP 仍在途）
    rejectA(ended);
    await flush();
    oldCallbacks.onMessage({ type: EventType.RunFinished, runId: 1, threadId: 's1' });
    oldCallbacks.onDone();
    await flush();
    expect(harness.plusMessageHttp).toHaveBeenCalledTimes(1);

    // 3. A 保存期间用户提交新改道 C
    const steerC = harness.agent.steer({ sessionCode: 's1', content: 'C' });
    await flush();

    // 4. A 保存完成打开后继流（尚未发 RUN_STARTED），此时 B 尚未返回 409
    resolveSaveA({ id: 'saved-A', messageId: 'saved-A', role: MessageRole.User, content: 'A', status: MessageStatus.Complete });
    await flush();
    expect(harness.streamRequest).toHaveBeenCalledTimes(2);
    const nextCallbacks = harness.lastStreamCallbacks();

    // 5. B 在后继流 RUN_STARTED 前返回 409，归类并抢在 C 之前占座
    rejectB(ended);
    await flush();

    // 6. 后继流收到 RUN_STARTED：必须严格按 B 先、C 后发送（总 HTTP 顺序 A, B, B, C）
    nextCallbacks.onMessage({ type: EventType.RunStarted, runId: 2, threadId: 's1' });
    await Promise.all([steerA, steerB, steerC]);
    expect(sentInputs).toEqual(['A', 'B', 'B', 'C']);

    // 子场景：C 在旧轮归类屏障中等待挂起的 B 时，abortChat 必须立即结算 C 而不卡死
    const harness2 = createHarness();
    const oldCallbacks2 = await startRunningStream(harness2);
    let rejectA2!: (error: Error) => void;
    let resolveSaveA2!: (value: unknown) => void;
    harness2.steerHttp
      .mockImplementationOnce(
        () =>
          new Promise((_, reject) => {
            rejectA2 = reject;
          }),
      )
      .mockImplementationOnce(() => new Promise(() => {})); // B 永久挂起
    harness2.plusMessageHttp.mockImplementationOnce(
      () =>
        new Promise(resolve => {
          resolveSaveA2 = resolve;
        }),
    );

    const pA2 = harness2.agent.steer({ sessionCode: 's1', content: 'A2' });
    void harness2.agent.steer({ sessionCode: 's1', content: 'B2' });
    await flush();
    rejectA2(ended);
    await flush();
    oldCallbacks2.onMessage({ type: EventType.RunFinished, runId: 1, threadId: 's1' });
    oldCallbacks2.onDone();
    await flush();

    const pC2 = harness2.agent.steer({ sessionCode: 's1', content: 'C2' });
    resolveSaveA2({ id: 'saved-A2', messageId: 'saved-A2', role: MessageRole.User, content: 'A2', status: MessageStatus.Complete });
    await flush();
    await pA2;

    let c2Settled = false;
    void pC2.then(() => {
      c2Settled = true;
    });
    harness2.agent.abortChat();
    await flush();
    expect(c2Settled).toBe(true);
  });

  it('R2 P2-3: 会话 1 被取消的挂起降级保存不得阻塞会话 2 的后续 409 降级，且旧保存迟到完成/失败不得污染会话 2', async () => {
    const harness = createHarness();
    const s1Callbacks = await startRunningStream(harness, 's1');
    const ended = Object.assign(new Error('run ended'), {
      response: { status: 409, data: { message: { code: STEER_RUN_ENDED_CODE } } },
    });

    let resolveSaveA!: (value: unknown) => void;
    let rejectSaveA!: (error: Error) => void;
    harness.steerHttp.mockRejectedValueOnce(ended).mockRejectedValueOnce(ended);
    harness.plusMessageHttp
      .mockImplementationOnce(
        () =>
          new Promise((resolve, reject) => {
            resolveSaveA = resolve;
            rejectSaveA = reject;
          }),
      )
      .mockResolvedValueOnce({
        id: 'saved-D',
        messageId: 'saved-D',
        role: MessageRole.User,
        content: 'D',
        status: MessageStatus.Complete,
      });

    // 1. 会话 1 触发 409 降级，A 的保存挂起
    const steerA = harness.agent.steer({ sessionCode: 's1', content: 'A' });
    await flush();
    s1Callbacks.onMessage({ type: EventType.RunFinished, runId: 1, threadId: 's1' });
    s1Callbacks.onDone();
    await flush();
    expect(harness.plusMessageHttp).toHaveBeenCalledTimes(1);

    // 2. abortChat 取消会话 1 并切到会话 2（A 的保存仍未返回）
    let aSettled = false;
    void steerA.then(() => {
      aSettled = true;
    });
    harness.agent.abortChat();
    await flush();
    expect(aSettled).toBe(true);

    // 3. 会话 2 正常跑一轮后结束，D 收到 409 -> D 的降级保存必须立即启动，无需等待 A
    harness.mediator.session!.current.value = { sessionCode: 's2', status: SessionStatus.Running } as never;
    const s2Callbacks = await startRunningStream(harness, 's2');
    const steerD = harness.agent.steer({ sessionCode: 's2', content: 'D' });
    await flush();
    s2Callbacks.onMessage({ type: EventType.RunFinished, runId: 2, threadId: 's2' });
    s2Callbacks.onDone();
    await flush();

    await steerD;
    expect(harness.plusMessageHttp).toHaveBeenCalledTimes(2);
    expect(harness.plusMessageHttp.mock.calls[1][0]).toMatchObject({ sessionCode: 's2', content: 'D' });
    expect(harness.streamRequest).toHaveBeenCalledTimes(3);
    expect(harness.agent.isChatting.value).toBe(true);

    // 4. 此时被取消的 A 保存迟到失败，不得污染会话 2 的 isChatting / pendingSteers / 活跃流
    rejectSaveA(new Error('late cancelled save error'));
    void resolveSaveA;
    await flush();
    expect(harness.agent.isChatting.value).toBe(true);
    expect(harness.streamRequest).toHaveBeenCalledTimes(3);
  });
});

describe('useAgent run.initialization with AGUIProtocol', () => {
  it('消费本轮 run.initialization 事件并忽略旧连接与切换会话后的迟到事件', async () => {
    const streamRequest = vi.fn().mockResolvedValue(undefined);
    const protocol = new AGUIProtocol();
    const mediator = {
      agent: null,
      http: {
        fetchClient: { streamRequest },
        message: {
          stopChat: vi.fn().mockResolvedValue(undefined),
          getMessages: vi.fn().mockResolvedValue([]),
          plusMessage: vi.fn().mockImplementation(async (msg: IMessage) => ({ ...msg, id: 'saved-user-id' })),
        },
        session: { isResumeSession: vi.fn().mockResolvedValue(false) },
        agent: { getLlms: vi.fn(), getAgentInfo: vi.fn(), getObservability: vi.fn(), steer: vi.fn() },
      },
      session: {
        current: ref({ sessionCode: 's1', status: SessionStatus.Running }),
        getSession: vi.fn().mockResolvedValue(undefined),
      },
      message: null,
    } as unknown as IMediatorModule;
    (mediator as { message: unknown }).message = useMessage(mediator);
    const agent = useAgent(mediator, protocol);

    await agent.chat('启动测试', 's1');
    const firstStream = streamRequest.mock.calls[0][0];
    firstStream.onStart();
    firstStream.onMessage({ type: EventType.RunStarted, threadId: 's1', runId: 'run-1' });
    firstStream.onMessage({
      type: EventType.Custom,
      name: CustomEventName.RunInitialization,
      value: {
        threadId: 's1',
        runId: 'run-1',
        operation: RunInitializationOperation.ColdStart,
        status: RunInitializationStatus.Started,
        message: '正在启动沙箱…',
      },
    });
    expect(mediator.message!.list.value).toHaveLength(2);
    expect(mediator.message!.list.value[1]).toMatchObject({
      role: MessageRole.Activity,
      activityType: ActivityType.RunInitialization,
      status: MessageStatus.Streaming,
      content: {
        threadId: 's1',
        runId: 'run-1',
        operation: RunInitializationOperation.ColdStart,
        status: RunInitializationStatus.Started,
        message: '正在启动沙箱…',
      },
    });

    // 开启新连接取代旧连接后，旧连接迟到的 run.initialization 应被忽略
    await agent.streamRequest({ sessionCode: 's1' });
    const secondStream = streamRequest.mock.calls[1][0];
    secondStream.onStart();

    firstStream.onMessage({
      type: EventType.Custom,
      name: CustomEventName.RunInitialization,
      value: {
        threadId: 's1',
        runId: 'run-1',
        operation: RunInitializationOperation.ColdStart,
        status: RunInitializationStatus.Failed,
        message: '旧连接失败提示',
      },
    });
    expect(mediator.message!.list.value[1]).toMatchObject({
      status: MessageStatus.Streaming,
      content: { message: '正在启动沙箱…' },
    });

    // 新连接收到 RUN_STARTED + run.initialization 后覆盖更新最新消息
    secondStream.onMessage({ type: EventType.RunStarted, threadId: 's1', runId: 'run-2' });
    secondStream.onMessage({
      type: EventType.Custom,
      name: CustomEventName.RunInitialization,
      value: {
        threadId: 's1',
        runId: 'run-2',
        operation: RunInitializationOperation.ConfigReload,
        status: RunInitializationStatus.Succeeded,
        message: '智能体配置已更新',
      },
    });
    expect(mediator.message!.list.value).toHaveLength(2);
    expect(mediator.message!.list.value[1]).toMatchObject({
      role: MessageRole.Activity,
      activityType: ActivityType.RunInitialization,
      status: MessageStatus.Complete,
      content: {
        threadId: 's1',
        runId: 'run-2',
        operation: RunInitializationOperation.ConfigReload,
        status: RunInitializationStatus.Succeeded,
        message: '智能体配置已更新',
      },
    });
  });
});

describe('useAgent goal mode with AGUIProtocol', () => {
  it('消费本轮 CUSTOM(goal) 与 ACTIVITY_SNAPSHOT(goal) 并忽略旧连接迟到的目标快照', async () => {
    const streamRequest = vi.fn().mockResolvedValue(undefined);
    const protocol = new AGUIProtocol();
    const mediator = {
      agent: null,
      http: {
        fetchClient: { streamRequest },
        message: {
          stopChat: vi.fn().mockResolvedValue(undefined),
          getMessages: vi.fn().mockResolvedValue([]),
          plusMessage: vi.fn().mockImplementation(async (msg: IMessage) => ({ ...msg, id: 'saved-user-id' })),
        },
        session: { isResumeSession: vi.fn().mockResolvedValue(false) },
        agent: { getLlms: vi.fn(), getAgentInfo: vi.fn(), getObservability: vi.fn(), steer: vi.fn() },
      },
      session: {
        current: ref({ sessionCode: 's1', status: SessionStatus.Running }),
        getSession: vi.fn().mockResolvedValue(undefined),
      },
      message: null,
    } as unknown as IMediatorModule;
    (mediator as { message: unknown }).message = useMessage(mediator);
    const agent = useAgent(mediator, protocol);

    await agent.chat('帮我拆分并执行目标', 's1');
    const firstStream = streamRequest.mock.calls[0][0];
    firstStream.onStart();
    firstStream.onMessage({ type: EventType.RunStarted, threadId: 's1', runId: 'run-1' });
    firstStream.onMessage({
      type: EventType.Custom,
      name: CustomEventName.Goal,
      value: {
        messageId: 'goal-msg-1',
        content: {
          goal_content: '完成部署巡检',
          goal_id: 'g1',
          goal_status: GoalStatus.Running,
          goal_version: 1,
          revision: 1,
          source_message_id: 'saved-user-id',
          tasks: [
            {
              task_id: 't1',
              subject: '检查 Pod 状态',
              description: '确认所有副本已就绪',
              status: GoalStepStatus.Running,
            },
          ],
        },
      },
    });
    expect(mediator.message!.list.value).toHaveLength(2);
    expect(mediator.message!.list.value[1]).toMatchObject({
      role: MessageRole.Activity,
      activityType: ActivityType.Goal,
      messageId: 'goal-msg-1',
      status: MessageStatus.Complete,
      content: {
        goal_id: 'g1',
        goal_status: GoalStatus.Running,
        revision: 1,
      },
    });

    // 开启新连接取代旧连接后，旧连接迟到的 ACTIVITY_SNAPSHOT(goal) 应被忽略
    await agent.streamRequest({ sessionCode: 's1' });
    const secondStream = streamRequest.mock.calls[1][0];
    secondStream.onStart();

    firstStream.onMessage({
      type: EventType.ActivitySnapshot,
      activityType: ActivityType.Goal,
      messageId: 'goal-msg-1',
      content: {
        goal_content: '完成部署巡检',
        goal_id: 'g1',
        goal_status: GoalStatus.Failed,
        goal_version: 1,
        revision: 2,
        source_message_id: 'saved-user-id',
        tasks: [],
      },
    });
    expect(mediator.message!.list.value[1]).toMatchObject({
      content: { goal_status: GoalStatus.Running, revision: 1 },
    });

    // 新连接推送最新 ACTIVITY_SNAPSHOT(goal) 原地更新
    secondStream.onMessage({ type: EventType.RunStarted, threadId: 's1', runId: 'run-2' });
    secondStream.onMessage({
      type: EventType.ActivitySnapshot,
      activityType: ActivityType.Goal,
      messageId: 'goal-msg-1',
      content: {
        goal_content: '完成部署巡检',
        goal_id: 'g1',
        goal_status: GoalStatus.Completed,
        goal_version: 1,
        revision: 2,
        source_message_id: 'saved-user-id',
        tasks: [
          {
            task_id: 't1',
            subject: '检查 Pod 状态',
            description: '确认所有副本已就绪',
            status: GoalStepStatus.Completed,
          },
        ],
      },
    });
    expect(mediator.message!.list.value).toHaveLength(2);
    expect(mediator.message!.list.value[1]).toMatchObject({
      role: MessageRole.Activity,
      activityType: ActivityType.Goal,
      messageId: 'goal-msg-1',
      status: MessageStatus.Complete,
      content: {
        goal_id: 'g1',
        goal_status: GoalStatus.Completed,
        revision: 2,
      },
    });
  });
});

describe('useAgent getObservability', () => {
  it('stores the payload and fails closed when the request rejects', async () => {
    const { agent, mediator } = createHarness();
    const getObservabilityHttp = (
      mediator.http as { agent: { getObservability: ReturnType<typeof vi.fn> } }
    ).agent.getObservability;
    const payload = {
      enabled: true,
      bkmonitorUrl: 'https://bkmonitor.example.com',
      spaceUid: 'bksaas__demo',
      appName: 'bkapp_demo_prod',
      traceUrlTemplate: 'https://bkmonitor.example.com/?trace_id={trace_id}',
    };
    getObservabilityHttp.mockResolvedValueOnce(payload);

    await expect(agent.getObservability()).resolves.toEqual(payload);
    expect(agent.observability.value).toEqual(payload);

    getObservabilityHttp.mockRejectedValueOnce(new Error('404'));
    await expect(agent.getObservability()).resolves.toEqual({
      enabled: false,
      bkmonitorUrl: '',
      spaceUid: '',
      appName: '',
      traceUrlTemplate: '',
    });
    expect(agent.observability.value.enabled).toBe(false);
  });
});
