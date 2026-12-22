<template>
  <Tippy
    ref="tip"
    :append-to="tippyOptions?.appendTo ?? getBody"
    :interactive="true"
    :max-width="362"
    :offset="[0, 6]"
    :placement="tippyOptions?.placement ?? 'top'"
    theme="ai-goal-steps"
    trigger="mouseenter focusin click"
    :z-index="tippyOptions?.zIndex ?? EDITOR_MENU_Z_INDEX"
    @hidden="open = false"
    @show="open = true"
    @shown="steps?.revealCurrent()"
  >
    <button
      :aria-expanded="open"
      class="ai-goal-progress"
      type="button"
      @keydown.esc.stop="tip?.hide()"
    >
      <span
        v-if="running"
        aria-hidden="true"
        class="ai-goal-progress-spinner"
      />
      {{
        t('第 {current} / {total} 步')
          .replace('{current}', String(progress.current))
          .replace('{total}', String(progress.total))
      }}
    </button>
    <template #content>
      <GoalTaskList
        ref="steps"
        compact
        :progress="progress"
        :tasks="tasks"
      />
    </template>
  </Tippy>
</template>
<script setup lang="ts">
  import { shallowRef, useTemplateRef } from 'vue';

  import { type useTippy, Tippy } from 'vue-tippy';

  import { EDITOR_MENU_Z_INDEX } from '../../common';
  import { t } from '../../lang/lang';
  import GoalTaskList from './goal-task-list.vue';

  import type { GoalTask } from '../../ag-ui/types';
  import type { GoalProgressState } from '../../composables/goal/goal-progress';
  import type { AITippyProps } from '../../types';

  defineProps<{ progress: GoalProgressState; running: boolean; tasks: GoalTask[]; tippyOptions?: AITippyProps }>();
  const getBody = () => document.fullscreenElement ?? document.body;
  const steps = useTemplateRef<InstanceType<typeof GoalTaskList>>('steps');
  const open = shallowRef(false);
  const tip = useTemplateRef<InstanceType<typeof Tippy> & ReturnType<typeof useTippy>>('tip');
</script>
<style lang="scss">
  .ai-goal-progress {
    display: inline-flex;
    gap: 6px;
    align-items: center;
    justify-content: center;
    min-height: 32px;
    padding: 4px 12px;
    font: inherit;
    font-variant-numeric: tabular-nums;
    color: #313238;
    cursor: pointer;
    background: #fff;
    border: 1px solid #dcdee5;
    border-radius: 12px;

    &:hover,
    &[aria-expanded='true'] {
      background: #f5f7fa;
    }

    &-spinner {
      width: 12px;
      height: 12px;
      border: 2px dotted #3a84ff;
      border-left-color: transparent;
      border-radius: 50%;
      animation: ai-goal-spin 1s linear infinite;
    }
  }

  .tippy-box[data-theme~='ai-goal-steps'] {
    color: #4d4f56;
    background: #fff;
    border-radius: 8px;
    box-shadow: 0 0 20px #0002;

    .tippy-arrow {
      color: #fff;
    }

    .tippy-content {
      padding: 12px 18px;
    }

    .ai-goal-tasks {
      position: relative;
      width: min(326px, calc(100vw - 62px));
      max-height: min(320px, 44vh);
      overflow-y: auto;
    }
  }
</style>
