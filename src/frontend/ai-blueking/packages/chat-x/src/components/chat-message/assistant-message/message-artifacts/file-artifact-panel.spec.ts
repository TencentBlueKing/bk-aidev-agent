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
import { computed, defineComponent, h, ref } from 'vue';

import { type VueWrapper, flushPromises, mount } from '@vue/test-utils';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import { ARTIFACT_PREVIEW_TOKEN } from '../../../../composables/use-artifact-preview';
import { INPUT_MENTION_TOKEN } from '../../../../composables/use-input-mention';
import FileArtifactPanel from './file-artifact-panel.vue';

import type { SessionArtifact } from '../../../../composables/use-artifact-preview';

vi.mock('tippy.js/dist/tippy.css', () => ({}));

vi.mock('vue-tippy', () => ({
  directive: { mounted: vi.fn(), unmounted: vi.fn() },
}));

vi.mock('bkui-vue', () => ({
  Button: defineComponent({
    emits: ['click'],
    setup:
      (_, { emit, slots }) =>
      () =>
        h('button', { class: 'mock-btn', onClick: () => emit('click') }, slots.default?.()),
  }),
  Input: defineComponent({
    props: { modelValue: { default: '', type: String } },
    emits: ['update:modelValue'],
    setup:
      (props, { emit }) =>
      () =>
        h('input', {
          class: 'mock-input',
          value: props.modelValue,
          onInput: (e: Event) => emit('update:modelValue', (e.target as HTMLInputElement).value),
        }),
  }),
  Loading: defineComponent({
    setup: () => () => h('span', { class: 'mock-loading' }),
  }),
  Message: vi.fn(),
  Exception: defineComponent({
    props: { type: { default: 'empty', type: String } },
    setup: () => () => h('div', { class: 'mock-exception' }),
  }),
}));

const copyMock = vi.fn();
vi.mock('../../../../composables/use-clipboard', () => ({
  useClipboard: () => ({ copy: copyMock }),
}));

vi.mock('../../../message-loading/message-loading.vue', () => ({
  default: defineComponent({
    name: 'MessageLoading',
    setup: () => () => h('div', { class: 'mock-message-loading' }),
  }),
}));

const createArtifact = (overrides: Partial<SessionArtifact> = {}): SessionArtifact => ({
  name: '项目立项书.pdf',
  outputId: 'o1',
  size: 1024,
  type: 'pdf',
  ...overrides,
});

const createPreviewContext = (
  artifacts: SessionArtifact[] = [],
  activeId = '',
  overrides: Record<string, unknown> = {},
) => ({
  activeArtifactId: ref(activeId),
  artifacts: computed(() => artifacts),
  canResolveArtifactUrl: computed(() => true),
  openPreview: vi.fn(),
  resolveArtifactUrls: vi.fn().mockResolvedValue({
    download_url: 'https://example.com/download.pdf',
    preview_url: 'https://example.com/preview.pdf',
  }),
  setActiveArtifactId: vi.fn(),
  ...overrides,
});

const mountPanel = (
  options: { activeId: string; artifacts: SessionArtifact[] },
  previewOverrides?: Record<string, unknown>,
  extraProvide: Record<symbol, unknown> = {},
) => {
  const previewCtx = createPreviewContext(options.artifacts, options.activeId, previewOverrides);
  return {
    previewCtx,
    wrapper: mount(FileArtifactPanel, {
      global: {
        provide: {
          [ARTIFACT_PREVIEW_TOKEN]: previewCtx,
          ...extraProvide,
        },
      },
    }),
  };
};

describe('FileArtifactPanel', () => {
  let wrapper: VueWrapper;

  beforeEach(() => {
    vi.clearAllMocks();
    vi.stubGlobal(
      'fetch',
      vi.fn(async () => new Response('', { headers: { 'Content-Type': 'text/html' } })),
    );
  });

  afterEach(() => {
    wrapper?.unmount();
    vi.unstubAllGlobals();
  });

  it('应该渲染文件列表与数量', () => {
    const artifacts = [
      createArtifact({ outputId: 'a', name: '文档.pdf' }),
      createArtifact({ outputId: 'b', name: '统计.xlsx' }),
    ];
    wrapper = mountPanel({ activeId: '', artifacts }).wrapper;

    expect(wrapper.findAll('.ai-artifact-file-card.is-list').length).toBe(2);
    expect(wrapper.find('.ai-file-artifact-panel-list-title').text()).toContain('2');
  });

  it('命中文件的列表项应带 is-active 态', () => {
    const artifacts = [createArtifact({ outputId: 'a' }), createArtifact({ outputId: 'b' })];
    wrapper = mountPanel({ activeId: artifacts[1].outputId, artifacts }).wrapper;

    const items = wrapper.findAll('.ai-artifact-file-card.is-list');
    expect(items[0].classes()).not.toContain('is-active');
    expect(items[1].classes()).toContain('is-active');
  });

  it('点击其它文件项应写入命中态', async () => {
    const artifacts = [createArtifact({ outputId: 'a' }), createArtifact({ outputId: 'b' })];
    const mounted = mountPanel({ activeId: artifacts[0].outputId, artifacts });
    wrapper = mounted.wrapper;

    await wrapper.findAll('.ai-artifact-file-card.is-list')[1].trigger('click');

    expect(mounted.previewCtx.setActiveArtifactId).toHaveBeenCalledWith(artifacts[1].outputId);
  });

  it('搜索应过滤文件列表', async () => {
    const artifacts = [
      createArtifact({ outputId: 'a', name: '运维文档.pdf' }),
      createArtifact({ outputId: 'b', name: '统计.xlsx' }),
    ];
    wrapper = mountPanel({ activeId: '', artifacts }).wrapper;

    await wrapper.find('.mock-input').setValue('统计');

    const items = wrapper.findAll('.ai-artifact-file-card.is-list');
    expect(items.length).toBe(1);
    expect(items[0].text()).toContain('统计');
  });

  it('未传 onArtifactClick 时预览区应展示无数据', async () => {
    const artifact = createArtifact();
    wrapper = mountPanel(
      { activeId: artifact.outputId, artifacts: [artifact] },
      { canResolveArtifactUrl: computed(() => false) },
    ).wrapper;
    await flushPromises();

    expect(wrapper.find('.ai-artifact-preview-host-empty').exists()).toBe(true);
    expect(wrapper.find('.ai-artifact-url-iframe-preview').exists()).toBe(false);
  });

  it('PDF 在线阅读页需使用 preview_url 并隔离，不能把下载地址当预览地址', async () => {
    const fetchSpy = vi.fn(async () => new Response('', { headers: { 'Content-Type': 'text/html' } }));
    vi.stubGlobal('fetch', fetchSpy);
    const resolveArtifactUrls = vi.fn().mockResolvedValue({
      download_url: 'https://example.com/download.pdf',
      preview_url: 'https://example.com/x.pdf',
    });
    const artifact = createArtifact({ type: 'pdf' });
    wrapper = mountPanel({ activeId: artifact.outputId, artifacts: [artifact] }, { resolveArtifactUrls }).wrapper;
    await flushPromises();

    const iframe = wrapper.find('.ai-artifact-url-iframe-preview');
    expect(iframe.attributes('src')).toBe('https://example.com/x.pdf');
    expect(iframe.attributes('sandbox')).toBe('allow-scripts');
    expect(fetchSpy).toHaveBeenCalledExactlyOnceWith('https://example.com/x.pdf', expect.any(Object));
    expect(resolveArtifactUrls).toHaveBeenCalledTimes(1);
    expect(resolveArtifactUrls).toHaveBeenCalledWith(artifact);
    vi.unstubAllGlobals();
  });

  it('html 文件应使用 download_url 拉取并用 iframe srcdoc 渲染', async () => {
    const fetchSpy = vi.fn().mockResolvedValue({ ok: true, text: () => Promise.resolve('<h1>hi</h1>') });
    vi.stubGlobal('fetch', fetchSpy);
    const resolveArtifactUrls = vi.fn().mockResolvedValue({
      download_url: 'https://example.com/page.html',
      preview_url: 'https://example.com/preview.pdf',
    });
    const artifact = createArtifact({
      name: 'page.html',
      type: 'html',
    });
    wrapper = mountPanel({ activeId: artifact.outputId, artifacts: [artifact] }, { resolveArtifactUrls }).wrapper;
    await flushPromises();

    expect(fetchSpy).toHaveBeenCalledWith('https://example.com/page.html', expect.any(Object));
    const iframe = wrapper.find('.ai-artifact-html-preview');
    expect(iframe.attributes('srcdoc')).toContain('<h1>hi</h1>');
    expect(iframe.attributes('sandbox')).toBe('allow-scripts');
    await wrapper.get('.ai-file-artifact-panel-preview-header-action').trigger('click');
    expect(copyMock).toHaveBeenCalledWith('<h1>hi</h1>');
    vi.unstubAllGlobals();
  });

  it('html 拉取失败应展示错误态', async () => {
    const fetchSpy = vi.fn().mockRejectedValue(new Error('EOF'));
    vi.stubGlobal('fetch', fetchSpy);
    const resolveArtifactUrls = vi.fn().mockResolvedValue({
      download_url: 'https://example.com/page.html',
    });
    const artifact = createArtifact({ name: 'page.html', type: 'html' });
    wrapper = mountPanel({ activeId: artifact.outputId, artifacts: [artifact] }, { resolveArtifactUrls }).wrapper;
    await flushPromises();

    expect(wrapper.find('.ai-artifact-preview-host-error').exists()).toBe(true);
    vi.unstubAllGlobals();
  });

  it('异步取链过程中应展示 MessageLoading', async () => {
    let resolveUrls: (value: { preview_url: string }) => void = () => {};
    const resolveArtifactUrls = vi.fn(
      () =>
        new Promise<{ preview_url: string }>(resolve => {
          resolveUrls = resolve;
        }),
    );
    const artifact = createArtifact();
    wrapper = mountPanel({ activeId: artifact.outputId, artifacts: [artifact] }, { resolveArtifactUrls }).wrapper;

    expect(wrapper.find('.mock-message-loading').exists()).toBe(true);

    resolveUrls({ preview_url: 'https://example.com/x.pdf' });
    await flushPromises();

    expect(wrapper.find('.mock-message-loading').exists()).toBe(false);
    expect(wrapper.find('.ai-artifact-url-iframe-preview').exists()).toBe(true);
  });

  it('无命中文件时应展示空态', () => {
    wrapper = mountPanel({ activeId: 'not-exist', artifacts: [createArtifact()] }).wrapper;

    expect(wrapper.find('.ai-artifact-preview-host-empty').exists()).toBe(true);
  });

  it('pdf 等非文本文件不应展示复制按钮', async () => {
    const artifact = createArtifact({ type: 'pdf' });
    wrapper = mountPanel({ activeId: artifact.outputId, artifacts: [artifact] }).wrapper;
    await flushPromises();

    expect(wrapper.find('.ai-file-artifact-panel-preview-header-action .ai-copy-icon').exists()).toBe(false);
  });

  it('代码文件预览就绪后点击复制应写入剪贴板', async () => {
    const fetchSpy = vi.fn().mockResolvedValue({
      ok: true,
      text: () => Promise.resolve('console.log(1)'),
    });
    vi.stubGlobal('fetch', fetchSpy);
    const resolveArtifactUrls = vi.fn().mockResolvedValue({
      download_url: 'https://example.com/app.js',
    });
    const artifact = createArtifact({ name: 'app.js', type: 'js' });
    wrapper = mountPanel({ activeId: artifact.outputId, artifacts: [artifact] }, { resolveArtifactUrls }).wrapper;
    await flushPromises();

    const copyBtn = wrapper.find('.ai-file-artifact-panel-preview-header-action');
    expect(copyBtn.exists()).toBe(true);
    expect(copyBtn.classes()).not.toContain('is-disabled');

    await copyBtn.trigger('click');

    expect(copyMock).toHaveBeenCalledWith('console.log(1)');
    vi.unstubAllGlobals();
  });

  it('文本预览加载中复制按钮应禁用', async () => {
    let resolveFetch: (value: { ok: boolean; text: () => Promise<string> }) => void = () => {};
    const fetchSpy = vi.fn(
      () =>
        new Promise<{ ok: boolean; text: () => Promise<string> }>(resolve => {
          resolveFetch = resolve;
        }),
    );
    vi.stubGlobal('fetch', fetchSpy);
    const resolveArtifactUrls = vi.fn().mockResolvedValue({
      download_url: 'https://example.com/app.js',
    });
    const artifact = createArtifact({ name: 'app.js', type: 'js' });
    wrapper = mountPanel({ activeId: artifact.outputId, artifacts: [artifact] }, { resolveArtifactUrls }).wrapper;
    await flushPromises();

    const copyBtn = wrapper.find('.ai-file-artifact-panel-preview-header-action');
    expect(copyBtn.classes()).toContain('is-disabled');

    resolveFetch({ ok: true, text: () => Promise.resolve('ok') });
    await flushPromises();

    expect(copyBtn.classes()).not.toContain('is-disabled');
    vi.unstubAllGlobals();
  });

  it('无产物时应展示整块空态，不渲染文件列表与预览区', () => {
    wrapper = mountPanel({ activeId: '', artifacts: [] }).wrapper;

    expect(wrapper.find('.ai-file-artifact-panel.is-empty').exists()).toBe(true);
    expect(wrapper.find('.mock-exception').exists()).toBe(true);
    expect(wrapper.find('.ai-file-artifact-panel-list').exists()).toBe(false);
    expect(wrapper.find('.ai-file-artifact-panel-preview').exists()).toBe(false);
  });

  describe('引用到输入框', () => {
    it('无输入框上下文时预览头不展示引用', async () => {
      const artifact = createArtifact({ type: 'pdf' });
      wrapper = mountPanel({ activeId: artifact.outputId, artifacts: [artifact] }).wrapper;
      await flushPromises();

      expect(wrapper.findAll('.ai-file-artifact-panel-preview-header-action')).toHaveLength(1);
    });

    it('有输入框上下文时预览头展示引用，点击后按 outputId 插入', async () => {
      const insertMention = vi.fn();
      const artifact = createArtifact({ type: 'pdf', outputId: 'o1', name: '项目立项书.pdf' });
      wrapper = mountPanel({ activeId: artifact.outputId, artifacts: [artifact] }, undefined, {
        [INPUT_MENTION_TOKEN]: { insertMention },
      }).wrapper;
      await flushPromises();

      const actions = wrapper.findAll('.ai-file-artifact-panel-preview-header-action');
      expect(actions).toHaveLength(2);
      await actions[0].trigger('click');

      expect(insertMention).toHaveBeenCalledWith({ id: 'o1', type: 'artifact', name: '项目立项书.pdf' });
    });
  });
});
