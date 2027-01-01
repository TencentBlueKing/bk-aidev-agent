/*
 * Tencent is pleased to support the open source community by making
 * 蓝鲸智云PaaS平台 (BlueKing PaaS) available.
 *
 * Copyright (C) 2021 THL A29 Limited, a Tencent company.  All rights reserved.
 *
 * 蓝鲸智云PaaS平台 (BlueKing PaaS) is licensed under the MIT License.
 */
import type { IReferenceDocument, IReferenceDocumentApi } from './type';

// 旧记录可能包含文件名或残缺地址。先排除这些值，避免它们覆盖其他字段中的可用链接。
const readLink = (value?: string) => {
  if (typeof value !== 'string' || /[\\\u0000-\u001f\u007f]/.test(value)) return '';
  const raw = value.trim();
  if (raw.startsWith('/') && !raw.startsWith('//')) return raw;
  if (!/^https?:\/\/[^/]/i.test(raw)) return '';
  try {
    const url = new URL(raw);
    return url.username || url.password ? '' : raw;
  } catch {
    return '';
  }
};

// 与 SDK 的预览路由判断保持一致，原文的查询参数和锚点也可能包含预览路径。
const isPreview = (url: string) => /\/agent-develop\/knowledgebase(?:\/|$)/.test(url.split(/[?#]/, 1)[0]);

/** 实时事件、展示快照和原始历史都转换成 url（预览或唯一链接）与 originFileUrl（独立原文）。 */
export function normalizeReferenceDocuments(documents: IReferenceDocumentApi): IReferenceDocument {
  if (!Array.isArray(documents)) return [];
  return documents.filter(item => item && typeof item === 'object').map(({ origin_file, origin_file_url, ...doc }) => {
    let source = readLink(doc.originFileUrl) || readLink(origin_file_url) || readLink(doc.originFile);
    let preview = readLink(doc.url);
    const savedPreview = readLink(origin_file);
    // 原始落库的 url 指向原文，展示快照的 url 指向预览。显式原文字段优先。
    if (!source && savedPreview) {
      source = preview;
      preview = savedPreview;
    }

    // 部分旧版历史把两个地址反向保存，只有识别出知识库预览路由时才纠正。
    if (isPreview(source) && !isPreview(preview)) {
      [source, preview] = [preview, source];
    }
    const originFileUrl = source && source !== preview && !isPreview(source) ? source : undefined;
    return {
      ...doc,
      url: preview || source,
      originFileUrl,
      ...('originFile' in doc ? { originFile: originFileUrl || '' } : {}),
    };
  });
}
