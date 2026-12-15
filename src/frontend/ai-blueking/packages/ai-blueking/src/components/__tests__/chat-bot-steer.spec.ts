import { ChatContainer, MessageStatus } from '@blueking/chat-x';
import { shallowMount } from '@vue/test-utils';
import { describe, expect, it } from 'vitest';
import { markRaw, nextTick } from 'vue';

import { createMockChatHelper } from '../../__tests__/helpers';
import ChatBot from '../chat-bot.vue';

describe('ChatBot 改道交互', () => {
  it('根据异步返回的智能体类型同步切换生成中发送能力和待插入列表', async () => {
    const chatHelper = markRaw(createMockChatHelper());
    const { agent } = chatHelper;
    agent.isChatting.value = true;
    agent.pendingSteers.value = [{ messageId: 'm1', sessionCode: 's1', content: '待插入' }];
    const wrapper = shallowMount(ChatBot, { props: { chatHelper, enableSteer: true } });
    const container = wrapper.getComponent(ChatContainer);
    expect(container.props('sendWhileStreaming')).toBe(true);
    expect(container.props('pendingSteers')).toHaveLength(1);

    agent.info.value = { agentType: 'flow' };
    await nextTick();
    expect(container.props('messageStatus')).toBe(MessageStatus.Streaming);
    expect(container.props('sendWhileStreaming')).toBe(false);
    expect(container.props('pendingSteers')).toEqual([]);

    agent.info.value = { agentType: 'single' };
    await nextTick();
    expect(container.props('sendWhileStreaming')).toBe(true);
    expect(container.props('pendingSteers')).toHaveLength(1);

    await wrapper.setProps({ enableSteer: false });
    expect(container.props('sendWhileStreaming')).toBe(false);
    expect(container.props('pendingSteers')).toEqual([]);
    wrapper.unmount();
  });
});
