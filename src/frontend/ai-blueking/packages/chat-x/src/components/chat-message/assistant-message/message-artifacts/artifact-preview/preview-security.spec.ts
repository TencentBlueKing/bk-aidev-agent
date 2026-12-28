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
import { mount } from '@vue/test-utils';
import { describe, expect, it } from 'vitest';

import HtmlPreview from './renderers/html-preview.vue';
import UrlIframePreview from './renderers/url-iframe-preview.vue';

describe('文件产物的预览隔离', () => {
  it('完整文档中的脚本也在 CSP 之后，更新内容时保留隔离', async () => {
    const source = '<!doctype html><html lang="zh"><head><script>void 0</script></head><body>报告</body></html>';
    const wrapper = mount(HtmlPreview, { props: { content: source } });
    const doc = wrapper.get('iframe').attributes('srcdoc') ?? '';
    expect(doc).toContain(source);
    expect(doc.indexOf('Content-Security-Policy')).toBeGreaterThanOrEqual(0);
    expect(doc.indexOf('Content-Security-Policy')).toBeLessThan(doc.indexOf('<script>'));
    await wrapper.setProps({ content: '<article>更新</article>' });
    expect(wrapper.get('iframe').attributes('sandbox')).toBe('allow-scripts');
    expect(wrapper.get('iframe').attributes('srcdoc')).toContain('<article>更新</article>');
    wrapper.unmount();
  });

  it.each(['https://files.example.com/view?sig=A%2FB%3D&n=1', 'http://localhost:8080/view'])(
    '在隔离的 iframe 中原样使用有效的 HTTP(S) 地址 %s',
    url => {
      const wrapper = mount(UrlIframePreview, { props: { url } });
      const iframe = wrapper.get('iframe');
      expect(iframe.attributes('src')).toBe(url);
      expect(iframe.attributes('sandbox')).toBe('allow-scripts');
      expect(iframe.attributes('referrerpolicy')).toBe('no-referrer');
      wrapper.unmount();
    },
  );

  it('只允许站内根路径按当前页面的 origin 解析', () => {
    const wrapper = mount(UrlIframePreview, { props: { url: '/preview?file=1' } });
    expect(wrapper.get('iframe').attributes('src')).toBe(`${window.location.origin}/preview?file=1`);
    wrapper.unmount();
  });

  it.each([
    '',
    ' ',
    'bad url',
    '/\\other.test/path',
    '//other.test/view',
    'http://',
    'https://user@other.test/view',
    'javascript:void(0)',
    'DaTa:text/plain,abc',
    'blob:https://example.com/file',
    'file:///test.pdf',
    'ftp://files.test/a',
  ])('从合法地址切换到 %j 时移除 iframe', async url => {
    const wrapper = mount(UrlIframePreview, { props: { url: 'https://example.com/view' } });
    expect(wrapper.find('iframe').exists()).toBe(true);
    await wrapper.setProps({ url });
    expect(wrapper.find('iframe').exists()).toBe(false);
    wrapper.unmount();
  });
});
