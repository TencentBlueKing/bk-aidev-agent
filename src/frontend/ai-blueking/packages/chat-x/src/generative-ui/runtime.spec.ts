import { flushPromises, mount } from '@vue/test-utils';
import { defineComponent, h, nextTick, onMounted, ref, shallowRef } from 'vue';
import { Table } from 'bkui-vue';
import { describe, expect, it, vi } from 'vitest';
import { z } from 'zod';

import { MessageRole, MessageStatus, type Message } from '../ag-ui/types';
import { RenderMode } from '../common';
import ChatContainer from '../components/chat-container/chat-container.vue';
import { bkuiCatalog } from './bkui/catalog';
import { bkuiRegistry } from './bkui/vue';
import { defineUICatalog, type ChatXUICardV1 } from './catalog';
import { createGenerativeUI, GenerativeUIRenderer, provideGenerativeUI } from './runtime';

const catalog = defineUICatalog({
  id: 'monitor', version: '1', extends: [bkuiCatalog],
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
  return createGenerativeUI({ catalog, presets: [bkuiRegistry], components: { Summary }, actions: { open } });
}

const binding = { action: 'open', params: { id: 'A-1024' } };
const card: ChatXUICardV1 = {
  protocolVersion: 1, catalog: { id: 'monitor', version: '1' }, fallbackText: '告警摘要文本',
  spec: {
    root: 'card', elements: {
      card: { type: 'bk.Card', props: { title: '当前告警' }, children: ['summary', 'button'] },
      summary: { type: 'Summary', props: { title: '告警 A-1024' }, children: [], on: { open: binding } },
      button: { type: 'bk.Button', props: { label: '查看详情' }, children: [], on: { press: binding } },
    },
  },
};

describe('GenerativeUIRenderer', () => {
  it('把蓝鲸与业务组件组合在同一张卡片，只响应用户操作', async () => {
    const open = vi.fn();
    const wrapper = mount(GenerativeUIRenderer, { props: { card, generativeUi: makeRuntime(open) } });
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

  it('把表格列键映射为蓝鲸字段，并保留标签、提示和数据值', () => {
    const columns = [{ key: 'host', label: '主机' }];
    const rows = [{ host: 'server-01' }];
    const wrapper = mount(GenerativeUIRenderer, {
      props: { generativeUi: makeRuntime(), card: { ...card, spec: {
        root: 'root', elements: {
          root: { type: 'bk.Card', props: { title: '主机概览' }, children: ['tag', 'alert', 'table'] },
          tag: { type: 'bk.Tag', props: { label: '在线' }, children: [] },
          alert: { type: 'bk.Alert', props: { title: '检查主机负载' }, children: [] },
          table: { type: 'bk.Table', props: { columns, rows }, children: [] },
        },
      } } },
    });
    expect(wrapper.text()).toContain('在线');
    expect(wrapper.text()).toContain('检查主机负载');
    expect(wrapper.getComponent(Table).props('columns')).toEqual([{ field: 'host', label: '主机' }]);
    expect(wrapper.getComponent(Table).props('data')).toEqual(rows);
    wrapper.unmount();
  });

  it('执行中禁止重复点击，错误反馈后可重试', async () => {
    let reject!: () => void;
    const open = vi.fn().mockImplementationOnce(() => new Promise<void>((_, fail) => { reject = fail; }));
    const wrapper = mount(GenerativeUIRenderer, { props: { card, generativeUi: makeRuntime(open) } });
    const button = wrapper.get('button');
    await button.trigger('click');
    await wrapper.get('a').trigger('click');
    expect(button.attributes('disabled')).toBeDefined();
    expect(open).toHaveBeenCalledTimes(1);
    reject();
    await flushPromises();
    expect(wrapper.get('[role="alert"]').text()).toContain('重试');
    await button.trigger('click');
    await flushPromises();
    expect(open).toHaveBeenCalledTimes(2);
    expect(wrapper.find('[role="alert"]').exists()).toBe(false);
  });

  it('经宿主继承目录，容器可覆盖目录，分享和多选只读逐层生效', async () => {
    const parentOpen = vi.fn();
    const localOpen = vi.fn();
    const parentRuntime = makeRuntime(parentOpen);
    const localRuntime = makeRuntime(localOpen);
    const parentReadonly = ref(false);
    const localMode = ref(RenderMode.Chat);
    const container = shallowRef<InstanceType<typeof ChatContainer>>();
    const messages: Message[] = [{
      role: MessageRole.Assistant, content: '告警', id: 'a', messageId: 'a', status: MessageStatus.Complete,
    }];
    const containerProps = { messages, modelValue: '' };
    const slots = { default: () => h(GenerativeUIRenderer, { card }) };
    const Host = defineComponent({
      setup: () => () => h('section', [
        h(ChatContainer, { ...containerProps, ref: container }, slots),
        h(ChatContainer, { ...containerProps, generativeUi: localRuntime, renderMode: localMode.value }, slots),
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
    const inheritedCard = inherited.getComponent(GenerativeUIRenderer);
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

  it('缺少注册或版本不一致时显示摘要', async () => {
    const wrapper = mount(GenerativeUIRenderer, { props: { card } });
    expect(wrapper.text()).toBe(card.fallbackText);
    await wrapper.setProps({ generativeUi: makeRuntime(), card: { ...card, protocolVersion: 2 } });
    expect(wrapper.text()).toBe(card.fallbackText);
  });

  it('指出缺少、重复或未声明的实现', () => {
    expect(() => createGenerativeUI({ catalog, actions: { open: vi.fn() } })).toThrow('bk.Card');
    expect(() => createGenerativeUI({ catalog, presets: [bkuiRegistry, bkuiRegistry] })).toThrow('重复');
    expect(() => createGenerativeUI({ catalog, presets: [bkuiRegistry], components: { Summary } })).toThrow('open');
    expect(() => createGenerativeUI({ catalog, components: { Unknown: Summary } })).toThrow('Unknown');
  });
});
