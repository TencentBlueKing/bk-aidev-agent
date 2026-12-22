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
import type { GoalContent, GoalInfo } from '../../ag-ui/types';

export type GoalProgressState = ReturnType<typeof selectGoalProgress>;

/** 串行执行下未开始的 pending 不能算当前步。版本重规划后按最新数组的位置重新计数。 */
export function selectGoalProgress(content: GoalContent | GoalInfo, hasOpenInterrupt = false) {
  const { goal_status } = content;
  const tasks = 'tasks' in content ? content.tasks : [];
  const visible = goal_status === 'running' || goal_status === 'paused';
  let index = visible ? tasks.findIndex(task => task.status === 'running') : -1;
  if (visible && index < 0) {
    for (let i = tasks.length - 1; i >= 0; i--) {
      if (tasks[i].status === 'paused') {
        index = i;
        break;
      }
    }
  }
  return {
    total: tasks.length,
    current: index < 0 ? null : index + 1,
    currentTaskId: tasks[index]?.task_id ?? null,
    waiting: goal_status === 'paused' && hasOpenInterrupt,
  };
}
