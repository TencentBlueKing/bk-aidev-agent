<template>
  <Tippy
    ref="tippyRef"
    v-bind="innerTippyProps"
    @show="handleTippyShow"
  >
    <ToolBtn v-bind="toolBtnProps" />
    <template #content>
      <div class="ai-more-menu">
        <button
          v-for="item in menuItems"
          :key="item.id"
          class="ai-more-menu__item"
          type="button"
          @click="handleSelect(item)"
        >
          <component
            :is="resolveIcon(item)"
            class="ai-more-menu__icon"
          />
          <span>{{ item.name }}</span>
        </button>
      </div>
    </template>
  </Tippy>
</template>

<script setup lang="ts">
  import { computed, onUnmounted, useTemplateRef } from 'vue';

  import { type TippyOptions, Tippy, useTippy } from 'vue-tippy';

  import { ToolIconsMap } from '../../../icons/tools';
  import ToolBtn from '../../ai-buttons/tool-btn/tool-btn.vue';

  import type { ToolIcons } from '../../../icons/tools';
  import type { IToolBtn } from '../../../types';

  const props = withDefaults(
    defineProps<
      IToolBtn & {
        disabled?: boolean;
        menuItems?: IToolBtn[];
        tippyOptions?: Partial<Omit<TippyOptions, 'getReferenceClientRect' | 'triggerTarget'>>;
      }
    >(),
    {
      menuItems: () => [],
    },
  );
  const emit = defineEmits<{
    (e: 'action', tool: IToolBtn): void;
  }>();

  const tippyRef = useTemplateRef<InstanceType<typeof Tippy> & ReturnType<typeof useTippy>>('tippyRef');

  const toolBtnProps = computed(() => ({
    id: props.id,
    name: props.name,
    description: props.description,
    disabled: props.disabled,
    loading: props.loading,
    tippyOptions: props.tippyOptions,
  }));

  const innerTippyProps = computed(
    () =>
      ({
        arrow: false,
        interactive: true,
        offset: [0, 6],
        theme: 'ai-chat-box-light light',
        trigger: 'click',
        appendTo: () => document.body,
        ...(props.tippyOptions || {}),
      }) as InstanceType<typeof Tippy>['$props'],
  );

  const handleTippyShow = () => {
    if (props.disabled || props.loading) return false;
  };

  const hide = () => {
    tippyRef.value?.hide?.();
  };

  const resolveIcon = (item: IToolBtn) => {
    if (item.icon) return item.icon;
    if (item.id && item.id in ToolIconsMap) {
      return ToolIconsMap[item.id as ToolIcons];
    }
    return undefined;
  };

  const handleSelect = (item: IToolBtn) => {
    if (props.disabled || props.loading) return;
    hide();
    emit('action', item);
  };

  onUnmounted(() => {
    hide();
  });
</script>

<style lang="scss">
  .ai-more-menu {
    min-width: 140px;
    padding: 4px;
    background: #fff;

    &__item {
      display: flex;
      gap: 8px;
      align-items: center;
      width: 100%;
      padding: 6px 8px;
      font-size: var(--ai-font-size, 12px);
      line-height: 20px;
      color: #4d4f56;
      text-align: left;
      cursor: pointer;
      background: transparent;
      border: 0;
      border-radius: 4px;

      &:hover {
        background: #f0f1f5;
      }
    }

    &__icon {
      flex-shrink: 0;
      width: 16px;
      height: 16px;
      color: #4d4f56;
    }
  }
</style>
