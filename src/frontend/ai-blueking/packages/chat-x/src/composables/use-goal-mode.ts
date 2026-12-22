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
import { computed, onScopeDispose, proxyRefs, shallowRef, watch } from 'vue';

import { MessageContentType, MessageRole, MessageStatus } from '../ag-ui/types';
import { isComposerSendBlocked } from '../components/chat-input/send-status';
import { t } from '../lang/lang';
import { isGoalMessage, isGoalTaskGroup } from './goal/goal-message';
import { selectGoalProgress } from './goal/goal-progress';

import type { Message } from '../ag-ui/types';
import type { GoalAction, GoalComposer, GoalDraft, OnGoalAction } from '../types';

export type GoalMode = ReturnType<typeof useGoalMode>;

export interface GoalModeProps {
  messages: Message[];
  messageStatus?: MessageStatus;
  onGoalAction?: OnGoalAction;
  sendDisabledTip?: string;
  sendWhileStreaming?: boolean;
}

type Confirmation = 'delete' | 'switch';

/** 只维护输入标签、编辑草稿和确认框。使用方可先传入摘要，再用同版本的实时活动补充进度。 */
export function useGoalMode(
  props: GoalModeProps,
  options: { interrupted?: () => boolean; readOnly?: () => boolean } = {},
) {
  const latestGoal = computed(() => {
    // 普通补充或任务组不会覆盖目标。先定位最近的显式目标，再判断取消，避免删除后回退到旧版。
    const last = props.messages.findLast(
      message =>
        message.role === MessageRole.Activity &&
        message.activityType === MessageContentType.Goal &&
        !isGoalTaskGroup(message.content),
    );
    if (last && isGoalMessage(last)) return last;
  });
  // 完成时摘要仍可查询，但目标栏和输入标签要同时退出，不回退到之前的活动。
  const latestGoalStatus = computed(() => latestGoal.value?.content.goal_status);
  const card = computed(() => {
    if (latestGoalStatus.value !== 'cancelled' && latestGoalStatus.value !== 'completed') return latestGoal.value;
  });
  const interrupted = computed(() => Boolean(options.interrupted?.()));
  const progress = computed(() => card.value && selectGoalProgress(card.value.content, interrupted.value));
  const enabled = computed(() => Boolean(props.onGoalAction) && !options.readOnly?.());
  const intent = shallowRef<'create' | 'exit' | 'normal'>('normal');
  const editing = shallowRef(false);
  const editText = shallowRef('');
  const confirm = shallowRef<Confirmation>();
  const busy = shallowRef(false);
  const error = shallowRef('');
  const locked = computed(
    () =>
      !enabled.value ||
      props.messageStatus === MessageStatus.Disabled ||
      props.messageStatus === MessageStatus.StopLoading,
  );
  const disabled = computed(() => locked.value || busy.value || interrupted.value);
  const canSend = computed(
    () => !locked.value && !interrupted.value && !props.sendDisabledTip && !isComposerSendBlocked(props),
  );
  const canSubmit = computed(() => !busy.value && canSend.value);
  const canEdit = computed(
    () => canSubmit.value && (latestGoalStatus.value === 'running' || latestGoalStatus.value === 'paused'),
  );
  const canDelete = computed(() => !!card.value && !locked.value && !busy.value && !editing.value);
  let resolveConfirmation: ((confirmed: boolean) => void) | undefined;
  let disposed = false;

  function closeConfirm(confirmed = false) {
    resolveConfirmation?.(confirmed);
    resolveConfirmation = undefined;
  }

  async function dispatch(action: GoalAction): Promise<boolean> {
    if (disposed || busy.value || locked.value) return false;
    error.value = '';
    // 确认框与回调共用一次提交锁，避免确认后到回调开始之间重复触发。
    busy.value = true;
    try {
      if (action.kind === 'delete' || action.kind === 'switch') {
        confirm.value = action.kind;
        const confirmed = await new Promise<boolean>(resolve => {
          resolveConfirmation = resolve;
        });
        // 取消时同一轮渲染内解除按钮禁用，弹窗卸载时才能把焦点交回入口。
        confirm.value = undefined;
        const message = card.value;
        if (
          !confirmed ||
          disposed ||
          locked.value ||
          message?.content.goal_id !== action.message.content.goal_id ||
          message.content.goal_version !== action.message.content.goal_version
        )
          return false;
        if (action.kind === 'switch' && !canSend.value) return false;
        // 同一条消息可能在确认期间被使用方替换为更新的进度。
        action = { ...action, message };
      }
      if (!props.onGoalAction) return false;
      const accepted = await props.onGoalAction(action);
      return !disposed && accepted !== false;
    } catch {
      if (!disposed) error.value = t('目标操作失败，请重试');
      return false;
    } finally {
      busy.value = false;
    }
  }

  function cancelEdit() {
    editing.value = false;
    editText.value = '';
    error.value = '';
  }
  function beginEdit() {
    if (!canEdit.value || !card.value || editing.value) return;
    editing.value = true;
    editText.value = card.value.content.goal_content;
    error.value = '';
  }
  async function saveEdit() {
    if (!editing.value || !canEdit.value || !card.value || !editText.value.trim()) return false;
    const content = editText.value;
    const accepted = await dispatch({ kind: 'edit', message: card.value, content });
    if (accepted && editText.value === content) cancelEdit();
    return accepted;
  }

  async function requestPause() {
    const message = card.value;
    if (disabled.value || message?.content.goal_status !== 'running') return false;
    return dispatch({ kind: 'pause', message });
  }

  async function requestDelete() {
    if (!canDelete.value || !card.value) return false;
    const accepted = await dispatch({ kind: 'delete', message: card.value });
    if (accepted) intent.value = 'normal';
    return accepted;
  }

  function setIntent(value: typeof intent.value) {
    if (disabled.value || editing.value) return;
    intent.value = value;
    error.value = '';
  }
  async function submit(draft: GoalDraft) {
    if (!canSubmit.value || editing.value || intent.value === 'normal') return false;
    const message = card.value;
    if (intent.value === 'exit' && !message) return false;
    const accepted = await dispatch(
      message ? { kind: intent.value === 'exit' ? 'exit' : 'switch', message, draft } : { kind: 'create', draft },
    );
    if (accepted) intent.value = 'normal';
    return accepted;
  }
  const composer = computed<GoalComposer | undefined>(() => {
    if (!enabled.value) return;
    const creating = intent.value === 'create';
    const exiting = intent.value === 'exit';
    return {
      creating,
      selected: creating || (!!card.value && !exiting),
      disabled: disabled.value || editing.value,
      disabledTip: busy.value ? t('处理中') : (creating || exiting) && disabled.value ? t('当前不可操作') : undefined,
      // 输入框标签是下一次发送的选择，暂停始终对应当前正在执行的活动消息。
      pause: card.value?.content.goal_status === 'running' ? requestPause : undefined,
      select: () => setIntent('create'),
      close: () => setIntent(creating ? 'normal' : 'exit'),
      submit: creating || exiting ? submit : undefined,
    };
  });

  // 摘要没有服务端卡片 ID。接管流时 messageId 会变，正文版本没变就保留未提交的输入。
  watch(
    [() => card.value?.content.goal_id, () => card.value?.content.goal_version],
    () => {
      closeConfirm();
      cancelEdit();
      if (intent.value === 'exit' || latestGoalStatus.value === 'completed') intent.value = 'normal';
    },
    { flush: 'sync' },
  );
  // 同一目标在确认期间可能已经结束执行。切换所依据的运行状态变化后，让用户用原稿重新确认。
  watch(
    () => card.value?.content.goal_status,
    () => {
      if (confirm.value === 'switch') closeConfirm();
    },
    { flush: 'sync' },
  );
  watch(locked, value => {
    if (value) closeConfirm();
  });
  watch(enabled, value => {
    if (!value) {
      intent.value = 'normal';
      cancelEdit();
    }
  });
  onScopeDispose(() => {
    disposed = true;
    closeConfirm();
  });

  return proxyRefs({
    card,
    latestGoalStatus,
    progress,
    composer,
    intent,
    busy,
    error,
    editing,
    editText,
    canEdit,
    canDelete,
    confirm,
    beginEdit,
    cancelEdit,
    saveEdit,
    requestDelete,
    undoExit: () => setIntent('normal'),
    confirmAction: () => closeConfirm(true),
    cancelConfirm: () => closeConfirm(),
  });
}
