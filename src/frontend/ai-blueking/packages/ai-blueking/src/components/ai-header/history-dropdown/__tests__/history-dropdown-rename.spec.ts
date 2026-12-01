/*
 * Tencent is pleased to support the open source community by making
 * 蓝鲸智云PaaS平台 (BlueKing PaaS) available.
 *
 * Copyright (C) 2021 THL A29 Limited, a Tencent company.  All rights reserved.
 *
 * 蓝鲸智云PaaS平台 (BlueKing PaaS) is licensed under the MIT License.
 */
import { defineComponent, nextTick, ref } from 'vue';

import { mount } from '@vue/test-utils';
import { describe, expect, it, vi } from 'vitest';

vi.mock('bkui-vue', () => ({
  Exception: defineComponent({ name: 'BkException', template: '<div class="bk-exception" />' }),
  Input: defineComponent({
    name: 'BkInput',
    props: { modelValue: { type: String, default: '' } },
    emits: ['update:modelValue', 'blur', 'keyup'],
    template: '<input class="mock-bk-input" :value="modelValue" />',
  }),
  OverflowTitle: defineComponent({
    name: 'BkOverflowTitle',
    template: '<span class="mock-overflow-title"><slot /></span>',
  }),
  PopConfirm: defineComponent({
    name: 'BkPopConfirm',
    emits: ['confirm'],
    template: '<span class="mock-pop-confirm"><slot /></span>',
  }),
  bkTooltips: {},
}));

vi.mock('../history-search.vue', () => ({
  default: defineComponent({
    name: 'HistorySearch',
    props: { modelValue: { type: String, default: '' }, placeholder: { type: String, default: '' } },
    emits: ['update:modelValue'],
    template: '<input class="mock-history-search" />',
  }),
}));

vi.mock('../../../../lang', () => ({
  t: (key: string) => key,
}));

import { SessionBusinessManager } from '../../../../manager/business/session-business-manager';
import HistoryItem from '../history-item.vue';
import HistoryDropdown from '../index.vue';

import type { ISession } from '@blueking/chat-helper';

function createSessionBusinessManager(sessions: ISession[], current: ISession | null = null) {
  const sessionModule = {
    current: ref<ISession | null>(current),
    list: ref<ISession[]>(sessions),
    page: ref(1),
    numPages: ref(1),
    count: ref(sessions.length),
    hasMore: ref(false),
    getSessions: vi.fn().mockResolvedValue(undefined),
    loadMoreSessions: vi.fn().mockResolvedValue(undefined),
    chooseSession: vi.fn(),
    createSession: vi.fn(),
    forkSession: vi.fn(),
    deleteSession: vi.fn(),
    getSession: vi.fn(),
    updateSession: vi.fn(),
    isCreateLoading: ref(false),
    isCurrentLoading: ref(false),
    isDeleteLoading: ref(false),
    isListLoading: ref(false),
    isLoadingMore: ref(false),
    isUpdateLoading: ref(false),
  };

  return new SessionBusinessManager(sessionModule as never, null, null, {});
}

describe('HistoryItem canRename', () => {
  const baseSession: ISession = {
    sessionCode: 's-1',
    sessionName: '新会话',
    sessionContentCount: 0,
  };

  it('hides edit icon and keeps delete icon when canRename is false', () => {
    const wrapper = mount(HistoryItem, {
      props: {
        session: baseSession,
        isActive: true,
        isEditing: false,
        canRename: false,
      },
    });

    expect(wrapper.find('.bkai-bianji').exists()).toBe(false);
    expect(wrapper.find('.bkai-shanchu').exists()).toBe(true);
  });

  it('shows edit icon and emits edit when canRename is true', async () => {
    const wrapper = mount(HistoryItem, {
      props: {
        session: baseSession,
        isActive: false,
        isEditing: false,
        canRename: true,
      },
    });

    const editIcon = wrapper.find('.bkai-bianji');
    expect(editIcon.exists()).toBe(true);

    await editIcon.trigger('click');
    expect(wrapper.emitted('edit')).toEqual([[baseSession]]);
  });
});

describe('HistoryDropdown empty session rename restriction', () => {
  it('hides edit icon only for empty sessions and reactively shows it after markSessionHasContent', async () => {
    const now = new Date().toISOString();
    const emptySession: ISession = {
      sessionCode: 'empty-1',
      sessionName: '新会话',
      sessionContentCount: 0,
      createdAt: now,
    };
    const activeChat: ISession = {
      sessionCode: 'chat-1',
      sessionName: '排查告警',
      sessionContentCount: 4,
      createdAt: now,
    };
    const manager = createSessionBusinessManager([emptySession, activeChat], emptySession);

    const wrapper = mount(HistoryDropdown, {
      props: {
        sessionBusinessManager: manager,
      },
    });

    const items = wrapper.findAllComponents(HistoryItem);
    expect(items).toHaveLength(2);

    const emptyItem = items.find(i => i.props('session').sessionCode === 'empty-1')!;
    const chatItem = items.find(i => i.props('session').sessionCode === 'chat-1')!;

    expect(emptyItem.props('canRename')).toBe(false);
    expect(emptyItem.find('.bkai-bianji').exists()).toBe(false);
    expect(emptyItem.find('.bkai-shanchu').exists()).toBe(true);

    expect(chatItem.props('canRename')).toBe(true);
    expect(chatItem.find('.bkai-bianji').exists()).toBe(true);

    // 发出消息后，历史下拉中的编辑图标响应式恢复显示
    manager.markSessionHasContent('empty-1');
    await nextTick();

    expect(emptyItem.props('canRename')).toBe(true);
    expect(emptyItem.find('.bkai-bianji').exists()).toBe(true);
  });
});
