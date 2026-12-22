<template>
  <ol
    ref="list"
    :aria-label="t('任务步骤')"
    class="ai-goal-tasks"
    :class="{ 'is-compact': compact }"
  >
    <li
      v-for="task in tasks"
      :key="task.task_id"
      :aria-current="task.task_id === progress.currentTaskId ? 'step' : undefined"
      class="ai-goal-task"
      :data-state="stateOf(task)"
      :title="task.description"
    >
      <span
        aria-hidden="true"
        class="ai-goal-indicator"
      />
      <div class="ai-goal-task-content">
        <div>{{ task.subject }}</div>
        <span v-if="!compact && task.description !== task.subject">{{ task.description }}</span>
        <span v-if="!compact && (task.active_form || task.owner)">
          {{ [task.active_form, task.owner].filter(Boolean).join(' · ') }}
        </span>
      </div>
      <span class="ai-goal-task-state">{{ goalStatusLabel(stateOf(task)) }}</span>
    </li>
  </ol>
</template>
<script setup lang="ts">
  import { useTemplateRef } from 'vue';

  import { t } from '../../lang/lang';
  import { goalStatusLabel } from './goal-display';

  import type { GoalTask } from '../../ag-ui/types';
  import type { GoalProgressState } from '../../composables/goal/goal-progress';

  const props = defineProps<{ compact?: boolean; progress: GoalProgressState; tasks: GoalTask[] }>();
  const list = useTemplateRef<HTMLOListElement>('list');

  // 只移动浮层内的滚动条，避免 scrollIntoView 连带滚动外部会话或页面。
  function revealCurrent() {
    const box = list.value;
    const current = box?.querySelector<HTMLElement>('[aria-current="step"]');
    if (!box || !current) return;
    const { offsetTop: top, offsetHeight: height } = current;
    if (top < box.scrollTop || top + height > box.scrollTop + box.clientHeight) {
      box.scrollTop = Math.max(0, top - (box.clientHeight - height) / 2);
    }
  }
  defineExpose({ revealCurrent });

  const stateOf = (task: GoalTask) =>
    props.progress.waiting && props.progress.currentTaskId === task.task_id && task.status === 'paused'
      ? 'waiting'
      : task.status;
</script>
<style lang="scss">
  .ai-goal-tasks {
    display: grid;
    gap: 4px;
    padding: 0;
    margin: 0;
    font-size: var(--ai-font-size, 12px);
    line-height: var(--ai-line-height-compact, 20px);
    color: #4d4f56;
    list-style: none;

    .ai-goal-task {
      display: flex;
      gap: 8px;
      align-items: baseline;
      overflow-wrap: anywhere;

      --goal-color: #979ba5;

      &[data-state='running'] {
        --goal-color: #3a84ff;
      }

      &[data-state='completed'] {
        --goal-color: #14a568;
      }

      &[data-state='waiting'],
      &[data-state='paused'] {
        --goal-color: #e78500;
      }

      &[data-state='failed'] {
        --goal-color: #ea3636;
      }

      &[data-state='skipped'],
      &[data-state='cancelled'] {
        color: #979ba5;
      }
    }

    .ai-goal-task-content {
      flex: 1;
      min-width: 0;

      > span {
        display: block;
        color: #757982;
      }
    }

    .ai-goal-task-state {
      flex: none;
      color: var(--goal-color);
    }

    .ai-goal-indicator {
      flex: none;
      width: 8px;
      height: 8px;
      background: #eaebf0;
      border: 1px solid #c4c6cc;
      border-radius: 50%;
    }

    [data-state='running'] .ai-goal-indicator {
      width: 11px;
      height: 11px;
      margin: 0 -1.5px;
      background: none;
      border: 2px dotted #3a84ff;
      border-left-color: transparent;
      animation: ai-goal-spin 1s linear infinite;
    }

    [data-state='completed'] .ai-goal-indicator {
      height: 5px;
      background: none;
      border: solid var(--goal-color);
      border-width: 0 0 2px 2px;
      border-radius: 0;
      transform: translateY(-2px) rotate(-45deg);
    }

    [data-state='waiting'] .ai-goal-indicator {
      background: #ffe8c3;
      border-color: #ff9c01;
    }

    [data-state='failed'] .ai-goal-indicator {
      background: #ea3636;
      border-color: #ea3636;
    }

    [data-state='paused'] .ai-goal-indicator {
      background: none;
      border: solid var(--goal-color);
      border-width: 0 2px;
      border-radius: 0;
    }

    &.is-compact [data-state='pending'] .ai-goal-task-state,
    &.is-compact [data-state='completed'] .ai-goal-task-state,
    &.is-compact [data-state='running'] .ai-goal-task-state {
      position: absolute;
      width: 1px;
      height: 1px;
      overflow: hidden;
      clip-path: inset(50%);
    }
  }

  @keyframes ai-goal-spin {
    to {
      transform: rotate(360deg);
    }
  }
</style>
