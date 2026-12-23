/*
 * Tencent is pleased to support the open source community by making
 * 蓝鲸智云PaaS平台 (BlueKing PaaS) available.
 *
 * Copyright (C) 2021 THL A29 Limited, a Tencent company.  All rights reserved.
 *
 * 蓝鲸智云PaaS平台 (BlueKing PaaS) is licensed under the MIT License.
 */

import { RenderMode } from '../common/constants';

import type { ChatFeatures, MessageSides } from '../types/features';
import type { IToolBtn } from '../types/tool';

const resolveSides = (value?: MessageSides) => ({
  user: typeof value === 'boolean' ? value : (value?.user ?? true),
  assistant: typeof value === 'boolean' ? value : (value?.assistant ?? true),
});

export type ResolvedChatFeatures = ReturnType<typeof resolveChatFeatures>;

/** 按操作而非所在工具组判断，支持把删除等按钮移动到主工具组。自定义 id 由调用方决定是否传入。 */
export function isMessageToolEnabled(features: ResolvedChatFeatures, side: 'assistant' | 'user', tool: IToolBtn): boolean {
  switch (tool.id) {
    case 'copy':
      return features.messageCopy[side];
    case 'delete':
      return features.messageDelete[side];
    case 'edit':
      return features.messageEdit;
    case 'rebuild':
      return features.messageRebuild;
    case 'fork':
      return features.sessionFork;
    case 'share':
      return features.messageShare;
    case 'like':
      return features.messageFeedback.like;
    case 'unlike':
      return features.messageFeedback.unlike;
    case 'more':
    case 'copyRequestId':
    case 'agentObservation':
      return features.messageObservability;
    default:
      return true;
  }
}

/** 在应用容器默认值时一并处理场景限制，保证工具栏、插槽和操作回调读到相同的结果。 */
export function resolveChatFeatures(features: ChatFeatures = {}, renderMode?: RenderMode) {
  const feedback = features.messageFeedback;
  const isTest = renderMode === RenderMode.Test;
  return {
    sessionSteer: features.sessionSteer ?? false,
    sessionFork: !isTest && (features.sessionFork ?? true),
    stopGeneration: features.stopGeneration ?? true,
    messageCopy: resolveSides(features.messageCopy),
    messageEdit: features.messageEdit ?? true,
    messageDelete: resolveSides(features.messageDelete),
    messageRebuild: features.messageRebuild ?? true,
    messageShare: !isTest && (features.messageShare ?? true),
    messageFeedback: {
      like: typeof feedback === 'boolean' ? feedback : (feedback?.like ?? true),
      unlike: typeof feedback === 'boolean' ? feedback : (feedback?.unlike ?? true),
    },
    fileUpload: features.fileUpload ?? false,
    modelSelector: features.modelSelector ?? true,
    shortcuts: features.shortcuts ?? true,
    promptMenu: features.promptMenu ?? true,
    messageCollapse: features.messageCollapse ?? true,
    messageMinimap: features.messageMinimap ?? true,
    messageObservability: features.messageObservability ?? false,
  } satisfies Required<ChatFeatures>;
}
