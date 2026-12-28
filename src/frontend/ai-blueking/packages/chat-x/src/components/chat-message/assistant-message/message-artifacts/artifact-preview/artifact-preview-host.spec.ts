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

import { ARTIFACT_PREVIEW_TOKEN } from '../../../../../composables/use-artifact-preview';
import ArtifactPreviewHost from './artifact-preview-host.vue';

import type { AIFileInfo } from '../../../../../ag-ui/types/file';

vi.mock('bkui-vue', () => ({
  Button: defineComponent({
    emits: ['click'],
    setup:
      (_, { emit, slots }) =>
      () =>
        h('button', { class: 'mock-btn', onClick: () => emit('click') }, slots.default?.()),
  }),
}));

vi.mock('../../../../message-loading/message-loading.vue', () => ({
  default: defineComponent({
    name: 'MessageLoading',
    setup: () => () => h('div', { class: 'mock-message-loading' }),
  }),
}));

vi.mock('../../../../chat-content/markdown-content/markdown-content.vue', () => ({
  default: defineComponent({
    name: 'MarkdownContent',
    props: { content: { required: true, type: String } },
    setup: props => () => h('div', { class: 'mock-markdown-content' }, props.content),
  }),
}));

const createFile = (overrides: Partial<AIFileInfo> = {}): AIFileInfo => ({
  name: '项目立项书.pdf',
  outputId: 'output-1',
  size: 1024,
  type: 'pdf',
  ...overrides,
});

const createPreviewContext = (overrides: Record<string, unknown> = {}) => ({
  activeArtifactId: ref(''),
  canResolveArtifactUrl: computed(() => true),
  openPreview: vi.fn(),
  resolveArtifactUrls: vi.fn().mockResolvedValue({
    download_url: 'https://example.com/download',
    preview_url: 'https://example.com/preview.pdf',
  }),
  setActiveArtifactId: vi.fn(),
  ...overrides,
});

const mountHost = (file?: AIFileInfo, previewCtx?: unknown) =>
  mount(ArtifactPreviewHost, {
    global: previewCtx ? { provide: { [ARTIFACT_PREVIEW_TOKEN]: previewCtx } } : {},
    props: { file },
  });

describe('ArtifactPreviewHost', () => {
  let wrapper: VueWrapper;

  beforeEach(() => {
    vi.clearAllMocks();
    vi.stubGlobal(
      'fetch',
      vi.fn(async () => new Response('', { headers: { 'Content-Type': 'text/html; charset=utf-8' } })),
    );
  });

  afterEach(() => {
    wrapper?.unmount();
    vi.unstubAllGlobals();
    vi.restoreAllMocks();
  });

  it('未传文件时应展示空态', async () => {
    wrapper = mountHost();
    await flushPromises();

    expect(wrapper.find('.ai-artifact-preview-host-empty').exists()).toBe(true);
  });

  it('PDF 预览服务返回网页时使用沙箱 iframe', async () => {
    const resolveArtifactUrls = vi.fn().mockResolvedValue({
      preview_url: 'https://example.com/file.pdf',
    });
    const file = createFile();
    wrapper = mountHost(file, createPreviewContext({ resolveArtifactUrls }));
    await flushPromises();

    // 常规加载只传 file，不传第二参（避免 (file, undefined)）
    expect(resolveArtifactUrls).toHaveBeenCalledTimes(1);
    expect(resolveArtifactUrls).toHaveBeenCalledWith(file);
    const iframe = wrapper.get('.ai-artifact-url-iframe-preview');
    expect(iframe.attributes('src')).toBe('https://example.com/file.pdf');
    expect(iframe.attributes('sandbox')).toBe('allow-scripts');
    expect(wrapper.find('object').exists()).toBe(false);
  });

  it('后台返回转码 PDF 时只向浏览器阅读器传入已校验的本地副本', async () => {
    vi.spyOn(URL, 'createObjectURL').mockReturnValue('blob:verified');
    vi.stubGlobal(
      'fetch',
      vi.fn(async () => new Response('%PDF-1.7\n', { headers: { 'Content-Type': 'application/pdf' } })),
    );
    wrapper = mountHost(createFile({ name: '报告.docx', type: 'docx' }), createPreviewContext());
    await flushPromises();
    expect(wrapper.find('iframe').exists()).toBe(false);
    const viewer = wrapper.get('object');
    expect(viewer.attributes('type')).toBe('application/pdf');
    expect(viewer.attributes('data')).toBe('blob:verified');
  });

  it('预览服务拒绝跨域读取时提示失败，不能退回无隔离的预览', async () => {
    vi.stubGlobal('fetch', vi.fn().mockRejectedValue(new TypeError('Failed to fetch')));
    wrapper = mountHost(createFile(), createPreviewContext());
    await flushPromises();
    expect(wrapper.find('.ai-artifact-preview-host-error').exists()).toBe(true);
    expect(wrapper.find('iframe, object').exists()).toBe(false);
  });

  it('无取链能力时应展示空态', async () => {
    wrapper = mountHost(createFile(), createPreviewContext({ canResolveArtifactUrl: computed(() => false) }));
    await flushPromises();

    expect(wrapper.find('.ai-artifact-preview-host-empty').exists()).toBe(true);
  });

  it('切换不同 outputId 的文件时应重新加载预览', async () => {
    const resolveArtifactUrls = vi.fn().mockResolvedValue({
      preview_url: 'https://example.com/file.pdf',
    });
    const firstFile = createFile({ outputId: 'output-1' });
    const secondFile = createFile({ outputId: 'output-2' });
    wrapper = mountHost(firstFile, createPreviewContext({ resolveArtifactUrls }));
    await flushPromises();

    await wrapper.setProps({ file: secondFile });
    await flushPromises();

    expect(resolveArtifactUrls).toHaveBeenCalledTimes(2);
    expect(resolveArtifactUrls).toHaveBeenNthCalledWith(1, firstFile);
    expect(resolveArtifactUrls).toHaveBeenLastCalledWith(secondFile);
  });

  it('切换相同 outputId 且类型不变时不应重新加载预览', async () => {
    const resolveArtifactUrls = vi.fn().mockResolvedValue({
      preview_url: 'https://example.com/file.pdf',
    });
    const firstFile = createFile({ name: 'a.pdf', outputId: 'same' });
    const secondFile = createFile({ name: 'b.pdf', outputId: 'same' });
    wrapper = mountHost(firstFile, createPreviewContext({ resolveArtifactUrls }));
    await flushPromises();

    await wrapper.setProps({ file: secondFile });
    await flushPromises();

    expect(resolveArtifactUrls).toHaveBeenCalledTimes(1);
  });

  it('相同 outputId 但 type 变更时应重新加载预览', async () => {
    const resolveArtifactUrls = vi
      .fn()
      .mockResolvedValueOnce({ preview_url: 'https://example.com/a.pdf' })
      .mockResolvedValueOnce({ download_url: 'https://example.com/a.txt' });
    vi.stubGlobal('fetch', vi.fn().mockResolvedValue({ ok: true, text: () => Promise.resolve('txt') }));
    const firstFile = createFile({ name: 'a.pdf', outputId: 'same', type: 'pdf' });
    const secondFile = createFile({ name: 'a.txt', outputId: 'same', type: 'txt' });
    wrapper = mountHost(firstFile, createPreviewContext({ resolveArtifactUrls }));
    await flushPromises();

    await wrapper.setProps({ file: secondFile });
    await flushPromises();

    expect(resolveArtifactUrls).toHaveBeenCalledTimes(2);
    expect(resolveArtifactUrls).toHaveBeenNthCalledWith(1, firstFile);
    expect(resolveArtifactUrls).toHaveBeenLastCalledWith(secondFile);
    expect(wrapper.find('.ai-artifact-txt-preview').text()).toBe('txt');
  });

  it('html 预览只允许沙箱内脚本执行，且安全策略在产物正文之前生效', async () => {
    const fetchSpy = vi.fn().mockResolvedValue({ ok: true, text: () => Promise.resolve('<h1>预览</h1>') });
    vi.stubGlobal('fetch', fetchSpy);
    const resolveArtifactUrls = vi.fn().mockResolvedValue({
      download_url: 'https://example.com/file.html',
    });
    wrapper = mountHost(createFile({ name: 'file.html', type: 'html' }), createPreviewContext({ resolveArtifactUrls }));
    await flushPromises();

    expect(fetchSpy).toHaveBeenCalledWith('https://example.com/file.html', expect.any(Object));
    const iframe = wrapper.get('.ai-artifact-html-preview');
    expect(iframe.attributes('sandbox')).toBe('allow-scripts');
    expect(iframe.attributes('referrerpolicy')).toBe('no-referrer');
    const srcdoc = iframe.attributes('srcdoc') ?? '';
    const policy = new DOMParser()
      .parseFromString(srcdoc, 'text/html')
      .head.querySelector('meta[http-equiv="Content-Security-Policy"]')
      ?.getAttribute('content');
    expect(policy).toContain("default-src 'none'");
    expect(policy).toContain("form-action 'none'");
    expect(policy).toContain("base-uri 'none'");
    expect(policy).toContain("script-src 'unsafe-inline'");
    expect(srcdoc).toContain('<h1>预览</h1>');
    expect(srcdoc.indexOf('Content-Security-Policy')).toBeLessThan(srcdoc.indexOf('<h1>'));
  });

  it('txt 文件应获取下载内容并渲染文本', async () => {
    const fetchSpy = vi.fn().mockResolvedValue({ ok: true, text: () => Promise.resolve('文本预览内容') });
    vi.stubGlobal('fetch', fetchSpy);
    const resolveArtifactUrls = vi.fn().mockResolvedValue({
      download_url: 'https://example.com/file.txt',
    });
    wrapper = mountHost(createFile({ name: 'file.txt', type: 'txt' }), createPreviewContext({ resolveArtifactUrls }));
    await flushPromises();

    expect(fetchSpy).toHaveBeenCalledWith('https://example.com/file.txt', expect.any(Object));
    expect(wrapper.find('.ai-artifact-txt-preview').text()).toBe('文本预览内容');
  });

  it('代码类文件应按 highlight.js 高亮渲染下载内容', async () => {
    const fetchSpy = vi.fn().mockResolvedValue({ ok: true, text: () => Promise.resolve('{"a":1}') });
    vi.stubGlobal('fetch', fetchSpy);
    const resolveArtifactUrls = vi.fn().mockResolvedValue({
      download_url: 'https://example.com/file.json',
    });
    wrapper = mountHost(createFile({ name: 'file.json', type: 'json' }), createPreviewContext({ resolveArtifactUrls }));
    await flushPromises();

    expect(fetchSpy).toHaveBeenCalledWith('https://example.com/file.json', expect.any(Object));
    const codePreview = wrapper.find('.ai-artifact-code-preview');
    expect(codePreview.text()).toBe('{"a":1}');
    // 命中 json 语法高亮，产出 hljs 语义标签
    expect(codePreview.html()).toContain('hljs-attr');
  });

  it('图片文件应使用 download_url 直出 img', async () => {
    const resolveArtifactUrls = vi.fn().mockResolvedValue({
      download_url: 'https://example.com/shot.png',
    });
    wrapper = mountHost(createFile({ name: 'shot.png', type: 'png' }), createPreviewContext({ resolveArtifactUrls }));
    await flushPromises();

    expect(wrapper.find('.ai-artifact-image-preview img').attributes('src')).toBe('https://example.com/shot.png');
  });

  it('markdown 文件应将下载内容传给 MarkdownContent', async () => {
    vi.stubGlobal('fetch', vi.fn().mockResolvedValue({ ok: true, text: () => Promise.resolve('# 标题') }));
    wrapper = mountHost(
      createFile({ name: 'file.md', type: 'markdown' }),
      createPreviewContext({
        resolveArtifactUrls: vi.fn().mockResolvedValue({ download_url: 'https://example.com/file.md' }),
      }),
    );
    await flushPromises();

    expect(wrapper.find('.mock-markdown-content').text()).toBe('# 标题');
  });

  it('type 为 Md 时应将下载内容传给 MarkdownContent', async () => {
    vi.stubGlobal('fetch', vi.fn().mockResolvedValue({ ok: true, text: () => Promise.resolve('# Md 别名') }));
    wrapper = mountHost(
      createFile({ name: '说明.md', type: 'md' }),
      createPreviewContext({
        resolveArtifactUrls: vi.fn().mockResolvedValue({ download_url: 'https://example.com/file.md' }),
      }),
    );
    await flushPromises();

    expect(wrapper.find('.mock-markdown-content').text()).toBe('# Md 别名');
  });

  it('加载失败时应展示错误态，点击重试后再次加载', async () => {
    const resolveArtifactUrls = vi
      .fn()
      .mockRejectedValueOnce(new Error('请求失败'))
      .mockResolvedValueOnce({ preview_url: 'https://example.com/retry.pdf' });
    wrapper = mountHost(createFile(), createPreviewContext({ resolveArtifactUrls }));
    await flushPromises();

    expect(wrapper.find('.ai-artifact-preview-host-error').exists()).toBe(true);

    await wrapper.find('.mock-btn').trigger('click');
    await flushPromises();

    expect(resolveArtifactUrls).toHaveBeenCalledTimes(2);
    expect(resolveArtifactUrls).toHaveBeenLastCalledWith(expect.objectContaining({ outputId: 'output-1' }));
    expect(wrapper.find('.ai-artifact-url-iframe-preview').attributes('src')).toBe('https://example.com/retry.pdf');
  });
});
