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

import type { Message, MessageForkInfo, UserMessage } from '../ag-ui/types';
import type { OnInterruptResume } from '../ag-ui/types/interrupt';
import type { ResolvedChatFeatures } from '../utils/chat-features';
import type { TagSchema } from './input';
import type { AITippyProps, IToolBtn, MessageToolsStatus } from './tool';

/**
 * MessageContainer 默认插槽 / ChatContainer `#message` 插槽作用域。
 * 字段与 MessageRender 的 props 对齐，宿主可以直接 `<MessageRender v-bind="slotProps" />`。
 * `onAction` / `onInputConfirm` / `onShortcutConfirm` 已绑定当前 message。
 */
export interface MessageSlotProps {
  /** 默认渲染和自定义消息共用的当前开关。 */
  features?: ResolvedChatFeatures;
  message: Message;
  messageTools?: IToolBtn[];
  messageToolsStatus?: MessageToolsStatus;
  onInterruptResume?: OnInterruptResume;
  tippyOptions?: AITippyProps;
  onAction?: (
    tool: IToolBtn,
    content?: UserMessage['content'],
    docSchema?: TagSchema,
  ) => Promise<string[] | void> | string[] | void;
  /** 点击分支会话的「从其他会话中继续」分隔线 */
  onForkSourceClick?: (forkInfo: MessageForkInfo) => Promise<void> | void;
  onInputConfirm?: (content: UserMessage['content'], docSchema: TagSchema) => Promise<void>;
  onShortcutConfirm?: (formModel: Record<string, unknown>) => Promise<void>;
}
