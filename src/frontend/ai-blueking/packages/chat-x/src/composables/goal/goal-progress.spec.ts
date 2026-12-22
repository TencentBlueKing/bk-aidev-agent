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
import { describe, expect, it } from 'vitest';

import { selectGoalProgress } from './goal-progress';

import type { GoalContent, GoalStepStatus } from '../../ag-ui/types';

const content = (statuses: GoalStepStatus[], changes: Partial<GoalContent> = {}): GoalContent => ({
  goal_id: 'g1',
  goal_version: 1,
  source_message_id: 'u1',
  goal_content: '整理周报',
  goal_status: 'running',
  revision: 1,
  tasks: statuses.map((status, i) => ({
    task_id: ['9~a', '10~b', '2~c', '1~d'][i],
    subject: `步骤${i}`,
    description: '详情',
    status,
  })),
  ...changes,
});

describe('GOAL 进度与串行确认', () => {
  it.each<[GoalStepStatus[], GoalContent['goal_status'], boolean, null | number, boolean]>([
    [[], 'running', false, null, false],
    [['pending', 'pending'], 'running', false, null, false],
    [['completed', 'running', 'pending', 'pending'], 'running', false, 2, false],
    [['completed', 'paused', 'pending', 'pending'], 'paused', true, 2, true],
    [['completed', 'paused', 'pending'], 'paused', false, 2, false],
    [[], 'paused', true, null, true],
    [['completed', 'skipped', 'running'], 'running', false, 3, false],
    [['paused', 'running'], 'running', true, 2, false],
    [['completed', 'completed'], 'running', false, null, false],
    [['completed', 'failed', 'pending'], 'failed', false, null, false],
    [['running'], 'cancelled', true, null, false],
    [['completed'], 'completed', false, null, false],
  ])('%j %s interrupt=%s', (statuses, goal_status, interrupt, current, waiting) => {
    expect(selectGoalProgress(content(statuses, { goal_status }), interrupt)).toMatchObject({
      total: statuses.length,
      current,
      waiting,
    });
  });
});
