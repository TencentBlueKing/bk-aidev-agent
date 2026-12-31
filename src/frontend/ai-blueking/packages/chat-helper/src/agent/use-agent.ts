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

import { ref, toRaw } from 'vue';

import {
  AGUIProtocol,
  ApprovalInterruptTicketStatus,
  CustomEventName,
  EventType,
  IApprovalInterrupt,
  InterruptReason,
  ResumeStatus,
  RunFinishedOutcomeType,
  type IEvent,
  type IResume,
  type IRunFinishedOutcome,
  type IRunInputStatusCustomValue,
  type ISteerAcceptedCustomValue,
  type ISteerItem,
  type ITextMessageChunkEvent,
  type ITextMessageStartEvent,
} from '../event';
import { MessageRole, MessageStatus, UserOperation } from '../message';
import {
  lookupTranscriptController,
  runWithStreamTicket,
  type IStreamTicket,
  type IViewTicket,
} from '../message/transcript-internal';

import type { IRequestConfig, IRequestError, ISSEProtocol } from '../http';
import type { IMediatorModule } from '../mediator';
import type { IInterruptMessage, IMessage, IMessageProperty, IUserMessage, IUserOperationPayload } from '../message/type';
import type {
  IAgentInfo,
  IAgentObservability,
  ILlmItem,
  ILlmListQuery,
  ISteerParams,
  IStreamRequestOptions,
  ReasoningEffort,
  StreamMode,
} from './type';
import { isSessionSteerEnabled } from './capabilities';
import { CLOSED_AGENT_OBSERVABILITY } from './observability';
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
export const STEER_HITL_BLOCKED_MESSAGE = 'Cannot continue steer fallback while an interrupt is pending';
export const STEER_BLOCKED_MESSAGE = 'Steering is not supported';

const isPlainRecord = (value: unknown): value is Record<string, unknown> =>
  typeof value === 'object' && value !== null && !Array.isArray(value);

/** 判断 RUN_FINISHED.outcome 是否包含阻塞自动续跑的活跃 HITL 中断（用户提问或待审批） */
export const isBlockingHitlOutcome = (outcome?: IRunFinishedOutcome): boolean => {
  if (outcome?.type !== RunFinishedOutcomeType.Interrupt) {
    return false;
  }
  return outcome.interrupts.some(
    interrupt =>
      interrupt.reason === InterruptReason.UserQuestion ||
      (interrupt.reason === InterruptReason.AIDevToolApproval &&
        [ApprovalInterruptTicketStatus.Pending, ApprovalInterruptTicketStatus.Draft].includes(
          interrupt.metadata?.ticket?.status,
        )),
  );
};

/** 检查消息列表中是否存在尚未解除的 HITL 阻塞中断（用户提问或待审批） */
export const hasPendingHitlInterrupt = (messages?: IMessage[]): boolean => {
  if (!messages?.length) {
    return false;
  }
  return messages.some(
    message =>
      message.role === MessageRole.Interrupt &&
      isBlockingHitlOutcome((message as IInterruptMessage).content?.outcome),
  );
};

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
  const observability = ref<IAgentObservability>({ ...CLOSED_AGENT_OBSERVABILITY });
  const canSteer = () => isSessionSteerEnabled(info.value);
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
  /** 最近一次以阻塞型 HITL 中断结束的逻辑轮次号 */
  let hitlBlockedTurnId: number | null = null;
  /** 最近一次非取消导致的 409 降级启动失败信息，避免同代迟到 409 被误判为取消并静默 resolve */
  let lastFailedFallback: { error: unknown; generation: number; sessionCode: string } | null = null;
  /** 逻辑轮次号：每次开新轮或停止/中止/替换时递增；静默重连（isReconnect）不递增 */
  let activeTurnId = 0;
  // 只有 409 降级启动的后继轮次沿用同一代，主动开新轮、停止和中止均使旧改道失效。
  let steerGeneration = 0;
  const steerCancelListeners = new Set<() => void>();
  const notifySteerCancelled = () => {
    if (steerCancelListeners.size === 0) {
      return;
    }
    const listeners = [...steerCancelListeners];
    listeners.forEach(listener => listener());
  };
  const advanceTurn = (isSteerFallback = false, preserveFailedFallback = false) => {
    if (!isSteerFallback) {
      steerGeneration += 1;
      if (!preserveFailedFallback) {
        lastFailedFallback = null;
      }
      notifySteerCancelled();
    }
    return ++activeTurnId;
  };
  const hasActiveHitlGate = (turnId?: number): boolean =>
    (turnId !== undefined && hitlBlockedTurnId === turnId) ||
    hasPendingHitlInterrupt(mediator.message?.list.value);
  const waitUntilSettledOrCancelled = (promises: Promise<void>[], canContinue: () => boolean): Promise<boolean> => {
    if (promises.length === 0) {
      return Promise.resolve(canContinue());
    }
    if (!canContinue()) {
      return Promise.resolve(false);
    }
    return new Promise<boolean>(resolve => {
      let settled = false;
      const finish = (ok: boolean) => {
        if (settled) {
          return;
        }
        settled = true;
        steerCancelListeners.delete(onCancel);
        resolve(ok);
      };
      const onCancel = () => {
        if (!canContinue()) {
          finish(false);
        }
      };
      steerCancelListeners.add(onCancel);
      void Promise.all(promises).then(() => finish(canContinue()));
    });
  };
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
  /** 等待当前 chat_completion 收到 RUN_STARTED 的回调列表（按提交序号 seq 升序唤醒） */
  let runStartWaiters: Array<{ seq: number; resolve: (result: RunStartWaitResult) => void }> = [];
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
    const waiters = runStartWaiters.sort((a, b) => a.seq - b.seq);
    runStartWaiters = [];
    waiters.forEach(waiter => waiter.resolve(result));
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
  const waitForRunStarted = (seq = Number.MAX_SAFE_INTEGER): Promise<RunStartWaitResult> =>
    new Promise(resolve => {
      runStartWaiters.push({ seq, resolve });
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
    inputRow?: IMessage;
    inputView?: IViewTicket;
    reasoningEffort?: ReasoningEffort | null;
  } | null = null;
  let activeStreamTicket: IStreamTicket | undefined;
  const detachActiveStreamTicket = (ticket?: IStreamTicket) => {
    if (!ticket) {
      return;
    }
    lookupTranscriptController(mediator.message?.list)?.detachStream(ticket);
    if (activeStreamTicket === ticket) {
      activeStreamTicket = undefined;
    }
  };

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

  const getObservability = () => {
    const request = mediator.http?.agent.getObservability();
    if (!request) {
      observability.value = { ...CLOSED_AGENT_OBSERVABILITY };
      return Promise.resolve(observability.value);
    }
    return request
      .then((res: IAgentObservability) => {
        observability.value = res;
        return res;
      })
      ['catch'](() => {
        observability.value = { ...CLOSED_AGENT_OBSERVABILITY };
        return observability.value;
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

  /** 仅为插入时捕获的那条仍未落库用户消息回填后端 id，不整表替换列表、不跨会话写入 */
  const backfillInsertedUserMessageId = (
    sessionCode: string,
    insertedRow: IMessage | undefined,
    insertedView: IViewTicket | undefined,
  ) => {
    if (!insertedRow) {
      return;
    }
    const request = mediator.http?.message?.getMessages(sessionCode);
    if (!request) {
      return;
    }
    void request
      .then(res => {
        const controller = lookupTranscriptController(mediator.message?.list);
        if (insertedView && controller && !controller.isCurrent(insertedView)) {
          return;
        }
        const list = mediator.message?.list.value;
        if (!list?.length) {
          return;
        }
        const liveRow = list.find(item => toRaw(item) === toRaw(insertedRow));
        if (!liveRow || hasPersistedMessageId(liveRow.id)) {
          return;
        }
        const lastUserMessage = list.findLast(item => item.role === MessageRole.User);
        if (!lastUserMessage || toRaw(lastUserMessage) !== toRaw(liveRow)) {
          return;
        }
        const lastApiUserMessage = res.findLast(item => item.role === MessageRole.User);
        if (!lastApiUserMessage) {
          return;
        }
        if (liveRow.messageId && lastApiUserMessage.messageId && liveRow.messageId !== lastApiUserMessage.messageId) {
          return;
        }
        if (!liveRow.messageId || !lastApiUserMessage.messageId) {
          if (liveRow.content !== lastApiUserMessage.content) {
            return;
          }
          const localMatches = list.filter(
            item => item.role === MessageRole.User && item.content === lastApiUserMessage.content && !hasPersistedMessageId(item.id),
          );
          const serverMatches = res.filter(
            item => item.role === MessageRole.User && item.content === lastApiUserMessage.content,
          );
          if (localMatches.length !== 1 || serverMatches.length !== 1) {
            return;
          }
        }
        liveRow.id = lastApiUserMessage.id;
        controller?.recordLocalEdit(liveRow);
      })
      .catch((): undefined => undefined);
  };

  const hasPersistedMessageId = (id: IMessage['id']): boolean => id != null && String(id) !== '' && !String(id).startsWith('temp_');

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

  interface IInternalStreamRequestOptions extends IStreamRequestOptions {
    /** 内部延续 chat() 创建的逻辑轮次号 */
    turnId?: number;
  }

  const runStreamRequest = async ({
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
  }: IInternalStreamRequestOptions): Promise<void> => {
    let resolvedTurnId = activeTurnId;
    if (!isReconnect) {
      if (inheritedTurnId !== undefined) {
        if (inheritedTurnId !== activeTurnId) {
          return;
        }
        resolvedTurnId = inheritedTurnId;
      } else {
        resolvedTurnId = advanceTurn();
        pendingChatStart = null;
        notifyOpenStreamSettled('replaced');
        notifyRunStartWaiters('aborted');
        cancelSteerFallbacks();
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
      if (!stillQueued) {
        return;
      }
      if (!isSameActiveSession(sessionCode)) {
        advanceTurn();
        isChatting.value = false;
        clearPendingSteers();
        notifyRunStartWaiters('aborted');
        cancelSteerFallbacks();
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
        detachActiveStreamTicket(streamTicket);
      }
    };

    // ag-ui 协议需要注入消息模块
    if (usedProtocol instanceof AGUIProtocol) {
      usedProtocol.injectMessageModule(mediator.message);
    }
    const transcript = lookupTranscriptController(mediator.message?.list);
    const previousStreamTicket = activeStreamTicket;
    const streamTicket = transcript?.createStreamTicket(sessionCode, () => isActiveStream());
    activeStreamTicket = streamTicket;
    if (previousStreamTicket && previousStreamTicket !== streamTicket) {
      transcript?.detachStream(previousStreamTicket);
    }
    let insertedInputRow: IMessage | undefined;
    let insertedInputView: IViewTicket | undefined;
    if (input) {
      const inputRow: IMessage = {
        role: MessageRole.User,
        content: input,
        status: MessageStatus.Complete,
        sessionCode,
      };
      mediator.message?.plusMessage(inputRow);
      insertedInputRow = inputRow;
      insertedInputView = transcript?.captureView();
    }
    if (activeStreamContext) {
      activeStreamContext.inputRow = insertedInputRow;
      activeStreamContext.inputView = insertedInputView;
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
        backfillInsertedUserMessageId(sessionCode, insertedInputRow, insertedInputView);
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
        if (typedEvent.type === EventType.RunFinished && isBlockingHitlOutcome(typedEvent.outcome)) {
          hitlBlockedTurnId = resolvedTurnId;
        } else if (hitlBlockedTurnId === resolvedTurnId) {
          hitlBlockedTurnId = null;
        }
        clearPendingSteers();
      } else if (typedEvent) {
        reconcilePendingSteersOnEvent(typedEvent);
      }
      if (mediator.session?.current && !isSameActiveSession(sessionCode)) {
        return;
      }
      if (streamTicket && !streamTicket.isLive()) {
        return;
      }
      runWithStreamTicket(usedProtocol, streamTicket, () => {
        usedProtocol.onMessage?.call(usedProtocol, event);
      });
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

  /** 公开流式请求入口（不暴露内部 turnId 凭证） */
  const streamRequest = (options: IStreamRequestOptions): Promise<void> => runStreamRequest(options);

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
  const startChat = async (
    isSteerFallback: boolean,
    userInput: IUserMessage['content'],
    sessionCode: string,
    url?: string,
    config?: IRequestConfig,
    property?: IMessageProperty,
    model?: string,
    reasoningEffort?: ReasoningEffort | null,
  ): Promise<void> => {
    const initialSessionCode = mediator.session?.current?.value?.sessionCode;
    const turnId = advanceTurn(isSteerFallback);
    if (!isSteerFallback) {
      cancelSteerFallbacks();
    }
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
          if (isSteerFallback) {
            lastFailedFallback = { error, generation: steerGeneration, sessionCode };
          }
          advanceTurn(false, isSteerFallback);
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
    if (!stillActive) {
      return;
    }
    const currentSessionCode = mediator.session?.current?.value?.sessionCode;
    const sessionChanged =
      (Boolean(currentSessionCode) && currentSessionCode !== sessionCode) ||
      (initialSessionCode === sessionCode && currentSessionCode !== sessionCode);
    if (sessionChanged) {
      advanceTurn();
      isChatting.value = false;
      clearPendingSteers();
      notifyRunStartWaiters('aborted');
      cancelSteerFallbacks();
      return;
    }
    // 发起聊天（延续同一逻辑轮次）
    void runStreamRequest({ sessionCode, model, url, config, reasoningEffort, turnId });
  };

  const chat = (
    userInput: IUserMessage['content'],
    sessionCode: string,
    url?: string,
    config?: IRequestConfig,
    property?: IMessageProperty,
    model?: string,
    reasoningEffort?: ReasoningEffort | null,
  ): Promise<void> => startChat(false, userInput, sessionCode, url, config, property, model, reasoningEffort);

  /**
   * 恢复流式聊天
   * 仅接管 running 会话。历史末条为 User 不代表本轮仍在生成。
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
    const sealedInputRow = activeStreamContext.inputRow;
    const sealedInputView = activeStreamContext.inputView;
    mediator.message?.settleStoppedTurn?.(sessionCode);
    if (sealedInput) {
      backfillInsertedUserMessageId(sessionCode, sealedInputRow, sealedInputView);
    }
    clearPendingSteers();
    isChatting.value = false;
    clearReconnectTimer(false);
    clearLongPollTimer();
    // 先失效世代与逻辑轮次：此后该连接的 onMessage/onDone/onError 与在途 steer 409 都不会再触发重连或降级
    detachActiveStreamTicket(activeStreamTicket);
    activeStreamId += 1;
    advanceTurn();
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
    detachActiveStreamTicket(activeStreamTicket);
    activeStreamId += 1;
    hitlBlockedTurnId = null;
    advanceTurn();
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
    advanceTurn();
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
    advanceTurn();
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
      advanceTurn();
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
    steerGeneration: number;
    url?: string;
  }

  interface ISteerFallbackTask extends ISteerExecutionTask {
    reject: (reason?: unknown) => void;
    resolve: (value: ISteerItem) => void;
  }

  interface IPendingSteerClassification {
    boundTurnId: number;
    promise: Promise<void>;
    resolve: () => void;
    sessionCode: string;
    steerGeneration: number;
  }

  type FallbackStartOutcome =
    | { status: 'resolved' }
    | { status: 'rejected'; error: unknown }
    | { status: 'cancelled' };

  let steerSeq = 0;
  /** 正在发 chat_steer/ HTTP 的请求（按 seq 跟踪，供同轮后发先到 409 的条目等待先发条目落定再排序） */
  const inFlightSteerRequests = new Map<number, { boundTurnId: number; promise: Promise<void> }>();
  /** 按 seq 跟踪已发出 HTTP 但尚未完成归类（成功 / 非 409 失败 / 409 重排占座）的旧轮改道，防止后继轮新改道抢跑 */
  const pendingSteerClassifications = new Map<number, IPendingSteerClassification>();
  /** 等待旧流结束后串行降级的 FIFO 队列（按 seq 升序） */
  const steerFallbackQueue: ISteerFallbackTask[] = [];
  /** 当前活跃的降级 drain 所有权令牌（取消后立即置空，避免被挂起的旧保存阻塞新会话降级） */
  let fallbackDrainToken = 0;
  let activeFallbackDrainToken: number | null = null;
  // 建立降级轮时，把迟到的 409 和已取出的同轮任务并在一起派发，避免抢先注册 RUN_STARTED。
  let steerFallbackHandoff: {
    drainToken: number;
    generation: number;
    sessionCode: string;
    tasks: ISteerFallbackTask[];
    turnId: number;
  } | null = null;

  const startSteerClassification = (task: ISteerExecutionTask): (() => void) => {
    let resolveFn!: () => void;
    const promise = new Promise<void>(resolve => {
      resolveFn = resolve;
    });
    const entry: IPendingSteerClassification = {
      boundTurnId: task.boundTurnId,
      sessionCode: task.sessionCode,
      steerGeneration: task.steerGeneration,
      promise,
      resolve: resolveFn,
    };
    pendingSteerClassifications.set(task.seq, entry);
    return () => {
      if (pendingSteerClassifications.get(task.seq) === entry) {
        pendingSteerClassifications.delete(task.seq);
      }
      resolveFn();
    };
  };

  const raceWithDrainCancel = (
    startPromise: Promise<void>,
    isDrainOwner: () => boolean,
  ): Promise<FallbackStartOutcome> => {
    if (!isDrainOwner()) {
      startPromise.catch((): undefined => undefined);
      return Promise.resolve({ status: 'cancelled' });
    }
    return new Promise<FallbackStartOutcome>(resolve => {
      let settled = false;
      const finish = (outcome: FallbackStartOutcome) => {
        if (settled) {
          return;
        }
        settled = true;
        steerCancelListeners.delete(onCancel);
        resolve(outcome);
      };
      const onCancel = () => {
        if (!isDrainOwner()) {
          finish({ status: 'cancelled' });
        }
      };
      steerCancelListeners.add(onCancel);
      startPromise.then(
        () => finish(isDrainOwner() ? { status: 'resolved' } : { status: 'cancelled' }),
        error => finish(isDrainOwner() ? { status: 'rejected', error } : { status: 'cancelled' }),
      );
    });
  };

  const cancelSteerFallbacks = () => {
    const cancelled = [
      ...steerFallbackQueue.splice(0),
      ...(steerFallbackHandoff?.tasks.splice(0) ?? []),
    ];
    activeFallbackDrainToken = null;
    steerFallbackHandoff = null;
    notifySteerCancelled();
    for (const task of cancelled) {
      removePendingSteer(task.item.messageId);
      task.resolve(task.item);
    }
  };

  const rejectFallbackTasks = (tasks: ISteerFallbackTask[], error: unknown) => {
    for (const task of tasks) {
      removePendingSteer(task.item.messageId);
      task.reject(error);
    }
  };

  const drainMatchingQueuedFallbacks = (sessionCode: string, generation: number): ISteerFallbackTask[] => {
    const matched: ISteerFallbackTask[] = [];
    for (let index = steerFallbackQueue.length - 1; index >= 0; index -= 1) {
      if (
        steerFallbackQueue[index].sessionCode === sessionCode &&
        steerFallbackQueue[index].steerGeneration === generation
      ) {
        matched.unshift(steerFallbackQueue.splice(index, 1)[0]);
      }
    }
    return matched;
  };

  const enqueueSteerFallback = (task: ISteerExecutionTask): Promise<ISteerItem> =>
    new Promise<ISteerItem>((resolve, reject) => {
      steerFallbackQueue.push({ ...task, resolve, reject });
      void drainSteerFallbackQueue();
    });

  const drainSteerFallbackQueue = async () => {
    if (activeFallbackDrainToken !== null) {
      return;
    }
    const myDrainToken = ++fallbackDrainToken;
    activeFallbackDrainToken = myDrainToken;
    const isDrainOwner = () => activeFallbackDrainToken === myDrainToken;
    try {
      // 让同一微任务中同时因旧流 EOF 唤醒的所有降级任务全部入队后再按 seq 排序
      await Promise.resolve();
      while (isDrainOwner() && steerFallbackQueue.length > 0) {
        steerFallbackQueue.sort((a, b) => a.seq - b.seq);
        const head = steerFallbackQueue.shift()!;
        if (head.boundTurnId !== activeTurnId) {
          removePendingSteer(head.item.messageId);
          if (
            lastFailedFallback &&
            lastFailedFallback.generation === head.steerGeneration &&
            lastFailedFallback.sessionCode === head.sessionCode
          ) {
            head.reject(lastFailedFallback.error);
          } else {
            head.resolve(head.item);
          }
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

        // 排队期间才确认当前智能体不支持改道时，也不能降级为新一轮对话。
        if (!canSteer()) {
          rejectFallbackTasks([head, ...siblingTasks], new Error(STEER_BLOCKED_MESSAGE));
          continue;
        }
        // 旧轮若以活跃 HITL 中断（用户提问/待审批）收尾，禁止绕过门控直接开无 resume 的 chat_completion
        if (hasActiveHitlGate(head.boundTurnId)) {
          const hitlError = new Error(STEER_HITL_BLOCKED_MESSAGE);
          rejectFallbackTasks([head, ...siblingTasks], hitlError);
          continue;
        }

        removePendingSteer(head.item.messageId);
        const nextTurnId = activeTurnId + 1;
        const handoff = {
          drainToken: myDrainToken,
          generation: head.steerGeneration,
          sessionCode: head.sessionCode,
          turnId: nextTurnId,
          tasks: siblingTasks,
        };
        steerFallbackHandoff = handoff;
        const startPromise = startChat(
          true,
          head.content,
          head.sessionCode,
          undefined,
          head.config,
          head.property,
          head.model,
          head.resolvedReasoningEffort,
        );
        const outcome = await raceWithDrainCancel(startPromise, isDrainOwner);
        if (steerFallbackHandoff === handoff) {
          steerFallbackHandoff = null;
        }

        if (outcome.status === 'cancelled') {
          // 启动保存期间被取消/中止/切会话：立即结算本条并退出过期 drain，避免阻塞后续会话的降级
          removePendingSteer(head.item.messageId);
          head.resolve(head.item);
          for (const sibling of siblingTasks.splice(0)) {
            removePendingSteer(sibling.item.messageId);
            sibling.resolve(sibling.item);
          }
          return;
        }

        if (outcome.status === 'rejected') {
          const fallbackError = outcome.error;
          head.reject(fallbackError);
          // 显式取消（stop/abort/切会话）已由 cancelSteerFallbacks 清空 siblingTasks；
          // 此处剩余未发条目属于启动保存失败受影响指令，必须 reject 保留可恢复失败态，不能静默 resolve 丢弃
          const affectedSiblings = [
            ...siblingTasks.splice(0),
            ...drainMatchingQueuedFallbacks(head.sessionCode, head.steerGeneration),
          ];
          rejectFallbackTasks(affectedSiblings, fallbackError);
          continue;
        }

        head.resolve(head.item);

        // 若新轮已在 createAndPlusMessage 期间被取消或切走会话，则不再派发同轮后续条目
        const newTurnStillActive =
          activeTurnId === nextTurnId &&
          (hasOpenStreamForSession(head.sessionCode) ||
            pendingChatStart?.sessionCode === head.sessionCode ||
            queuedStart?.sessionCode === head.sessionCode);
        if (!newTurnStillActive) {
          for (const sibling of siblingTasks) {
            removePendingSteer(sibling.item.messageId);
            sibling.resolve(sibling.item);
          }
          continue;
        }

        if (hasActiveHitlGate(nextTurnId)) {
          rejectFallbackTasks(siblingTasks.splice(0), new Error(STEER_HITL_BLOCKED_MESSAGE));
          continue;
        }

        for (const sibling of siblingTasks.sort((a, b) => a.seq - b.seq)) {
          if (!pendingSteers.value.some(pending => pending.messageId === sibling.item.messageId)) {
            pendingSteers.value = [...pendingSteers.value, sibling.item];
          }
          void runSteerTask({
            ...sibling,
            boundTurnId: nextTurnId,
          }).then(sibling.resolve, sibling.reject);
        }
      }
    } finally {
      if (activeFallbackDrainToken === myDrainToken) {
        activeFallbackDrainToken = null;
      }
      if (steerFallbackHandoff?.drainToken === myDrainToken) {
        steerFallbackHandoff = null;
      }
      if (activeFallbackDrainToken === null && steerFallbackQueue.length > 0) {
        void drainSteerFallbackQueue();
      }
    }
  };

  const runSteerTask = async (
    task: ISteerExecutionTask,
    onPredecessorSlotClaimed?: () => void,
  ): Promise<ISteerItem> => {
    const { item, seq, boundTurnId, sessionCode, content, property, model, resolvedReasoningEffort, url, config } = task;
    const { messageId } = item;
    let slotClaimed = false;
    const claimPredecessorSlot = () => {
      if (slotClaimed) {
        return;
      }
      slotClaimed = true;
      onPredecessorSlotClaimed?.();
    };

    const throwIfFallbackGenerationFailed = () => {
      if (
        lastFailedFallback &&
        lastFailedFallback.generation === task.steerGeneration &&
        lastFailedFallback.sessionCode === sessionCode
      ) {
        removePendingSteer(messageId);
        throw lastFailedFallback.error;
      }
    };

    try {
      // 若本任务挂载在降级后继轮，先等待同代、同会话中更早提交且仍在旧轮归类中的改道（如迟到 409）完成归类与占座，
      // 确保不会抢先注册 RUN_STARTED 或发 HTTP 越过更早提交的指令；取消/中止时可立即唤醒。
      const canProceedBarrier = () =>
        task.steerGeneration === steerGeneration &&
        (!mediator.session?.current?.value?.sessionCode || isSameActiveSession(sessionCode));
      while (true) {
        const earlierPredecessorPromises: Promise<void>[] = [];
        for (const [otherSeq, entry] of pendingSteerClassifications.entries()) {
          if (
            otherSeq < seq &&
            entry.steerGeneration === task.steerGeneration &&
            entry.sessionCode === sessionCode &&
            entry.boundTurnId < boundTurnId
          ) {
            earlierPredecessorPromises.push(entry.promise);
          }
        }
        if (earlierPredecessorPromises.length === 0) {
          break;
        }
        const settled = await waitUntilSettledOrCancelled(earlierPredecessorPromises, canProceedBarrier);
        if (!settled) {
          throwIfFallbackGenerationFailed();
          removePendingSteer(messageId);
          return item;
        }
      }

      // 等待旧轮归类期间若同代已再次推进到更新的后继轮，跟随到该轮并保持原 seq 顺序
      if (boundTurnId !== activeTurnId && task.steerGeneration === steerGeneration) {
        const rebasedTask = { ...task, boundTurnId: activeTurnId };
        const handoff = steerFallbackHandoff;
        if (handoff?.turnId === activeTurnId && handoff.sessionCode === sessionCode) {
          const handoffPromise = new Promise<ISteerItem>((resolve, reject) => {
            handoff.tasks.push({ ...rebasedTask, resolve, reject });
          });
          claimPredecessorSlot();
          return handoffPromise;
        }
        if (hasOpenStreamForSession(sessionCode) || isWaitingForRunStart(sessionCode)) {
          return await runSteerTask(rebasedTask, claimPredecessorSlot);
        }
        const fallbackPromise = enqueueSteerFallback(rebasedTask);
        claimPredecessorSlot();
        return fallbackPromise;
      }

      // 流尚未收到 RUN_STARTED（含「请求中」尚未首包返回阶段）时先进入 UI 待插入列表，等 RUN_STARTED 后按 seq 顺序再发 chat_steer/
      while (isWaitingForRunStart(sessionCode) && boundTurnId === activeTurnId) {
        const waitPromise = waitForRunStarted(seq);
        claimPredecessorSlot();
        const waitResult = await waitPromise;
        if (waitResult === 'aborted' || boundTurnId !== activeTurnId) {
          throwIfFallbackGenerationFailed();
          removePendingSteer(messageId);
          return item;
        }
        if (waitResult === 'ended') {
          return enqueueSteerFallback(task);
        }
      }

      if (boundTurnId !== activeTurnId) {
        throwIfFallbackGenerationFailed();
        removePendingSteer(messageId);
        return item;
      }

      const activeSessionBeforeSend = mediator.session?.current?.value?.sessionCode;
      if (activeSessionBeforeSend && activeSessionBeforeSend !== sessionCode) {
        removePendingSteer(messageId);
        return item;
      }

      if (steerFallbackQueue.some(queued => queued.sessionCode === sessionCode && queued.boundTurnId === boundTurnId)) {
        const fallbackPromise = enqueueSteerFallback(task);
        claimPredecessorSlot();
        return fallbackPromise;
      }

      // 等待 RUN_STARTED 时 agent/info/ 可能才返回，发出请求前再次确认。
      if (!canSteer()) {
        removePendingSteer(messageId);
        throw new Error(STEER_BLOCKED_MESSAGE);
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
      const finishClassification = startSteerClassification(task);

      let steerError: unknown = null;
      let hasError = false;
      let keepClassificationOpen = false;
      try {
        const httpPromise = mediator.http?.agent.steer(data, url, steerConfig);
        // 已同步发出本条 HTTP 请求，可释放后继新改道的旧轮归类屏障
        claimPredecessorSlot();
        const response = await httpPromise;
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
        if (!hasError || !isSteerRunEndedError(steerError)) {
          finishClassification();
        }
      }

      if (hasError) {
        if (!isSteerRunEndedError(steerError)) {
          removePendingSteer(messageId);
          throw steerError;
        }
        try {
          const canFallback = () =>
            task.steerGeneration === steerGeneration &&
            (!mediator.session?.current?.value?.sessionCode || isSameActiveSession(sessionCode));
          if (!canFallback()) {
            throwIfFallbackGenerationFailed();
            removePendingSteer(messageId);
            return item;
          }
          // 等待同轮更早提交且仍在途的请求落定，保证后发先到 409 不抢跑乱序；同时响应取消/中止立即唤醒
          const earlierInFlight: Promise<void>[] = [];
          for (const [otherSeq, entry] of inFlightSteerRequests.entries()) {
            if (otherSeq < seq && entry.boundTurnId === boundTurnId) {
              earlierInFlight.push(entry.promise);
            }
          }
          if (earlierInFlight.length > 0) {
            const settled = await waitUntilSettledOrCancelled(earlierInFlight, canFallback);
            if (!settled) {
              throwIfFallbackGenerationFailed();
              removePendingSteer(messageId);
              return item;
            }
          }
          // 旧流未收完时等待 EOF，避免截断上一轮。若它已被同代的 409 降级轮替代，跟到后继轮。
          while (canFallback() && hasOpenStreamForSession(sessionCode) && boundTurnId === activeTurnId) {
            const reason = await waitForOpenStreamToEnd();
            if (reason !== 'finished') {
              throwIfFallbackGenerationFailed();
              removePendingSteer(messageId);
              return item;
            }
          }
          if (!canFallback()) {
            throwIfFallbackGenerationFailed();
            removePendingSteer(messageId);
            return item;
          }
          if (hasActiveHitlGate(boundTurnId) || hasActiveHitlGate(activeTurnId)) {
            removePendingSteer(messageId);
            throw new Error(STEER_HITL_BLOCKED_MESSAGE);
          }
          if (boundTurnId !== activeTurnId) {
            const rebasedTask = { ...task, boundTurnId: activeTurnId };
            if (!pendingSteers.value.some(pending => pending.messageId === messageId)) {
              pendingSteers.value = [...pendingSteers.value, item];
            }
            const handoff = steerFallbackHandoff;
            if (handoff?.turnId === activeTurnId && handoff.sessionCode === sessionCode) {
              const handoffPromise = new Promise<ISteerItem>((resolve, reject) => {
                handoff.tasks.push({ ...rebasedTask, resolve, reject });
              });
              finishClassification();
              return handoffPromise;
            }
            if (hasOpenStreamForSession(sessionCode) || isWaitingForRunStart(sessionCode)) {
              keepClassificationOpen = true;
              return await runSteerTask(rebasedTask, finishClassification);
            }
            const fallbackPromise = enqueueSteerFallback(rebasedTask);
            finishClassification();
            return fallbackPromise;
          }
          const fallbackPromise = enqueueSteerFallback(task);
          finishClassification();
          return fallbackPromise;
        } finally {
          if (!keepClassificationOpen) {
            finishClassification();
          }
        }
      }

      return item;
    } finally {
      claimPredecessorSlot();
    }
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
    if (!canSteer()) throw new Error(STEER_BLOCKED_MESSAGE);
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

    const task: ISteerExecutionTask = {
      item,
      seq: ++steerSeq,
      boundTurnId: activeTurnId,
      steerGeneration,
      sessionCode,
      content,
      property,
      model,
      resolvedReasoningEffort,
      url,
      config,
    };

    // 409 降级新轮建立期间提交的新改道指令并入同一有序交接队列，防止抢先注册 RUN_STARTED 越过更早的 409 重放
    const handoff = steerFallbackHandoff;
    if (
      handoff &&
      handoff.sessionCode === sessionCode &&
      (handoff.turnId === activeTurnId || handoff.turnId === activeTurnId + 1)
    ) {
      return new Promise<ISteerItem>((resolve, reject) => {
        handoff.tasks.push({ ...task, boundTurnId: handoff.turnId, resolve, reject });
      });
    }

    if (steerFallbackQueue.some(queued => queued.sessionCode === sessionCode && queued.boundTurnId === activeTurnId)) {
      return enqueueSteerFallback(task);
    }

    return runSteerTask(task);
  };

  const reset = (protocol: ISSEProtocol) => {
    abortChat();
    // 重置状态（保留 manualAbort=true，避免 abort 异步 onDone 误触发重连；下次 streamRequest 会复位）
    usedProtocol = protocol || new AGUIProtocol();
    info.value = null;
    observability.value = { ...CLOSED_AGENT_OBSERVABILITY };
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
    observability,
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
    getObservability,
    getLlms,
    reset,
    pollResumeSession,
    clearLongPollTimer,
    userOperationStreamRequest,
    streamRequest,
  };
};

export type IAgentModule = ReturnType<typeof useAgent>;
