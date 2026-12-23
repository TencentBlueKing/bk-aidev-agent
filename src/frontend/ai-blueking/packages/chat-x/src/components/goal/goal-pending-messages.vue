<template>
  <div
    aria-live="polite"
    class="ai-goal-pending"
  >
    <div
      v-for="item in items"
      :key="item.messageId"
    >
      <UserMessage
        :content="item.content"
        :loading="!item.retry"
        :message-id="item.messageId"
        :message-tools-status="MessageToolsStatus.Hidden"
        :property="item.property"
      />
      <div
        v-if="item.retry"
        class="ai-goal-pending-failed"
      >
        {{ t('发送失败') }}
        <button
          :disabled="disabled"
          type="button"
          @click="item.retry()"
        >
          {{ t('重试') }}
        </button>
      </div>
    </div>
  </div>
</template>
<script setup lang="ts">
  import { t } from '../../lang/lang';
  import { MessageToolsStatus } from '../../types';
  import UserMessage from '../chat-message/user-message/user-message.vue';

  import type { SteerPendingItem } from '../chat-input/steer-pending-list';

  defineProps<{ disabled?: boolean; items?: SteerPendingItem[] }>();
</script>
<style lang="scss">
  .ai-goal-pending {
    display: flex;
    flex-direction: column;
    gap: 8px;
    width: 100%;
    padding: 8px 0;

    &-failed {
      margin-top: 4px;
      font-size: var(--ai-font-size, 12px);
      color: #ea3636;
      text-align: right;
    }

    button {
      color: #3a84ff;
      cursor: pointer;
      background: none;
      border: 0;

      &:disabled {
        color: #c4c6cc;
        cursor: not-allowed;
      }
    }
  }
</style>
