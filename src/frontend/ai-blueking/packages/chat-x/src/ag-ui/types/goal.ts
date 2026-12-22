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

import type { MessageContentType } from './constants';
import type { ActivityMessage } from './messages';

export type GoalActivityMessage = ActivityMessage & {
  activityType: MessageContentType.Goal;
  content: GoalContent;
};

/** v3.3 会话详情中的 session_property.goal_info。即使没有活动流，也能恢复当前目标。 */
export interface GoalInfo extends Pick<GoalContent, 'goal_content' | 'goal_id' | 'goal_status' | 'goal_version' | 'source_message_id'> {
  run_id: string;
}

/** 由使用方在当前页面投影的摘要。messageId 是本地渲染键，不用作真实任务卡 ID。 */
export type GoalInfoMessage = ActivityMessage & {
  activityType: MessageContentType.Goal;
  content: GoalInfo;
};

export type GoalMessage = GoalActivityMessage | GoalInfoMessage;

/** GOAL 每次下发完整快照，同一正文版本内仅 revision 递增。 */
export interface GoalContent {
  /** 空字符串表示普通对话拆出的任务组，不能开启目标模式。 */
  goal_content: string;
  goal_id: string;
  goal_status: GoalStatus;
  goal_version: number;
  reason?: 'mode_cancelled' | 'removed' | 'revised';
  revision: number;
  source_message_id: string;
  tasks: GoalTask[];
}

export type GoalStatus = 'cancelled' | 'completed' | 'failed' | 'paused' | 'running';

export type GoalStepStatus = 'pending' | 'skipped' | GoalStatus;

export interface GoalTask {
  active_form?: string;
  blocked_by?: string[];
  description: string;
  owner?: string;
  status: GoalStepStatus;
  subject: string;
  task_id: string;
}
