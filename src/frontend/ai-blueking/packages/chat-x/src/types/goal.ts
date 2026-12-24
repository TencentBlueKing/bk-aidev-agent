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
import type { GoalActivityMessage, UserMessage } from '../ag-ui/types';
import type { ReasoningEffort } from '../components/chat-input/model-selector/types';
import type { TagSchema } from './input';
import type { Shortcut } from './shortcut';

/**
 * 交互发生时的消息和草稿。涉及已有目标的操作传回原消息，便于使用方校验操作对象。
 * 确认切换只触发一次 switch，具体的停止和新建流程由使用方处理。
 */
export type GoalAction =
  | { content: string; kind: 'edit'; message: GoalActivityMessage }
  | { draft: GoalDraft; kind: 'create' }
  | { draft: GoalDraft; kind: 'exit'; message: GoalActivityMessage }
  | { draft: GoalDraft; kind: 'switch'; message: GoalActivityMessage }
  | { kind: 'delete'; message: GoalActivityMessage }
  | { kind: 'pause'; message: GoalActivityMessage };

/** ChatInput 只消费本次输入需要的状态，不从历史气泡推断模式。 */
export interface GoalComposer {
  creating: boolean;
  disabled: boolean;
  disabledTip?: string;
  selected: boolean;
  close: () => void;
  /** 目标执行中时，输入区和消息区共用暂停回调，避免同时触发普通停止。 */
  pause?: () => Promise<boolean>;
  select: () => void;
  submit?: (draft: GoalDraft) => Promise<boolean>;
}

export type GoalDraft = {
  cite?: string;
  model?: string;
  reasoningEffort?: null | ReasoningEffort;
} & (
  | { content: UserMessage['content']; docSchema: TagSchema; entry: 'input'; shortcut?: Shortcut }
  | { entry: 'form'; formModel: Record<string, unknown>; shortcut: Shortcut }
  | { entry: 'shortcut'; shortcut: Shortcut }
);

/** 返回 false 或抛错保留本次输入。回调完成只影响编辑界面，目标内容始终取自 messages。 */
export type OnGoalAction = (action: GoalAction) => boolean | Promise<boolean | void> | void;
