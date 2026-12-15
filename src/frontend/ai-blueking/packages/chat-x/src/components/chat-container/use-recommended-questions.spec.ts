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
import { computed, effectScope, nextTick, ref, shallowRef } from 'vue';

import { flushPromises } from '@vue/test-utils';
import { afterEach, describe, expect, it, vi } from 'vitest';

import { type AssistantMessage, type Message, type UserMessage, MessageRole, MessageStatus } from '../../ag-ui/types';
import { useMessageGroup } from '../../composables/use-message-group';
import { useRecommendedQuestions } from './use-recommended-questions';

import type { GetRecommendedQuestions } from '../ai-questions/recommended-questions';

const question = (id = 'user'): UserMessage => ({
  id,
  messageId: id,
  role: MessageRole.User,
  content: '哪些接口异常？',
  status: MessageStatus.Complete,
});
const answer = (id = 'answer', status = MessageStatus.Complete): AssistantMessage => ({
  id,
  messageId: id,
  role: MessageRole.Assistant,
  content: '订单查询',
  status,
});

const setup = (getQuestions: GetRecommendedQuestions = async () => ['原因是什么？']) => {
  const scope = effectScope();
  const provider = vi.fn(getQuestions);
  const messages = shallowRef<Message[]>([question(), answer()]);
  const status = ref(MessageStatus.Complete);
  const result = scope.run(() => {
    const { messageGroups } = useMessageGroup({
      messages: computed(() => messages.value),
      selectedUserMessages: shallowRef([]),
    });
    return useRecommendedQuestions({
      getGroups: () => messageGroups.value,
      getStatus: () => status.value,
      getProvider: () => provider,
    });
  })!;
  const transition = async (next: MessageStatus, list?: Message[]) => {
    if (list) messages.value = list;
    status.value = next;
    await nextTick();
  };
  return { ...result, messages, provider, transition, scope };
};

describe('末轮推荐问题', () => {
  let chat: ReturnType<typeof setup>;
  afterEach(() => chat.scope.stop());

  it('历史回显、上一段文本结束和工具调用阶段均不请求，整轮结束后只传最后一组问答', async () => {
    chat = setup();
    const { messages, provider, transition, recommendedQuestions } = chat;
    const user = question('second');
    const partial = answer('partial');
    const final = answer('final');
    const history = messages.value;
    await transition(MessageStatus.Complete, [...history, user]);
    await transition(MessageStatus.Complete, [...history, user, partial]);
    await transition(MessageStatus.Fetching, [...history, user]);
    await transition(MessageStatus.Pending);
    await transition(MessageStatus.Streaming, [...history, user, partial]);
    await transition(MessageStatus.Streaming, [...messages.value, final]);
    expect(provider).not.toHaveBeenCalled();
    await transition(MessageStatus.Complete);
    expect(provider).toHaveBeenCalledWith({ userMessage: user, assistantMessage: final });
    user.id = 'server-id';
    await transition(MessageStatus.Complete, [...messages.value]);
    expect(provider).toHaveBeenCalledTimes(1);
    expect(recommendedQuestions.value).toEqual(['原因是什么？']);
    await transition(MessageStatus.Complete, history);
    expect(recommendedQuestions.value).toEqual([]);
    expect(provider).toHaveBeenCalledTimes(1);
  });

  it('回填用户消息时重建对象，仍接收同一轮的在途推荐', async () => {
    const pending = Promise.withResolvers<string[]>();
    chat = setup(() => pending.promise);
    await chat.transition(MessageStatus.Streaming);
    await chat.transition(MessageStatus.Complete);
    await chat.transition(MessageStatus.Complete, [{ ...question(), id: 'server-user' }, chat.messages.value[1]]);
    pending.resolve(['继续追问']);
    await flushPromises();
    expect(chat.recommendedQuestions.value).toEqual(['继续追问']);
    expect(chat.provider).toHaveBeenCalledTimes(1);
  });

  it('重建相同 messageId 的助手消息时保留已展示的推荐，换成另一条回答后收起', async () => {
    chat = setup();
    const user = question();
    await chat.transition(MessageStatus.Streaming, [user, { ...answer(), messageId: 0 }]);
    await chat.transition(MessageStatus.Complete);
    expect(chat.recommendedQuestions.value).toEqual(['原因是什么？']);
    await chat.transition(MessageStatus.Complete, [user, { ...answer(), messageId: 0, id: 'server-answer' }]);
    expect(chat.recommendedQuestions.value).toEqual(['原因是什么？']);
    await chat.transition(MessageStatus.Complete, [user, answer('other')]);
    expect(chat.recommendedQuestions.value).toEqual([]);
    expect(chat.provider).toHaveBeenCalledTimes(1);
  });

  it('messageId 为空时用 uid 区分回答，避免不同回答共用推荐', async () => {
    chat = setup();
    const user = question();
    const reply = answer('');
    await chat.transition(MessageStatus.Streaming, [user, reply]);
    await chat.transition(MessageStatus.Complete);
    reply.id = 'server-answer';
    await chat.transition(MessageStatus.Complete, [user, reply]);
    expect(chat.recommendedQuestions.value).toEqual(['原因是什么？']);
    await chat.transition(MessageStatus.Complete, [user, { ...answer(''), id: reply.id }]);
    expect(chat.recommendedQuestions.value).toEqual([]);
    expect(chat.provider).toHaveBeenCalledTimes(1);
  });

  it.each([MessageStatus.Error, MessageStatus.Complete])('失败消息在容器回到 %s 时也获取推荐', async status => {
    chat = setup(async () => [' ', '一', '二', '三', '四']);
    await chat.transition(MessageStatus.Streaming);
    await chat.transition(status, [chat.messages.value[0], answer('failed', MessageStatus.Error)]);
    expect(chat.provider).toHaveBeenCalledTimes(1);
    expect(chat.recommendedQuestions.value).toEqual(['一', '二', '三']);
  });

  it('本地提问在 SSE 建连前失败，临时用户消息换成真实消息后仍能请求一次', async () => {
    chat = setup();
    const history = chat.messages.value;
    const user = question('server');
    const failed = answer('error', MessageStatus.Error);
    chat.beginSend();
    await chat.transition(MessageStatus.Complete, [...history, question('temp')]);
    await chat.transition(MessageStatus.Complete, [...history, user]);
    expect(chat.provider).not.toHaveBeenCalled();
    await chat.transition(MessageStatus.Complete, [...history, user, failed]);
    expect(chat.provider).toHaveBeenCalledTimes(1);
    expect(chat.provider).toHaveBeenCalledWith({ userMessage: user, assistantMessage: failed });
  });

  it('不能越过待处理的中断取前一段助手文本，恢复后使用最终回答', async () => {
    chat = setup();
    const user = question();
    await chat.transition(MessageStatus.Streaming, [user, answer('partial')]);
    await chat.transition(MessageStatus.Complete, [
      ...chat.messages.value,
      {
        role: MessageRole.Interrupt,
        id: 'interrupt',
        messageId: 'interrupt',
        status: MessageStatus.Pending,
        content: { outcome: { type: 'interrupt', interrupts: [] } },
      },
    ]);
    expect(chat.provider).not.toHaveBeenCalled();
    await chat.transition(MessageStatus.Streaming);
    const final = answer('final');
    await chat.transition(MessageStatus.Complete, [...chat.messages.value, final]);
    expect(chat.provider).toHaveBeenCalledWith({ userMessage: user, assistantMessage: final });
  });

  it('生成结束与最后一条回答分两次更新时，等待消息落到终态', async () => {
    chat = setup();
    const user = question();
    await chat.transition(MessageStatus.Streaming, [user, answer('a', MessageStatus.Streaming)]);
    await chat.transition(MessageStatus.Complete);
    expect(chat.provider).not.toHaveBeenCalled();
    await chat.transition(MessageStatus.Complete, [user, answer('a')]);
    expect(chat.provider).toHaveBeenCalledTimes(1);
  });

  it('停止、停止中转错误及暂停的回答不获取推荐', async () => {
    chat = setup();
    const user = question();
    await chat.transition(MessageStatus.Streaming, [user]);
    await chat.transition(MessageStatus.StopLoading);
    await chat.transition(MessageStatus.Complete, [user, answer('cancel', MessageStatus.Error)]);
    await chat.transition(MessageStatus.Streaming);
    await chat.transition(MessageStatus.Complete, [user, answer('stop', MessageStatus.Stop)]);
    await chat.transition(MessageStatus.Streaming);
    await chat.transition(MessageStatus.Stop);
    await chat.transition(MessageStatus.Streaming);
    await chat.transition(MessageStatus.Complete, [
      user,
      { ...answer(), property: { extra: { pause: true } } } as AssistantMessage,
    ]);
    expect(chat.provider).not.toHaveBeenCalled();
  });

  it('同一提问重新生成，旧请求后返回也不覆盖新推荐', async () => {
    const old = Promise.withResolvers<string[]>();
    chat = setup();
    chat.provider.mockReturnValueOnce(old.promise);
    await chat.transition(MessageStatus.Streaming);
    await chat.transition(MessageStatus.Complete);
    expect(chat.recommendedQuestions.value).toEqual([]);
    await chat.transition(MessageStatus.Streaming);
    await chat.transition(MessageStatus.Complete);
    old.resolve(['过期推荐']);
    await flushPromises();
    expect(chat.provider).toHaveBeenCalledTimes(2);
    expect(chat.recommendedQuestions.value).toEqual(['原因是什么？']);
    await chat.transition(MessageStatus.Streaming);
    expect(chat.recommendedQuestions.value).toEqual([]);
  });

  it.each(['切换会话', '清空', '卸载'])('%s 后丢弃旧请求', async action => {
    const old = Promise.withResolvers<string[]>();
    chat = setup(() => old.promise);
    await chat.transition(MessageStatus.Streaming);
    await chat.transition(MessageStatus.Complete);
    if (action === '卸载') chat.scope.stop();
    else await chat.transition(MessageStatus.Complete, action === '清空' ? [] : [question('other'), answer('other')]);
    old.resolve(['过期推荐']);
    await flushPromises();
    expect(chat.recommendedQuestions.value).toEqual([]);
    expect(chat.provider).toHaveBeenCalledTimes(1);
  });

  it('推荐失败或为空时保持静默，下一轮仍可正常获取', async () => {
    chat = setup();
    chat.provider.mockRejectedValueOnce(new Error('offline')).mockResolvedValueOnce([]);
    for (const expected of [[], [], ['原因是什么？']]) {
      await chat.transition(MessageStatus.Streaming);
      await chat.transition(MessageStatus.Complete);
      await flushPromises();
      expect(chat.recommendedQuestions.value).toEqual(expected);
    }
  });
});
