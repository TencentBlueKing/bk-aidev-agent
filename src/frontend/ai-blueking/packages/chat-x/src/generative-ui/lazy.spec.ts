import { mount } from '@vue/test-utils';
import { expect, it, vi } from 'vitest';

import { ChatContainer } from '../index';
import { MessageRole, MessageStatus } from '../ag-ui/types';

const { loaded, getBaseCatalog } = vi.hoisted(() => ({
  loaded: vi.fn(),
  getBaseCatalog: vi.fn(() => { throw new Error('目录加载失败'); }),
}));

vi.mock('./runtime', async importOriginal => {
  loaded();
  return importOriginal();
});
vi.mock('./bkui/base-catalog', () => ({ getBaseCatalog }));

it('普通消息不加载生成式运行时，默认目录异常仅影响已闭合的围栏', async () => {
  const msg = { id: 'a', messageId: 'a', role: MessageRole.Assistant, status: MessageStatus.Complete };
  const wrapper = mount(ChatContainer, {
    props: { modelValue: '', messages: [{ ...msg, content: '消息正文' }] },
    global: { stubs: { ResizeLayout: { template: '<slot name="main" />' }, ChatInput: true } },
  });
  expect(wrapper.text()).toContain('消息正文');
  expect(loaded).not.toHaveBeenCalled();
  expect(getBaseCatalog).not.toHaveBeenCalled();
  await wrapper.setProps({ messages: [{ ...msg, content: '消息正文\n```generative_ui\n{}\n```' }] });
  await vi.waitFor(() => expect(wrapper.text()).toContain('界面暂时无法显示'));
  expect(wrapper.text()).toContain('消息正文');
  expect(loaded).toHaveBeenCalledOnce();
  expect(getBaseCatalog).toHaveBeenCalledOnce();
  wrapper.unmount();
});
