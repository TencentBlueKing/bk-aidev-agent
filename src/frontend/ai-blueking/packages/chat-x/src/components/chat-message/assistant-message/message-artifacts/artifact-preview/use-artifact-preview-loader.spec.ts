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
import { defineComponent, h, shallowRef } from 'vue';

import { flushPromises, mount } from '@vue/test-utils';
import { afterEach, describe, expect, it, vi } from 'vitest';

import { useArtifactPreviewLoader } from './use-artifact-preview-loader';

import type { AIFileInfo, ArtifactUrlResult } from '../../../../../ag-ui/types/file';

const createFile = (type: string, name = `a.${type}`): AIFileInfo => ({
  name,
  outputId: '1',
  size: 1,
  type,
});

const createDeferred = <T>() => {
  let resolve: ((value: T) => void) | undefined;
  const promise = new Promise<T>(resolvePromise => {
    resolve = resolvePromise;
  });
  if (!resolve) {
    throw new Error('延迟 Promise 未初始化');
  }
  return { promise, resolve };
};

describe('use-artifact-preview-loader', () => {
  afterEach(() => {
    vi.unstubAllGlobals();
    vi.restoreAllMocks();
  });

  const mountLoader = (opts: {
    canResolve?: boolean;
    file: AIFileInfo | undefined;
    resolveUrls: (file: AIFileInfo) => Promise<ArtifactUrlResult>;
  }) => {
    let api: ReturnType<typeof useArtifactPreviewLoader> | undefined;
    const fileRef = shallowRef(opts.file);
    const Comp = defineComponent({
      setup() {
        api = useArtifactPreviewLoader({
          canResolve: () => opts.canResolve !== false,
          getFile: () => fileRef.value,
          resolveUrls: opts.resolveUrls,
        });
        return () => h('div');
      },
    });
    const wrapper = mount(Comp);
    if (!api) {
      throw new Error('加载器未初始化');
    }
    return {
      api,
      setFile: (file: AIFileInfo | undefined) => {
        fileRef.value = file;
      },
      wrapper,
    };
  };

  it('无取链能力时应为 empty', async () => {
    const { api, wrapper } = mountLoader({
      canResolve: false,
      file: createFile('pdf'),
      resolveUrls: vi.fn(),
    });

    await api.load();

    expect(api.status.value).toBe('empty');
    wrapper.unmount();
  });

  it.each(['application/pdf', 'application/octet-stream'])(
    '仅返回无后缀的 preview_url 时，验证 %s 的 PDF 内容并释放临时地址',
    async mime => {
      const fetchSpy = vi.fn(async () => new Response('%PDF-1.7\n', { headers: { 'Content-Type': mime } }));
      vi.stubGlobal('fetch', fetchSpy);
      const create = vi.spyOn(URL, 'createObjectURL').mockReturnValueOnce('blob:one').mockReturnValueOnce('blob:two');
      const revoke = vi.spyOn(URL, 'revokeObjectURL').mockImplementation(() => {});
      const { api, wrapper } = mountLoader({
        file: createFile('docx'),
        resolveUrls: vi.fn().mockResolvedValue({ preview_url: 'https://example.com/preview?sig=x%2Fy' }),
      });

      await api.load();

      expect(api.status.value).toBe('ready');
      expect(fetchSpy).toHaveBeenCalledWith(
        'https://example.com/preview?sig=x%2Fy',
        expect.objectContaining({ referrerPolicy: 'no-referrer' }),
      );
      expect(create).toHaveBeenCalledWith(expect.objectContaining({ type: 'application/pdf' }));
      expect(api.renderer.value).toBe('pdf');
      expect(api.previewUrl.value).toBe('blob:one');
      await api.load();
      expect(revoke).toHaveBeenCalledWith('blob:one');
      expect(api.previewUrl.value).toBe('blob:two');
      wrapper.unmount();
      expect(revoke).toHaveBeenCalledWith('blob:two');
    },
  );

  it('本地上传的 PDF 也必须检验文件内容，只释放预览自己创建的 URL', async () => {
    const source = `blob:${window.location.origin}/local-pdf`;
    const revoke = vi.spyOn(URL, 'revokeObjectURL').mockImplementation(() => {});
    vi.spyOn(URL, 'createObjectURL').mockReturnValue('blob:verified');
    vi.stubGlobal(
      'fetch',
      vi.fn(async () => new Response('%PDF-1.5\n', { headers: { 'Content-Type': 'application/pdf' } })),
    );
    const { api, wrapper } = mountLoader({
      file: createFile('pdf'),
      resolveUrls: vi.fn().mockResolvedValue({ download_url: source, preview_url: source }),
    });
    await api.load();
    expect(api.renderer.value).toBe('pdf');
    expect(api.previewUrl.value).toBe('blob:verified');
    wrapper.unmount();
    expect(revoke).toHaveBeenCalledExactlyOnceWith('blob:verified');
  });

  it.each(['data:text/plain,abc', 'blob:https://other.test/file', 'file:///x', '//other.test/file'])(
    '不请求不允许的预览地址 %s，也不保留旧地址',
    async preview_url => {
      const fetchSpy = vi.fn(async () => new Response('', { headers: { 'Content-Type': 'text/html' } }));
      vi.stubGlobal('fetch', fetchSpy);
      const resolveUrls = vi
        .fn()
        .mockResolvedValueOnce({ preview_url: '/view' })
        .mockResolvedValueOnce({ preview_url });
      const { api, wrapper } = mountLoader({ file: createFile('pdf'), resolveUrls });
      await api.load();
      expect(api.status.value).toBe('ready');
      fetchSpy.mockClear();
      await api.load();
      expect(api.status.value).toBe('error');
      expect(api.previewUrl.value).toBe('');
      expect(fetchSpy).not.toHaveBeenCalled();
      wrapper.unmount();
    },
  );

  it.each(['application/pdf', 'application/octet-stream', 'image/svg+xml'])(
    '不将非 PDF 数据 %s 交给原生阅读器或普通 iframe',
    async mime => {
      const create = vi.spyOn(URL, 'createObjectURL');
      vi.stubGlobal(
        'fetch',
        vi.fn(async () => new Response('<h1>其他内容</h1>', { headers: { 'Content-Type': mime } })),
      );
      const { api, wrapper } = mountLoader({
        file: createFile('pdf'),
        resolveUrls: vi.fn().mockResolvedValue({ preview_url: 'https://example.com/file.pdf' }),
      });
      await api.load();
      expect(api.status.value).toBe('error');
      expect(api.previewUrl.value).toBe('');
      expect(create).not.toHaveBeenCalled();
      wrapper.unmount();
    },
  );

  it('浏览器禁用内置 PDF 阅读器时停止下载，不创建预览地址', async () => {
    vi.stubGlobal('navigator', { pdfViewerEnabled: false });
    const fetchSpy = vi.fn(async () => new Response('%PDF-1.7\n', { headers: { 'Content-Type': 'application/pdf' } }));
    vi.stubGlobal('fetch', fetchSpy);
    const { api, wrapper } = mountLoader({
      file: createFile('pdf'),
      resolveUrls: vi.fn().mockResolvedValue({ preview_url: '/preview' }),
    });
    await api.load();
    expect(api.status.value).toBe('error');
    expect(api.previewUrl.value).toBe('');
    expect(fetchSpy).toHaveBeenCalledWith(
      expect.any(String),
      expect.objectContaining({ signal: expect.objectContaining({ aborted: true }) }),
    );
    wrapper.unmount();
  });

  it('切换文件后终止 PDF 请求，过期响应不能创建地址或覆盖新文件', async () => {
    const pending = createDeferred<Response>();
    const create = vi.spyOn(URL, 'createObjectURL');
    const fetchSpy = vi.fn().mockReturnValueOnce(pending.promise);
    vi.stubGlobal('fetch', fetchSpy);
    const { api, setFile, wrapper } = mountLoader({
      file: createFile('pdf'),
      resolveUrls: vi
        .fn()
        .mockResolvedValueOnce({ preview_url: '/view' })
        .mockResolvedValueOnce({ download_url: '/photo.jpg' }),
    });
    const first = api.load();
    await flushPromises();
    setFile(createFile('jpg'));
    await api.load();
    pending.resolve(new Response('%PDF-1.7\n', { headers: { 'Content-Type': 'application/pdf' } }));
    await first;
    expect(fetchSpy).toHaveBeenCalledWith(
      expect.any(String),
      expect.objectContaining({ signal: expect.objectContaining({ aborted: true }) }),
    );
    expect(create).not.toHaveBeenCalled();
    expect(api.renderer.value).toBe('image');
    expect(api.previewUrl.value).toBe('');
    wrapper.unmount();
  });

  it('图片应使用 download_url 且不 fetch', async () => {
    const fetchSpy = vi.fn();
    vi.stubGlobal('fetch', fetchSpy);
    const { api, wrapper } = mountLoader({
      file: createFile('png', 'shot.png'),
      resolveUrls: vi.fn().mockResolvedValue({ download_url: 'https://example.com/shot.png' }),
    });

    await api.load();

    expect(api.status.value).toBe('ready');
    expect(api.downloadUrl.value).toBe('https://example.com/shot.png');
    expect(api.renderer.value).toBe('image');
    expect(fetchSpy).not.toHaveBeenCalled();
    wrapper.unmount();
  });

  it('图片缺 download_url 时应为 empty', async () => {
    const { api, wrapper } = mountLoader({
      file: createFile('png', 'shot.png'),
      resolveUrls: vi.fn().mockResolvedValue({ preview_url: 'https://example.com/shot.png' }),
    });

    await api.load();

    expect(api.status.value).toBe('empty');
    wrapper.unmount();
  });

  it('txt 应 fetch download_url 得到 content', async () => {
    vi.stubGlobal('fetch', vi.fn().mockResolvedValue({ ok: true, text: () => Promise.resolve('hello txt') }));
    const { api, wrapper } = mountLoader({
      file: createFile('txt'),
      resolveUrls: vi.fn().mockResolvedValue({
        download_url: 'https://example.com/a.txt',
        preview_url: 'https://example.com/a.pdf',
      }),
    });

    await api.load();

    expect(api.status.value).toBe('ready');
    expect(api.content.value).toBe('hello txt');
    expect(api.renderer.value).toBe('txt');
    expect(api.previewUrl.value).toBe('');
    wrapper.unmount();
  });

  it('markdown 应使用下载内容及 markdown 渲染器', async () => {
    vi.stubGlobal('fetch', vi.fn().mockResolvedValue({ ok: true, text: () => Promise.resolve('# 标题') }));
    const { api, wrapper } = mountLoader({
      file: createFile('markdown'),
      resolveUrls: vi.fn().mockResolvedValue({ download_url: 'https://example.com/a.md' }),
    });

    await api.load();

    expect(api.status.value).toBe('ready');
    expect(api.content.value).toBe('# 标题');
    expect(api.renderer.value).toBe('markdown');
    wrapper.unmount();
  });

  it('type 为 Md 时应按 markdown 直渲染', async () => {
    vi.stubGlobal('fetch', vi.fn().mockResolvedValue({ ok: true, text: () => Promise.resolve('# md alias') }));
    const { api, wrapper } = mountLoader({
      file: createFile('md', '说明.md'),
      resolveUrls: vi.fn().mockResolvedValue({ download_url: 'https://example.com/a.md' }),
    });

    await api.load();

    expect(api.status.value).toBe('ready');
    expect(api.content.value).toBe('# md alias');
    expect(api.renderer.value).toBe('markdown');
    wrapper.unmount();
  });

  it('加载失败时应为 error', async () => {
    const { api, wrapper } = mountLoader({
      file: createFile('pdf'),
      resolveUrls: vi.fn().mockRejectedValue(new Error('resolve failed')),
    });

    await api.load();

    expect(api.status.value).toBe('error');
    wrapper.unmount();
  });

  it('缺 preview_url 时应为 empty', async () => {
    const { api, wrapper } = mountLoader({
      file: createFile('pdf'),
      resolveUrls: vi.fn().mockResolvedValue({}),
    });

    await api.load();

    expect(api.status.value).toBe('empty');
    wrapper.unmount();
  });

  it('缺 download_url 的文本类文件时应为 empty', async () => {
    const { api, wrapper } = mountLoader({
      file: createFile('txt'),
      resolveUrls: vi.fn().mockResolvedValue({ preview_url: 'https://example.com/a.pdf' }),
    });

    await api.load();

    expect(api.status.value).toBe('empty');
    wrapper.unmount();
  });

  it('json 应按 code 高亮渲染', async () => {
    vi.stubGlobal('fetch', vi.fn().mockResolvedValue({ ok: true, text: () => Promise.resolve('{"ok":true}') }));
    const { api, wrapper } = mountLoader({
      file: createFile('json', 'a.json'),
      resolveUrls: vi.fn().mockResolvedValue({ download_url: 'https://example.com/a.json' }),
    });

    await api.load();

    expect(api.status.value).toBe('ready');
    expect(api.content.value).toBe('{"ok":true}');
    expect(api.renderer.value).toBe('code');
    wrapper.unmount();
  });

  it('load() 默认只向 resolveUrls 传 file', async () => {
    vi.stubGlobal(
      'fetch',
      vi.fn(async () => new Response('', { headers: { 'Content-Type': 'text/html' } })),
    );
    const file = createFile('pdf');
    const resolveUrls = vi.fn().mockResolvedValue({ preview_url: 'https://example.com/a.pdf' });
    const { api, wrapper } = mountLoader({ file, resolveUrls });

    await api.load();

    expect(resolveUrls).toHaveBeenCalledTimes(1);
    expect(resolveUrls).toHaveBeenCalledWith(file);
    expect(resolveUrls.mock.calls[0]).toHaveLength(1);
    wrapper.unmount();
  });

  it('dispose 后 abort 不应置为 error', async () => {
    const fetchMock = vi.fn(
      (_url: string, options: { signal: AbortSignal }) =>
        new Promise((_resolve, reject) => {
          options.signal.addEventListener('abort', () => reject(new DOMException('Aborted', 'AbortError')));
        }),
    );
    vi.stubGlobal('fetch', fetchMock);
    const { api, wrapper } = mountLoader({
      file: createFile('txt'),
      resolveUrls: vi.fn().mockResolvedValue({ download_url: 'https://example.com/a.txt' }),
    });

    const loading = api.load();
    await flushPromises();
    api.dispose();
    await loading;

    expect(fetchMock).toHaveBeenCalledOnce();
    expect(api.status.value).not.toBe('error');
    wrapper.unmount();
  });

  it('切换文件后过期结果不应覆盖最新内容', async () => {
    const first = createDeferred<ArtifactUrlResult>();
    const resolveUrls = vi
      .fn()
      .mockReturnValueOnce(first.promise)
      .mockResolvedValueOnce({ download_url: 'https://example.com/b.txt' });
    vi.stubGlobal('fetch', vi.fn().mockResolvedValue({ ok: true, text: () => Promise.resolve('new content') }));
    const { api, setFile, wrapper } = mountLoader({
      file: createFile('txt', 'a.txt'),
      resolveUrls,
    });

    const firstLoad = api.load();
    setFile(createFile('txt', 'b.txt'));
    await api.load();
    first.resolve({ download_url: 'https://example.com/a.txt' });
    await firstLoad;

    expect(api.content.value).toBe('new content');
    expect(api.status.value).toBe('ready');
    wrapper.unmount();
  });

  it('清空文件后过期结果不应覆盖 empty 状态', async () => {
    const first = createDeferred<ArtifactUrlResult>();
    const { api, setFile, wrapper } = mountLoader({
      file: createFile('pdf'),
      resolveUrls: vi.fn().mockReturnValue(first.promise),
    });

    const firstLoad = api.load();
    setFile(undefined);
    await api.load();
    first.resolve({ preview_url: 'https://example.com/a.pdf' });
    await firstLoad;

    expect(api.status.value).toBe('empty');
    expect(api.previewUrl.value).toBe('');
    wrapper.unmount();
  });
});
