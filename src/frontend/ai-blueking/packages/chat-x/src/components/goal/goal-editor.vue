<template>
  <div class="ai-goal-editor">
    <textarea
      ref="field"
      v-model="text"
      :aria-label="t('修改目标')"
      :disabled="busy"
      :style="{ maxHeight: maxHeight + 'px' }"
      @keydown.ctrl.enter.prevent="save"
      @keydown.esc.stop="!busy && $emit('cancel')"
      @keydown.meta.enter.prevent="save"
    />
    <div class="ai-goal-buttons">
      <button
        class="ai-goal-primary"
        :disabled="!canSave"
        type="button"
        @click="save"
      >
        {{ t('保存') }}
      </button>
      <button
        class="ai-goal-editor-cancel"
        :disabled="busy"
        type="button"
        @click="$emit('cancel')"
      >
        {{ t('取消') }}
      </button>
    </div>
  </div>
</template>
<script setup lang="ts">
  import { computed, onMounted, useTemplateRef } from 'vue';

  import { t } from '../../lang/lang';

  const text = defineModel<string>({ required: true });
  const props = withDefaults(defineProps<{ busy: boolean; disabled: boolean; maxHeight?: number }>(), {
    maxHeight: 280,
  });
  const emit = defineEmits<{ cancel: []; save: [] }>();
  const field = useTemplateRef<HTMLTextAreaElement>('field');
  const canSave = computed(() => !props.busy && !props.disabled && !!text.value.trim());
  const save = (event: Event) => {
    if (canSave.value && !(event instanceof KeyboardEvent && event.isComposing)) emit('save');
  };
  onMounted(() => {
    field.value?.focus();
    field.value?.setSelectionRange(text.value.length, text.value.length);
  });
</script>
<style lang="scss">
  .ai-goal-editor {
    width: 100%;
    padding: 8px 12px 12px;
    background: #fff;
    border: 1px solid #3a84ff;
    border-radius: 16px;

    textarea {
      display: block;
      width: 100%;
      min-height: 90px;
      padding: 0;
      font: inherit;
      line-height: var(--ai-line-height, 20px);
      color: #4d4f56;
      resize: none;
      outline: none;
      background: transparent;
      border: none;
      field-sizing: content;
    }
  }

  .ai-goal-buttons {
    display: flex;
    gap: 8px;
    justify-content: flex-end;
    margin-top: 6px;

    button {
      min-width: 48px;
      min-height: 26px;
      padding: 0 10px;
      font: inherit;
      color: #4d4f56;
      cursor: pointer;
      background: #fff;
      border: 1px solid #c4c6cc;
      border-radius: 2px;

      &:hover {
        color: #3a84ff;
        border-color: #3a84ff;
      }

      &:disabled {
        cursor: not-allowed;
        opacity: 0.55;
      }

      &.ai-goal-primary {
        color: #fff;
        background: #3a84ff;
        border-color: #3a84ff;

        &:hover:not(:disabled) {
          background: #1768ef;
        }
      }
    }
  }
</style>
