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
        </div>
      </div>
    </div>
  </div>
</template>

<script setup lang="ts">
  import { computed } from 'vue';

  import { type BinaryInputContent, type UserMessage, MessageContentType } from '../../../ag-ui/types';
  import { SteerDirectionIcon } from '../../../icons';
  import FileIcon from '../../file-icon/file-icon.vue';

  defineOptions({ name: 'SteerPendingList' });

  export interface SteerPendingItem {
    content: UserMessage['content'];
    messageId: string;
  }

  export interface SteerPendingListProps {
    items?: SteerPendingItem[];
  }

  const MAX_VISIBLE_ITEMS = 5;

  const props = withDefaults(defineProps<SteerPendingListProps>(), {
    items: () => [],
  });

  interface ResolvedSteerItem {
    attachment: { fileName?: string; fileType?: string } | null;
    messageId: string;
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
        messageId: item.messageId,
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
      messageId: item.messageId,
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
    background: #fafbfd;
    border: 1px solid #dcdee5;
    border-bottom: none;
    border-radius: 16px 16px 0 0;

    &::-webkit-scrollbar {
      width: 6px;
    }

    &::-webkit-scrollbar-thumb {
      background: #dcdee5;
      border-radius: 99px;
    }

    &::-webkit-scrollbar-track {
      background: transparent;
    }

    &__row {
      display: flex;
      flex-shrink: 0;
      align-items: center;
      width: 100%;
      height: 36px;
      padding: 0 12px;

      & + & {
        .ai-steer-pending-list__row-inner {
          border-top: 1px solid #eaebf0;
        }
      }
    }

    &__row-inner {
      display: flex;
      flex: 1 0 0;
      gap: 4px;
      align-items: center;
      min-width: 0;
      height: 100%;
    }

    &__direction-icon {
      flex-shrink: 0;
      width: 14px;
      height: 14px;
      font-size: 14px;
      color: #979ba5;
    }

    &__file-icon {
      flex-shrink: 0;
      font-size: 14px;
    }

    &__text {
      flex: 1 1 auto;
      min-width: 0;
      overflow: hidden;
      font-size: var(--ai-font-size, 12px);
      line-height: var(--ai-line-height-compact, 20px);
      color: #4d4f56;
      text-overflow: ellipsis;
      white-space: nowrap;
    }
  }
</style>
