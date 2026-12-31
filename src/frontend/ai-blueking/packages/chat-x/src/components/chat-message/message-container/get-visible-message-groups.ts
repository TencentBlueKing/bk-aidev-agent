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
import { MessageContentType, MessageRole, MessageStatus } from '../../../ag-ui/types';
import { LOADING_MESSAGE_ID, RenderMode } from '../../../common';
import { isMessageGenerating } from '../message-process/message-process-status';

import type { MessageGroup } from '../../../composables';

/** 消息列表和定位器共用同一套加载提示可见性规则。 */
export const getVisibleMessageGroups = (groups: MessageGroup[], renderMode?: RenderMode, status?: MessageStatus) => {
  if (renderMode === RenderMode.Share) return groups.filter(group => group.type !== MessageRole.Loading);
  if (status === undefined || isMessageGenerating(status)) return groups;

  // 兼容外部传入的旧分组：宿主已确认结束时，不展示残留的首包占位或未结束的初始化进度。
  const last = groups.at(-1);
  const progress = last?.type === MessageRole.Loading ? last.messages[0] : undefined;
  if (progress?.role === MessageRole.Loading && progress.id === LOADING_MESSAGE_ID) return groups.slice(0, -1);
  if (
    progress?.role === MessageRole.Activity &&
    progress.activityType === MessageContentType.RunInitialization &&
    (progress.status === MessageStatus.Streaming || progress.status === MessageStatus.Pending)
  ) {
    return groups.slice(0, -1);
  }
  return groups;
};
