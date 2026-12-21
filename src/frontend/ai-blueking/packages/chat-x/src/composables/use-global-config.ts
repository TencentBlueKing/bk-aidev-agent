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

import { type ComputedRef, inject, provide } from 'vue';

import type ChatInput from '../components/chat-input/chat-input.vue';
import type { ChatInputUploadResult } from '../components/chat-input/chat-input.vue';
import type { ChatFeatures, UploadFile } from '../types';
import type { IInputMenuItem } from '../types/input-menu';

export const GLOBAL_CONFIG_TOKEN = Symbol('GLOBAL_CONFIG_TOKEN');

export type AiSizeMode = 'normal' | 'small';

export type GlobalConfig = {
  /** 仅在当前容器及其插槽子树内生效。 */
  features?: ComputedRef<ChatFeatures>;
  /** 历史消息编辑时复用当前容器的菜单项内容插槽 */
  menuItemSlot?: InstanceType<typeof ChatInput>['$slots']['menu-item'];
  /** 输入框菜单数据源；消息编辑态的内嵌输入框据此渲染 @ / \ 与 + 号菜单 */
  menuSources?: ComputedRef<IInputMenuItem[]>;
  /** 取消编辑态草稿里本次新选的附件；与主输入框 `@delete-file` 同源 */
  onDeleteFile?: (file: Partial<UploadFile>) => void;
  /** 编辑态内嵌输入框复用主输入框的上传实现 */
  onUpload?: (files: File[]) => Promise<ChatInputUploadResult | ChatInputUploadResult[]>;
  size?: ComputedRef<AiSizeMode>;
  /** IANA 时区名，用于消息时间展示；未配置时按浏览器时区展示 */
  timezone?: ComputedRef<string | undefined>;
};

export const useGlobalConfig = (options: GlobalConfig) => {
  provide(GLOBAL_CONFIG_TOKEN, options);
  return {
    get menuItemSlot() {
      return options.menuItemSlot;
    },
    menuSources: options.menuSources,
    onDeleteFile: options.onDeleteFile,
    onUpload: options.onUpload,
    size: options.size,
    features: options.features,
    timezone: options.timezone,
  };
};

export const injectGlobalConfig = () => {
  return inject<GlobalConfig | undefined>(GLOBAL_CONFIG_TOKEN, undefined);
};
