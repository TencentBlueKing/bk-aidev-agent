/*
 * Tencent is pleased to support the open source community by making
 * 蓝鲸智云PaaS平台 (BlueKing PaaS) available.
 *
 * Copyright (C) 2021 THL A29 Limited, a Tencent company.  All rights reserved.
 *
 * 蓝鲸智云PaaS平台 (BlueKing PaaS) is licensed under the MIT License.
 */
import type { ComputedRef } from 'vue';

import { type Message, MessageRole } from '../../../ag-ui/types';
import { getGenerativeMessageText } from '../../../generative-ui/message';
import type { IToolBtn } from '../../../types/tool';
import { type ResolvedChatFeatures, isMessageToolEnabled } from '../../../utils/chat-features';

import type { MessageContainerProps } from './message-container.vue';

type MessageActions = Pick<
  MessageContainerProps,
  'onAgentFeedback' | 'onUserAction' | 'onUserInputConfirm' | 'onUserShortcutConfirm'
>;

/** 引用只替换含界面围栏的助手正文，保留消息标识和用于历史回放的原文。 */
export function getAgentActionMessages(tool: IToolBtn, messages: Message[]): Message[] {
  if (tool.id !== 'cite') return messages;
  return messages.map(message => {
    if (message.role !== MessageRole.Assistant) return message;
    const content = getGenerativeMessageText(message);
    return content === undefined ? message : { ...message, content };
  });
}

/** 默认消息区和完全自定义的消息插槽共享入口。回调可能被保存，执行时再读当前实例的开关。 */
export function guardMessageActions(
  props: MessageActions,
  features: ComputedRef<ResolvedChatFeatures>,
): Required<MessageActions> {
  return {
    onAgentFeedback(tool, messages, reasons, other) {
      if (!isMessageToolEnabled(features.value, 'assistant', tool)) return;
      return props.onAgentFeedback?.(tool, messages, reasons, other);
    },
    onUserAction(tool, message) {
      if (!isMessageToolEnabled(features.value, 'user', tool)) return;
      return props.onUserAction?.(tool, message);
    },
    async onUserInputConfirm(message, content, docSchema) {
      if (features.value.messageEdit) await props.onUserInputConfirm?.(message, content, docSchema);
    },
    async onUserShortcutConfirm(message, formModel) {
      if (features.value.messageEdit && features.value.shortcuts)
        await props.onUserShortcutConfirm?.(message, formModel);
    },
  };
}
