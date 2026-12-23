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
import { effectScope, nextTick, reactive } from 'vue';

import { afterEach, describe, expect, it, vi } from 'vitest';

import { MessageContentType, MessageRole, MessageStatus } from '../ag-ui/types';
import { type GoalModeProps, useGoalMode } from './use-goal-mode';

import type { GoalActivityMessage } from '../ag-ui/types';
import type { GoalDraft, OnGoalAction } from '../types';

const card = (version = 1, revision = 1): GoalActivityMessage => ({
  messageId: `m${version}`,
  id: `m${version}`,
  role: MessageRole.Activity,
  status: MessageStatus.Complete,
  activityType: MessageContentType.Goal,
  content: {
    goal_id: 'g1',
    goal_version: version,
    revision,
    source_message_id: `u${version}`,
    goal_content: `周报${version}`,
    goal_status: 'running',
    tasks: [],
  },
});
const draft: GoalDraft = { entry: 'input', content: '月报', docSchema: [] };
const scopes: ReturnType<typeof effectScope>[] = [];
afterEach(() => scopes.splice(0).forEach(scope => scope.stop()));

function setup(active = true) {
  const run = vi.fn<OnGoalAction>(() => {});
  const props = reactive<GoalModeProps>({
    messages: active ? [card()] : [],
    onGoalAction: run,
    messageStatus: active ? MessageStatus.Streaming : MessageStatus.Complete,
  });
  const ui = reactive({ readOnly: false, interrupted: false });
  const scope = effectScope();
  scopes.push(scope);
  const mode = scope.run(() =>
    useGoalMode(props, {
      readOnly: () => ui.readOnly,
      interrupted: () => ui.interrupted,
    }),
  )!;
  return { props, mode, run, scope, ui };
}

describe('目标展示与输入', () => {
  it('仅靠活动消息展示，操作入口可随回调和只读状态切换', () => {
    const { props, mode, ui, run } = setup();
    expect(mode.card).toBe(props.messages[0]);
    expect(mode.composer?.selected).toBe(true);
    props.onGoalAction = undefined;
    expect(mode.composer).toBeUndefined();
    expect(mode.card).toBe(props.messages[0]);
    props.onGoalAction = run;
    ui.readOnly = true;
    expect(mode.composer).toBeUndefined();
    expect(mode.canDelete).toBe(false);
    expect(mode.canEdit).toBe(false);
    expect(run).not.toHaveBeenCalled();
  });
  it('关闭未发送的标签无副作用，成功提交也不生成临时卡片', async () => {
    const { mode, run, props } = setup(false);
    mode.composer?.select();
    mode.composer?.close();
    expect(run).not.toHaveBeenCalled();
    expect(mode.intent).toBe('normal');
    mode.composer?.select();
    expect(await mode.composer?.submit?.(draft)).toBe(true);
    expect(run).toHaveBeenCalledExactlyOnceWith({ kind: 'create', draft });
    expect(props.messages).toEqual([]);
    expect(mode.card).toBeUndefined();
    expect(mode.composer?.selected).toBe(false);
    props.messages.push(card());
    expect(mode.composer?.selected).toBe(true);
  });
  it('普通补充走默认路径，只有关闭后再次发送才触发退出', async () => {
    const { props, mode, run } = setup();
    expect(mode.composer?.submit).toBeUndefined();
    mode.composer?.close();
    expect(mode.intent).toBe('exit');
    mode.undoExit();
    expect(run).not.toHaveBeenCalled();
    mode.composer?.close();
    expect(await mode.composer?.submit?.(draft)).toBe(true);
    expect(run).toHaveBeenCalledExactlyOnceWith({ kind: 'exit', message: props.messages[0], draft });
    expect(mode.card).toBe(props.messages[0]);
    expect(mode.composer?.submit).toBeUndefined();
  });
  it('组件以使用方传入的消息为准，不修改活动正文或推断新状态', async () => {
    const { props, mode, run } = setup();
    const message = card();
    Object.freeze(message.content);
    props.messages = [Object.freeze(message)];
    mode.beginEdit();
    mode.editText = '新目标';
    expect(await mode.saveEdit()).toBe(true);
    expect(run).toHaveBeenCalledExactlyOnceWith({ kind: 'edit', message, content: '新目标' });
    expect(mode.card).toBe(message);
    expect(mode.card?.content.goal_content).toBe('周报1');
    expect(mode.editing).toBe(false);
  });
  it('回调拒绝或抛错保留编辑正文，再次确认只通知一次', async () => {
    const { mode, run } = setup();
    mode.beginEdit();
    mode.editText = '完整正文';
    run.mockResolvedValueOnce(false).mockRejectedValueOnce(new Error('异常'));
    expect(await mode.saveEdit()).toBe(false);
    expect(await mode.saveEdit()).toBe(false);
    expect(mode.editing).toBe(true);
    expect(mode.editText).toBe('完整正文');
    expect(mode.error).toBeTruthy();
    expect(await mode.saveEdit()).toBe(true);
    expect(mode.error).toBe('');
    expect(run).toHaveBeenCalledTimes(3);
  });
  it('同卡进度更新不影响正在编辑的草稿，换卡关闭编辑避免误修改', async () => {
    const { props, mode, run } = setup();
    mode.beginEdit();
    mode.editText = '保留本地输入';
    props.messages = [card(1, 3)];
    await nextTick();
    expect(mode.editText).toBe('保留本地输入');
    props.messages = [card(1, 4), card(2)];
    await nextTick();
    expect(mode.editing).toBe(false);
    expect(await mode.saveEdit()).toBe(false);
    expect(run).not.toHaveBeenCalled();
  });
  it('等待回调时禁止重复提交，卸载后的回调不能清除新会话输入', async () => {
    const { mode, scope, run } = setup(false);
    const pending = Promise.withResolvers<void>();
    run.mockReturnValueOnce(pending.promise);
    mode.composer?.select();
    const submit = mode.composer?.submit!;
    const sent = submit(draft);
    expect(mode.busy).toBe(true);
    expect(await submit(draft)).toBe(false);
    expect(run).toHaveBeenCalledTimes(1);
    scope.stop();
    pending.resolve();
    expect(await sent).toBe(false);
  });
  it.each([MessageStatus.Disabled, MessageStatus.StopLoading])('禁用状态 %s 下不能操作', async messageStatus => {
    const { mode, props, run } = setup();
    props.messageStatus = messageStatus;
    mode.beginEdit();
    mode.composer?.select();
    expect(mode.editing).toBe(false);
    expect(mode.intent).toBe('normal');
    expect(await mode.requestDelete()).toBe(false);
    expect(run).not.toHaveBeenCalled();
  });
  it('生成中保留业务禁用和提交锁，解除后无需等待流结束即可编辑', async () => {
    const { props, mode, run } = setup();
    props.sendDisabledTip = '当前不可提交';
    mode.beginEdit();
    expect(mode.editing).toBe(false);
    props.sendDisabledTip = undefined;
    mode.beginEdit();
    mode.editText = '更新周报';
    const accepted = Promise.withResolvers<void>();
    run.mockReturnValueOnce(accepted.promise);
    const saved = mode.saveEdit();
    expect(mode.canEdit).toBe(false);
    expect(await mode.saveEdit()).toBe(false);
    accepted.resolve();
    expect(await saved).toBe(true);
    expect(run).toHaveBeenCalledTimes(1);
    expect(props.messageStatus).toBe(MessageStatus.Streaming);
    expect(mode.canEdit).toBe(true);
  });
  it('中断提示由当前可见的问询或审批决定，消息状态保持不变', () => {
    const { props, mode, ui } = setup();
    const paused = card();
    paused.content.goal_status = 'paused';
    props.messages = [paused];
    expect(mode.progress?.waiting).toBe(false);
    ui.interrupted = true;
    expect(mode.progress?.waiting).toBe(true);
    expect(mode.canEdit).toBe(false);
    expect(mode.composer?.disabled).toBe(true);
    expect(paused.content.goal_status).toBe('paused');
  });
  it('已暂停的快照可没有当前步，编辑使用原消息，等待问询时不能保存', async () => {
    const { props, mode, run, ui } = setup(false);
    const paused = card();
    paused.content.goal_status = 'paused';
    props.messages = [paused];
    expect(mode.card?.content).toEqual(paused.content);
    expect(mode.progress?.current).toBeNull();
    expect(mode.composer?.pause).toBeUndefined();
    mode.beginEdit();
    expect(mode.editText).toBe('周报1');
    mode.editText = '完整的修改稿';
    ui.interrupted = true;
    expect(mode.progress?.waiting).toBe(true);
    expect(await mode.saveEdit()).toBe(false);
    ui.interrupted = false;
    expect(await mode.saveEdit()).toBe(true);
    expect(run).toHaveBeenCalledExactlyOnceWith({ kind: 'edit', message: paused, content: '完整的修改稿' });
  });
  it('同版本快照更换消息 ID 时保留草稿，换版时收起编辑器', async () => {
    const { props, mode } = setup();
    mode.beginEdit();
    mode.editText = '暂未保存';
    props.messages = [{ ...card(1, 2), id: 'new', messageId: 'new' }];
    await nextTick();
    expect(mode.editing).toBe(true);
    expect(mode.editText).toBe('暂未保存');
    props.messages = [card(2)];
    await nextTick();
    expect(mode.editing).toBe(false);
  });
  it('同版本更新进度时保留删除确认，提交时使用最新快照', async () => {
    const { mode, props, run } = setup();
    const result = mode.requestDelete();
    expect(mode.confirm).toBe('delete');
    props.messages = [card(1, 2)];
    await nextTick();
    expect(mode.confirm).toBe('delete');
    mode.confirmAction();
    expect(await result).toBe(true);
    expect(run).toHaveBeenCalledExactlyOnceWith({ kind: 'delete', message: props.messages[0] });
  });
  it('缺少 tasks 或 revision 的活动不会恢复目标，也不会回退到旧目标', () => {
    const { props, mode } = setup();
    for (const keys of [['tasks'], ['revision'], ['tasks', 'revision']]) {
      const invalid = card(2);
      Object.assign(invalid.content, { run_id: 'r2' });
      for (const key of keys) Reflect.deleteProperty(invalid.content, key);
      props.messages = [card(), invalid];
      expect(mode.card).toBeUndefined();
      expect(mode.progress).toBeUndefined();
      expect(mode.composer?.selected).toBe(false);
      expect(mode.composer?.pause).toBeUndefined();
    }
  });
  it('不接受用无效版本、空白正文或零修订伪装的快照', () => {
    const { props, mode } = setup(false);
    for (const change of [{ goal_version: Number.MAX_SAFE_INTEGER + 1 }, { goal_content: '  ' }, { revision: 0 }]) {
      props.messages = [{ ...card(), content: { ...card().content, ...change } }];
      expect(mode.card).toBeUndefined();
    }
  });
});

describe('目标操作确认', () => {
  it('确认前不发请求，重复点击也只产生一次切换', async () => {
    const { mode, run, props } = setup();
    mode.composer?.select();
    const submit = mode.composer?.submit!;
    const first = submit(draft);
    expect(mode.confirm).toBe('switch');
    expect(await submit(draft)).toBe(false);
    expect(run).not.toHaveBeenCalled();
    mode.confirmAction();
    mode.confirmAction();
    expect(await first).toBe(true);
    expect(run).toHaveBeenCalledExactlyOnceWith({ kind: 'switch', draft, message: props.messages[0] });
    expect(mode.card).toBe(props.messages[0]);
  });
  it.each(['cancel', 'replaced', 'closed', 'readonly', 'unmounted'] as const)(
    '%s 时结算确认框且不触发回调',
    async reason => {
      const { mode, props, run, scope, ui } = setup();
      const result = mode.requestDelete();
      expect(mode.confirm).toBe('delete');
      if (reason === 'cancel') mode.cancelConfirm();
      if (reason === 'replaced') props.messages.push(card(2));
      if (reason === 'closed') props.messages = [];
      if (reason === 'readonly') ui.readOnly = true;
      if (reason === 'unmounted') scope.stop();
      await nextTick();
      expect(mode.confirm).toBeUndefined();
      expect(await result).toBe(false);
      expect(run).not.toHaveBeenCalled();
    },
  );
  it('确认期间同卡进度更新，回调拿到最新消息且不会重复弹窗', async () => {
    const { mode, props, run } = setup();
    const result = mode.requestDelete();
    props.messages = [card(1, 5)];
    await nextTick();
    expect(mode.confirm).toBe('delete');
    mode.confirmAction();
    expect(mode.busy).toBe(true);
    expect(await mode.requestDelete()).toBe(false);
    expect(await result).toBe(true);
    expect(run).toHaveBeenCalledExactlyOnceWith({ kind: 'delete', message: props.messages[0] });
  });
  it('确认切换期间原目标结束，不把本次输入自动当作新建', async () => {
    const { mode, props, run } = setup();
    mode.composer?.select();
    const sent = mode.composer?.submit?.(draft);
    const ended = card();
    ended.content.goal_status = 'completed';
    props.messages = [ended];
    await nextTick();
    expect(await sent).toBe(false);
    expect(run).not.toHaveBeenCalled();
    expect(mode.intent).toBe('normal');
    expect(mode.card).toBeUndefined();
    expect(mode.composer?.selected).toBe(false);
    expect(mode.confirm).toBeUndefined();
    mode.composer?.select();
    const retry = mode.composer?.submit?.(draft);
    expect(mode.confirm).toBeUndefined();
    expect(await retry).toBe(true);
    expect(run).toHaveBeenCalledExactlyOnceWith({ kind: 'create', draft });
  });
});
