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
import type { UserMessage } from '../../src/ag-ui/types';
import type { GoalDraft } from '../../src/types';
import type { GoalRequest } from './protocol';

type Property = NonNullable<UserMessage['property']>;

/**
 * 只构造报文，不发请求。已有的指令/引用序列化可直接作为 property 传入。
 * 新建和暂停后编辑先保存后执行。运行中的编辑、退出由原流持久化。
 */
export function buildGoalRequests(action: GoalRequest, options: { property?: Property; sessionCode?: string } = {}) {
  const session_code = action.sessionCode ?? options.sessionCode;
  if (!session_code) throw new Error('Missing session_code');
  const stream = { stream: true, stream_mode: 'start' } as const;
  if (action.kind === 'start') {
    const { draft, goal_mode, edit } = action;
    const execute = {
      session_code,
      ...(draft.model && { model: draft.model }),
      ...(draft.reasoningEffort !== undefined && { reasoning_effort: draft.reasoningEffort }),
      execute_kwargs: {
        ...stream,
        persist_input: false,
        ...(goal_mode && { goal_mode }),
        ...(goal_mode === 'enable' && edit),
      } as const,
    };
    if (action.savedMessageId) return { execute };
    const property = getProperty(draft, options.property);
    if (goal_mode === 'enable') property.goal_mode = true;
    else delete property.goal_mode;
    return {
      save: {
        session_code,
        role: 'user' as const,
        status: 'complete' as const,
        property,
        content: draft.entry === 'input' ? draft.content : draft.shortcut.name,
      },
      execute,
    };
  }
  if (action.kind === 'steer') {
    return {
      steer: {
        session_code,
        message_id: action.message_id,
        goal_id: action.goal_id,
        input: action.input,
        execute_kwargs: { ...stream, persist_input: true, goal_mode: action.goal_mode } as const,
      },
    };
  }
  const { goal_id, command_id, expected_goal_version } = action;
  const binding = { goal_id, command_id, expected_goal_version };
  if (action.kind === 'stop') {
    return { stop: { session_code, ...binding, action: action.action, run_id: action.run_id } };
  }
  return {
    execute: {
      session_code,
      execute_kwargs: {
        ...stream,
        ...binding,
        persist_input: false as const,
        goal_action: action.goal_action,
        previous_run_id: action.previous_run_id,
      },
    },
  };
}

function getProperty(draft: GoalDraft, supplied?: Property): Property {
  const property = { ...supplied };
  if (draft.entry === 'input') property.docSchema = draft.docSchema;
  const shortcut = draft.shortcut;
  if (!property.extra && (shortcut || draft.cite)) {
    // 顺序以表单定义为准。原始字段供指令消费，展示值与历史表单回填沿用已有文本格式。
    const context =
      draft.entry === 'form'
        ? (draft.shortcut.components ?? []).map(field => {
            const value = draft.formModel[field.key];
            return {
              [field.key]: value,
              context_type: field.type,
              __key: field.key,
              __label: field.name || field.formItemProps?.label || field.key,
              __value: String(value ?? ''),
            };
          })
        : [];
    property.extra = {
      command: shortcut?.id ?? '',
      context,
      cite:
        draft.entry === 'form'
          ? {
              type: 'structured',
              title: draft.shortcut.alias || draft.shortcut.name,
              data: context.map(item => ({ key: item.__label, value: item.__value })),
            }
          : (draft.cite ?? ''),
    };
  }
  return property;
}
