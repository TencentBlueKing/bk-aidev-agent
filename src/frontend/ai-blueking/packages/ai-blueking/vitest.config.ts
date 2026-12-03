/*
 * Tencent is pleased to support the open source community by making
 * 蓝鲸智云PaaS平台 (BlueKing PaaS) available.
 *
 * Copyright (C) 2021 THL A29 Limited, a Tencent company.  All rights reserved.
 *
 * 蓝鲸智云PaaS平台 (BlueKing PaaS) is licensed under the MIT License.
 */
import vue from '@vitejs/plugin-vue';
import path from 'path';
import { defineConfig } from 'vitest/config';

export default defineConfig({
  plugins: [vue()],
  test: {
    globals: true,
    environment: 'happy-dom',
    include: ['src/**/*.{test,spec}.{js,ts,vue}'],
    coverage: {
      provider: 'v8',
      reporter: ['text', 'json', 'html'],
      include: ['src/**/*.{ts,vue}'],
      exclude: ['src/**/*.d.ts', 'src/**/*.{test,spec}.ts'],
    },
  },
  resolve: {
    alias: [
      { find: '@', replacement: path.resolve(__dirname, 'src') },
      { find: '@blueking/chat-helper', replacement: path.resolve(__dirname, '../chat-helper/src') },
      { find: '@blueking/chat-x/generative-ui/catalog', replacement: path.resolve(__dirname, '../chat-x/src/generative-ui/agent.ts') },
      { find: '@blueking/chat-x', replacement: path.resolve(__dirname, '../chat-x/src') },
      { find: /^bkui-vue$/, replacement: path.resolve(__dirname, '../chat-x/node_modules/bkui-vue/lib/index.js') },
    ],
  },
});
