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
        v-if="item.retry || item.dismiss"
        class="ai-goal-pending-actions"
      >
        <template v-if="item.retry">
          <span class="ai-goal-pending-failed">{{ t('发送失败') }}</span>
          <button
            :disabled="disabled"
            type="button"
            @click="!disabled && item.retry()"
          >
            {{ t('重试') }}
          </button>
        </template>
        <button
          v-if="item.dismiss"
          type="button"
          @click="item.dismiss()"
        >
          {{ t('移除') }}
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

    &-actions {
      margin-top: 4px;
      font-size: var(--ai-font-size, 12px);
      text-align: right;
    }

    &-failed {
      color: #ea3636;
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
