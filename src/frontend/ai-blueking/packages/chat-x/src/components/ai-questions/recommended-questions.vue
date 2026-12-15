<template>
  <div
    v-if="visibleQuestions.length"
    class="ai-recommended-questions"
  >
    <button
      v-for="(question, index) in visibleQuestions"
      :key="`${index}-${question}`"
      class="ai-recommended-questions-item"
      type="button"
      @click="emit('select', question)"
    >
      <span
        v-overflow-tips="{ ...commonTippyOptions, text: question }"
        class="ai-recommended-questions-text"
      >
        {{ question }}
      </span>
      <span class="ai-recommended-questions-arrow">
        <img
          alt=""
          src="./forward.svg"
        />
      </span>
    </button>
  </div>
</template>
<script setup lang="ts">
  import { computed } from 'vue';

  import { useCommonTippyInject } from '../../composables/use-common';
  import { OverflowTips as vOverflowTips } from '../../directives';
  import { normalizeRecommendedQuestions } from './recommended-questions';

  const props = defineProps<{ questions: string[] }>();
  const emit = defineEmits<{
    (event: 'select', question: string): void;
  }>();

  const commonTippyOptions = useCommonTippyInject();
  const visibleQuestions = computed(() => normalizeRecommendedQuestions(props.questions));
</script>
<style lang="scss">
  @use '../../styles/variables.scss' as variables;

  .ai-recommended-questions {
    display: flex;
    flex-direction: column;
    gap: 8px;
    align-items: flex-start;
    min-width: 0;

    &-item {
      box-sizing: border-box;
      display: flex;
      gap: 16px;
      align-items: center;
      max-width: 100%;
      min-height: 36px;
      padding: 8px 12px;
      font-family: inherit;
      font-size: var(--ai-font-size, 12px);
      line-height: var(--ai-line-height, 20px);
      color: variables.$color-text;
      cursor: pointer;
      background: variables.$color-bg-hover;
      border: 0;
      border-radius: 8px;

      &:hover,
      &:focus-visible {
        background: variables.$color-bg-tab;
      }

      &:focus-visible {
        outline: 2px solid variables.$color-primary;
        outline-offset: 2px;
      }
    }

    &-text {
      min-width: 0;
      overflow: hidden;
      text-overflow: ellipsis;
      white-space: nowrap;
    }

    &-arrow {
      display: grid;
      flex: 0 0 20px;
      place-items: center;
      height: 20px;
    }
  }
</style>
