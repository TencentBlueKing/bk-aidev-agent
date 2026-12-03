import { mount } from '@vue/test-utils';
import { describe, expect, it, vi } from 'vitest';

import { MessageStatus } from '../ag-ui/types/constants';
import MarkdownContent from '../components/chat-content/markdown-content/markdown-content.vue';
import { getGenerativeMessageText, getMessageGroupText } from './message';
import { GenerativeUIRenderer } from './runtime';

vi.mock('../composables', () => ({ useContainerScrollConsumer: () => undefined }));
vi.mock('../components/markdown-token', () => ({
  CodeContent: { template: '<pre>代码</pre>' }, MermaidContent: { template: '<div />' },
}));
vi.mock('../components/chat-content/vnode-renderer', () => ({
  default: { props: ['tokens'], template: '<p>{{ tokens[1]?.content }}</p>' },
}));

const payload = JSON.stringify({ root: 'load', elements: { load: { type: 'bk.Progress', props: { percent: 72 }, children: [] } } });
const opening = '```generative_ui\n' + payload;
const block = opening + '\n```';

describe('助手界面围栏', () => {
  it('原始围栏闭合后才挂载，后续增量保留已经挂载的 spec 对象', async () => {
    const wrapper = mount(MarkdownContent, {
      props: { assistantContent: true, content: '告警\n' + opening, status: MessageStatus.Streaming },
    });
    expect(wrapper.text()).toContain('正在生成界面');
    expect(wrapper.findComponent(GenerativeUIRenderer).exists()).toBe(false);
    await wrapper.setProps({ content: '告警\n' + block });
    await vi.waitFor(() => expect(wrapper.find('.ai-generative-ui-spec').exists()).toBe(true));
    const spec = wrapper.getComponent(GenerativeUIRenderer).props('spec');
    await wrapper.setProps({ content: '告警\n' + block + '\n总结' });
    await vi.waitFor(() => expect(wrapper.text()).toContain('总结'));
    expect(wrapper.getComponent(GenerativeUIRenderer).props('spec')).toBe(spec);
    wrapper.unmount();
  });

  it('停止时显示不完整提示，普通 Markdown 将同样的内容作为代码', async () => {
    const wrapper = mount(MarkdownContent, {
      props: { assistantContent: true, content: opening, status: MessageStatus.Stop },
    });
    expect(wrapper.text()).toBe('界面内容不完整');
    await wrapper.setProps({ assistantContent: false, content: block });
    await vi.waitFor(() => expect(wrapper.find('pre').exists()).toBe(true));
    expect(wrapper.findComponent(GenerativeUIRenderer).exists()).toBe(false);
    wrapper.unmount();
  });

  it('连续界面中只有闭合的块挂载，坏 JSON 降级时其余内容仍可读', async () => {
    const wrapper = mount(MarkdownContent, {
      props: { assistantContent: true, content: [block, opening].join('\n'), status: MessageStatus.Streaming },
    });
    await vi.waitFor(() => expect(wrapper.findAllComponents(GenerativeUIRenderer)).toHaveLength(1));
    expect(wrapper.text()).toContain('正在生成界面');
    await wrapper.setProps({ status: MessageStatus.Stop });
    expect(wrapper.text()).toContain('界面内容不完整');
    await vi.waitFor(() => expect(wrapper.find('.ai-generative-ui-spec').exists()).toBe(true));

    await wrapper.setProps({
      content: [block, '```generative_ui', 'invalid', '```', '总结'].join('\n'),
      status: MessageStatus.Complete,
    });
    await vi.waitFor(() => expect(wrapper.text()).toContain('总结'));
    expect(wrapper.findAll('.ai-generative-ui-fallback')).toHaveLength(1);
    wrapper.unmount();
  });

  it.each(['chat-x-ui', 'json', 'generative_ui example'])('语言标记 %s 按普通代码渲染', language => {
    const content = ['```' + language, payload, '```'].join('\n');
    const wrapper = mount(MarkdownContent, { props: { assistantContent: true, content } });
    expect(wrapper.findComponent(GenerativeUIRenderer).exists()).toBe(false);
    expect(wrapper.find('pre').exists()).toBe(true);
    expect(getGenerativeMessageText({ role: 'assistant', content })).toBeUndefined();
    wrapper.unmount();
  });

  it('复制、引用保留正文并移除界面代码，只识别顶层显式围栏', () => {
    const text = (content: string) => getGenerativeMessageText({ role: 'assistant', content });
    expect(text(['说明', block, block, '总结'].join('\r\n'))).toBe('说明\n总结');
    expect(text('```generative_ui\ninvalid\n```')).toBe('');
    expect(text(opening)).toBe('');
    expect(text('````md\n' + block + '\n````')).toBeUndefined();
    expect(text('> ' + block.replaceAll('\n', '\n> '))).toBeUndefined();
    expect(text('- ' + block.replaceAll('\n', '\n  '))).toBeUndefined();
    expect(text('::: hljs-left\n' + block + '\n:::')).toBeUndefined();
    expect(getGenerativeMessageText({ role: 'user', content: block })).toBeUndefined();
    expect(getGenerativeMessageText({ role: 'activity', content: { root: 'other' } })).toBeUndefined();
  });

  it('按消息顺序提取可读正文，跳过思考过程并保留普通结构化消息', () => {
    expect(getMessageGroupText([
      { role: 'reasoning', content: '中间推理' },
      { role: 'assistant', content: '告警\n' + block },
      { role: 'activity', content: { status: 'done' } },
    ])).toBe('告警\n{"status":"done"}');
    expect(getMessageGroupText([{ role: 'assistant', content: block }])).toBe('');
  });
});
