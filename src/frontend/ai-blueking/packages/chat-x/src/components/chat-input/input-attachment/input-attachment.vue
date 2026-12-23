<template>
  <div class="ai-input-attachment">
    <div class="ai-input-attachment-default">
      <slot name="default" />
    </div>
    <div class="ai-input-attachment-before-send">
      <slot name="before-send" />
    </div>
    <slot
      v-if="!isStopState || canStop !== false"
      name="send-icon"
    >
      <div
        :aria-disabled="sendDisabled"
        :aria-label="isStopState ? stopText : t('发送')"
        class="send-message-icon"
        :class="[
          messageState && `send-message-icon__${messageState}`,
          { 'send-message-icon__disabled': sendDisabledTip },
        ]"
        role="button"
        :tabindex="sendDisabled ? -1 : 0"
        @click="handleButtonClick"
        @keydown.enter.stop.prevent="handleButtonClick"
        @keydown.space.stop.prevent="handleButtonClick"
      >
        <LoadingMessageIcon
          v-if="isStopState"
          v-tippy="{ ...tippyOptions, content: stopText, theme: 'ai-chat-box', offset: [0, 16] }"
        />
        <SendMessageIcon
          v-else
          v-tippy="{
            ...tippyOptions,
            content: sendDisabledTip || (props.messageState === MessageStatus.Disabled ? undefined : t('发送')),
            theme: 'ai-chat-box',
            offset: [0, 16],
          }"
        />
      </div>
    </slot>
  </div>
</template>

<script setup lang="ts">
  import { computed } from 'vue';

  import { directive as vTippy } from 'vue-tippy';

  import { MessageStatus } from '../../../ag-ui/types';
  import { LoadingMessageIcon, SendMessageIcon } from '../../../icons/messages';
  import { t } from '../../../lang/lang';
  import { STOP_MESSAGE_STATUSES } from '../send-status';

  import type { AITippyProps } from '../../../types';

  import 'tippy.js/dist/tippy.css';

  const props = withDefaults(
    defineProps<{
      canStop?: boolean;
      messageState?: MessageStatus;
      sendDisabledTip?: string;
      stopLabel?: string;
      tippyOptions?: AITippyProps;
    }>(),
    { canStop: true },
  );
  const emit = defineEmits<{
    (e: 'sendMessage'): void;
    (e: 'stopSending'): void;
  }>();
  // Fetching 出现在助手消息落地前：输入已清空，但按钮仍可点。漏掉它时连点会把空内容当成新的用户消息。
  const isStopState = computed(
    () => props.messageState !== undefined && STOP_MESSAGE_STATUSES.includes(props.messageState),
  );
  const stopText = computed(() => props.stopLabel || t('停止'));
  const sendDisabled = computed(
    () => !isStopState.value && Boolean(props.sendDisabledTip || props.messageState === MessageStatus.Disabled),
  );
  const handleButtonClick = () => {
    if (isStopState.value) {
      if (props.canStop !== false) emit('stopSending');
      return;
    }
    if (sendDisabled.value) {
      return;
    }
    emit('sendMessage');
  };
</script>

<style lang="scss">
  .ai-input-attachment {
    display: flex;
    flex: 0 0 32px;
    gap: 6px;
    align-items: center;
    width: 100%;
    height: 32px;
    padding: 0 var(--ai-spacing-comfortable, 8px);

    &-default {
      z-index: 22;
      display: flex;
      flex: 1;
      gap: 8px;
      align-items: center;
      width: 1px;
      height: 100%;
    }

    &-before-send {
      display: flex;
      flex: 0 0 140px;
      align-items: center;
      justify-content: center;
      width: fit-content;
      height: 100%;
    }

    .send-message-icon {
      right: 12px;
      display: flex;
      flex: 0 0 32px;
      align-items: center;
      justify-content: center;
      width: 32px;
      height: 32px;
      font-size: 16px;
      color: #fff;
      cursor: pointer;
      background: #3a84ff;
      border-radius: 8px;

      // &__active {
      //   color: #fff;
      //   cursor: pointer;
      //   background: #3a84ff;
      // }

      &__disabled {
        color: #c4c6cc;
        cursor: not-allowed;
        background: #f0f1f5;
      }

      &__streaming,
      &__pending {
        color: #fff;
        cursor: pointer;
        background: #3a84ff;
      }
    }
  }
</style>
