<template>
  <div
    v-if="!standaloneConversation"
    class="app-nav"
  >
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
      :class="{ active: page === 'goal' }"
      @click="page = 'goal'"
    >
      目标模式
    </button>
    <a href="?demo=goal-stream">目标对话</a>
  </div>
  <!-- <ChatBot v-if="page === 'chat'" /> -->
  <GoalStream v-if="standaloneConversation" />
  <chatBotNew v-else-if="page === 'chat'" />
  <ImageDemo v-else-if="page === 'image'" />
  <GoalDemo v-else-if="page === 'goal'" />
</template>

<script setup lang="ts">
  import { ref } from 'vue';

  import chatBotNew from './chat-bot-new.vue';
  import GoalDemo from './goal-demo.vue';
  import GoalStream from './goal/goal-stream.vue';
  // import ChatBot from './chat-bot.vue';
  import ImageDemo from './image-play/index.vue';

  const demo = new URLSearchParams(location.search).get('demo');
  const standaloneConversation = demo === 'goal-stream';
  const page = ref<'chat' | 'goal' | 'image'>(demo === 'goal' ? 'goal' : 'chat');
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

  .app-nav a,
  .app-nav button {
    padding: 4px 12px;
    font-size: 12px;
    color: #63656e;
    text-decoration: none;
    cursor: pointer;
    background: #f0f1f5;
    border: 1px solid #dcdee5;
    border-radius: 4px;
    transition: all 0.2s;
  }

  .app-nav a:hover,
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
