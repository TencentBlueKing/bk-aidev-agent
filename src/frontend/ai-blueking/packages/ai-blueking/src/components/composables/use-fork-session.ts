/*
 * Tencent is pleased to support the open source community by making
 * 蓝鲸智云PaaS平台 (BlueKing PaaS) available.
 *
 * Copyright (C) 2021 THL A29 Limited, a Tencent company.  All rights reserved.
 *
 * 蓝鲸智云PaaS平台 (BlueKing PaaS) is licensed under the MIT License.
 */

import type { Ref } from 'vue';

import { isAgentCapabilityEnabled } from '@blueking/chat-helper';

import type { SessionBusinessManager } from '../../manager/business/session-business-manager';
import type { IChatHelper } from '../../types';
import type { ChatBotEmitFn } from './use-chatbot-init';
import type { ReportChatBotError } from './use-error-reporter';
import type { IMessage } from '@blueking/chat-helper';
import type { Message, MessageForkInfo } from '@blueking/chat-x';

export interface UseForkSessionParams {
  chatHelper: Ref<IChatHelper | null>;
  clearCite: () => void;
  emit: ChatBotEmitFn;
  exitShareMode: () => void;
  reportError: ReportChatBotError;
  sessionBusinessManager: Ref<null | SessionBusinessManager>;
}

export interface UseForkSessionReturn {
  forkFromMessages: (messages: Message[]) => Promise<void>;
  handleForkSourceClick: (forkInfo: MessageForkInfo) => Promise<void>;
}

export function useForkSession(params: UseForkSessionParams): UseForkSessionReturn {
  const { emit, chatHelper, sessionBusinessManager, reportError, exitShareMode, clearCite } = params;

  const forkFromMessages = async (messages: Message[]) => {
    const manager = sessionBusinessManager.value;
    const helper = chatHelper.value;
    if (!manager || !helper) {
      console.error('[ChatBot] Cannot fork session: not initialized');
      return;
    }

    const sourceCode = manager.currentSession.value?.sessionCode;
    const canFork = () =>
      chatHelper.value === helper &&
      sessionBusinessManager.value === manager &&
      manager.currentSession.value?.sessionCode === sourceCode &&
      isAgentCapabilityEnabled(helper.agent.info.value, 'sessionFork');
    if (!sourceCode || !canFork()) return;

    try {
      const contentId = await manager.getForkContentId(messages as unknown as IMessage[]);
      // 补查持久化 ID 期间可能切换会话或收到新的 agent/info，失效时保留当前界面。
      if (!canFork()) return;
      if (contentId === undefined) {
        console.error('[ChatBot] Cannot fork session: no persisted content id');
        return;
      }
      exitShareMode();
      clearCite();
      const forked = await manager.forkSession(contentId);
      if (sessionBusinessManager.value === manager && chatHelper.value === helper) {
        emit('session-switched', forked);
      }
    } catch (error) {
      reportError(error, 'Failed to fork session');
    }
  };

  const handleForkSourceClick = async (forkInfo: MessageForkInfo) => {
    if (!sessionBusinessManager.value) {
      console.error('[ChatBot] Cannot open fork source: sessionBusinessManager not initialized');
      return;
    }

    if (!forkInfo?.source_session_code) {
      console.error('[ChatBot] Cannot open fork source: missing source_session_code');
      return;
    }

    try {
      exitShareMode();
      clearCite();
      await sessionBusinessManager.value.openForkSource(forkInfo.source_session_code);
      emit('session-switched', sessionBusinessManager.value.currentSession.value);
    } catch (error) {
      reportError(error, 'Failed to open fork source session');
    }
  };

  return {
    forkFromMessages,
    handleForkSourceClick,
  };
}
