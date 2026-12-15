/*
 * Tencent is pleased to support the open source community by making
 * 蓝鲸智云PaaS平台 (BlueKing PaaS) available.
 *
 * Copyright (C) 2021 THL A29 Limited, a Tencent company.  All rights reserved.
 *
 * 蓝鲸智云PaaS平台 (BlueKing PaaS) is licensed under the MIT License.
 */

import { MessageStatus } from '../../ag-ui/types';

/** 输入框保持停止态（不可直接普通发送）的消息状态集合 */
export const STOP_MESSAGE_STATUSES: readonly MessageStatus[] = [
  MessageStatus.Pending,
  MessageStatus.Streaming,
  MessageStatus.Fetching,
  MessageStatus.StopLoading,
];

/** sendWhileStreaming 开启时允许输入内容后提交改道（Steer）的生成中状态集合 */
export const STEERABLE_MESSAGE_STATUSES: readonly MessageStatus[] = [
  MessageStatus.Pending,
  MessageStatus.Streaming,
  MessageStatus.Fetching,
];

/**
 * 判断非空输入或失败改道条目在当前消息状态与 sendWhileStreaming 开关下是否被禁止提交。
 * ChatInput 与 ChatContainer（SteerPendingList 重试按钮）共用此门控规则。
 */
export const isComposerSendBlocked = ({
  messageStatus,
  sendWhileStreaming = false,
}: {
  messageStatus?: MessageStatus;
  sendWhileStreaming?: boolean;
}): boolean => {
  if (messageStatus === MessageStatus.Disabled || messageStatus === MessageStatus.StopLoading) {
    return true;
  }
  if (messageStatus && STEERABLE_MESSAGE_STATUSES.includes(messageStatus)) {
    return !sendWhileStreaming;
  }
  return false;
};
