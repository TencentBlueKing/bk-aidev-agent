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
import { enableAutoUnmount, mount } from '@vue/test-utils';
import { afterEach, describe, expect, it } from 'vitest';

import RecommendedQuestions from './recommended-questions.vue';

enableAutoUnmount(afterEach);

describe('RecommendedQuestions', () => {
  it('空列表和全空白列表不占位，按原顺序展示前三个有效问题', async () => {
    const wrapper = mount(RecommendedQuestions, { props: { questions: [] } });
    expect(wrapper.find('.ai-recommended-questions').exists()).toBe(false);

    await wrapper.setProps({ questions: ['问题甲', ' ', '问题乙', '', '问题丙', '问题丁'] });
    expect(wrapper.findAll('button').map(item => item.text())).toEqual(['问题甲', '问题乙', '问题丙']);

    await wrapper.setProps({ questions: [' ', '\n'] });
    expect(wrapper.find('.ai-recommended-questions').exists()).toBe(false);
  });

  it('整条按钮均可选择，点击文本或箭头均只抛出对应问题一次', async () => {
    const questions = ['今天会下雨吗？', '明天呢？', '后天呢？'];
    const wrapper = mount(RecommendedQuestions, { props: { questions } });
    const buttons = wrapper.findAll('button');
    await buttons[0].trigger('click');
    await buttons[1].get('.ai-recommended-questions-text').trigger('click');
    await buttons[2].get('img').trigger('click');
    expect(wrapper.emitted('select')).toEqual(questions.map(question => [question]));
  });

  it('长文只做视觉省略，原生按钮可聚焦，激活后传递完整纯文本', () => {
    const question = `${'最近半年的告警趋势如何？'.repeat(10)}<b>按天统计</b>`;
    const wrapper = mount(RecommendedQuestions, {
      attachTo: document.body,
      props: { questions: [question] },
    });
    const button = wrapper.get('button');
    expect(button.element.type).toBe('button');
    expect(button.element.tabIndex).toBe(0);
    expect(button.text()).toBe(question);
    expect(button.find('b').exists()).toBe(false);
    expect(button.get('img').attributes('alt')).toBe('');

    button.element.focus();
    expect(document.activeElement).toBe(button.element);
    button.element.click();
    expect(wrapper.emitted('select')).toEqual([[question]]);
  });
});
