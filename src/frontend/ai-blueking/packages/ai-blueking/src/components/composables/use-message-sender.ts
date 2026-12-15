/*
 * Tencent is pleased to support the open source community by making
 * 蓝鲸智云PaaS平台 (BlueKing PaaS) available.
 *
 * Copyright (C) 2021 THL A29 Limited, a Tencent company.  All rights reserved.
 *
 * 蓝鲸智云PaaS平台 (BlueKing PaaS) is licensed under the MIT License.
 */

import { computed, shallowRef, watch } from 'vue';
import type { ComputedRef, Ref, ShallowRef } from 'vue';

import { hasPendingHitlInterrupt } from '@blueking/chat-helper';

import { applyRequestOptionsContext, buildDocSchemaPayload } from '../../utils';
import type { ChatBusinessManager } from '../../manager/business/chat-business-manager';
import type { IChatHelper, IRequestOptions } from '../../types';
import type { ChatBotEmitFn } from './use-chatbot-init';
import type { ReportChatBotError } from './use-error-reporter';
import type { IUploadFileResult, IUserMessage } from '@blueking/chat-helper';
import type { Interrupt, InterruptResume, OnArtifactClick, TagSchema, UploadFile, UserMessage } from '@blueking/chat-x';

import type { UseInterruptResumeReturn } from './use-interrupt-resume';

export interface UseMessageSenderParams {
  chatBusinessManager: Ref<ChatBusinessManager | null>;
  chatHelper: Ref<IChatHelper | null>;
  emit: ChatBotEmitFn;
  /** 是否开启生成中 Agent Steering（默认 true） */
  enableSteer?: () => boolean;
  /** 返回最新 requestOptions 的 getter（每次调用时读取，确保响应式） */
  getRequestOptions?: () => IRequestOptions | undefined;
  reportError: ReportChatBotError;
  resumeUserQuestionWithInput?: UseInterruptResumeReturn['resumeUserQuestionWithInput'];
  selectedShortcut: Ref<null | { id?: string }>;
}

interface FailedSteer {
  content: UserMessage['content'];
  messageId: string;
  retry: () => Promise<void>;
  dismiss: () => void;
}

export interface UseMessageSenderReturn {
  isSteerEnabled: ComputedRef<boolean>;
  failedSteers: ComputedRef<FailedSteer[]>;
  cite: Ref<string>;
  userInput: ShallowRef<string | TagSchema>;
  doSendMessage: (message: IUserMessage['content'], options?: { property?: Record<string, unknown> }) => Promise<void>;
  handleSendMessage: (
    content: UserMessage['content'],
    docSchema: TagSchema,
    options?: { interrupt?: Interrupt; payload?: InterruptResume },
  ) => Promise<void>;
  handleArtifactClick: OnArtifactClick;
  handleDeleteFile: (file: Partial<UploadFile>) => Promise<void>;
  handleStopSending: () => Promise<void>;
  handleUpdateModelValue: (value: string | TagSchema) => void;
  handleUpload: (files: File[]) => Promise<IUploadFileResult[]>;
  handleUploadFilesChange: (files: Partial<UploadFile>[]) => void;
  /** 替换整个输入框。结构化文档会克隆后再写入，避免 shallowRef 吃掉同一引用上的后续修改。 */
  setInputContent: (value: string | TagSchema) => void;
  stopGeneration: () => Promise<void>;
}

export function useMessageSender(params: UseMessageSenderParams): UseMessageSenderReturn {
  const {
    emit,
    enableSteer,
    chatHelper,
    chatBusinessManager,
    getRequestOptions,
    reportError,
    resumeUserQuestionWithInput,
    selectedShortcut,
  } = params;

  const userInput = shallowRef<string | TagSchema>([[]]);
  const cite = shallowRef('');
  // info 可能在生成中才返回，输入框、提交和重试都应读取最新的智能体类型。
  const isFlowAgent = computed(() => chatHelper.value?.agent?.info?.value?.agentType === 'flow');
  const isSteerEnabled = computed(() => !isFlowAgent.value && (enableSteer?.() ?? true));
  const getSessionCode = () => chatHelper.value?.session.current?.value?.sessionCode;
  const failedSteerEntries = shallowRef<Array<FailedSteer & { helper: IChatHelper; sessionCode: string }>>([]);
  const failedSteers = computed(() => {
    // 非 flow 手动关闭改道时仍可在生成结束后重试已有的失败消息。
    if (isFlowAgent.value) return [];
    return failedSteerEntries.value.filter(
      entry => entry.helper === chatHelper.value && entry.sessionCode === getSessionCode(),
    );
  });
  let failedSteerSeq = 0;
  let draftVersion = 0;
  let helperLifecycleVersion = 0;
  const sessionLifecycleVersions = new Map<string, number>();

  const getSessionLifecycleKey = (sessionCode: string) => `${helperLifecycleVersion}:${sessionCode}`;
  const getSessionRevision = (sessionCode: string): number =>
    sessionLifecycleVersions.get(getSessionLifecycleKey(sessionCode)) ?? 0;

  const invalidateSessionFailedSteers = (sessionCode?: string) => {
    if (!sessionCode) {
      return;
    }
    const key = getSessionLifecycleKey(sessionCode);
    sessionLifecycleVersions.set(key, (sessionLifecycleVersions.get(key) ?? 0) + 1);
    if (failedSteerEntries.value.some(entry => entry.sessionCode === sessionCode)) {
      failedSteerEntries.value = failedSteerEntries.value.filter(entry => entry.sessionCode !== sessionCode);
    }
  };

  const invalidateAllFailedSteers = () => {
    helperLifecycleVersion += 1;
    sessionLifecycleVersions.clear();
    if (failedSteerEntries.value.length > 0) {
      failedSteerEntries.value = [];
    }
  };

  const bumpDraftVersion = () => {
    draftVersion += 1;
  };

  watch(
    [userInput, cite, chatHelper, getSessionCode],
    () => {
      bumpDraftVersion();
    },
    { flush: 'sync' },
  );

  // 替换 chatHelper 实例：立即清理旧 helper 残留失败条目并递增代次，阻断在途迟到失败回写
  watch(
    chatHelper,
    (nextHelper, prevHelper) => {
      if (nextHelper !== prevHelper) {
        invalidateAllFailedSteers();
      }
    },
    { flush: 'sync' },
  );

  // 同一 helper 原地 reset（session.reset()）：立即清空全部失败条目并递增代次
  watch(
    () => chatHelper.value?.session?.resetRevision?.value,
    (nextRev, prevRev) => {
      if (prevRev !== undefined && nextRev !== prevRev) {
        invalidateAllFailedSteers();
      }
    },
    { flush: 'sync' },
  );

  // 清空会话历史（message.clearMessages() 带明确目标 sessionCode；message.reset() 为 null 代表全局）
  watch(
    () => chatHelper.value?.message?.clearedMessagesEvent?.value?.seq,
    (nextSeq, prevSeq) => {
      if (prevSeq === undefined || nextSeq === prevSeq) {
        return;
      }
      const event = chatHelper.value?.message?.clearedMessagesEvent?.value;
      if (event?.sessionCode) {
        invalidateSessionFailedSteers(event.sessionCode);
      } else {
        invalidateAllFailedSteers();
      }
    },
    { flush: 'sync' },
  );

  // 兼容仅暴露旧版 clearRevision（未提供 clearedMessagesEvent）的外部/测试 helper
  watch(
    () => chatHelper.value?.message?.clearRevision?.value,
    (nextRev, prevRev) => {
      if (chatHelper.value?.message?.clearedMessagesEvent) {
        return;
      }
      if (prevRev !== undefined && nextRev !== prevRev) {
        const code = getSessionCode();
        if (code) {
          invalidateSessionFailedSteers(code);
        } else {
          invalidateAllFailedSteers();
        }
      }
    },
    { flush: 'sync' },
  );

  // 显式删除会话（deleteSession / batchDeleteSessions）：仅依据显式删除事件清理，不靠分页列表子集推测
  watch(
    () => chatHelper.value?.session?.deletedSessionsEvent?.value?.seq,
    (nextSeq, prevSeq) => {
      if (prevSeq === undefined || nextSeq === prevSeq) {
        return;
      }
      const deletedCodes = chatHelper.value?.session?.deletedSessionsEvent?.value?.sessionCodes ?? [];
      deletedCodes.forEach(code => invalidateSessionFailedSteers(code));
    },
    { flush: 'sync' },
  );

  // 兜底感知当前会话原地清空历史（同一 session 内 message.list 由非空变空），不误伤活会话切换
  let lastObservedHelper: IChatHelper | null = chatHelper.value;
  let lastObservedSessionCode: string | undefined = getSessionCode();
  let lastObservedListRef: unknown = chatHelper.value?.message?.list?.value;
  let sessionHadMessagesInVisit = (chatHelper.value?.message?.list?.value?.length ?? 0) > 0;
  watch(
    () => [
      chatHelper.value,
      getSessionCode(),
      chatHelper.value?.message?.list?.value,
      chatHelper.value?.message?.list?.value?.length ?? 0,
    ] as const,
    ([helper, sessionCode, listRef, messageCount]) => {
      const sameHelper = helper === lastObservedHelper;
      const sameSession = Boolean(sessionCode) && sessionCode === lastObservedSessionCode;
      if (!sameHelper) {
        lastObservedHelper = helper;
        lastObservedSessionCode = sessionCode;
        lastObservedListRef = listRef;
        sessionHadMessagesInVisit = messageCount > 0;
        return;
      }
      if (!sameSession) {
        // 离开会话或切换到新会话（含清空 current.value = null）
        if (!sessionCode && lastObservedSessionCode) {
          const listEmpty = (helper?.session?.list?.value?.length ?? 0) === 0;
          if (listEmpty) {
            invalidateAllFailedSteers();
          } else {
            invalidateSessionFailedSteers(lastObservedSessionCode);
          }
        }
        lastObservedSessionCode = sessionCode;
        lastObservedListRef = listRef;
        // 切会话瞬间 list 可能尚未刷新，等本会话实际加载/写入非空列表后再标记
        sessionHadMessagesInVisit = false;
        return;
      }
      if (messageCount > 0) {
        // 仅当列表确实属于当前会话或已变化时标记本访问周期存在消息
        if (listRef !== lastObservedListRef || sessionHadMessagesInVisit || messageCount > 0) {
          sessionHadMessagesInVisit = true;
        }
      } else if (sessionHadMessagesInVisit) {
        // 仅当 helper 未提供权威 clearedMessagesEvent（旧版/自定义 mock helper）时，才启用列表变空启发式兜底；
        // 有权威事件时由 clearedMessagesEvent 驱动，避免乐观清空后接口失败回滚却误丢失败改道条目。
        if (!helper?.message?.clearedMessagesEvent) {
          invalidateSessionFailedSteers(sessionCode);
        }
        sessionHadMessagesInVisit = false;
      }
      lastObservedListRef = listRef;
    },
    { flush: 'sync' },
  );

  // 引用绑定当前会话：切换/新建会话后不应把旧会话的引用带到新对话
  watch(
    () => chatHelper.value?.session.current?.value?.sessionCode,
    (newCode, oldCode) => {
      if (oldCode && oldCode !== newCode) {
        cite.value = '';
      }
    },
  );

  const handleUpdateModelValue = (value: string | TagSchema) => {
    userInput.value = value;
  };

  const handleUploadFilesChange = (_files: Partial<UploadFile>[]) => {
    bumpDraftVersion();
  };

  const cloneInputContent = (value: string | TagSchema): string | TagSchema => {
    if (typeof value === 'string') {
      return value;
    }
    return value.map(line =>
      line.map(node => {
        if (node.type === 'text') {
          return { type: 'text' as const, text: node.text };
        }
        return { type: 'tag' as const, data: { ...node.data } };
      }),
    );
  };

  /**
   * 整篇替换输入框。不发送、不清引用。
   * 每次都写入新数组，调用方改完同一个文档再调一次也能更新。
   */
  const setInputContent = (value: string | TagSchema) => {
    userInput.value = cloneInputContent(value);
  };

  /** 上传未完成时点了取消：等回包拿到 path 再 DELETE */
  const pendingDeleteFiles = new Set<File>();

  const getUploadResultPath = (item?: IUploadFileResult): string | undefined => {
    if (!item) {
      return undefined;
    }
    if ('path' in item && item.path) {
      return item.path;
    }
    if ('id' in item && item.id) {
      return item.id;
    }
    return undefined;
  };

  const deleteRemotePvFile = async (sessionCode: string, path: string): Promise<void> => {
    try {
      await chatHelper.value!.session.deletePvFile(sessionCode, path);
    } catch (error) {
      reportError(error, 'Failed to delete uploaded file');
    }
  };

  const deleteCancelledUploads = (sessionCode: string, files: File[], results: IUploadFileResult[]): void => {
    files.forEach((file, index) => {
      if (!pendingDeleteFiles.has(file)) {
        return;
      }
      pendingDeleteFiles.delete(file);
      const path = getUploadResultPath(results[index]);
      if (path) {
        void deleteRemotePvFile(sessionCode, path);
      }
    });
  };

  /**
   * 内部发送消息的核心方法
   */
  const doSendMessage = async (
    message: IUserMessage['content'],
    options: { property?: Record<string, unknown> } = {},
  ) => {
    if (!chatBusinessManager.value || !chatHelper.value) {
      throw new Error('[ChatBot] Cannot send message: chatBusinessManager not initialized');
    }

    const sessionCode = chatHelper.value.session.current?.value?.sessionCode;
    if (!sessionCode) {
      throw new Error('[ChatBot] Cannot send message: no active session');
    }

    // 清空输入框和引用
    userInput.value = [[]];
    cite.value = '';

    // 通知外部
    const messageText = typeof message === 'string' ? message : '';
    emit('send-message', messageText);

    // 合并 requestOptions.context 到 property.extra.context
    const mergedProperty = applyRequestOptionsContext(options.property, getRequestOptions);

    // 发送消息
    await chatBusinessManager.value.sendMessage(message, sessionCode, {
      ...options,
      ...(mergedProperty ? { property: mergedProperty } : {}),
    });
  };

  /**
   * 处理文件上传。一次选择多个文件时走 session.uploadFiles，由底层决定批量或逐个请求。
   * 单条失败不抛错，交给 ChatInput 按项标记 Error。
   */
  const handleUpload = async (files: File[]): Promise<IUploadFileResult[]> => {
    if (files.length > 0) {
      bumpDraftVersion();
    }
    const sessionCode = chatHelper.value?.session.current?.value?.sessionCode;
    if (!sessionCode) {
      throw new Error('[ChatBot] Cannot upload: no active session');
    }

    try {
      const results = await chatHelper.value!.session.uploadFiles(sessionCode, files);
      if (!results?.length) {
        throw new Error('[ChatBot] Upload failed: empty response');
      }
      deleteCancelledUploads(sessionCode, files, results);
      return results;
    } catch (error) {
      files.forEach(file => pendingDeleteFiles.delete(file));
      throw error;
    }
  };

  const handleArtifactClick: OnArtifactClick = async file => {
    const sessionCode = chatHelper.value?.session.current?.value?.sessionCode;
    if (!sessionCode) {
      throw new Error('[ChatBot] Cannot resolve artifact URL: no active session');
    }

    const result = await chatHelper.value!.session.getPvFileDownloadUrl(sessionCode, file.outputId);
    return {
      download_url: result?.download_url,
      preview_url: result?.preview_url,
    };
  };

  /**
   * 取消输入框未发送附件。UI 已立即移除，失败不恢复。
   * 已有 PV path 立即 DELETE；上传中尚无 path 则记下 File，等 upload 回包再删。
   */
  const handleDeleteFile = async (file: Partial<UploadFile>): Promise<void> => {
    bumpDraftVersion();
    const path = file.outputId || file.id;
    if (file.file && !path) {
      pendingDeleteFiles.add(file.file);
      return;
    }
    if (file.file) {
      pendingDeleteFiles.delete(file.file);
    }

    const sessionCode = chatHelper.value?.session.current?.value?.sessionCode;
    if (!path || !sessionCode) {
      return;
    }

    await deleteRemotePvFile(sessionCode, path);
  };

  const isEmptyInput = (value: string | TagSchema): boolean => {
    if (typeof value === 'string') {
      return value.trim() === '';
    }
    return value.every(line => line.length === 0 || line.every(node => node.type === 'text' && node.text.trim() === ''));
  };

  const keepFailedSteer = (
    helper: IChatHelper,
    sessionCode: string,
    capturedHelperVersion: number,
    capturedSessionRevision: number,
    content: UserMessage['content'],
    property?: IUserMessage['property'],
  ) => {
    if (
      isFlowAgent.value ||
      chatHelper.value !== helper ||
      capturedHelperVersion !== helperLifecycleVersion ||
      capturedSessionRevision !== getSessionRevision(sessionCode)
    ) {
      return;
    }
    const messageId = `failed-steer-${++failedSteerSeq}`;
    let retrying = false;
    const dismiss = () => {
      failedSteerEntries.value = failedSteerEntries.value.filter(entry => entry.messageId !== messageId);
    };
    const retry = async () => {
      const manager = chatBusinessManager.value;
      const isStale =
        chatHelper.value !== helper ||
        capturedHelperVersion !== helperLifecycleVersion ||
        capturedSessionRevision !== getSessionRevision(sessionCode);
      if (isStale) {
        dismiss();
        return;
      }
      if (retrying || !manager || sessionCode !== getSessionCode()) {
        return;
      }
      if (isFlowAgent.value || (helper.agent.isChatting.value && !isSteerEnabled.value)) {
        return;
      }
      retrying = true;
      try {
        const message = content as IUserMessage['content'];
        const options = property ? { property } : {};
        if (helper.agent.isChatting.value) {
          await manager.steerMessage(message, sessionCode, options);
        } else {
          emit('send-message', typeof content === 'string' ? content : '');
          await manager.sendMessage(message, sessionCode, options);
        }
        dismiss();
      } catch (error) {
        reportError(error, 'Failed to retry steer message');
      } finally {
        retrying = false;
      }
    };
    failedSteerEntries.value = [...failedSteerEntries.value, { helper, sessionCode, messageId, content, retry, dismiss }];
  };

  /**
   * 处理发送消息
   */
  const handleSendMessage = async (
    content: UserMessage['content'],
    docSchema: TagSchema,
    options?: { interrupt?: Interrupt; payload?: InterruptResume },
  ) => {
    try {
      if (options?.payload && resumeUserQuestionWithInput) {
        userInput.value = [[]];
        cite.value = '';
        await resumeUserQuestionWithInput(content, options);
        return;
      }

      const helper = chatHelper.value;
      // flow 生成中仅允许停止，避免残留的发送事件另起一轮普通对话。
      if (isFlowAgent.value && helper?.agent?.isChatting?.value) return;

      const extra: Record<string, unknown> = {};
      if (cite.value) extra.cite = cite.value;
      if (selectedShortcut.value) extra.command = selectedShortcut.value.id;
      // 不再写 extra.resources —— 新协议统一走 property.docSchema

      // 上传文件的 artifact 标签由 chat-x 在发送前注入进 docSchema，这里只透传
      const docSchemaPayload = buildDocSchemaPayload(docSchema);
      const property = {
        ...(Object.keys(extra).length ? { extra } : {}),
        ...(docSchemaPayload ? { docSchema: docSchemaPayload } : {}),
      };

      // 生成中（含「请求中」尚未首包返回阶段）且开启 steer 时，改为提交改道指令（chat_steer/）；失败回填输入框
      // agent.isChatting 已覆盖 chat() 保存消息 → streamRequest → 流式收尾/停止的全程，避免误读未复位的 manager 状态
      if (isSteerEnabled.value && helper?.agent?.isChatting?.value) {
        if (!chatBusinessManager.value) {
          throw new Error('[ChatBot] Cannot steer message: chatBusinessManager not initialized');
        }
        const sessionCode = getSessionCode();
        if (!sessionCode) {
          throw new Error('[ChatBot] Cannot steer message: no active session');
        }

        const prevInput = cloneInputContent(userInput.value);
        const prevCite = cite.value;
        const fallbackRestoreInput = isEmptyInput(prevInput)
          ? !isEmptyInput(docSchema)
            ? cloneInputContent(docSchema)
            : typeof content === 'string'
              ? content
              : prevInput
          : prevInput;

        userInput.value = [[]];
        cite.value = '';
        const submittedDraftVersion = draftVersion;
        const submittedHelperVersion = helperLifecycleVersion;
        const submittedSessionRevision = getSessionRevision(sessionCode);

        const mergedProperty = applyRequestOptionsContext(
          Object.keys(property).length ? property : undefined,
          getRequestOptions,
        );
        try {
          await chatBusinessManager.value.steerMessage(
            content as IUserMessage['content'],
            sessionCode,
            mergedProperty ? { property: mergedProperty } : {},
          );
        } catch (error) {
          const isStillLiveSession =
            chatHelper.value === helper &&
            submittedHelperVersion === helperLifecycleVersion &&
            submittedSessionRevision === getSessionRevision(sessionCode);
          if (isStillLiveSession) {
            const hitlGateActive = hasPendingHitlInterrupt(helper.message?.list?.value);
            if (submittedDraftVersion === draftVersion && typeof content === 'string' && !hitlGateActive) {
              setInputContent(fallbackRestoreInput);
              cite.value = prevCite;
            } else {
              // 附件不在编辑器文档中，或草稿已变/存在活跃 HITL 门控，保留完整请求，重试时不触碰当前草稿。
              keepFailedSteer(
                helper,
                sessionCode,
                submittedHelperVersion,
                submittedSessionRevision,
                content,
                mergedProperty,
              );
            }
          }
          reportError(error, 'Failed to steer message');
        }
        return;
      }

      await doSendMessage(content as IUserMessage['content'], Object.keys(property).length ? { property } : {});
    } catch (error) {
      reportError(error, 'Failed to send message');
    }
  };

  /**
   * 处理停止发送
   */
  const handleStopSending = async () => {
    await stopGeneration();
  };

  const stopGeneration = async () => {
    if (!chatBusinessManager.value) {
      console.error('[ChatBot] Cannot stop generation: chatBusinessManager not initialized');
      return;
    }
    try {
      await chatBusinessManager.value.stopGeneration();
      emit('stop');
    } catch (error) {
      reportError(error, 'Failed to stop generation');
    }
  };

  return {
    isSteerEnabled,
    failedSteers,
    userInput,
    cite,
    handleUpdateModelValue,
    setInputContent,
    doSendMessage,
    handleSendMessage,
    handleArtifactClick,
    handleDeleteFile,
    handleUpload,
    handleUploadFilesChange,
    handleStopSending,
    stopGeneration,
  };
}
