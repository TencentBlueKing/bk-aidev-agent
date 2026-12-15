/*
 * Tencent is pleased to support the open source community by making
 * 蓝鲸智云PaaS平台 (BlueKing PaaS) available.
 *
 * Copyright (C) 2021 THL A29 Limited, a Tencent company.  All rights reserved.
 *
 * 蓝鲸智云PaaS平台 (BlueKing PaaS) is licensed under the MIT License.
 */

import { mount } from '@vue/test-utils';
import { describe, expect, it, vi } from 'vitest';

import { MessageContentType } from '../../../ag-ui/types';
import SteerPendingList, { type SteerPendingItem } from './steer-pending-list.vue';

describe('SteerPendingList', () => {
  it('空列表时不渲染任何 DOM', () => {
    const wrapper = mount(SteerPendingList, { props: { items: [] } });
    expect(wrapper.find('.ai-steer-pending-list').exists()).toBe(false);
  });

  it('渲染文本条目，带调整方向图标且不包含任何操作按钮', () => {
    const items: SteerPendingItem[] = [{ messageId: 's1', content: 'ToB 改成 ToC' }];
    const wrapper = mount(SteerPendingList, { props: { items } });

    expect(wrapper.findAll('.ai-steer-pending-list__row')).toHaveLength(1);
    expect(wrapper.find('.ai-steer-pending-list__direction-icon').exists()).toBe(true);
    expect(wrapper.find('.ai-steer-pending-list__file-icon').exists()).toBe(false);
    expect(wrapper.find('.ai-steer-pending-list__text').text()).toBe('ToB 改成 ToC');
    expect(wrapper.findAll('button')).toHaveLength(0);
  });

  it('仅发送失败的条目提供重试和移除操作', async () => {
    const retry = vi.fn();
    const dismiss = vi.fn();
    const wrapper = mount(SteerPendingList, {
      props: {
        items: [
          { messageId: 'pending', content: '正在提交' },
          { messageId: 'failed', content: '提交失败的指令', retry, dismiss },
        ],
      },
    });

    const [pending, failed] = wrapper.findAll('.ai-steer-pending-list__row');
    expect(pending.findAll('button')).toHaveLength(0);
    expect(failed.text()).toContain('发送失败');
    const [retryButton, dismissButton] = failed.findAll('button');
    await retryButton.trigger('click');
    await dismissButton.trigger('click');
    expect(retry).toHaveBeenCalledOnce();
    expect(dismiss).toHaveBeenCalledOnce();
  });

  it('重试禁用时仍显示失败提示且允许移除', async () => {
    const retry = vi.fn();
    const dismiss = vi.fn();
    const wrapper = mount(SteerPendingList, {
      props: {
        items: [{ messageId: 'failed', content: '补充说明', retry, dismiss }],
        retryDisabled: true,
      },
    });

    expect(wrapper.get('.ai-steer-pending-list__failure').text()).toBe('发送失败');
    const [retryButton, dismissButton] = wrapper.findAll('button');
    expect(retryButton.element.disabled).toBe(true);
    expect(dismissButton.element.disabled).toBe(false);
    await retryButton.trigger('click');
    await dismissButton.trigger('click');
    expect(retry).not.toHaveBeenCalled();
    expect(dismiss).toHaveBeenCalledOnce();
  });

  it('超过 5 条时标记可滚动', () => {
    const items: SteerPendingItem[] = Array.from({ length: 6 }, (_, i) => ({
      messageId: `s-${i}`,
      content: `指令 ${i + 1}`,
    }));
    const wrapper = mount(SteerPendingList, { props: { items } });

    expect(wrapper.findAll('.ai-steer-pending-list__row')).toHaveLength(6);
    expect(wrapper.find('.ai-steer-pending-list').classes()).toContain('is-scrollable');
  });

  it('包含图片或文件附件时显示对应类型图标，纯附件回退展示文件名', () => {
    const items: SteerPendingItem[] = [
      {
        messageId: 'img-1',
        content: [
          { type: MessageContentType.Binary, mimeType: 'image/png', filename: 'design.png' },
          { type: MessageContentType.Text, text: 'ToB 改成 ToC' },
        ],
      },
      {
        messageId: 'pdf-1',
        content: [{ type: MessageContentType.Binary, mimeType: 'application/pdf', filename: 'spec.pdf' }],
      },
    ];
    const wrapper = mount(SteerPendingList, { props: { items } });
    const rows = wrapper.findAll('.ai-steer-pending-list__row');

    expect(rows[0].find('.ai-steer-pending-list__file-icon').exists()).toBe(true);
    expect(rows[0].find('.ai-steer-pending-list__text').text()).toBe('ToB 改成 ToC');

    expect(rows[1].find('.ai-steer-pending-list__file-icon').exists()).toBe(true);
    expect(rows[1].find('.ai-steer-pending-list__text').text()).toBe('spec.pdf');
  });
});
