import { defineComponent, h, nextTick, onMounted } from 'vue';

/*
 * Tencent is pleased to support the open source community by making
 * 蓝鲸智云PaaS平台 (BlueKing PaaS) available.
 *
 * Copyright (C) 2021 THL A29 Limited, a Tencent company.  All rights reserved.
 *
 * 蓝鲸智云PaaS平台 (BlueKing PaaS) is licensed under the MIT License.
 */
import { describe, expect, it, vi } from 'vitest';

import { createVue2Wrapper } from '../vue2-wrapper';

import type { NimbusPosition, NimbusSize } from '../types';

vi.mock('bkui-vue', () => ({
  ConfigProvider: defineComponent({
    name: 'ConfigProvider',
    setup(_, { slots }) {
      return () => slots.default?.();
    },
  }),
}));

interface SimulatedVue2Instance {
  $attrs: Record<string, unknown>;
  $el: HTMLElement;
  $emit: ReturnType<typeof vi.fn>;
  $nextTick: (fn: () => void) => void;
  $scopedSlots: Record<string, (props: unknown) => unknown>;
  $watch: (path: string, cb: (val: unknown) => void, opts?: { deep?: boolean }) => () => void;
  app: unknown;
  componentInstance: unknown;
  nimbusPosition?: NimbusPosition;
  nimbusSize?: NimbusSize;
  unWatchStack: Array<() => void>;
}

describe('createVue2Wrapper reactiveProps', () => {
  it('propagates nimbusSize and nimbusPosition updates (replace and in-place mutation) without remounting', async () => {
    let mountCount = 0;

    const InnerProbe = defineComponent({
      name: 'InnerProbe',
      props: {
        nimbusSize: { type: [String, Number], default: 'normal' },
        nimbusPosition: { type: Object, default: undefined },
      },
      setup(props) {
        onMounted(() => {
          mountCount += 1;
        });
        return () =>
          h('div', {
            'data-size': String(props.nimbusSize),
            'data-left': String((props.nimbusPosition as NimbusPosition | undefined)?.left ?? ''),
          });
      },
    });

    const wrapperDef = createVue2Wrapper(InnerProbe, {
      name: 'AIBluekingV2Probe',
      props: {
        nimbusSize: { type: [String, Number], default: 'normal' },
        nimbusPosition: { type: Object, default: undefined },
      },
      emitNames: [],
      exposeKeys: [],
      reactiveProps: ['nimbusSize', 'nimbusPosition'],
    }) as {
      beforeDestroy: (this: SimulatedVue2Instance) => void;
      created: (this: SimulatedVue2Instance) => void;
      mounted: (this: SimulatedVue2Instance) => void;
    };

    const watchers = new Map<string, Array<(val: unknown) => void>>();
    const el = document.createElement('div');
    document.body.appendChild(el);

    const pos: NimbusPosition = { left: 16 };
    const ctx: SimulatedVue2Instance = {
      $attrs: {},
      $el: el,
      $emit: vi.fn(),
      $nextTick: fn => {
        void nextTick(fn);
      },
      $scopedSlots: {},
      $watch: (path, cb) => {
        const list = watchers.get(path) ?? [];
        list.push(cb);
        watchers.set(path, list);
        return () => {
          const cur = watchers.get(path);
          if (cur) {
            const idx = cur.indexOf(cb);
            if (idx >= 0) cur.splice(idx, 1);
          }
        };
      },
      app: null,
      componentInstance: null,
      nimbusSize: 48,
      nimbusPosition: pos,
      unWatchStack: [],
    };

    wrapperDef.created.call(ctx);
    wrapperDef.mounted.call(ctx);
    await nextTick();

    const probe = () => el.querySelector('div') as HTMLElement;
    expect(mountCount).toBe(1);
    expect(probe().dataset.size).toBe('48');
    expect(probe().dataset.left).toBe('16');

    // 1. 更新 nimbusSize
    ctx.nimbusSize = 120;
    watchers.get('nimbusSize')?.forEach(cb => cb(120));
    await nextTick();
    expect(probe().dataset.size).toBe('120');
    expect(mountCount).toBe(1);

    // 2. 替换 nimbusPosition 对象
    const nextPos: NimbusPosition = { left: 24 };
    ctx.nimbusPosition = nextPos;
    watchers.get('nimbusPosition')?.forEach(cb => cb(nextPos));
    await nextTick();
    expect(probe().dataset.left).toBe('24');
    expect(mountCount).toBe(1);

    // 3. 原地修改 nimbusPosition 字段（Vue 2 deep watch 触发并传入同一引用）
    nextPos.left = 32;
    watchers.get('nimbusPosition')?.forEach(cb => cb(nextPos));
    await nextTick();
    expect(probe().dataset.left).toBe('32');
    expect(mountCount).toBe(1);

    wrapperDef.beforeDestroy.call(ctx);
    el.remove();
  });
});
