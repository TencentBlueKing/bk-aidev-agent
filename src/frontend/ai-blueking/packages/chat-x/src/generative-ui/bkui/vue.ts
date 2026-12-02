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
import { h } from 'vue';

import { Alert, Button, Card, Table, Tag } from 'bkui-vue';

import { type UIRegistryPreset, defineUIAdapter } from '../runtime';

export const bkuiRegistry: UIRegistryPreset = {
  components: {
    'bk.Card': defineUIAdapter(({ props, slots }) => h(Card, { title: String(props.title ?? '') }, slots)),
    'bk.Alert': Alert,
    'bk.Tag': defineUIAdapter(({ props }) =>
      h(Tag, { theme: props.theme as InstanceType<typeof Tag>['$props']['theme'] }, () => String(props.label)),
    ),
    'bk.Button': defineUIAdapter(({ props, disabled, emit }) =>
      h(
        Button,
        {
          theme: props.theme as InstanceType<typeof Button>['$props']['theme'],
          disabled,
          onClick: () => emit('press'),
        },
        () => String(props.label),
      ),
    ),
    'bk.Table': defineUIAdapter(({ props }) => {
      const columns = props.columns as { key: string; label: string }[];
      return h(Table, {
        data: props.rows as Record<string, unknown>[],
        columns: columns.map(({ key, label }) => ({ field: key, label })),
      });
    }),
  },
};
