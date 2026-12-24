<template>
  <div
    ref="dialog"
    :aria-labelledby="titleId"
    class="ai-goal-confirm"
    :class="{ 'is-switch': switching }"
    role="alertdialog"
    @keydown.esc.stop.prevent="emit('cancel')"
    @keydown.tab.prevent="toggleFocus"
  >
    <div
      :id="titleId"
      class="ai-goal-confirm-title"
    >
      {{ switching ? t('确认切换目标？') : t('确认删除目标？') }}
    </div>
    <div v-if="switching">
      {{ running ? t('切换目标会中断当前任务。') : t('新目标将替换当前目标。') }}
    </div>
    <div v-else>{{ t('清除后将立即停止任务并删除目标，已完成内容和会话记录会保留。') }}</div>
    <div class="ai-goal-confirm-actions">
      <Button
        ref="primary"
        class="ai-goal-primary"
        size="small"
        :theme="switching ? 'primary' : 'danger'"
        @click="emit('confirm')"
      >
        {{ switching ? t('确认切换') : t('确认删除') }}
      </Button>
      <Button
        ref="cancel"
        class="ai-goal-confirm-cancel"
        size="small"
        @click="emit('cancel')"
        >{{ t('取消') }}</Button
      >
    </div>
  </div>
</template>
<script setup lang="ts">
  import { onBeforeUnmount, onMounted, useId, useTemplateRef } from 'vue';

  import { Button } from 'bkui-vue';

  import { t } from '../../lang/lang';

  defineProps<{ running: boolean; switching: boolean }>();
  const emit = defineEmits<{ cancel: []; confirm: [] }>();
  const titleId = useId();
  const dialog = useTemplateRef<HTMLDivElement>('dialog');
  const primary = useTemplateRef<InstanceType<typeof Button>>('primary');
  const cancel = useTemplateRef<InstanceType<typeof Button>>('cancel');
  let origin: HTMLElement | null;
  function outside(event: PointerEvent) {
    if (!dialog.value?.contains(event.target as Node)) emit('cancel');
  }
  const toggleFocus = () => (document.activeElement === primary.value?.$el ? cancel.value : primary.value)?.$el.focus();
  onMounted(() => {
    origin = document.activeElement as HTMLElement;
    cancel.value?.$el.focus({ preventScroll: true });
    document.addEventListener('pointerdown', outside, true);
  });
  onBeforeUnmount(() => {
    document.removeEventListener('pointerdown', outside, true);
    if (origin?.isConnected) origin.focus({ preventScroll: true });
  });
</script>
<style lang="scss">
  .ai-goal-confirm {
    position: absolute;
    right: 0;
    bottom: calc(100% + 6px);
    z-index: calc(var(--chat-z-index) + 4);
    width: min(338px, 100%);
    padding: 16px;
    font-size: var(--ai-font-size, 12px);
    line-height: var(--ai-line-height, 20px);
    color: #313238;
    background: #fff;
    border-radius: 3px;
    box-shadow: 0 2px 20px 0 #0002;

    &.is-switch {
      top: calc(100% - 54px);
      bottom: auto;
    }

    &::after {
      position: absolute;
      right: 18px;
      bottom: -5px;
      width: 10px;
      height: 10px;
      content: '';
      background: #fff;
      transform: rotate(45deg);
    }

    &-title {
      margin-bottom: 10px;
      font-size: 16px;
      line-height: 24px;
    }

    .ai-goal-confirm-actions {
      display: flex;
      gap: 8px;
      justify-content: flex-end;
      margin-top: 16px;

      button {
        min-width: 72px;
        padding: 0 11px;
      }

      .ai-goal-primary:focus-visible {
        outline: 1px solid #63656e;
        outline-offset: 2px;
      }

      .ai-goal-confirm-cancel {
        color: #4d4f56;

        // 弹窗默认聚焦取消，用原边框表示键盘焦点，避免与危险操作同时出现两层高亮。
        &:focus-visible {
          outline: none;
          border-color: #63656e;
        }
      }
    }
  }
</style>
