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
/** 仅供 Playground 演示使用方如何处理 v3.3，组件只接收归并后的 Message。 */
import type { GoalContent } from '../../src/ag-ui/types';
import type { GoalDraft } from '../../src/types';

export type { GoalInfo } from '../../src/ag-ui/types';

export interface GoalActivitySnapshot {
  activityType: 'GOAL';
  content: GoalContent;
  messageId: string;
  replace: true;
  type: 'ACTIVITY_SNAPSHOT';
}

export type GoalControl = {
  command_id: string;
  expected_goal_version: number;
  goal_id: string;
  sessionCode: string;
} & (
  | { action: 'cancel_goal' | 'pause_goal'; kind: 'stop'; run_id: string }
  | { goal_action: 'continue' | 'retry'; kind: 'recover'; previous_run_id: string }
);

export interface GoalEditBinding {
  goal_id: string;
  expected_goal_version: number;
  previous_run_id: string;
}

export type GoalStop = Extract<GoalControl, { kind: 'stop' }>;
export type GoalRecover = Extract<GoalControl, { kind: 'recover' }>;

/** HTTP 成功回执不携带任务快照。started / resumed 表示使用方已收到新执行的 SSE。 */
export type GoalReceipt =
  | { command_id: string; goal_id: string; goal_status: 'cancelled' | 'paused'; goal_version: number; session_code: string; status: 'applied' }
  | { command_id: string; goal_id: string; goal_version: number; status: 'applied' }
  | { command_id: string; goal_id: string; session_code: string; status: 'accepted' }
  | { code?: string; message: string; savedMessageId?: string; status: 'rejected' | 'unknown' }
  | { command_id: string; runId: string; status: 'resumed' }
  | { message_id: string; session_code: string; status: 'applied' | 'published' | 'unchanged' }
  | { savedMessageId: string; sessionCode: string; status: 'started' };

export type GoalRequest = GoalControl | GoalStart | GoalSteer;

export interface GoalStart {
  draft: GoalDraft;
  /** 省略为普通发送。只有暂停后修改全文才携带 edit，运行中的编辑使用 steer。 */
  goal_mode?: 'cancel' | 'enable';
  edit?: GoalEditBinding;
  kind: 'start';
  /** 仅标识本次输入已保存，重试启动时不会作为参数重复提交。 */
  savedMessageId?: string;
  sessionCode: null | string;
}

export interface GoalSteer {
  goal_id: string;
  goal_mode: 'cancel' | 'enable';
  input: string;
  kind: 'steer';
  message_id: string;
  sessionCode: string;
}

export type SendRequest = (request: GoalRequest) => Promise<GoalReceipt>;
