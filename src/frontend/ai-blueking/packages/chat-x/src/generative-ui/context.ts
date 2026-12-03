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

import { defineAsyncComponent, h, inject, provide, type InjectionKey } from 'vue';
import { t } from '../lang/lang';

import type { GenerativeUI } from './runtime';

export const runtimeKey: InjectionKey<{
  readonly: () => boolean;
  runtime: () => GenerativeUI | undefined;
}> = Symbol('chat-x-generative-ui');

export function provideGenerativeUI(runtime: () => GenerativeUI | undefined, readonly = () => false) {
  const parent = inject(runtimeKey, undefined);
  provide(runtimeKey, {
    runtime: () => runtime() ?? parent?.runtime(),
    // 容器可以覆盖目录，仍需遵守上层分享视图的只读状态。
    readonly: () => readonly() || !!parent?.readonly(),
  });
}

// 普通聊天只需提供上下文。首次挂载已闭合的围栏时才加载渲染器和组件实现。
export const GenerativeUIRenderer = defineAsyncComponent({
  loader: () => import('./runtime').then(module => module.GenerativeUIRenderer),
  errorComponent: () => h('div', { class: 'ai-generative-ui-fallback' }, t('界面暂时无法显示')),
});
