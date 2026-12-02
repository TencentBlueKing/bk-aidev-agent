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
import { MessageContentType, MessageRole } from '../ag-ui/types/constants';
import { t } from '../lang/lang';
import MarkdownIt, { type Token } from '../markdown-it/index';
import { markdownItContainer } from '../plugins/markdown-container';
import { getCardFallbackText } from './catalog';

const markdown = new MarkdownIt().use(markdownItContainer, /^hljs-(left|center|right)$/);

type GenerativeFence = { card: unknown; closed: true } | { closed: false };

type MessageTextSource = { activityType?: string; content?: unknown; role?: string };

/** 供复制与引用复用。返回 undefined 时交给对应消息原有的文本逻辑。 */
export function getGenerativeMessageText(message: MessageTextSource): string | undefined {
  if (message.role === MessageRole.Activity && message.activityType === MessageContentType.GenerativeUI) {
    return getCardFallbackText(message.content) || t('卡片暂时无法显示');
  }
  const { content } = message;
  if (message.role !== MessageRole.Assistant || typeof content !== 'string' || !content.includes('chat-x-ui')) {
    return undefined;
  }
  const tokens = markdown.parse(content, {}).filter(isGenerativeFence);
  if (!tokens.length) return undefined;

  const lines = content.split(/\r\n?|\n/);
  const result: string[] = [];
  let cursor = 0;
  for (const token of tokens) {
    const [start, end] = token.map!;
    const fence = readGenerativeFence(token, lines);
    if (cursor < start) result.push(lines.slice(cursor, start).join('\n'));
    result.push(fence.closed ? getCardFallbackText(fence.card) || t('卡片暂时无法显示') : t('卡片内容不完整'));
    cursor = end;
  }
  if (cursor < lines.length) result.push(lines.slice(cursor).join('\n'));
  return result.join('\n');
}

export function isGenerativeFence(token: Token) {
  return token.type === 'fence' && token.level === 0 && token.info.trim() === 'chat-x-ui' && !!token.map;
}

/** markdown-it 会在文末自动结束围栏；只有原始消息中的结束行才能提交卡片。 */
export function readGenerativeFence(token: Token, sourceLines: string[], previous?: GenerativeFence): GenerativeFence {
  const closingLine = sourceLines[token.map?.[1] - 1] ?? '';
  const marker = /^ {0,3}(`{3,}|~{3,})[ \t]*$/.exec(closingLine)?.[1];
  if (!marker?.startsWith(token.markup)) return { closed: false };
  if (previous?.closed) return previous;
  try {
    return { closed: true, card: JSON.parse(token.content) as unknown };
  } catch {
    return { closed: true, card: undefined };
  }
}
