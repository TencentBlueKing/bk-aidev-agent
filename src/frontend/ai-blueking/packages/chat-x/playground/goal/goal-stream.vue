<template>
  <main class="goal-stream">
    <header>
      <GoalIcon aria-hidden="true" />
      <h1>发布周报助手</h1>
      <span>示例对话</span>
      <button
        class="replay"
        type="button"
        @click="replay"
      >
        <component
          :is="ReloadIcon"
          aria-hidden="true"
        />
        重新演示
      </button>
    </header>
    <div class="conversation">
      <ChatContainer
        :key="generation"
        v-model="draft"
        :enable-message-minimap="false"
        :message-status="messageStatus"
        :message-tools-status="MessageToolsStatus.Hidden"
        :messages="messages"
        :on-artifact-click="onArtifactClick"
        :on-goal-action="onGoalAction"
        :on-interrupt-resume="onInterruptResume"
        :on-send-message="onSendMessage"
        send-while-streaming
        :support-upload="false"
      >
        <template #pending>
          <GoalPlanning v-if="planning" />
          <button
            v-else-if="canContinue"
            class="resume"
            type="button"
            @click="resume"
          >
            继续执行
          </button>
        </template>
      </ChatContainer>
    </div>
  </main>
</template>
<script setup lang="ts">
  import { ref } from 'vue';

  import { type TagSchema, ChatContainer, GoalIcon, GoalPlanning, MessageToolsStatus, ReloadIcon } from '../../src';
  import { useGoalMessageStream } from './message-stream';

  const {
    messages,
    messageStatus,
    planning,
    canContinue,
    onGoalAction,
    onInterruptResume,
    onSendMessage,
    onArtifactClick,
    resume,
    restart,
  } = useGoalMessageStream();
  const draft = ref<string | TagSchema>('');
  const generation = ref(0);

  function replay() {
    draft.value = '';
    generation.value++;
    restart();
  }
</script>
<style scoped>
  .goal-stream {
    display: flex;
    flex-direction: column;
    width: min(100%, 960px);
    height: 100dvh;
    margin: auto;
    font-family: 'Microsoft YaHei', system-ui, sans-serif;
    background: white;
  }

  header {
    display: flex;
    gap: 8px;
    align-items: center;
    padding: 12px 16px;
    font-size: 12px;
    color: #979ba5;
    border-bottom: 1px solid #eaebf0;
  }

  header > svg {
    width: 20px;
    height: 20px;
    color: #3a84ff;
  }

  h1 {
    margin: 0;
    font-size: 15px;
    color: #313238;
  }

  .conversation {
    flex: 1;
    min-height: 0;
  }

  button {
    display: inline-flex;
    gap: 4px;
    align-items: center;
    padding: 6px 8px;
    font-size: 12px;
    color: #1768e5;
    cursor: pointer;
    background: white;
    border: 0;
    border-radius: 4px;
  }

  .replay {
    margin-left: auto;
  }

  .resume {
    padding: 6px 14px;
    border: 1px solid #a3c5fd;
  }

  button:hover {
    background: #f0f5ff;
  }
</style>
