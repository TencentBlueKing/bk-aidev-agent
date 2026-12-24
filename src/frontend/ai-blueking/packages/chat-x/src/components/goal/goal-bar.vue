<template>
  <div class="ai-goal-region">
    <template v-if="mode.card">
      <GoalProgress
        v-if="mode.progress?.current"
        :key="mode.card.messageId"
        :progress="mode.progress"
        :running="mode.card.content.goal_status === 'running'"
        :tasks="mode.card.content.tasks"
        :tippy-options="tippyOptions"
      />
      <section
        :aria-label="t('目标')"
        class="ai-goal-bar"
      >
        <div class="ai-goal-heading">
          <GoalIcon />
          <span>{{ heading }}</span>
          <template v-if="mode.composer">
            <button
              :aria-label="t('修改目标')"
              class="ai-goal-edit"
              :disabled="!mode.canEdit || mode.editing"
              :title="mode.canEdit ? t('修改目标') : t('当前不可操作')"
              type="button"
              @click="mode.beginEdit"
            >
              <EditIcon />
            </button>
            <button
              :aria-label="t('删除目标')"
              class="ai-goal-delete"
              :disabled="!mode.canDelete"
              :title="t('删除目标')"
              type="button"
              @click="mode.requestDelete"
            >
              <DeleteIcon />
            </button>
          </template>
        </div>
        <div class="ai-goal-summary">
          <span
            v-tippy="{
              ...tippyOptions,
              theme: 'ai-chat-box',
              content: mode.card.content.goal_content,
              allowHTML: false,
            }"
            class="ai-goal-text"
            tabindex="0"
            >{{ mode.card.content.goal_content }}</span
          >
          <span
            v-if="badge"
            class="ai-goal-status"
            :class="{ 'is-waiting': mode.progress?.waiting }"
            >{{ badge }}</span
          >
        </div>
        <GoalConfirm
          v-if="mode.confirm"
          :running="mode.card.content.goal_status === 'running'"
          :switching="mode.confirm === 'switch'"
          @cancel="mode.cancelConfirm"
          @confirm="mode.confirmAction"
        />
      </section>
    </template>
    <div
      v-if="mode.intent === 'exit'"
      class="ai-goal-note"
    >
      {{ t('下次发送将退出目标模式') }}
      <button
        type="button"
        @click="mode.undoExit"
      >
        {{ t('撤销') }}
      </button>
    </div>
    <div
      v-if="mode.error"
      class="ai-goal-note is-error"
      role="alert"
    >
      {{ mode.error }}
    </div>
  </div>
</template>
<script setup lang="ts">
  import { computed } from 'vue';

  import { directive as vTippy } from 'vue-tippy';

  import { GoalIcon } from '../../icons/menu-item';
  import { DeleteIcon, EditIcon } from '../../icons/tools';
  import { t } from '../../lang/lang';
  import GoalConfirm from './goal-confirm.vue';
  import { goalStatusLabel } from './goal-display';
  import GoalProgress from './goal-progress.vue';

  import type { GoalMode } from '../../composables/use-goal-mode';
  import type { AITippyProps } from '../../types';

  const props = defineProps<{ mode: GoalMode; tippyOptions?: AITippyProps }>();
  const heading = computed(() =>
    props.mode.card?.content.goal_status === 'running' || props.mode.progress?.waiting ? t('进行中的目标') : t('目标'),
  );
  const badge = computed(() => {
    const mode = props.mode;
    const content = mode.card?.content;
    if (!content) return;
    if (mode.progress?.waiting) return t('待确认');
    if (content.goal_status !== 'running') return goalStatusLabel(content.goal_status);
    return;
  });
</script>
<style lang="scss">
  @use '../../styles/variables.scss' as variables;

  .ai-goal-region {
    position: relative;
    display: flex;
    flex-direction: column;
    gap: 4px;
    align-items: center;
    width: 100%;
    max-width: variables.$chat-input-max-width;
    margin-bottom: 4px;
    font-size: var(--ai-font-size, 12px);
    line-height: var(--ai-line-height, 20px);
    color: #4d4f56;

    .ai-goal-bar {
      // 以按钮所在的目标栏定位确认气泡，步骤条和提示行的增减不影响间距。
      position: relative;
      width: 100%;
      padding: 8px 12px;
      background: #fff;
      border: 1px solid #eaebf0;
      border-radius: 16px;
      box-shadow: 0 0 10px #0000001f;
    }

    .ai-goal-heading,
    .ai-goal-summary {
      display: flex;
      gap: 4px;
      align-items: center;
      min-height: 20px;
    }

    .ai-goal-heading {
      margin-bottom: 4px;
      color: #979ba5;

      > span {
        flex: 1;
      }

      .ai-common-icon {
        font-size: 16px;
      }

      button {
        display: grid;
        place-items: center;
        width: 22px;
        height: 22px;
        padding: 0;
        color: inherit;
        cursor: pointer;
        background: transparent;
        border: 0;
        border-radius: 2px;

        &:hover:not(:disabled) {
          color: #3a84ff;
          background: #f0f1f5;
        }

        &.ai-goal-delete:hover:not(:disabled) {
          color: #ea3636;
        }

        &:disabled {
          color: #c4c6cc;
          cursor: not-allowed;
        }
      }
    }

    .ai-goal-text {
      min-width: 0;
      overflow: hidden;
      text-overflow: ellipsis;
      white-space: nowrap;
    }

    .ai-goal-status {
      flex: none;
      padding: 0 6px;
      font-size: 11px;
      line-height: 16px;
      color: #63656e;
      background: #f0f1f5;
      border-radius: 2px;

      &.is-waiting {
        font-family: 'Microsoft YaHei', sans-serif;
        font-size: 10px;
        font-weight: 400;
        color: #e38b02;
        white-space: nowrap;
        background: #fdeed8;
      }
    }

    .ai-goal-note {
      display: flex;
      gap: 8px;
      align-self: stretch;
      padding: 4px 8px;
      overflow-wrap: anywhere;

      &.is-error {
        color: #ea3636;
      }

      button {
        color: #3a84ff;
        white-space: nowrap;
        cursor: pointer;
        background: none;
        border: none;
      }
    }
  }
</style>
