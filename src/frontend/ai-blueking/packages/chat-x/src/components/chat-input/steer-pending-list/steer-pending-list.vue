<!--
  Tencent is pleased to support the open source community by making
  蓝鲸智云PaaS平台 (BlueKing PaaS) available.

  Copyright (C) 2021 THL A29 Limited, a Tencent company.  All rights reserved.

  蓝鲸智云PaaS平台 (BlueKing PaaS) is licensed under the MIT License.
-->
<template>
  <div
    v-if="resolvedItems.length"
    class="ai-steer-pending-list-wrapper"
  >
    <div
      class="ai-steer-pending-list"
      :class="{ 'is-scrollable': resolvedItems.length > MAX_VISIBLE_ITEMS }"
    >
      <div
        v-for="item in resolvedItems"
        :key="item.messageId"
        class="ai-steer-pending-list__row"
      >
        <div class="ai-steer-pending-list__row-inner">
          <SteerDirectionIcon class="ai-steer-pending-list__direction-icon" />
          <FileIcon
            v-if="item.attachment"
            class="ai-steer-pending-list__file-icon"
            :file-name="item.attachment.fileName"
            :file-type="item.attachment.fileType"
          />
          <span
            class="ai-steer-pending-list__text"
            :title="item.text"
          >
            {{ item.text }}
          </span>
          <template v-if="item.retry">
            <span class="ai-steer-pending-list__failure">{{ t('发送失败') }}</span>
            <button
              class="ai-steer-pending-list__action"
              :disabled="retryDisabled"
              type="button"
              @click="!retryDisabled && item.retry()"
            >
              {{ t('重试') }}
            </button>
          </template>
          <button
            v-if="item.dismiss"
            class="ai-steer-pending-list__action"
            type="button"
            @click="item.dismiss()"
          >
            {{ t('移除') }}
          </button>
        </div>
      </div>
    </div>
  </div>
</template>

<script setup lang="ts">
  import { computed } from 'vue';

  import { type BinaryInputContent, type UserMessage, MessageContentType } from '../../../ag-ui/types';
  import { SteerDirectionIcon } from '../../../icons';
  import { t } from '../../../lang/lang';
  import FileIcon from '../../file-icon/file-icon.vue';

  defineOptions({ name: 'SteerPendingList' });

  export interface SteerPendingItem {
    content: UserMessage['content'];
    messageId: string;
    /** 恢复待采纳的目标编辑时沿用用户气泡的布尔标记。 */
    property?: Pick<NonNullable<UserMessage['property']>, 'goal_mode'>;
    dismiss?: () => void;
    retry?: () => Promise<void> | void;
  }

  export interface SteerPendingListProps {
    items?: SteerPendingItem[];
    retryDisabled?: boolean;
  }

  const MAX_VISIBLE_ITEMS = 5;

  const props = withDefaults(defineProps<SteerPendingListProps>(), {
    items: () => [],
  });

  interface ResolvedSteerItem extends Pick<SteerPendingItem, 'dismiss' | 'messageId' | 'retry'> {
    attachment: null | { fileName?: string; fileType?: string };
    text: string;
  }

  const resolveAttachment = (binary: BinaryInputContent): { fileName?: string; fileType?: string } => {
    if (binary.mimeType?.startsWith('image/')) {
      return {
        fileName: binary.filename,
        fileType: 'png',
      };
    }
    return {
      fileName: binary.filename,
    };
  };

  const resolveItem = (item: SteerPendingItem): ResolvedSteerItem => {
    if (typeof item.content === 'string') {
      return {
        ...item,
        text: item.content,
        attachment: null,
      };
    }

    const binaries: BinaryInputContent[] = [];
    const texts: string[] = [];
    for (const part of item.content) {
      if (part.type === MessageContentType.Text) {
        if (part.text) {
          texts.push(part.text);
        }
      } else if (part.type === MessageContentType.Binary) {
        binaries.push(part);
      }
    }

    const firstBinary = binaries[0];
    const joinedText = texts.join(' ').trim();
    const text = joinedText || firstBinary?.filename || '';

    return {
      ...item,
      text,
      attachment: firstBinary ? resolveAttachment(firstBinary) : null,
    };
  };

  const resolvedItems = computed(() => props.items.map(resolveItem));
</script>

<style lang="scss">
  @use '../../../styles/variables.scss' as variables;

  .ai-steer-pending-list-wrapper {
    width: 100%;
    min-width: variables.$chat-input-min-width;
    max-width: variables.$chat-input-max-width;
    padding: 0 13px;
  }

  .ai-steer-pending-list {
    width: 100%;
    max-height: 180px; // 最多显示 5 条（5 * 36px），超出滚动
    overflow-y: auto;
    background: variables.$color-bg-light;
    border: 1px solid variables.$color-border;
    border-bottom: none;
    border-radius: 16px 16px 0 0;

    &::-webkit-scrollbar {
      width: 6px;
    }

    &::-webkit-scrollbar-thumb {
      background: variables.$color-border;
      border-radius: 99px;
    }

    &::-webkit-scrollbar-track {
      background: transparent;
    }

    &__row-inner {
      display: flex;
      flex: 1 0 0;
      gap: 4px;
      align-items: center;
      min-width: 0;
      height: 100%;
    }

    &__row {
      display: flex;
      flex-shrink: 0;
      align-items: center;
      width: 100%;
      height: 36px;
      padding: 0 12px;

      & + & > div {
        border-top: 1px solid variables.$color-border-light;
      }
    }

    &__direction-icon {
      flex-shrink: 0;
      width: 14px;
      height: 14px;
      font-size: 14px;
      color: variables.$color-text-secondary;
    }

    &__file-icon {
      flex-shrink: 0;
      font-size: 14px;
    }

    &__failure,
    &__action {
      flex-shrink: 0;
      font-size: var(--ai-font-size, 12px);
      white-space: nowrap;
    }

    &__failure {
      color: #ea3636;
    }

    &__action {
      padding: 0 4px;
      color: variables.$color-primary;
      cursor: pointer;
      background: transparent;
      border: none;

      &:disabled {
        color: #c4c6cc;
        cursor: not-allowed;
      }

      &:hover:not(:disabled) {
        color: #1768ef;
      }
    }

    &__text {
      flex: 1 1 auto;
      min-width: 0;
      overflow: hidden;
      text-overflow: ellipsis;
      font-size: var(--ai-font-size, 12px);
      line-height: var(--ai-line-height-compact, 20px);
      color: variables.$color-text;
      white-space: nowrap;
    }
  }
</style>
