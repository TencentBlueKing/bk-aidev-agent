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

import { EventType } from '../event';
import { useMessage } from '../message';
import { MessageRole, MessageStatus, UserOperation } from '../message/type';
import { SessionStatus } from '../session/type';
import { useAgent } from './use-agent';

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
  const getMessages = vi.fn().mockResolvedValue([]);
  const getSession = vi.fn().mockResolvedValue(undefined);
  const getLlmsHttp = vi.fn();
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
      message: { stopChat: stopChatHttp, getMessages },
      session: { isResumeSession: vi.fn().mockResolvedValue(false) },
      agent: { getLlms: getLlmsHttp, getAgentInfo: vi.fn() },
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
    getMessages,
    getSession,
    getLlmsHttp,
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

describe('useAgent page tools transport', () => {
  const readTool = {
    name: 'page_read_form',
    description: 'read',
    parameters: { type: 'object', properties: {} },
    effect: 'read' as const,
    canRun: () => true,
    execute: async () => ({ ok: true, data: { name: '值班助手' } }),
  };

  it('omits tools from the body when none are registered', async () => {
    const harness = createHarness();
    await harness.agent.streamRequest({ sessionCode: 's1', input: 'hi' });
    const body = harness.lastStreamCallbacks()?.data as Record<string, unknown>;
    expect(body).not.toHaveProperty('tools');
    expect(body.execute_kwargs).toMatchObject({ persist_input: true });
    expect(body.input).toBe('hi');
  });

  it('sends stripped declarations and continues without an extra user message', async () => {
    const harness = createHarness();
    harness.agent.pageTools.register([readTool]);
    await harness.agent.streamRequest({ sessionCode: 's1', input: '核对表单' });
    const first = harness.lastStreamCallbacks();
    expect(first?.data.tools).toEqual([
      { name: 'page_read_form', description: 'read', parameters: { type: 'object', properties: {} } },
    ]);
    expect(JSON.stringify(first?.data.tools).includes('execute')).toBe(false);

    first?.onMessage?.({ type: EventType.RunStarted, threadId: 's1', runId: 'run-1' });
    first?.onMessage?.({
      type: EventType.ToolCallStart,
      toolCallId: 'c1',
      toolCallName: 'page_read_form',
    });
    first?.onMessage?.({ type: EventType.ToolCallArgs, toolCallId: 'c1', delta: '{"fields":["name"]}' });
    first?.onMessage?.({ type: EventType.ToolCallEnd, toolCallId: 'c1' });
    first?.onMessage?.({
      type: EventType.RunFinished,
      runId: 'run-1',
      threadId: 's1',
      result: { kind: 'page_tools', pendingCallIds: ['c1'] },
    });
    first?.onDone?.();
    await flush();
    await flush();

    expect(harness.streamRequest).toHaveBeenCalledTimes(2);
    const cont = harness.lastStreamCallbacks()?.data as Record<string, unknown>;
    expect(cont).not.toHaveProperty('input');
    expect(cont.execute_kwargs).toMatchObject({ persist_input: false });
    expect(cont.run_id).toBe('run-1');
    expect(cont.messages).toEqual([
      expect.objectContaining({ role: 'tool', toolCallId: 'c1' }),
    ]);
    const users = harness.mediator.message!.list.value.filter(item => item.role === MessageRole.User);
    expect(users).toHaveLength(1);
  });

  it('does not execute on attach replay', async () => {
    const execute = vi.fn(async () => ({ ok: true }));
    const harness = createHarness();
    harness.agent.pageTools.register([{ ...readTool, execute }]);
    await harness.agent.streamRequest({ sessionCode: 's1', streamMode: 'attach' });
    const cb = harness.lastStreamCallbacks();
    cb?.onMessage?.({ type: EventType.RunStarted, threadId: 's1', runId: 'run-1' });
    cb?.onMessage?.({ type: EventType.ToolCallStart, toolCallId: 'c1', toolCallName: 'page_read_form' });
    cb?.onMessage?.({ type: EventType.ToolCallEnd, toolCallId: 'c1' });
    cb?.onMessage?.({
      type: EventType.RunFinished,
      runId: 'run-1',
      threadId: 's1',
      result: { kind: 'page_tools', pendingCallIds: ['c1'] },
    });
    cb?.onDone?.();
    await flush();
    expect(execute).not.toHaveBeenCalled();
    expect(harness.streamRequest).toHaveBeenCalledTimes(1);
  });
});
