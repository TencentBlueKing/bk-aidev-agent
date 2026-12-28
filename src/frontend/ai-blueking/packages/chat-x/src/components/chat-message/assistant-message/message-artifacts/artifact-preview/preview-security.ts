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
// srcdoc 仅允许自包含的交互报告。sandbox 负责隔离宿主，CSP 限制脚本加载与资源请求。
const PREVIEW_CSP = [
  "default-src 'none'",
  "base-uri 'none'",
  "form-action 'none'",
  "script-src 'unsafe-inline'",
  "style-src 'unsafe-inline'",
  'img-src data:',
  'font-src data:',
].join('; ');

/** CSP 只约束浏览器在它之后解析的内容。仅组装预览副本，保留原文供复制和下载。 */
export const buildHtmlPreviewDocument = (content: string) =>
  `<!doctype html><head><meta http-equiv="Content-Security-Policy" content="${PREVIEW_CSP}"><meta name="referrer" content="no-referrer"></head>${content}`;

/** 只允许 HTTP(S) 和站内根路径。根路径绑定宿主 origin，避免受页面 <base> 影响。 */
export const resolvePreviewUrl = (value: string): string | undefined => {
  if (typeof value !== 'string' || /[\\\u0000-\u001f\u007f]/.test(value)) return;
  const raw = value.trim();
  const isRootPath = raw.startsWith('/') && !raw.startsWith('//');
  if (!isRootPath && !/^https?:\/\/[^/]/i.test(raw)) return;
  try {
    const url = isRootPath ? new URL(raw, window.location.origin) : new URL(raw);
    if ((url.protocol === 'https:' || url.protocol === 'http:') && !url.username && !url.password) {
      return url.href;
    }
  } catch {
    // 签名地址可能包含凭据，不在错误提示或日志中回显。
    return;
  }
};

/** 本地上传的文件只允许读取本站创建的 Blob，不能将这个地址直接交给 iframe。 */
const isLocalArtifactBlob = (value: string) => {
  if (typeof value !== 'string' || !value.startsWith('blob:')) return false;
  try {
    const origin = new URL(value).origin;
    return origin !== 'null' && origin === window.location.origin;
  } catch {
    return false;
  }
};

/** 二进制文件的 preview_url 可能是在线阅读页，也可能直接返回转码后的 PDF。 */
export const loadDocumentPreview = async (previewUrl: string, downloadUrl: string | undefined, signal: AbortSignal) => {
  const url = resolvePreviewUrl(previewUrl);
  if (!url && !(previewUrl === downloadUrl && isLocalArtifactBlob(previewUrl))) {
    throw new Error('Invalid artifact preview URL');
  }

  const response = await fetch(url ?? previewUrl, { referrerPolicy: 'no-referrer', signal });
  if (!response.ok) throw new Error(`HTTP ${response.status}`);
  const mime = response.headers.get('Content-Type')?.split(';')[0].trim().toLowerCase();
  if (url && mime === 'text/html') {
    // 在线阅读页需要自己的资源基址，交给隔离的 iframe 打开，无需读取探测请求的正文。
    await response.body?.cancel();
    return { renderer: 'urlIframe' as const, url };
  }

  // 原生 PDF 阅读器不能在沙箱 iframe 中工作。只交付检查过文件头、固定了 MIME 的副本，
  // 不把外部 URL 或后台返回的任意文档直接绑定到 object。
  if (
    navigator.pdfViewerEnabled === false ||
    (mime && mime !== 'application/pdf' && mime !== 'application/octet-stream')
  ) {
    throw new Error('Unsupported artifact preview');
  }
  const file = await response.blob();
  if ((await file.slice(0, 5).text()) !== '%PDF-') {
    throw new Error('Invalid PDF');
  }
  return { renderer: 'pdf' as const, file: file.slice(0, file.size, 'application/pdf') };
};
