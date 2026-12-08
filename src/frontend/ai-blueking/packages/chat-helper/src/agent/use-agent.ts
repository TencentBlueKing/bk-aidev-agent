/*
 * Tencent is pleased to support the open source community by making
 * 蓝鲸智云PaaS平台 (BlueKing PaaS) available.
 *
 * Copyright (C) 2021 THL A29 Limited, a Tencent company.  All rights reserved.
 *
 * 蓝鲸智云PaaS平台 (BlueKing PaaS) is licensed under the MIT License.
 *
 * License for 蓝鲸智云PaaS平台 (BlueKing PaaS):
 *
 * ---------------------------------------------------
 * Permission is hereby granted, free of charge, to any person obtaining a copy of this software and associated
 * documentation files (the "Software"), to deal in the Software without restriction, including without limitation
 * the rights to use, copy, modify, merge, publish, distribute, sublicense, and/or sell copies of the Software, and
 * to permit persons to whom the Software is furnished to do so, subject to the following conditions:
 *
 * The above copyright notice and this permission notice shall be included in all copies or substantial portions of
 * the Software.
 *
 * THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR IMPLIED, INCLUDING BUT NOT LIMITED TO
 * THE WARRANTIES OF MERCHANTABILITY, FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
 * AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER LIABILITY, WHETHER IN AN ACTION OF
 * CONTRACT, TORT OR OTHERWISE, ARISING FROM, OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS
 * IN THE SOFTWARE.
 */

import { ref } from 'vue';

import {
  AGUIProtocol,
  ApprovalInterruptTicketStatus,
  CustomEventName,
  EventType,
  IApprovalInterrupt,
  ResumeStatus,
  RunFinishedOutcomeType,
  type IEvent,
  type IResume,
  type IRunInputStatusCustomValue,
  type ISteerAcceptedCustomValue,
  type ISteerItem,
  type ITextMessageChunkEvent,
  type ITextMessageStartEvent,
} from '../event';
import { MessageRole, MessageStatus, UserOperation } from '../message';

import type { IRequestConfig, IRequestError, ISSEProtocol } from '../http';
import type { IMediatorModule } from '../mediator';
import type { IInterruptMessage, IMessageProperty, IUserMessage, IUserOperationPayload } from '../message/type';
import type { IAgentInfo, ILlmItem, ILlmListQuery, ISteerParams, ReasoningEffort, StreamMode } from './type';
import { SessionStatus } from '../session/type';

/** SSE 静默重连最大次数（退避总时长约 23s，落在后端 orphan grace ~30s 内） */
const MAX_RECONNECT_ATTEMPTS = 5;
const RECONNECT_BASE_DELAY_MS = 1000;
const RECONNECT_MAX_DELAY_MS = 8000;

const getReconnectDelayMs = (attempt: number): number =>
  Math.min(RECONNECT_BASE_DELAY_MS * 2 ** (attempt - 1), RECONNECT_MAX_DELAY_MS);

/** 相同查询参数的 getLlms 视为同一次请求 */
const buildLlmQueryKey = (params?: ILlmListQuery): string =>
  JSON.stringify({
    fuzzy: params?.fuzzy ?? '',
    llm_type: params?.llm_type ?? '',
    supports: params?.supports ?? '',
  });

/** 后端 attach_only 且无可接管流时抛出（见 StreamAttachUnavailableError） */
const isStreamAttachUnavailableError = (error: Error): boolean => /No active or replayable stream/i.test(error.message);

/**
 * 判断流式错误是否可静默重连。
 * 不重试：Abort、attach 无流、401/403 等业务 4xx（408/429 除外）；可重试：网络错误、5xx、无状态码的中断。
 */
const isRecoverableStreamError = (error: Error): boolean => {
  if (error.name === 'AbortError') {
    return false;
  }

  if (isStreamAttachUnavailableError(error)) {
    return false;
  }

  const requestError = error as IRequestError;
  const statusFromResponse = requestError.response?.status;
  const statusFromMessage = error.message.match(/status code (\d+)/i);
  const status = statusFromResponse ?? (statusFromMessage ? Number(statusFromMessage[1]) : undefined);

  if (status !== undefined) {
    if (status === 408 || status === 429) {
      return true;
    }
    if (status >= 400 && status < 500) {
      return false;
    }
    if (status >= 500) {
      return true;
    }
  }

  return true;
};

const generateMessageId = (): string => {
  if (typeof globalThis.crypto?.randomUUID === 'function') {
    return globalThis.crypto.randomUUID();
  }
  return `${Date.now().toString(36)}-${Math.random().toString(36).slice(2, 10)}-${Math.random().toString(36).slice(2, 10)}`;
};

export const STEER_RUN_ENDED_CODE = 'STEER_RUN_ENDED';

const isPlainRecord = (value: unknown): value is Record<string, unknown> =>
  typeof value === 'object' && value !== null && !Array.isArray(value);

/**
 * 判断 chat_steer/ 错误是否为 HTTP 409 + STEER_RUN_ENDED（后端旧 run 已结束，可静默降级为新一轮 chat_completion）
 */
export const isSteerRunEndedError = (error: unknown): boolean => {
  if (!isPlainRecord(error) && !(error instanceof Error)) {
    return false;
  }
  const requestError = error as IRequestError;
  if (requestError.response?.status !== 409) {
    return false;
  }
  const data = requestError.response.data as unknown;
  if (isPlainRecord(data)) {
    if (data.code === STEER_RUN_ENDED_CODE) {
      return true;
    }
    if (isPlainRecord(data.message) && data.message.code === STEER_RUN_ENDED_CODE) {
      return true;
    }
    if (isPlainRecord(data.error) && data.error.code === STEER_RUN_ENDED_CODE) {
      return true;
    }
  }
  return false;
};

const toNonEmptyString = (value: unknown): string | undefined => {
  if (typeof value === 'string' && value.length > 0) {
    return value;
  }
  if (typeof value === 'number') {
    return String(value);
  }
  return undefined;
};

/**
 * 从 userMessage 流式事件（TEXT_MESSAGE_START / TEXT_MESSAGE_CHUNK，role=user）提取可用于消重 pendingSteers 的标识：
 * - 事件顶层 messageId
 * - rawEvent.data.input_id（后端将前端 message_id 作为 input_id 并另行生成 message_id 时透出）
 * - rawEvent.data.message.id / message_id
 */
const extractUserMessageEventIds = (event: ITextMessageStartEvent | ITextMessageChunkEvent): string[] => {
  const ids: string[] = [];
  const pushId = (value: unknown) => {
    const normalized = toNonEmptyString(value);
    if (normalized) {
      ids.push(normalized);
    }
  };

  pushId(event.messageId);

  if (isPlainRecord(event.rawEvent) && isPlainRecord(event.rawEvent.data)) {
    const rawData = event.rawEvent.data;
    pushId(rawData.input_id);
    pushId(rawData.message_id);
    if (isPlainRecord(rawData.message)) {
      pushId(rawData.message.id);
      pushId(rawData.message.message_id);
    }
  }

  return ids;
};

interface IBuildChatCompletionDataParams {
  input?: IUserMessage['content'];
  lastMessageId?: string;
  messageId?: string;
  model?: string;
  property?: IMessageProperty;
  reasoningEffort?: ReasoningEffort | null;
  resume?: IResume;
  sessionCode: string;
  streamMode?: StreamMode;
}

const buildChatCompletionData = ({
  sessionCode,
  model,
  input,
  messageId,
  property,
  streamMode = 'start',
  reasoningEffort,
  lastMessageId,
  resume,
}: IBuildChatCompletionDataParams): Record<string, unknown> => ({
  session_code: sessionCode,
  model,
  input,
  ...(messageId ? { message_id: messageId } : {}),
  ...(property ? { property } : {}),
  // 只在新开一轮时带上。attach 是接管已有流，不能改写这一轮的档位。
  // 小鲸不传则后端不读会话档位和偏好，所以 null 也要显式带上。
  ...(streamMode === 'start' && reasoningEffort !== undefined ? { reasoning_effort: reasoningEffort } : {}),
  execute_kwargs: {
    stream: true,
    stream_mode: streamMode,
    persist_input: !!input,
    last_message_id: lastMessageId,
    resume,
  },
});

/**
 * Agent 模块
 * @param options - 配置选项
 * @param mediator - 中介者模块，用于获取其他模块的引用
 */
export const useAgent = (mediator: IMediatorModule, protocol: ISSEProtocol) => {
  const info = ref<IAgentInfo | null>(null);
  const isInfoLoading = ref(false);
  const isChatting = ref(false);
  const models = ref<ILlmItem[]>([]);
  const isModelsLoading = ref(false);
  const pendingSteers = ref<ISteerItem[]>([]);
  /** 后端分配的 message_id → 前端 pendingSteer.messageId（input_id）映射 */
  const steerMessageIdAliases = new Map<string, string>();
  let usedProtocol: ISSEProtocol = protocol || new AGUIProtocol();
  let chatAbortController: AbortController | null = null;
  let resumeAbortController: AbortController | null = null;
  let longPollTimer: ReturnType<typeof setTimeout> | null = null;

  /** 用户主动中止（abortChat），禁止自动重连 */
  let manualAbort = false;
  /** 当前轮次已静默重连次数 */
  let reconnectAttempt = 0;
  /** 本轮流是否已收到 RUN_STARTED */
  let runStarted = false;
  /** 本轮流是否已收到 RUN_FINISHED */
  let runFinished = false;
  /** 逻辑轮次号：每次开新轮或停止/中止/替换时递增；静默重连（isReconnect）不递增 */
  let activeTurnId = 0;
  /** 正在执行 createAndPlusMessage、即将发起 streamRequest 的可取消启动凭证 */
  let pendingChatStart: { sessionCode: string; turnId: number } | null = null;
  /** 流世代号：新开流时递增，用于忽略已被替换的旧 SSE 回调 */
  let activeStreamId = 0;
  /** 尚未结束的那条流的世代号；仅当它仍等于 activeStreamId 时才可被 stopChat 封口 */
  let openStreamId: number | null = null;
  type StreamSettleReason = 'finished' | 'aborted' | 'replaced';
  type RunStartWaitResult = 'started' | 'ended' | 'aborted';
  /** 等待当前 chat_completion 流结束的回调列表（如 409 STEER_RUN_ENDED 延迟降级） */
  let openStreamWaiters: Array<(reason: StreamSettleReason) => void> = [];
  /** 等待当前 chat_completion 收到 RUN_STARTED 的回调列表（请求中阶段的 steer 排队） */
  let runStartWaiters: Array<(result: RunStartWaitResult) => void> = [];
  const notifyOpenStreamSettled = (reason: StreamSettleReason) => {
    if (openStreamWaiters.length === 0) {
      return;
    }
    const waiters = openStreamWaiters;
    openStreamWaiters = [];
    waiters.forEach(resolve => resolve(reason));
  };
  const notifyRunStartWaiters = (result: RunStartWaitResult) => {
    if (runStartWaiters.length === 0) {
      return;
    }
    const waiters = runStartWaiters;
    runStartWaiters = [];
    waiters.forEach(resolve => resolve(result));
  };
  const hasOpenStreamForSession = (sessionCode: string): boolean =>
    openStreamId !== null && openStreamId === activeStreamId && activeStreamContext?.sessionCode === sessionCode;
  const isWaitingForRunStart = (sessionCode: string): boolean =>
    pendingChatStart?.sessionCode === sessionCode ||
    queuedStart?.sessionCode === sessionCode ||
    (hasOpenStreamForSession(sessionCode) && !runStarted);
  const waitForOpenStreamToEnd = (): Promise<StreamSettleReason> =>
    new Promise(resolve => {
      openStreamWaiters.push(resolve);
    });
  const waitForRunStarted = (): Promise<RunStartWaitResult> =>
    new Promise(resolve => {
      runStartWaiters.push(resolve);
    });
  /** 正在进行中的停止请求；同会话下一轮 start 需等它落定后再开新 producer */
  let pendingStop: { promise: Promise<unknown>; sessionCode: string } | null = null;
  /** 正在排队等 pendingStop 的 start（尚未发出请求）；被 stopChat / abortChat / 新的排队 start 替换即作废 */
  let queuedStart: { sessionCode: string; turnId: number } | null = null;
  let reconnectTimer: ReturnType<typeof setTimeout> | null = null;
  let reconnectWaitResolve: ((continued: boolean) => void) | null = null;
  /** 进行中的模型列表请求；相同查询且未传 config 时复用，避免初始化并发打两次 llms/ */
  let pendingLlms: { key: string; promise: Promise<ILlmItem[]> } | null = null;
  let activeStreamContext: {
    sessionCode: string;
    model?: string;
    url?: string;
    config?: IRequestConfig;
    streamMode: StreamMode;
    input?: string;
    reasoningEffort?: ReasoningEffort | null;
  } | null = null;

  /**
   * 获取可用模型列表，写入 models；失败时清空列表并抛出
   *
   * 未传 config 时，相同查询的并发调用复用同一次 HTTP。
   * 外壳 bootstrap 与内嵌 ChatBot 会在初始化时各调一次，这里合并成一次请求。
   * 带 config（例如 AbortSignal）的调用不参与合并，避免互相取消。
   */
  const getLlms = (params?: ILlmListQuery, config?: IRequestConfig): Promise<ILlmItem[]> => {
    const key = buildLlmQueryKey(params);
    if (!config && pendingLlms?.key === key) {
      return pendingLlms.promise;
    }

    isModelsLoading.value = true;
    const request = mediator.http?.agent.getLlms(params, config);
    if (!request) {
      isModelsLoading.value = false;
      models.value = [];
      return Promise.resolve([] as ILlmItem[]);
    }

    let promise!: Promise<ILlmItem[]>;
    promise = request
      .then((res: ILlmItem[]) => {
        models.value = res;
        return res;
      })
      ['catch']((error: unknown) => {
        models.value = [];
        throw error;
      })
      ['finally'](() => {
        if (pendingLlms?.promise === promise) {
          pendingLlms = null;
        }
        isModelsLoading.value = false;
      });

    if (!config) {
      pendingLlms = { key, promise };
    }
    return promise;
  };

  const getAgentInfo = () => {
    isInfoLoading.value = true;
    return mediator.http?.agent
      .getAgentInfo()
      .then((res: IAgentInfo) => {
        info.value = res;
      })
      ['finally'](() => {
        isInfoLoading.value = false;
      });
  };

  // 处理角色消息
  const handleRole = (data: IAgentInfo, sessionCode: string) => {
    const lastRoleMessage = data.promptSetting?.content?.at(-1);
    if (lastRoleMessage?.role === MessageRole.Pause) {
      mediator.message?.createAndPlusMessage({
        role: MessageRole.Assistant,
        content: lastRoleMessage.content,
        status: MessageStatus.Complete,
        sessionCode,
        property: {
          extra: {
            pause: true,
          },
        },
      });
    }
  };

  const userOperationStreamRequest = (
    sessionCode: string,
    operation: UserOperation,
    payload: IUserOperationPayload,
    config?: IRequestConfig,
    model?: string,
    reasoningEffort?: ReasoningEffort | null,
  ) => {
    return mediator.http?.message.userOperation(sessionCode, operation, payload, config).then(() => {
      if (operation !== UserOperation.ApprovalCancel) {
        streamRequest({ sessionCode, config, model, reasoningEffort });
      } else {
        clearLongPollTimer();
        pollResumeSession(sessionCode, model, reasoningEffort);
      }
    });
  };

  const clearReconnectTimer = (continued = false) => {
    if (reconnectTimer) {
      clearTimeout(reconnectTimer);
      reconnectTimer = null;
    }
    if (reconnectWaitResolve) {
      const resolve = reconnectWaitResolve;
      reconnectWaitResolve = null;
      resolve(continued);
    }
  };

  const waitForReconnectDelay = (ms: number): Promise<boolean> =>
    new Promise(resolve => {
      reconnectWaitResolve = resolve;
      reconnectTimer = setTimeout(() => {
        reconnectTimer = null;
        reconnectWaitResolve = null;
        resolve(true);
      }, ms);
    });

  const resetStreamReconnectState = () => {
    manualAbort = false;
    reconnectAttempt = 0;
    runFinished = false;
    clearReconnectTimer(false);
  };

  /** 裁掉尾部尚未完成的非用户消息，避免断线重放时重复气泡 */
  const pruneTrailingIncompleteMessages = () => {
    const list = mediator.message?.list.value;
    if (!list?.length) {
      return;
    }
    while (list.length > 0) {
      const last = list[list.length - 1];
      if (last.role === MessageRole.User) {
        break;
      }
      if (last.status === MessageStatus.Streaming || last.status === MessageStatus.Pending) {
        list.pop();
        continue;
      }
      break;
    }
  };

  const isSameActiveSession = (sessionCode: string): boolean =>
    sessionCode === mediator.session?.current?.value?.sessionCode;

  /** 仅为最后一条用户消息回填后端 id（input 型流的乐观消息用），不整表替换列表 */
  const backfillLastUserMessageId = (sessionCode: string) => {
    const request = mediator.http?.message?.getMessages(sessionCode);
    if (!request) {
      return;
    }
    void request
      .then(res => {
        const lastUserMessage = mediator.message?.list.value.findLast(item => item.role === MessageRole.User);
        const lastApiUserMessage = res.findLast(item => item.role === MessageRole.User);
        if (lastUserMessage && lastApiUserMessage) {
          lastUserMessage.id = lastApiUserMessage.id;
        }
      })
      .catch((): undefined => undefined);
  };

  /**
   * 尝试静默重连。
   * @param streamId - 发起重连的流世代；任一 await 后若已被新流/abort 取代则立即退出，避免 abort 掉更新流
   * @returns reconnected | finished（服务端已结束）| failed（需对外报错或中止）
   */
  const attemptSilentReconnect = async (
    sessionCode: string,
    streamId: number,
  ): Promise<'reconnected' | 'finished' | 'failed'> => {
    const isOwnerStream = () => streamId === activeStreamId && !manualAbort;

    if (!isOwnerStream() || !isSameActiveSession(sessionCode)) {
      return 'failed';
    }

    try {
      await mediator.session?.getSession(sessionCode);
    } catch {
      // 状态刷新失败时沿用本地 session.status
    }

    if (!isOwnerStream() || !isSameActiveSession(sessionCode)) {
      return 'failed';
    }

    if (mediator.session?.current.value?.status !== SessionStatus.Running) {
      return 'finished';
    }

    if (reconnectAttempt >= MAX_RECONNECT_ATTEMPTS) {
      return 'failed';
    }

    reconnectAttempt += 1;
    // 静默重连期间保持「生成中」态
    isChatting.value = true;
    const delayMs = getReconnectDelayMs(reconnectAttempt);
    const waited = await waitForReconnectDelay(delayMs);
    if (!waited || !isOwnerStream() || !isSameActiveSession(sessionCode)) {
      return 'failed';
    }

    if (mediator.session?.current.value?.status !== SessionStatus.Running) {
      return 'finished';
    }

    // 发起新流前再校验一次：防止 await 后窗口期被新用户请求抢走 activeStreamId
    if (!isOwnerStream()) {
      return 'failed';
    }

    pruneTrailingIncompleteMessages();
    const lastMessageId = mediator.message?.list.value.at(-1)?.id;
    const ctx = activeStreamContext;
    streamRequest({
      sessionCode,
      model: ctx?.model,
      url: ctx?.url,
      config: ctx?.config,
      reasoningEffort: ctx?.reasoningEffort,
      lastMessageId: lastMessageId !== undefined ? String(lastMessageId) : undefined,
      isReconnect: true,
      /** 静默重连：仅接管已有流，禁止后端新建 producer */
      streamMode: 'attach',
    });
    return 'reconnected';
  };

  const streamRequest = async ({
    sessionCode,
    model,
    url,
    config,
    resume,
    input,
    lastMessageId,
    reasoningEffort,
    isReconnect = false,
    /** start 可启动新一轮执行；attach 仅接管/回放已有流 */
    streamMode = 'start',
    turnId: inheritedTurnId,
  }: {
    sessionCode: string;
    model?: string;
    url?: string;
    config?: IRequestConfig;
    resume?: IResume;
    input?: string;
    lastMessageId?: string;
    /**
     * 本轮思考深度。小鲸不读会话档位，start 时必须显式传入。
     * 未传时回落到当前会话的 effectiveReasoningEffort；null 表示模型不支持。
     */
    reasoningEffort?: ReasoningEffort | null;
    /** 内部静默重连，不重置重连计数 */
    isReconnect?: boolean;
    streamMode?: StreamMode;
    /** 内部延续 chat() 创建的逻辑轮次号 */
    turnId?: number;
  }): Promise<void> => {
    let resolvedTurnId = activeTurnId;
    if (!isReconnect) {
      if (inheritedTurnId !== undefined) {
        if (inheritedTurnId !== activeTurnId) {
          return;
        }
        resolvedTurnId = inheritedTurnId;
      } else {
        resolvedTurnId = ++activeTurnId;
        pendingChatStart = null;
        notifyOpenStreamSettled('replaced');
        notifyRunStartWaiters('aborted');
      }
      runStarted = false;
    }

    // 同会话新一轮 start 必须等在途 stop 落定，避免新 producer 在取消标记生效前启动。
    // attach（切会话/静默重连）不等待。
    if (streamMode === 'start' && pendingStop?.sessionCode === sessionCode) {
      const ticket = { sessionCode, turnId: resolvedTurnId };
      queuedStart = ticket;
      // 等待期间保持生成态，界面仍展示停止按钮、禁止再次发送
      isChatting.value = true;
      await pendingStop.promise.catch((): undefined => undefined);
      const stillQueued = queuedStart === ticket && activeTurnId === resolvedTurnId;
      if (queuedStart === ticket) {
        queuedStart = null;
      }
      if (!stillQueued || !isSameActiveSession(sessionCode)) {
        if (stillQueued) {
          isChatting.value = false;
          notifyRunStartWaiters('aborted');
        }
        return;
      }
    }

    if (!isReconnect) {
      resetStreamReconnectState();
    }
    isChatting.value = true;

    const resolvedReasoningEffort =
      reasoningEffort !== undefined ? reasoningEffort : mediator.session?.current?.value?.effectiveReasoningEffort;

    activeStreamContext = {
      sessionCode,
      model,
      url,
      config,
      streamMode,
      input,
      reasoningEffort: resolvedReasoningEffort,
    };

    // 先递增世代再 abort 旧连接，避免旧流 onDone 误触发二次重连
    const streamId = ++activeStreamId;
    openStreamId = streamId;
    const previousController = chatAbortController;
    chatAbortController = new AbortController();
    previousController?.abort?.();

    const isActiveStream = () => streamId === activeStreamId;
    const closeOpenStream = (reason: StreamSettleReason = 'finished') => {
      if (openStreamId === streamId) {
        openStreamId = null;
        runStarted = false;
        notifyRunStartWaiters(reason === 'finished' ? 'ended' : 'aborted');
        notifyOpenStreamSettled(reason);
      }
    };

    // ag-ui 协议需要注入消息模块
    if (usedProtocol instanceof AGUIProtocol) {
      usedProtocol.injectMessageModule(mediator.message);
    }
    if (input) {
      // 列表新增一个用户消息
      mediator.message?.list.value.push({
        role: MessageRole.User,
        content: input,
        status: MessageStatus.Complete,
        sessionCode,
      });
    }

    const finishSuccessfully = () => {
      if (!isActiveStream()) {
        return;
      }
      closeOpenStream('finished');
      clearPendingSteers();
      isChatting.value = false;
      usedProtocol.onDone?.call(usedProtocol);
      if (input) {
        backfillLastUserMessageId(sessionCode);
      }
      // 轮询接口，判断是否可以继续聊天；审批通过后的续跑沿用本轮档位
      pollResumeSession(sessionCode, undefined, resolvedReasoningEffort);
    };

    const failWithError = (error: Error) => {
      if (!isActiveStream()) {
        return;
      }
      closeOpenStream('aborted');
      clearPendingSteers();
      isChatting.value = false;
      usedProtocol.onError?.call(usedProtocol, error);
    };

    // 事件代理
    const onDone = () => {
      if (!isActiveStream()) {
        return;
      }
      // 用户 abort：本地状态已在 abortChat 结算，勿走 completion/poll
      if (manualAbort) {
        return;
      }
      if (runFinished) {
        finishSuccessfully();
        return;
      }

      // 连接被干净掐断且未收到终端事件（RUN_FINISHED / RUN_ERROR）：尝试静默重连
      void attemptSilentReconnect(sessionCode, streamId).then(result => {
        if (!isActiveStream()) {
          return;
        }
        if (result === 'reconnected') {
          // 保持 isChatting=true，不展示错误
          return;
        }
        if (result === 'finished') {
          finishSuccessfully();
          return;
        }
        // abort / 切会话导致的失败：静默结束，不展示错误气泡
        if (manualAbort || !isSameActiveSession(sessionCode)) {
          closeOpenStream('aborted');
          clearPendingSteers();
          isChatting.value = false;
          return;
        }
        failWithError(new Error('Connection lost, please try again'));
      });
    };

    const onError = (error: Error) => {
      if (!isActiveStream() || manualAbort) {
        return;
      }

      // attach 时后端无可接管流：视为本轮已结束，勿静默重连空转
      if (streamMode === 'attach' && isStreamAttachUnavailableError(error)) {
        const settleAttachUnavailable = (): void => {
          if (!isActiveStream() || manualAbort || !isSameActiveSession(sessionCode)) {
            if (isActiveStream()) {
              closeOpenStream('aborted');
              clearPendingSteers();
              isChatting.value = false;
            }
            return;
          }
          if (mediator.session?.current.value?.status !== SessionStatus.Running) {
            finishSuccessfully();
            return;
          }
          closeOpenStream('finished');
          clearPendingSteers();
          isChatting.value = false;
        };
        const refresh = mediator.session?.getSession(sessionCode);
        if (refresh) {
          void refresh.catch((): undefined => undefined).then(settleAttachUnavailable);
        } else {
          settleAttachUnavailable();
        }
        return;
      }

      if (!isRecoverableStreamError(error)) {
        failWithError(error);
        return;
      }

      void attemptSilentReconnect(sessionCode, streamId).then(result => {
        if (!isActiveStream()) {
          return;
        }
        if (result === 'reconnected') {
          return;
        }
        if (result === 'finished') {
          finishSuccessfully();
          return;
        }
        if (manualAbort || !isSameActiveSession(sessionCode)) {
          closeOpenStream('aborted');
          clearPendingSteers();
          isChatting.value = false;
          return;
        }
        failWithError(error);
      });
    };

    const onMessage = (event: unknown) => {
      if (!isActiveStream()) {
        return;
      }
      const typedEvent = event as IEvent;
      if (
        !runStarted &&
        (typedEvent?.type === EventType.RunStarted ||
          (streamMode === 'attach' &&
            (typedEvent?.type === EventType.StepStarted ||
              typedEvent?.type === EventType.ThinkingStart ||
              typedEvent?.type === EventType.TextMessageStart ||
              typedEvent?.type === EventType.ToolCallStart)))
      ) {
        runStarted = true;
        notifyRunStartWaiters('started');
      }
      // RUN_FINISHED / RUN_ERROR 均为终端事件：关流后走正常收尾，勿静默重连
      // （用户 stop 后后端推 RUN_ERROR「用户已取消」，而非 RUN_FINISHED）
      if (typedEvent?.type === EventType.RunFinished || typedEvent?.type === EventType.RunError) {
        runFinished = true;
        clearPendingSteers();
      } else if (typedEvent) {
        reconcilePendingSteersOnEvent(typedEvent);
      }
      usedProtocol.onMessage?.call(usedProtocol, event);
    };

    const onStart = () => {
      if (!isActiveStream()) {
        return;
      }
      isChatting.value = true;
      usedProtocol.onStart?.call(usedProtocol);
    };

    // 发起聊天（controller / 回调必须在 ...config 之后，防止被覆盖）
    void mediator.http?.fetchClient
      .streamRequest({
        url: url || 'chat_completion/',
        method: 'POST',
        data: buildChatCompletionData({
          sessionCode,
          model,
          input,
          streamMode,
          reasoningEffort: resolvedReasoningEffort,
          lastMessageId,
          resume,
        }),
        ...config,
        controller: chatAbortController,
        onDone,
        onError,
        onMessage,
        onStart,
      })
      .catch(() => {
        // 非 abort 错误已通过 onError 回调处理；abort 为正常结束
      });
  };

  /**
   * 发送聊天消息
   * @param userInput - 用户输入的消息内容
   * @param sessionCode - 会话代码
   * @param url - 请求 URL（可选）
   * @param config - 请求配置（可选）
   * @param property - 消息属性，用于传递引用内容或快捷键相关信息（可选）
   * @param model - 模型标识（可选）
   * @param reasoningEffort - 本轮思考深度（可选）。小鲸每轮都要传当前生效档；null 表示模型不支持
   */
  const chat = async (
    userInput: IUserMessage['content'],
    sessionCode: string,
    url?: string,
    config?: IRequestConfig,
    property?: IMessageProperty,
    model?: string,
    reasoningEffort?: ReasoningEffort | null,
  ) => {
    const turnId = ++activeTurnId;
    const startTicket = { sessionCode, turnId };
    pendingChatStart = startTicket;
    runStarted = false;
    notifyOpenStreamSettled('replaced');
    notifyRunStartWaiters('aborted');
    isChatting.value = true;
    try {
      // 先新增一个 message
      await mediator.message?.createAndPlusMessage({
        role: MessageRole.User,
        content: userInput,
        status: MessageStatus.Complete,
        sessionCode,
        ...(property && { property }),
      });
    } catch (error) {
      if (pendingChatStart === startTicket) {
        pendingChatStart = null;
        if (activeTurnId === turnId) {
          activeTurnId += 1;
          isChatting.value = false;
          clearPendingSteers();
          notifyRunStartWaiters('aborted');
        }
      }
      throw error;
    }

    const stillActive = pendingChatStart === startTicket && activeTurnId === turnId;
    if (pendingChatStart === startTicket) {
      pendingChatStart = null;
    }
    const currentSessionCode = mediator.session?.current?.value?.sessionCode;
    if (!stillActive || (currentSessionCode && currentSessionCode !== sessionCode)) {
      return;
    }
    // 发起聊天（延续同一逻辑轮次）
    streamRequest({ sessionCode, model, url, config, reasoningEffort, turnId });
  };

  /**
   * 恢复流式聊天
   * 如果最后一条消息处于流式传输中或是用户消息，重新建立连接
   * @param sessionCode - 会话代码
   * @param url - 请求 URL（可选）
   * @param config - 请求配置（可选）
   * @param model - 模型标识（可选）
   */
  const resumeStreamingChat = (sessionCode: string, url?: string, config?: IRequestConfig, model?: string) => {
    if (mediator.session?.current.value?.status === SessionStatus.Running) {
      const lastMessageId = mediator.message?.list.value.at(-1)?.id;
      streamRequest({
        sessionCode,
        model,
        url,
        config,
        lastMessageId,
        /** 切会话/刷新恢复：仅接管已有流 */
        streamMode: 'attach',
      });
    }
  };

  /**
   * 轮询接口，判断是否可以继续聊天
   * @param sessionCode - 会话编码
   * @returns 是否可以继续聊天
   */
  const pollResumeSession = (sessionCode: string, model?: string, reasoningEffort?: ReasoningEffort | null) => {
    const lastMessage = mediator.message?.list.value.at(-1) as IInterruptMessage;
    const pendingApprovalInterrupt =
      lastMessage?.content?.outcome?.type === RunFinishedOutcomeType.Interrupt
        ? lastMessage.content.outcome.interrupts.find(interrupt =>
            [ApprovalInterruptTicketStatus.Pending, ApprovalInterruptTicketStatus.Draft].includes(
              (interrupt as IApprovalInterrupt).metadata?.ticket?.status,
            ),
          )
        : undefined;
    const getIsTicketLoading = () => {
      const isInterruptMessage = lastMessage?.role === MessageRole.Interrupt;
      return isInterruptMessage && !!pendingApprovalInterrupt;
    };
    if (getIsTicketLoading()) {
      // 清除轮询定时器和中断轮询控制器
      clearLongPollTimer();
      resumeAbortController = new AbortController();
      // 轮询接口，判断是否可以继续聊天
      mediator.http?.session.isResumeSession(sessionCode, { controller: resumeAbortController }).then(res => {
        if (res) {
          // 可以继续聊天，重新发起聊天（携带 execute_kwargs.resume 通知后端恢复中断）
          streamRequest({
            sessionCode,
            model,
            reasoningEffort,
            resume: {
              interruptId: pendingApprovalInterrupt.id,
              status: ResumeStatus.Resolved,
            },
          });
        } else {
          longPollTimer = setTimeout(() => {
            // 如果会话不匹配，则不继续轮询
            if (sessionCode !== mediator.session?.current?.value?.sessionCode) return;
            pollResumeSession(sessionCode, model, reasoningEffort);
          }, 10000);
        }
      });
    }
  };

  const clearPendingSteers = () => {
    if (pendingSteers.value.length) {
      pendingSteers.value = [];
    }
    steerMessageIdAliases.clear();
  };

  const removePendingSteersByIds = (candidateIds: Iterable<string>) => {
    if (pendingSteers.value.length === 0) {
      return;
    }
    const targetIds = new Set<string>();
    for (const rawId of candidateIds) {
      if (!rawId) {
        continue;
      }
      targetIds.add(rawId);
      const aliasedId = steerMessageIdAliases.get(rawId);
      if (aliasedId) {
        targetIds.add(aliasedId);
      }
    }
    if (targetIds.size === 0) {
      return;
    }
    const nextPendingSteers = pendingSteers.value.filter(item => !targetIds.has(item.messageId));
    if (nextPendingSteers.length === pendingSteers.value.length) {
      return;
    }
    pendingSteers.value = nextPendingSteers;
    for (const [aliasKey, mappedId] of steerMessageIdAliases.entries()) {
      if (targetIds.has(aliasKey) || targetIds.has(mappedId)) {
        steerMessageIdAliases.delete(aliasKey);
      }
    }
  };

  const removePendingSteer = (messageId: string) => {
    removePendingSteersByIds([messageId]);
  };

  const reconcilePendingSteersOnEvent = (typedEvent: IEvent) => {
    if (pendingSteers.value.length === 0) {
      return;
    }
    // 后端在推送 userMessage 前会先发 run_input_status，建立 backend message_id → 前端 input_id 映射
    if (typedEvent.type === EventType.Custom && typedEvent.name === CustomEventName.RunInputStatus) {
      const value = typedEvent.value as IRunInputStatusCustomValue | undefined;
      const backendMessageId = toNonEmptyString(value?.message_id);
      const inputId = toNonEmptyString(value?.input_id);
      if (backendMessageId && inputId) {
        steerMessageIdAliases.set(backendMessageId, inputId);
      }
      return;
    }
    // 后端吸收改道指令后推送 role=user 的流式消息，命中同 id / messageId 即移出待插入列表
    if (
      (typedEvent.type === EventType.TextMessageStart || typedEvent.type === EventType.TextMessageChunk) &&
      typedEvent.role === MessageRole.User
    ) {
      removePendingSteersByIds(extractUserMessageEventIds(typedEvent));
      return;
    }
    // 兼容 CUSTOM steer_accepted
    if (typedEvent.type === EventType.Custom && typedEvent.name === CustomEventName.SteerAccepted) {
      const acceptedMessage = (typedEvent.value as ISteerAcceptedCustomValue | undefined)?.message;
      const ids = [toNonEmptyString(acceptedMessage?.message_id), toNonEmptyString(acceptedMessage?.id)].filter(
        (id): id is string => Boolean(id),
      );
      removePendingSteersByIds(ids);
      return;
    }
    // 重连首帧 MESSAGES_SNAPSHOT 兜底消重
    if (typedEvent.type === EventType.MessagesSnapshot) {
      const snapshotIds: string[] = [];
      for (const item of typedEvent.messages ?? []) {
        const messageId = toNonEmptyString(item.message_id);
        const id = toNonEmptyString(item.id);
        if (messageId) {
          snapshotIds.push(messageId);
        }
        if (id) {
          snapshotIds.push(id);
        }
      }
      removePendingSteersByIds(snapshotIds);
    }
  };

  const clearLongPollTimer = () => {
    clearTimeout(longPollTimer);
    longPollTimer = null;
    resumeAbortController?.abort?.();
    resumeAbortController = null;
  };

  /**
   * 按流世代封口（用户主动停止时同步执行）。
   * 使当前流世代失效，后续 SSE 事件不再进入协议层；但不断开连接，
   * 让后端在原连接上完成取消收尾。无可封流时（已结束 / 已 abort）不做任何事。
   * @returns 是否实际封住了一条流
   */
  const sealOpenStream = (sessionCode: string): boolean => {
    if (openStreamId === null || openStreamId !== activeStreamId) {
      return false;
    }
    if (activeStreamContext?.sessionCode !== sessionCode) {
      return false;
    }
    const sealedInput = activeStreamContext.input;
    mediator.message?.settleStoppedTurn?.(sessionCode);
    if (sealedInput) {
      backfillLastUserMessageId(sessionCode);
    }
    clearPendingSteers();
    isChatting.value = false;
    clearReconnectTimer(false);
    clearLongPollTimer();
    // 先失效世代与逻辑轮次：此后该连接的 onMessage/onDone/onError 与在途 steer 409 都不会再触发重连或降级
    activeStreamId += 1;
    activeTurnId += 1;
    openStreamId = null;
    runStarted = false;
    notifyRunStartWaiters('aborted');
    notifyOpenStreamSettled('aborted');
    cancelSteerFallbacks();
    // 本轮唯一的 receive-end 出口；真实关流的 onDone 已因世代失效不会再触发
    usedProtocol.onDone?.call(usedProtocol);
    return true;
  };

  /**
   * 中止聊天（纯前端中止，后端继续处理）
   * 会使当前流世代失效，避免 abort 后的 onDone 误触发 finishSuccessfully / pollResumeSession
   */
  const abortChat = () => {
    manualAbort = true;
    // 先失效世代与逻辑轮次，再 abort：FetchClient 同步触发的 onDone 会因 isActiveStream=false 直接返回
    activeStreamId += 1;
    activeTurnId += 1;
    openStreamId = null;
    runStarted = false;
    pendingChatStart = null;
    notifyRunStartWaiters('aborted');
    notifyOpenStreamSettled('aborted');
    cancelSteerFallbacks();
    pendingStop = null;
    queuedStart = null;
    clearPendingSteers();
    clearReconnectTimer(false);
    clearLongPollTimer();
    isChatting.value = false;
    chatAbortController?.abort?.();
    chatAbortController = null;
  };

  /**
   * 取消尚在 createAndPlusMessage 保存首条消息中的启动凭证：
   * 消息已乐观写入列表，保存本身不回滚，但阻止保存完成后继续拉起 chat_completion 与排队 steer
   */
  const cancelPendingChatStart = (sessionCode: string): boolean => {
    if (pendingChatStart?.sessionCode !== sessionCode) {
      return false;
    }
    pendingChatStart = null;
    activeTurnId += 1;
    runStarted = false;
    clearPendingSteers();
    notifyRunStartWaiters('aborted');
    cancelSteerFallbacks();
    isChatting.value = false;
    mediator.message?.settleStoppedTurn?.(sessionCode);
    return true;
  };

  /**
   * 取消排队中的 start：它尚未发到后端，本地结算即可，无需再发停止请求
   * @returns 是否实际取消了排队的 start
   */
  const cancelQueuedStart = (sessionCode: string): boolean => {
    if (queuedStart?.sessionCode !== sessionCode) {
      return false;
    }
    queuedStart = null;
    activeTurnId += 1;
    clearPendingSteers();
    notifyRunStartWaiters('aborted');
    cancelSteerFallbacks();
    isChatting.value = false;
    mediator.message?.settleStoppedTurn?.(sessionCode);
    return true;
  };

  /**
   * 停止会话，后端中止。
   * 发请求前先同步封口，界面立即停止接受本轮流；请求记为 pendingStop，
   * 同会话下一轮 start 会等它落定。失败仍 reject，且不解除封口。
   * 若同会话尚在保存首条消息或排队等待上一轮停止，只取消本地待启动轮次，不重复发停止请求。
   * @param sessionCode - 会话代码
   */
  const stopChat = async (sessionCode: string): Promise<unknown> => {
    if (cancelPendingChatStart(sessionCode)) {
      return undefined;
    }
    if (cancelQueuedStart(sessionCode)) {
      return pendingStop?.promise.catch((): undefined => undefined);
    }
    const sealed = sealOpenStream(sessionCode);
    if (!sealed) {
      // 即使此时没有 open stream，也推进逻辑轮次并取消在途 steer 降级，防止迟到的 409 重开新流
      activeTurnId += 1;
      clearPendingSteers();
      notifyRunStartWaiters('aborted');
      cancelSteerFallbacks();
    }
    const promise: Promise<unknown> = Promise.resolve(mediator.http?.message?.stopChat(sessionCode));
    const record = { sessionCode, promise };
    pendingStop = record;
    try {
      return await promise;
    } finally {
      if (pendingStop === record) {
        pendingStop = null;
      }
    }
  };

  /**
   * 重新发送消息（乐观更新）
   * 删除指定用户消息及其后续所有消息，同时创建新消息并重新发送
   *
   * @param messageId - 用户消息 ID（id 字段）
   * @param sessionCode - 会话编码
   * @param newContent - 新内容（可选，不传则使用原消息内容；支持多模态）
   * @param url - 请求 URL（可选）
   * @param config - 请求配置（可选）
   * @param model - 模型标识（可选）
   * @param reasoningEffort - 本轮思考深度（可选），语义同 chat
   */
  const resendMessage = async (
    messageId: string,
    sessionCode: string,
    newContent?: IUserMessage['content'],
    url?: string,
    config?: IRequestConfig,
    model?: string,
    reasoningEffort?: ReasoningEffort | null,
  ) => {
    const messages = mediator.message?.list.value || [];

    // 1. 找到目标用户消息
    const messageIndex = messages.findIndex(m => String(m.id) === messageId);
    if (messageIndex === -1) {
      throw new Error(`Message not found: ${messageId}`);
    }

    const targetMessage = messages[messageIndex];
    if (targetMessage.role !== MessageRole.User) {
      throw new Error('Can only resend user messages');
    }

    // 2. 获取原消息内容和 property（在删除前保存）
    const originalContent = targetMessage.content;
    const originalProperty = targetMessage.property;

    // 3. 确定最终发送的内容
    const finalContent = newContent ?? originalContent;

    // 4. 收集需要删除的消息（目标用户消息 + 后续所有消息）
    const messagesToDelete = messages.slice(messageIndex);

    // 5. 并行执行删除和创建（乐观更新：立即更新 UI，API 调用在后台进行）
    // 不等待 API 返回，让 UI 立即响应
    const deletePromise = mediator.message?.deleteMessages(messagesToDelete);
    const createPromise = mediator.message?.createAndPlusMessage({
      role: MessageRole.User,
      content: finalContent,
      status: MessageStatus.Complete,
      sessionCode,
      ...(originalProperty && { property: originalProperty }),
    });

    // 6. 立即发起流式请求（不等待删除和创建的 API 完成）
    streamRequest({ sessionCode, model, url, config, reasoningEffort });

    // 7. 在后台等待 API 完成，处理可能的错误
    Promise.all([deletePromise, createPromise])['catch'](error => {
      console.error('[resendMessage] API error:', error);
    });
  };

  interface ISteerExecutionTask {
    boundTurnId: number;
    config?: IRequestConfig;
    content: IUserMessage['content'];
    item: ISteerItem;
    model?: string;
    property?: IMessageProperty;
    resolvedReasoningEffort?: ReasoningEffort | null;
    seq: number;
    sessionCode: string;
    url?: string;
  }

  interface ISteerFallbackTask extends ISteerExecutionTask {
    reject: (reason?: unknown) => void;
    resolve: (value: ISteerItem) => void;
  }

  let steerSeq = 0;
  /** 正在发 chat_steer/ HTTP 的请求（按 seq 跟踪，供同轮后发先到 409 的条目等待先发条目落定再排序） */
  const inFlightSteerRequests = new Map<number, { boundTurnId: number; promise: Promise<void> }>();
  /** 等待旧流结束后串行降级的 FIFO 队列（按 seq 升序） */
  const steerFallbackQueue: ISteerFallbackTask[] = [];
  let isDrainingSteerFallback = false;

  const cancelSteerFallbacks = () => {
    if (steerFallbackQueue.length === 0) {
      return;
    }
    const cancelled = steerFallbackQueue.splice(0, steerFallbackQueue.length);
    for (const task of cancelled) {
      removePendingSteer(task.item.messageId);
      task.resolve(task.item);
    }
  };

  const enqueueSteerFallback = (task: ISteerExecutionTask): Promise<ISteerItem> =>
    new Promise<ISteerItem>((resolve, reject) => {
      steerFallbackQueue.push({ ...task, resolve, reject });
      void drainSteerFallbackQueue();
    });

  const drainSteerFallbackQueue = async () => {
    if (isDrainingSteerFallback) {
      return;
    }
    isDrainingSteerFallback = true;
    try {
      // 让同一微任务中同时因旧流 EOF 唤醒的所有降级任务全部入队后再按 seq 排序
      await Promise.resolve();
      while (steerFallbackQueue.length > 0) {
        steerFallbackQueue.sort((a, b) => a.seq - b.seq);
        const head = steerFallbackQueue.shift()!;
        if (head.boundTurnId !== activeTurnId) {
          removePendingSteer(head.item.messageId);
          head.resolve(head.item);
          continue;
        }
        const activeSessionCode = mediator.session?.current?.value?.sessionCode;
        if (activeSessionCode && activeSessionCode !== head.sessionCode) {
          removePendingSteer(head.item.messageId);
          head.resolve(head.item);
          continue;
        }

        // 同轮后续降级条目不各自开新流，等队首开完新轮后挂载到新轮（等 RUN_STARTED 再发 chat_steer/）
        const siblingTasks: ISteerFallbackTask[] = [];
        for (let index = steerFallbackQueue.length - 1; index >= 0; index -= 1) {
          if (
            steerFallbackQueue[index].boundTurnId === head.boundTurnId &&
            steerFallbackQueue[index].sessionCode === head.sessionCode
          ) {
            siblingTasks.unshift(steerFallbackQueue.splice(index, 1)[0]);
          }
        }

        removePendingSteer(head.item.messageId);
        try {
          await chat(
            head.content,
            head.sessionCode,
            undefined,
            head.config,
            head.property,
            head.model,
            head.resolvedReasoningEffort,
          );
        } catch (fallbackError) {
          head.reject(fallbackError);
          for (const sibling of siblingTasks) {
            removePendingSteer(sibling.item.messageId);
            sibling.resolve(sibling.item);
          }
          continue;
        }
        head.resolve(head.item);

        // 若新轮已在 createAndPlusMessage 期间被取消或切走会话，则不再派发同轮后续条目
        const newTurnStillActive =
          hasOpenStreamForSession(head.sessionCode) ||
          pendingChatStart?.sessionCode === head.sessionCode ||
          queuedStart?.sessionCode === head.sessionCode;
        if (!newTurnStillActive) {
          for (const sibling of siblingTasks) {
            removePendingSteer(sibling.item.messageId);
            sibling.resolve(sibling.item);
          }
          continue;
        }

        const nextTurnId = activeTurnId;
        for (const sibling of siblingTasks) {
          if (!pendingSteers.value.some(pending => pending.messageId === sibling.item.messageId)) {
            pendingSteers.value = [...pendingSteers.value, sibling.item];
          }
          void runSteerTask({
            item: sibling.item,
            seq: sibling.seq,
            boundTurnId: nextTurnId,
            sessionCode: sibling.sessionCode,
            content: sibling.content,
            property: sibling.property,
            model: sibling.model,
            resolvedReasoningEffort: sibling.resolvedReasoningEffort,
            url: sibling.url,
            config: sibling.config,
          }).then(sibling.resolve, sibling.reject);
        }
      }
    } finally {
      isDrainingSteerFallback = false;
    }
  };

  const runSteerTask = async (task: ISteerExecutionTask): Promise<ISteerItem> => {
    const { item, seq, boundTurnId, sessionCode, content, property, model, resolvedReasoningEffort, url, config } = task;
    const { messageId } = item;

    // 流尚未收到 RUN_STARTED（含「请求中」尚未首包返回阶段）时先进入 UI 待插入列表，等 RUN_STARTED 后再发 chat_steer/
    while (isWaitingForRunStart(sessionCode) && boundTurnId === activeTurnId) {
      const waitResult = await waitForRunStarted();
      if (waitResult === 'aborted' || boundTurnId !== activeTurnId) {
        removePendingSteer(messageId);
        return item;
      }
      if (waitResult === 'ended') {
        return enqueueSteerFallback(task);
      }
    }

    if (boundTurnId !== activeTurnId) {
      removePendingSteer(messageId);
      return item;
    }

    const activeSessionBeforeSend = mediator.session?.current?.value?.sessionCode;
    if (activeSessionBeforeSend && activeSessionBeforeSend !== sessionCode) {
      removePendingSteer(messageId);
      return item;
    }

    const data = buildChatCompletionData({
      sessionCode,
      model,
      input: content,
      messageId,
      property,
      streamMode: 'start',
      reasoningEffort: resolvedReasoningEffort,
    });

    const userSkipGlobalErrorHandler = config?.skipGlobalErrorHandler;
    const steerConfig: IRequestConfig = {
      ...config,
      skipGlobalErrorHandler: (requestError: IRequestError) =>
        isSteerRunEndedError(requestError) ||
        (typeof userSkipGlobalErrorHandler === 'function'
          ? userSkipGlobalErrorHandler(requestError)
          : Boolean(userSkipGlobalErrorHandler)),
    };

    let resolveInFlight!: () => void;
    const inFlightPromise = new Promise<void>(resolve => {
      resolveInFlight = resolve;
    });
    inFlightSteerRequests.set(seq, { boundTurnId, promise: inFlightPromise });

    let steerError: unknown = null;
    let hasError = false;
    try {
      const response = await mediator.http?.agent.steer(data, url, steerConfig);
      if (isPlainRecord(response)) {
        const serverMessageId = toNonEmptyString(response.message_id);
        if (
          serverMessageId &&
          serverMessageId !== messageId &&
          pendingSteers.value.some(pending => pending.messageId === messageId)
        ) {
          steerMessageIdAliases.set(serverMessageId, messageId);
        }
      }
      return item;
    } catch (error) {
      steerError = error;
      hasError = true;
    } finally {
      inFlightSteerRequests.delete(seq);
      resolveInFlight();
    }

    if (hasError) {
      if (!isSteerRunEndedError(steerError)) {
        removePendingSteer(messageId);
        throw steerError;
      }
      // 在途期间若用户已 stop / abort / 切走或已开新轮，直接放弃降级，不重开流
      if (boundTurnId !== activeTurnId) {
        removePendingSteer(messageId);
        return item;
      }
      // 等待同轮更早提交且仍在途的 chat_steer/ HTTP 落定，保证后发先到 409 不抢跑乱序
      const earlierInFlight: Promise<void>[] = [];
      for (const [otherSeq, entry] of inFlightSteerRequests.entries()) {
        if (otherSeq < seq && entry.boundTurnId === boundTurnId) {
          earlierInFlight.push(entry.promise);
        }
      }
      if (earlierInFlight.length > 0) {
        await Promise.all(earlierInFlight);
      }
      if (boundTurnId !== activeTurnId) {
        removePendingSteer(messageId);
        return item;
      }
      // 上一条 chat_completion 流尚未接收完时，保留待插入展示并等其完整收尾后再交由 FIFO 调度器降级
      while (hasOpenStreamForSession(sessionCode) && boundTurnId === activeTurnId) {
        const reason = await waitForOpenStreamToEnd();
        if (reason !== 'finished' || boundTurnId !== activeTurnId) {
          removePendingSteer(messageId);
          return item;
        }
      }
      if (boundTurnId !== activeTurnId) {
        removePendingSteer(messageId);
        return item;
      }
      return enqueueSteerFallback(task);
    }

    return item;
  };

  /**
   * 提交运行中的 Agent Steering 改道指令
   * 仅发普通 JSON POST（chat_steer/），不触碰当前活跃 SSE 连接（activeStreamId / chatAbortController / isChatting）；
   * 若尚未收到 RUN_STARTED 则先入 UI 待插入列表并排队等待；
   * 若后端返回 409 STEER_RUN_ENDED（旧 run 已结束但前端旧 SSE 尚未接收完），等当前流自然收尾后按 FIFO 串行降级为新一轮 chat_completion。
   */
  const steer = async ({
    sessionCode,
    content,
    property,
    model,
    reasoningEffort,
    url,
    config,
  }: ISteerParams): Promise<ISteerItem> => {
    const messageId = generateMessageId();
    const item: ISteerItem = {
      messageId,
      sessionCode,
      content,
      ...(property ? { property } : {}),
    };
    const resolvedReasoningEffort =
      reasoningEffort !== undefined ? reasoningEffort : mediator.session?.current?.value?.effectiveReasoningEffort;

    pendingSteers.value = [...pendingSteers.value, item];

    return runSteerTask({
      item,
      seq: ++steerSeq,
      boundTurnId: activeTurnId,
      sessionCode,
      content,
      property,
      model,
      resolvedReasoningEffort,
      url,
      config,
    });
  };

  const reset = (protocol: ISSEProtocol) => {
    abortChat();
    // 重置状态（保留 manualAbort=true，避免 abort 异步 onDone 误触发重连；下次 streamRequest 会复位）
    usedProtocol = protocol || new AGUIProtocol();
    info.value = null;
    isInfoLoading.value = false;
    isChatting.value = false;
    models.value = [];
    isModelsLoading.value = false;
    pendingLlms = null;
    activeStreamContext = null;
    reconnectAttempt = 0;
    runStarted = false;
    runFinished = false;
  };

  return {
    info,
    isInfoLoading,
    isChatting,
    models,
    isModelsLoading,
    pendingSteers,
    chat,
    steer,
    handleRole,
    resendMessage,
    resumeStreamingChat,
    abortChat,
    stopChat,
    getAgentInfo,
    getLlms,
    reset,
    pollResumeSession,
    clearLongPollTimer,
    userOperationStreamRequest,
    streamRequest,
  };
};

export type IAgentModule = ReturnType<typeof useAgent>;
