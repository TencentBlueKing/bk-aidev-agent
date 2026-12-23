import { ChatContainer, MessageStatus } from '@blueking/chat-x';
import { shallowMount } from '@vue/test-utils';
import { describe, expect, it, vi } from 'vitest';
import { markRaw, nextTick } from 'vue';

import { createMockChatHelper } from '../../__tests__/helpers';
import ChatBot from '../chat-bot.vue';
import type { IShortcut } from '../../types';

describe('ChatBot 改道交互', () => {
  it('根据异步返回的智能体类型同步切换生成中发送能力和待插入列表', async () => {
    const chatHelper = markRaw(createMockChatHelper());
    const { agent } = chatHelper;
    agent.isChatting.value = true;
    agent.pendingSteers.value = [{ messageId: 'm1', sessionCode: 's1', content: '待插入' }];
    const wrapper = shallowMount(ChatBot, { props: { chatHelper, enableSteer: true } });
    const container = wrapper.getComponent(ChatContainer);
    expect(container.props('features')).toMatchObject({ sessionSteer: true });
    expect(container.props('pendingSteers')).toHaveLength(1);

    agent.info.value = { agentType: 'flow' };
    await nextTick();
    expect(container.props('messageStatus')).toBe(MessageStatus.Streaming);
    expect(container.props('features')).toMatchObject({ sessionSteer: false });
    expect(container.props('pendingSteers')).toEqual([]);

    agent.info.value = { agentType: 'single', capabilities: { sessionSteer: true } };
    await nextTick();
    expect(container.props('features')).toMatchObject({ sessionSteer: true });
    expect(container.props('pendingSteers')).toHaveLength(1);

    agent.info.value = { agentType: 'single', capabilities: { sessionSteer: false } };
    await nextTick();
    expect(container.props('features')).toMatchObject({ sessionSteer: false });

    await wrapper.setProps({ enableSteer: false });
    agent.info.value = { agentType: 'single', capabilities: { sessionSteer: true } };
    await nextTick();
    expect(container.props('features')).toMatchObject({ sessionSteer: false });
    expect(container.props('pendingSteers')).toEqual([]);
    wrapper.unmount();
  });
});

describe('ChatBot 快捷指令发送', () => {
  const shortcut: IShortcut = {
    id: 'summary',
    name: '摘要',
    agentId: 1,
    status: 'enabled',
    content: null,
    components: [{ key: 'input', name: '原文', type: 'textarea', fillBack: true }],
  };

  const setup = (enableSteer = true, sessionSteer = true) => {
    const chatHelper = markRaw(createMockChatHelper());
    const { agent } = chatHelper;
    chatHelper.session.current.value = { sessionCode: 's1', sessionName: '对话' };
    agent.info.value = { agentType: 'flow', capabilities: { sessionSteer } };
    agent.isChatting.value = true;
    const wrapper = shallowMount(ChatBot, {
      props: { chatHelper, enableSteer, errorToast: false, requestOptions: { context: { env: 'prod' } } },
    });
    const container = wrapper.getComponent(ChatContainer);
    return { agent, wrapper, container };
  };

  it.each(['表单', '直接发送'])('生成中通过%s改道，保留结构化引用、指令和合并后的上下文', async source => {
    const { agent, wrapper, container } = setup();
    if (source === '表单') {
      wrapper.vm.selectShortcut(shortcut);
      container.vm.$emit('shortcutSubmit', { input: '正文' });
    } else {
      await wrapper.vm.sendShortcut(shortcut, '正文');
    }
    await nextTick();

    expect(agent.chat).not.toHaveBeenCalled();
    expect(agent.steer).toHaveBeenCalledTimes(1);
    expect(vi.mocked(agent.steer).mock.calls[0][0]).toMatchObject({
      content: '摘要',
      sessionCode: 's1',
      property: {
        extra: {
          command: 'summary',
          cite: { type: 'structured', title: '摘要', data: [{ key: '原文', value: '正文' }] },
          context: [{ __key: 'input', __value: '正文' }, { __key: 'env', __value: 'prod' }],
        },
      },
    });
    expect(wrapper.emitted('send-message')).toBeUndefined();
    expect(container.props('selectedShortcut')).toBeFalsy();
    wrapper.unmount();
  });

  it.each([
    { enableSteer: false, sessionSteer: true },
    { enableSteer: true, sessionSteer: false },
  ])('生成中关闭改道时拦截两种快捷指令并保留面板：%o', async ({ enableSteer, sessionSteer }) => {
    const { agent, wrapper, container } = setup(enableSteer, sessionSteer);
    wrapper.vm.selectShortcut(shortcut, '草稿');
    await nextTick();
    container.vm.$emit('shortcutSubmit', { input: '草稿' });
    await wrapper.vm.sendShortcut(shortcut, '正文');
    expect(agent.chat).not.toHaveBeenCalled();
    expect(agent.steer).not.toHaveBeenCalled();
    expect(container.props('selectedShortcut')).toMatchObject({ formModel: { input: '草稿' } });

    agent.isChatting.value = false;
    await wrapper.vm.sendShortcut(shortcut, '正文');
    expect(agent.chat).toHaveBeenCalledTimes(1);
    wrapper.unmount();
  });
});
