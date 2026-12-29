import { flushPromises, mount } from '@vue/test-utils';
import { defineComponent, h, nextTick, onMounted, ref, shallowRef } from 'vue';
import { describe, expect, it, vi } from 'vitest';
import { z } from 'zod';

import { MessageRole, MessageStatus, type Message } from '../ag-ui/types';
import { RenderMode } from '../common';
import ChatContainer from '../components/chat-container/chat-container.vue';
import MessageContainer from '../components/chat-message/message-container/message-container.vue';
import { baseCatalog } from './agent';
import { defineUICatalog, type ChatXUISpec } from './catalog';
import { createGenerativeUI, GenerativeUIRenderer, provideGenerativeUI } from './runtime';

const catalog = defineUICatalog({
  id: 'monitor', version: '1', extends: [baseCatalog],
  components: {
    Summary: { description: '告警摘要', props: z.strictObject({ title: z.string() }), events: ['open'] },
  },
  actions: {
    open: { description: '查看告警', params: z.strictObject({ id: z.string() }) },
  },
});

const Summary = defineComponent({
  props: { title: String },
  emits: ['open'],
  setup(props, { emit }) {
    onMounted(() => emit('open'));
    return () => h('a', { onClick: () => emit('open') }, props.title);
  },
});

function makeRuntime(open = vi.fn()) {
  return createGenerativeUI({ catalog, components: { Summary }, actions: { open } });
}

const binding = { action: 'open', params: { id: 'A-1024' } };
const spec: ChatXUISpec = {
    root: 'card', elements: {
      card: { type: 'bk.Card', props: { title: '当前告警' }, children: ['summary', 'button'] },
      summary: { type: 'Summary', props: { title: '告警 A-1024' }, children: [], on: { open: binding } },
      button: { type: 'bk.Button', props: { title: '查看详情' }, children: [], on: { click: binding } },
    },
};

function assistantMessage(ui: ChatXUISpec): Message {
  return {
    id: 'a', messageId: 'a', role: MessageRole.Assistant, status: MessageStatus.Complete,
    content: ['```generative_ui', JSON.stringify(ui), '```'].join('\n'),
  };
}

describe('GenerativeUIRenderer', () => {
  it('同一 spec 渲染蓝鲸和业务组件，挂载时不执行业务动作', async () => {
    const open = vi.fn();
    const wrapper = mount(GenerativeUIRenderer, { props: { spec, generativeUi: makeRuntime(open) } });
    await flushPromises();
    expect(wrapper.text()).toContain('当前告警');
    expect(wrapper.get('a').text()).toBe('告警 A-1024');
    expect(open).not.toHaveBeenCalled();
    await wrapper.get('a').trigger('click');
    await flushPromises();
    expect(open).toHaveBeenCalledExactlyOnceWith({ id: 'A-1024' });
    await wrapper.get('button').trigger('click');
    await flushPromises();
    expect(open).toHaveBeenCalledTimes(2);
  });

  it('执行中禁止重复点击，错误反馈后可重试', async () => {
    let reject!: () => void;
    const open = vi.fn().mockImplementationOnce(() => new Promise<void>((_, fail) => { reject = fail; }));
    const wrapper = mount(GenerativeUIRenderer, { props: { spec, generativeUi: makeRuntime(open) } });
    const button = wrapper.get('button');
    await button.trigger('click');
    await wrapper.get('a').trigger('click');
    expect(button.attributes('disabled')).toBeDefined();
    expect(wrapper.element.hasAttribute('inert')).toBe(true);
    expect(open).toHaveBeenCalledTimes(1);
    reject();
    await flushPromises();
    expect(wrapper.get('[role="alert"]').text()).toContain('重试');
    expect(wrapper.element.hasAttribute('inert')).toBe(false);
    await button.trigger('click');
    await flushPromises();
    expect(open).toHaveBeenCalledTimes(2);
    expect(wrapper.find('[role="alert"]').exists()).toBe(false);
  });

  it('分享时可以选择、复制和查找文本，业务动作仍被拦截', async () => {
    const open = vi.fn();
    const wrapper = mount(GenerativeUIRenderer, { props: { spec, generativeUi: makeRuntime(open), readonly: true } });
    expect(wrapper.element.hasAttribute('inert')).toBe(false);
    const summary = wrapper.get('a').element;
    for (const event of [
      new Event('pointerdown', { bubbles: true, cancelable: true }),
      new KeyboardEvent('keydown', { key: 'c', ctrlKey: true, bubbles: true, cancelable: true }),
      new KeyboardEvent('keydown', { key: 'f', metaKey: true, bubbles: true, cancelable: true }),
      new KeyboardEvent('keydown', { key: 'Tab', bubbles: true, cancelable: true }),
    ]) expect(summary.dispatchEvent(event)).toBe(true);
    await wrapper.get('a').trigger('click');
    await flushPromises();
    expect(open).not.toHaveBeenCalled();
    wrapper.unmount();
  });

  it('经宿主继承目录，容器可覆盖目录，分享和多选只读逐层生效', async () => {
    const parentOpen = vi.fn();
    const localOpen = vi.fn();
    const parentRuntime = makeRuntime(parentOpen);
    const localRuntime = makeRuntime(localOpen);
    const parentReadonly = ref(false);
    const localMode = ref(RenderMode.Chat);
    const container = shallowRef<InstanceType<typeof ChatContainer>>();
    const containerProps = { messages: [assistantMessage(spec)], modelValue: '' };
    const Host = defineComponent({
      setup: () => () => h('section', [
        h(ChatContainer, { ...containerProps, ref: container }),
        h(ChatContainer, { ...containerProps, generativeUi: localRuntime, renderMode: localMode.value }),
      ]),
    });
    const wrapper = mount(defineComponent({
      setup() {
        provideGenerativeUI(() => parentRuntime, () => parentReadonly.value);
        return () => h(Host);
      },
    }), {
      global: { stubs: { ResizeLayout: { template: '<slot name="main" />' }, ChatInput: true } },
    });
    const [inherited, local] = wrapper.findAllComponents(ChatContainer);
    const inheritedCard = await vi.waitFor(() => inherited.getComponent(GenerativeUIRenderer));
    const localCard = local.getComponent(GenerativeUIRenderer);
    await inheritedCard.get('a').trigger('click');
    await localCard.get('a').trigger('click');
    await flushPromises();
    expect(parentOpen).toHaveBeenCalledExactlyOnceWith({ id: 'A-1024' });
    expect(localOpen).toHaveBeenCalledExactlyOnceWith({ id: 'A-1024' });

    localMode.value = RenderMode.Share;
    await nextTick();
    expect(localCard.get('button').attributes('disabled')).toBeDefined();
    expect(inheritedCard.get('button').attributes('disabled')).toBeUndefined();

    parentReadonly.value = true;
    localMode.value = RenderMode.Chat;
    await nextTick();
    await localCard.get('a').trigger('click');
    expect(localOpen).toHaveBeenCalledTimes(1);
    expect(localCard.get('button').attributes('disabled')).toBeDefined();

    parentReadonly.value = false;
    container.value!.enterShareMode();
    await nextTick();
    expect(localCard.get('button').attributes('disabled')).toBeUndefined();
    expect(inheritedCard.get('button').attributes('disabled')).toBeDefined();
    container.value!.exitShareMode();
    await nextTick();
    expect(inheritedCard.get('button').attributes('disabled')).toBeUndefined();
    wrapper.unmount();
  });

  it('独立 MessageContainer 的分享和多选限制表单、链接及宿主动作，退出后恢复', async () => {
    const open = vi.fn();
    const runtime = makeRuntime(open);
    const messages = [assistantMessage({
      root: 'card',
      elements: {
        card: { type: 'bk.Card', props: {}, children: ['input', 'link', 'summary'] },
        input: { type: 'bk.Input', props: { modelValue: 'A-1024' }, children: [] },
        link: { type: 'bk.Link', props: { href: '/details' }, children: [] },
        summary: spec.elements.summary!,
      },
    })];
    const messageGroups = [{ uid: 'g', type: MessageRole.Assistant, checked: false, isHover: false, messages }];
    const mode = ref(RenderMode.Share);
    const selecting = ref(false);
    const wrapper = mount(defineComponent({
      setup() {
        provideGenerativeUI(() => runtime);
        return () => h(MessageContainer, { messages, messageGroups, renderMode: mode.value, enableSelection: selecting.value });
      },
    }));
    const card = await vi.waitFor(() => wrapper.getComponent(GenerativeUIRenderer));
    expect(card.get('input').attributes('disabled')).toBeDefined();
    expect(card.find('a[href="/details"]').exists()).toBe(false);
    await card.getComponent(Summary).trigger('click');
    expect(open).not.toHaveBeenCalled();

    mode.value = RenderMode.Chat;
    await nextTick();
    expect(card.get('input').attributes('disabled')).toBeUndefined();
    expect(card.find('a[href="/details"]').exists()).toBe(true);
    await card.getComponent(Summary).trigger('click');
    await flushPromises();
    expect(open).toHaveBeenCalledExactlyOnceWith({ id: 'A-1024' });

    selecting.value = true;
    await nextTick();
    await card.getComponent(Summary).trigger('click');
    expect(open).toHaveBeenCalledTimes(1);
    wrapper.unmount();
  });

  it('ChatContainer 默认渲染基础组件，按当前目录校验助手消息', async () => {
    const alert = assistantMessage({
      root: 'status', elements: { status: { type: 'bk.Alert', props: { title: '告警已恢复' }, children: [] } },
    });
    const wrapper = mount(ChatContainer, {
      props: { modelValue: '', messages: [alert] },
      global: { stubs: { ResizeLayout: { template: '<slot name="main" />' }, ChatInput: true } },
    });
    await vi.waitFor(() => expect(wrapper.get('.ai-generative-ui-spec').text()).toContain('告警已恢复'));
    await wrapper.setProps({ messages: [assistantMessage(spec)] });
    await vi.waitFor(() => expect(wrapper.find('.ai-generative-ui-fallback').exists()).toBe(true));
    await wrapper.setProps({ generativeUi: makeRuntime() });
    await vi.waitFor(() => expect(wrapper.get('.ai-generative-ui-spec a').text()).toBe('告警 A-1024'));
    await wrapper.setProps({ messages: [assistantMessage({ ...spec, root: 'missing' })] });
    await vi.waitFor(() => expect(wrapper.find('.ai-generative-ui-fallback').exists()).toBe(true));
    wrapper.unmount();
  });

  it('指出缺少、重复或未声明的实现', () => {
    expect(() => createGenerativeUI({ catalog, actions: { open: vi.fn() } })).toThrow('缺少组件实现');
    const preset = { components: { Summary } };
    expect(() => createGenerativeUI({ catalog, presets: [preset, preset] })).toThrow('重复');
    expect(() => createGenerativeUI({ catalog, components: { Summary } })).toThrow('open');
    expect(() => createGenerativeUI({ catalog, components: { Unknown: Summary } })).toThrow('Unknown');
  });
});
