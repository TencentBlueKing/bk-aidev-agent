<template>
  <ActivityLayout
    v-if="!content.goal_content"
    v-model:collapsed="collapsed"
    :activity-type="MessageContentType.Goal"
    class="ai-goal-content"
  >
    <template #title>
      <GoalIcon class="ai-activity-message-title-icon" />
      <span class="ai-activity-message-title-text"
        >{{ t('任务步骤') }} · {{ goalStatusLabel(content.goal_status) }}</span
      >
    </template>
    <div class="ai-goal-content-body">
      <GoalTaskList
        v-if="content.tasks.length"
        :progress="progress"
        :tasks="content.tasks"
      />
    </div>
  </ActivityLayout>
</template>
<script setup lang="ts">
  import { computed } from 'vue';

  import { type GoalContent, MessageContentType } from '../../../ag-ui/types';
  import { selectGoalProgress } from '../../../composables/goal/goal-progress';
  import { GoalIcon } from '../../../icons/menu-item';
  import { t } from '../../../lang/lang';
  import { goalStatusLabel } from '../../goal/goal-display';
  import GoalTaskList from '../../goal/goal-task-list.vue';
  import ActivityLayout from '../activity-layout/activity-layout.vue';

  defineOptions({ inheritAttrs: false });
  const props = defineProps<{ content: GoalContent }>();
  const collapsed = defineModel<boolean>('collapsed', { default: false });
  const progress = computed(() => selectGoalProgress(props.content));
</script>
<style lang="scss">
  .ai-goal-content-body {
    display: grid;
    gap: 8px;
    padding: 4px 12px;
    color: #4d4f56;
    overflow-wrap: anywhere;
    white-space: pre-wrap;
  }
</style>
