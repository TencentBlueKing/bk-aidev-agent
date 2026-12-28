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
  </div>
  <!-- <ChatBot v-if="page === 'chat'" /> -->
  <chatBotNew v-if="page === 'chat'" />
  <ImageDemo v-else-if="page === 'image'" />
  <RunInitializationDemo v-else />
</template>

<script setup lang="ts">
  import { defineAsyncComponent, ref, watch } from 'vue';

  import chatBotNew from './chat-bot-new.vue';
  // import ChatBot from './chat-bot.vue';
  import ImageDemo from './image-play/index.vue';

  const RunInitializationDemo = defineAsyncComponent(() => import('./run-initialization.vue'));
  const url = new URL(window.location.href);
  const demo = url.searchParams.get('demo');
  const page = ref<'chat' | 'image' | 'run-initialization'>(
    demo === 'image' || demo === 'run-initialization' ? demo : 'chat',
  );
  watch(page, value => {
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
    gap: 4px;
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
