/*
 * Tencent is pleased to support the open source community by making
 * 蓝鲸智云PaaS平台 (BlueKing PaaS) available.
 *
 * Copyright (C) 2021 THL A29 Limited, a Tencent company.  All rights reserved.
 *
 * 蓝鲸智云PaaS平台 (BlueKing PaaS) is licensed under the MIT License.
 */

import { MessageStatus } from '../../ag-ui/types';

/** 生成期间，普通补充和目标操作各自判断是否允许提交。 */
export const GENERATING_MESSAGE_STATUSES: readonly MessageStatus[] = [
  MessageStatus.Pending,
  MessageStatus.Streaming,
  MessageStatus.Fetching,
];

/** 请求停止期间始终禁止提交。 */
export const STOP_MESSAGE_STATUSES: readonly MessageStatus[] = [
  ...GENERATING_MESSAGE_STATUSES,
  MessageStatus.StopLoading,
];

/** 普通表单和失败引导的重试遵守普通消息的发送限制。 */
export const isComposerSendBlocked = ({
  messageStatus,
  sessionSteer = false,
}: {
  messageStatus?: MessageStatus;
  sessionSteer?: boolean;
}): boolean => {
  if (messageStatus === MessageStatus.Disabled || messageStatus === MessageStatus.StopLoading) {
    return true;
  }
  if (messageStatus && GENERATING_MESSAGE_STATUSES.includes(messageStatus)) {
    return !sessionSteer;
  }
  return false;
};
