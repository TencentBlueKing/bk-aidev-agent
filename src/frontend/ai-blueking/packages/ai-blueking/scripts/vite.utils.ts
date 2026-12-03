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
import vue from '@vitejs/plugin-vue';
import { readFileSync } from 'fs';
import { dirname, resolve } from 'path';
import { fileURLToPath } from 'url';
import { type LibraryFormats, type UserConfig, loadEnv, mergeConfig } from 'vite';

// ESM 模式下 __dirname 不可用，需要手动定义
const __filename = fileURLToPath(import.meta.url);
const __dirname = dirname(__filename);
import cssInjectedByJsPlugin from 'vite-plugin-css-injected-by-js';

interface PackageJSON {
  name: string;
  private?: boolean;
  version?: string;
}

const LessCodeGlobalVar = 'AIBluekingV2';
const StandaloneGlobalVar = 'AIBluekingStandalone';
const env = loadEnv(process.env.NODE_ENV || 'production', process.cwd(), '');

export enum VueVersion {
  Vue2 = 'vue2',
  Vue3 = 'vue3',
  /** 内联 Vue3 + chat-x 等依赖，供非 Vue 宿主使用 */
  Standalone = 'standalone',
}

export function getPackageInfo<T extends PackageJSON>(relativePth = '../package.json') {
  const pkgPath = resolve(__dirname, relativePth);
  const pkg = JSON.parse(readFileSync(pkgPath, 'utf-8')) as T;
  if (pkg.private) {
    throw new Error(`Package ${pkg.name} is private`);
  }

  return { pkg, pkgPath };
}

/** Standalone：全部打进 bundle，宿主无需预装 Vue / chat-x */
function getStandaloneExternal() {
  return (_id: string) => false;
}

function getExternal(formats: LibraryFormats[], version: VueVersion) {
  return (id: string) => {
    if (version === VueVersion.Standalone) {
      return getStandaloneExternal()(id);
    }

    const isVue3 = version === VueVersion.Vue3;
    if (formats.includes('iife')) {
      return isVue3 && /^vue$/.test(id);
    }

    // ES/UMD: externalize chat-x JS（chat-x 与宿主共享同一 Vue3 运行时）
    // CSS 通过 vue3.ts 中 import '@blueking/chat-x/dist/index.css' 合并进 style.css
    // 注意：仅 Vue3 external chat-x；Vue2 需要打包 chat-x（vue 通过 alias 替换为 bkui-library）

    // tippy.js 为纯 JS，Vue2/Vue3 均可由消费方提供
    if (/^tippy\.js/.test(id)) {
      return true;
    }

    if (isVue3) {
      // Vue3: externalize vue、bkui-vue、vue-tippy、chat-x
      // chat-x 作为独立包发布，其第三方依赖由 chat-x 自行管理，业务方安装 ai-blueking 时自动安装 chat-x 及其依赖
      // chat-helper 从源码内联，确保版本一致且避免业务方依赖版本未同步导致的问题
      if (/^vue$/.test(id) || /^bkui-vue/.test(id) || /^vue-tippy/.test(id) || id.startsWith('@blueking/chat-x')) {
        return true;
      }
      // chat-helper 从源码内联
      if (id.startsWith('@blueking/chat-helper')) {
        return false;
      }
      // external 所有其他第三方 npm 包名（非相对路径、非绝对路径）
      if (!id.startsWith('.') && !id.startsWith('/')) {
        return true;
      }
    } else {
      // Vue2: vue 通过 alias 替换为 @blueking/bkui-library，因此不 external vue 本身
      // bkui-vue、vue-tippy、@blueking/chat-helper 需打包进产物，使 import { ref } from 'vue' 统一走 bkui-library
      // （若 chat-helper external，其 ref 会解析到宿主 Vue2.7，与内嵌子应用响应式脱节）
      if (/^@blueking\/bkui-library/.test(id)) {
        return true;
      }
    }

    return false;
  };
}

const VUE2_BKUI_PREFIX = 'ai-bk';

function getPrefix(version: VueVersion, _formats: LibraryFormats[]) {
  if (env.BKUI_PREFIX) {
    return env.BKUI_PREFIX;
  }
  // 仅 Vue2 默认使用独立前缀 ai-bk，Vue3 / Standalone 保持 bk 前缀
  return version === VueVersion.Vue2 ? VUE2_BKUI_PREFIX : 'bk';
}

export const createCommonConfig = (prefix = 'bk', isIIFE = false): UserConfig => ({
  css: {
    preprocessorOptions: {
      scss: {
        additionalData: `$bk-prefix: ${prefix};`,
      },
      less: {
        modifyVars: {
          'bk-prefix': prefix,
        },
        javascriptEnabled: true,
      },
    },
  },
  define: {
    BKUI_PREFIX: JSON.stringify(prefix),
    'process.env.NODE_ENV': JSON.stringify(env.NODE_ENV || 'production'),
  },
  mode: env.NODE_ENV || 'production',
  plugins: [vue(), isIIFE ? cssInjectedByJsPlugin() : undefined].filter(Boolean),
  resolve: {
    alias: [
      // Vue2 非IIFE: chat-x 不 external，需从源码编译以走 vue → bkui-library alias
      // Vue3: chat-x 已 external，此 alias 仅在开发时生效（生产构建走 node_modules 中的 chat-x）
      ...(process.env.NODE_ENV === 'development'
        ? [
            {
              find: '@blueking/chat-x',
              replacement: resolve(__dirname, '../../chat-x/src'),
            },
          ]
        : []),
      // chat-helper 从源码编译内联打包，确保版本一致且 Tree Shaking 更友好
      {
        find: '@blueking/chat-helper',
        replacement: resolve(__dirname, '../../chat-helper/src'),
      },
    ],
  },
  // 包含 icon 资源文件
  assetsInclude: [
    '**/*.md',
    '**/*.png',
    '**/*.jpg',
    '**/*.jpeg',
    '**/*.svg',
    '**/*.woff',
    '**/*.woff2',
    '**/*.ttf',
    '**/*.eot',
  ],
});

export const createBuildConfig = (
  version: VueVersion,
  formats: LibraryFormats[],
  emptyOutDir: boolean,
  userConfig?: UserConfig,
): UserConfig => {
  const isIIFE = formats.includes('iife');
  const isVue2 = version === VueVersion.Vue2;
  const isStandalone = version === VueVersion.Standalone;
  const prefix = getPrefix(version, formats);
  const distDirName = isStandalone ? 'standalone' : version;
  const libEntry = isStandalone ? 'standalone.ts' : `${version}.ts`;
  const libGlobalName = isStandalone ? StandaloneGlobalVar : LessCodeGlobalVar;

  const vue2Alias = isVue2 && !isIIFE ? [{ find: 'vue', replacement: '@blueking/bkui-library' }] : [];

  // Vue2 / Standalone: 从 chat-x 源码编译并打进产物
  // Vue3: chat-x 已 external，alias 仅在开发时生效（由 createCommonConfig 处理）
  const chatxAlias =
    isVue2 || isStandalone
      ? [
          {
            find: '@blueking/chat-x',
            replacement: resolve(__dirname, '../../chat-x/src'),
          },
          // ConfigProvider 与 chat-x 基础组件要共享 BKUI 的注入键，才能继承同一个样式前缀。
          { find: /^bkui-vue$/, replacement: resolve(__dirname, '../../chat-x/node_modules/bkui-vue/lib/index.js') },
        ]
      : [];

  // 注意：不能用 ...createCommonConfig() 展开，否则 commonConfig.resolve 会覆盖 buildConfig.resolve
  // 必须通过 mergeConfig 深度合并，确保 resolve.alias 数组被拼接而非覆盖
  const buildSpecificConfig: UserConfig = {
    build: {
      copyPublicDir: false,
      cssCodeSplit: !isIIFE,
      emptyOutDir,
      lib: {
        entry: resolve(process.cwd(), `src/${libEntry}`),
        fileName: format => `index.${format}.min.js`,
        formats,
        name: libGlobalName,
      },
      minify: true,
      rollupOptions: {
        external: getExternal(formats, version),
        output: {
          assetFileNames: isIIFE ? undefined : () => 'style.css',
          dir: resolve(process.cwd(), `dist/${distDirName}`),
          exports: 'named',
          globals: {
            vue: 'Vue',
            'bkui-vue': 'BKUIVUE',
            '@blueking/chat-helper': 'ChatHelper',
            '@blueking/chat-x': 'BkUIChatX',
            '@blueking/chat-x/generative-ui/vue': 'BkUIChatXGenerativeUI',
            '@blueking/bkui-library': 'BKUI',
            'tippy.js': 'tippy',
            'vue-tippy': 'VueTippy',
            dompurify: 'DOMPurify',
            'lodash/throttle': 'lodash',
            'lodash/debounce': 'lodash',
            'markdown-it-footnote': 'markdownItFootnote',
            'markdown-it-ins': 'markdownItIns',
            'markdown-it-mark': 'markdownItMark',
            'markdown-it-sub': 'markdownItSub',
            'markdown-it-sup': 'markdownItSup',
            'markdown-it-task-checkbox': 'markdownItTaskCheckbox',
            'highlight.js': 'hljs',
            'highlight.js/styles/github-dark.css': 'hljs',
            katex: 'katex',
            'katex/dist/katex.min.css': 'katex',
            zod: 'zod',
            'tippy.js/dist/tippy.css': 'tippy',
            'linkify-it': 'linkifyIt',
            mdurl: 'mdurl',
            'punycode.js': 'punycode',
            entities: 'entities',
            'uc.micro': 'ucMicro',
            'bkui-vue/lib/icon': 'BKUIVUE',
            'vue-draggable-resizable': 'VueDraggableResizable',
            'vue-draggable-resizable/style.css': 'VueDraggableResizable',
          },
        },
      },
    },
    resolve: {
      alias: [
        {
          find: '@',
          replacement: resolve(process.cwd(), 'src'),
        },
        ...chatxAlias,
        ...vue2Alias,
      ],
    },
  };

  const merged = mergeConfig<UserConfig, UserConfig>(createCommonConfig(prefix, isIIFE), buildSpecificConfig);

  return mergeConfig<UserConfig, UserConfig>(merged, { ...userConfig });
};
