<template>
  <div class="app-nav">
    <button
      :class="{ active: page === 'chat' }"
      @click="page = 'chat'"
    >
      ChatBot
    </button>
    <button
      :class="{ active: page === 'image' }"
      @click="page = 'image'"
    >
      Image
    </button>
    <button
      :class="{ active: page === 'run-initialization' }"
      @click="page = 'run-initialization'"
    >
      初始化进度
    </button>
    <button
      :class="{ active: page === 'reference-document' }"
      @click="page = 'reference-document'"
    >
      引用文档
    </button>
    <button :class="{ active: page === 'generative-ui' }" @click="page = 'generative-ui'">Generative UI</button>
  </div>
  <!-- <ChatBot v-if="page === 'chat'" /> -->
  <chatBotNew v-if="page === 'chat'" />
  <ImageDemo v-else-if="page === 'image'" />
  <ReferenceDocumentDemo v-else-if="page === 'reference-document'" />
  <GenerativeUIDemo v-else-if="page === 'generative-ui'" />
  <RunInitializationDemo v-else />
</template>

<script setup lang="ts">
  import { defineAsyncComponent, ref, watch } from 'vue';

  import chatBotNew from './chat-bot-new.vue';
  // import ChatBot from './chat-bot.vue';
  import ImageDemo from './image-play/index.vue';

  const RunInitializationDemo = defineAsyncComponent(() => import('./run-initialization.vue'));
  const ReferenceDocumentDemo = defineAsyncComponent(() => import('./reference-document.vue'));
  const GenerativeUIDemo = defineAsyncComponent(() => import('./generative-ui/index.vue'));
  const url = new URL(window.location.href);
  const demo = url.searchParams.get('demo') ?? (url.hash === '#generative-ui' ? 'generative-ui' : null);
  const pages = ['chat', 'image', 'run-initialization', 'reference-document', 'generative-ui'] as const;
  const page = ref(pages.find(item => item === demo) ?? 'chat');
  watch(page, value => {
    // 切换页面后统一由 demo 参数记录当前页，避免刷新时被原来的锚点带回生成式界面。
    if (url.hash === '#generative-ui' || url.hash.startsWith('#reference/')) url.hash = '';
    if (value === 'chat') url.searchParams.delete('demo');
    else url.searchParams.set('demo', value);
    history.replaceState(history.state, '', url);
  });
</script>

<style>
  .app-nav {
    position: fixed;
    top: 8px;
    right: 8px;
    z-index: 9999;
    display: flex;
    max-width: calc(100vw - 16px);
    flex-wrap: wrap;
    gap: 4px;
    justify-content: flex-end;
  }

  .app-nav button {
    padding: 4px 12px;
    font-size: 12px;
    color: #63656e;
    cursor: pointer;
    background: #f0f1f5;
    border: 1px solid #dcdee5;
    border-radius: 4px;
    transition: all 0.2s;
  }

  .app-nav button:hover {
    color: #3a84ff;
    border-color: #3a84ff;
  }

  .app-nav button.active {
    color: #fff;
    background: #3a84ff;
    border-color: #3a84ff;
  }
</style>
