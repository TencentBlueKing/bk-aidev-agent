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
import { z } from 'zod';

import { defineUICatalog } from '../catalog';

const statusTheme = z.enum(['info', 'success', 'warning', 'danger']).optional();
const text = z.string().min(1);

export const bkuiCatalog = defineUICatalog({
  id: 'bkui',
  version: '1',
  components: {
    'bk.Card': {
      description: '以标题和正文容纳有关联的组件。把正文元素的 ID 放入 children。',
      props: z.strictObject({ title: text }),
      slots: ['default'],
      example: { title: '告警概览' },
    },
    'bk.Alert': {
      description: '展示一条需要用户注意的提示，theme 表示提示级别。',
      props: z.strictObject({ title: text, theme: statusTheme }),
      example: { title: '两个实例需要关注', theme: 'warning' },
    },
    'bk.Tag': {
      description: '显示简短的属性或状态标签。',
      props: z.strictObject({ label: text, theme: statusTheme }),
      example: { label: '已恢复', theme: 'success' },
    },
    'bk.Table': {
      description: '按列展示可比较的数据。columns 的 key 对应 rows 中的字段名，label 是表头。',
      props: z.strictObject({
        columns: z.array(z.strictObject({ key: text, label: text })).min(1),
        rows: z.array(z.record(z.string(), z.union([z.string(), z.number(), z.boolean(), z.null()]))),
      }),
      example: { columns: [{ key: 'service', label: '服务' }], rows: [{ service: '示例服务' }] },
    },
    'bk.Button': {
      description: '以按钮展示可执行操作，在 on.press 绑定目录中的动作。',
      props: z.strictObject({ label: text, theme: z.enum(['primary', 'success', 'warning', 'danger']).optional() }),
      events: ['press'],
      example: { label: '查看详情', theme: 'primary' },
    },
  },
});
