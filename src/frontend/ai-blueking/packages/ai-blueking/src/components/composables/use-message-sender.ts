/*
 * Tencent is pleased to support the open source community by making
 * 蓝鲸智云PaaS平台 (BlueKing PaaS) available.
 *
 * Copyright (C) 2021 THL A29 Limited, a Tencent company.  All rights reserved.
 *
 * 蓝鲸智云PaaS平台 (BlueKing PaaS) is licensed under the MIT License.
 */

import { shallowRef, watch } from 'vue';
import type { Ref, ShallowRef } from 'vue';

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

export interface UseMessageSenderReturn {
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
      const isSteerEnabled = enableSteer ? enableSteer() : true;
      if (isSteerEnabled && chatHelper.value?.agent?.isChatting?.value) {
        if (!chatBusinessManager.value) {
          throw new Error('[ChatBot] Cannot steer message: chatBusinessManager not initialized');
        }
        const sessionCode = chatHelper.value.session.current?.value?.sessionCode;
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
          setInputContent(fallbackRestoreInput);
          if (prevCite) {
            cite.value = prevCite;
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
    userInput,
    cite,
    handleUpdateModelValue,
    setInputContent,
    doSendMessage,
    handleSendMessage,
    handleArtifactClick,
    handleDeleteFile,
    handleUpload,
    handleStopSending,
    stopGeneration,
  };
}
