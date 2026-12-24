<template>
  <div
    :aria-busy="loading || undefined"
    class="ai-user-message"
  >
    <GoalBadge v-if="!isEdit && property?.goal_mode === true" />
    <CiteContent
      v-if="citeContent && typeof citeContent === 'string'"
      class="ai-user-message-cite"
      :content="citeContent"
    />
    <!-- 非编辑状态 -->
    <template v-if="!isEdit">
      <!-- 图片 / 文件的分组与排序由 FileContent 内部按设计稿处理 -->
      <FileContent
        v-if="binaryFiles.length"
        class="ai-user-message-binary-files"
        :files="binaryFiles"
        :readonly="true"
        variant="message"
      />
      <div
        v-if="loading || citeContent || textParts.length"
        class="ai-user-message-content"
      >
        <span
          v-if="loading"
          :aria-label="t('处理中')"
          class="ai-user-message-loading"
          role="status"
        />
        <!-- 设计稿标注：消息最高显示 200px，超出后由「显示更多 / 收起」控制 -->
        <CollapsibleContent
          v-if="citeContent || textParts.length"
          :max-height="CONST_USER_MESSAGE_MAX_HEIGHT"
        >
          <template v-if="Array.isArray(citeContent)">
            <!-- property.extra.cite 是数组时，显示结构化内容 -->
            <KeyValueContent
              :content="citeContent"
              :title="citeTitle"
            />
          </template>
          <!-- 发送时保留了富文本文档：把 @ 选中的资源原样还原成标签 -->
          <MentionText
            v-else-if="mentionDoc"
            :doc="mentionDoc"
          />
          <!-- agui user message content 显示-->
          <TextContent
            v-for="(text, index) in textParts"
            v-else-if="content"
            :key="index"
            :content="text"
          />
        </CollapsibleContent>
      </div>
      <MessageTools
        v-if="!loading && messageToolsStatus !== MessageToolsStatus.Hidden"
        class="ai-user-message-tools"
        :message-tools="mergedMessageTools"
        :message-tools-status="messageToolsStatus"
        :on-action="handleAction"
        :tippy-options="tippyOptions"
        :update-tools="[]"
      >
        <!-- 设计稿：用户消息的时间在工具图标左侧 -->
        <template #prepend>
          <MessageTime :created-at="createdAt" />
        </template>
      </MessageTools>
    </template>
    <!-- 编辑状态 -->
    <template v-else>
      <ShortcutRender
        v-if="shortcut"
        v-bind="shortcut"
        class="user-shortcut-render"
        :submit-disabled="!canEdit"
        @close="handleClose"
        @submit="handleSubmit"
      />
      <ChatInput
        v-else
        ref="chatInputRef"
        v-model="editContent"
        class="user-edit-input"
        :default-upload-files="binaryFiles"
        :features="resolvedFeatures"
        :menu-sources="globalConfig?.menuSources?.value ?? []"
        :message-status="canEdit ? undefined : MessageStatus.Disabled"
        :on-send-message="handleSendMessage"
        :on-upload="globalConfig?.onUpload"
        @delete-file="handleDraftDeleteFile"
      >
        <template
          v-if="globalConfig?.menuItemSlot"
          #menu-item="scope"
        >
          <component
            :is="globalConfig.menuItemSlot"
            v-bind="scope"
          />
        </template>
        <template #send-icon="{ sendDisabledTip }">
          <div class="user-edit-footer">
            <Button
              size="small"
              @click="handleCancel"
              >{{ t('取消') }}</Button
            >
            <span
              v-tippy="{
                content: sendDisabledTip,
                onShow: () => Boolean(sendDisabledTip),
                theme: 'ai-chat-box',
              }"
            >
              <Button
                :disabled="!canEdit || Boolean(sendDisabledTip)"
                size="small"
                theme="primary"
                @click="handleSave"
                >{{ t('发送') }}</Button
              >
            </span>
          </div>
        </template>
      </ChatInput>
    </template>
  </div>
</template>
<script setup lang="ts">
  import { computed, nextTick, shallowRef, useTemplateRef } from 'vue';

  import { Button } from 'bkui-vue';
  import { directive as vTippy } from 'vue-tippy';

  import { type InputContent, type TextInputContent, MessageContentType, MessageStatus } from '../../../ag-ui/types';
  import { CONST_USER_MESSAGE_MAX_HEIGHT, CONST_USER_MESSAGE_TOOLS } from '../../../common/constants';
  import { useClipboard } from '../../../composables';
  import { injectGlobalConfig } from '../../../composables/use-global-config';
  import { t } from '../../../lang/lang';
  import {
    type IToolBtn,
    type MessageContainerFeatures,
    type Shortcut,
    type ShortcutComponent,
    type TagSchema,
    type UploadFile,
    MessageToolsStatus,
  } from '../../../types';
  import { mergeToolsById, omitArtifactTags } from '../../../utils';
  import { isMessageToolEnabled, resolveChatFeatures } from '../../../utils/chat-features';
  import ShortcutRender from '../../ai-shortcut/shortcut-render/shortcut-render.vue';
  import CiteContent from '../../chat-content/cite-content/cite-content.vue';
  import CollapsibleContent from '../../chat-content/collapsible-content/collapsible-content.vue';
  import FileContent from '../../chat-content/file-content/file-content.vue';
  import KeyValueContent from '../../chat-content/key-value-content/key-value-content.vue';
  import TextContent from '../../chat-content/text-content/text-content.vue';
  import ChatInput from '../../chat-input/chat-input.vue';
  import GoalBadge from '../../goal/goal-badge.vue';
  import { MentionText } from '../../mention';
  import MessageTime from '../../message-tools/message-time/message-time.vue';
  import MessageTools, { type MessageToolsProps } from '../../message-tools/message-tools.vue';

  import type { UserMessage } from '../../../ag-ui/types/messages';

  import 'tippy.js/dist/tippy.css';

  export type UserMessageActionsProps = {
    features?: MessageContainerFeatures;
    messageToolsStatus?: MessageToolsStatus;
    onInputConfirm?: (content: UserMessage['content'], docSchema: TagSchema) => Promise<void>;
    onShortcutConfirm?: (formModel: Record<string, unknown>) => Promise<void>;
  };
  // 本地 interface：content 用字面量联合，避免 Vue 将泛型 BaseMessage.content 推断为 Object
  interface UserMessageProps extends UserMessageActionsProps {
    content?: InputContent[] | string;
    createdAt?: UserMessage['createdAt'];
    id?: UserMessage['id'];
    loading?: boolean;
    messageId?: UserMessage['messageId'];
    messageTools?: IToolBtn[];
    name?: UserMessage['name'];
    onAction?: MessageToolsProps['onAction'];
    property?: UserMessage['property'];
    role?: UserMessage['role'];
    status?: UserMessage['status'];
    tippyOptions?: MessageToolsProps['tippyOptions'];
    uid?: UserMessage['uid'];
  }
  const props = defineProps<UserMessageProps>();
  const globalConfig = injectGlobalConfig();
  const { copy } = useClipboard();
  const resolvedFeatures = computed(() => resolveChatFeatures(props.features ?? globalConfig?.features?.value));
  const canEdit = computed(
    () => resolvedFeatures.value.messageEdit && (!shortcut.value || resolvedFeatures.value.shortcuts),
  );
  const allowUserTool = (tool: IToolBtn) =>
    (tool.id !== 'edit' || canEdit.value) && isMessageToolEnabled(resolvedFeatures.value, 'user', tool);
  const mergedMessageTools = computed(() =>
    mergeToolsById(CONST_USER_MESSAGE_TOOLS, props.messageTools).filter(allowUserTool),
  );
  const isEdit = shallowRef(false);
  const editContent = shallowRef<string | TagSchema>('');
  const chatInputRef = useTemplateRef<InstanceType<typeof ChatInput>>('chatInputRef');
  const citeTitle = computed(() => {
    const cite = props.property?.extra?.cite;
    if (!cite || typeof cite === 'string') {
      return undefined;
    }
    return cite.title;
  });
  const citeContent = computed(() => {
    const cite = props.property?.extra?.cite;
    if (!cite || typeof cite === 'string') {
      return cite;
    }
    return cite.data;
  });
  const shortcut = computed<null | Partial<Shortcut>>(() => {
    if (!props.property?.extra) return null;
    const { extra } = props.property;
    const { shortcut, cite, context } = extra || {};
    if (shortcut) {
      return shortcut;
    }
    if (cite && typeof cite === 'object' && cite.data?.length) {
      const components: ShortcutComponent[] = [];
      for (const item of cite.data) {
        const data = context?.find(ctx => ctx.__label === item.key);
        if (data?.__key) {
          components.push({
            formItemProps: {
              label: data.__label,
              required: !!data.fillBack,
            },
            props: {
              default: data.__value,
            },
            key: data.__key,
            type: 'textarea',
          });
        }
      }
      return {
        components,
        name: cite.title,
      };
    }
    return null;
  });

  // 二进制文件
  const binaryFiles = computed(() => {
    if (!Array.isArray(props.content)) return [];
    return props.content?.filter(item => item.type === MessageContentType.Binary) as UploadFile[];
  });

  /**
   * 仅当文档里真的含标签时才走结构化渲染：
   * 纯文本走原有 TextContent，保持历史消息与第三方消息的表现不变。
   *
   * 发送时附件会被补成 artifact 标签，这里剥掉由附件卡片承载的那些，避免同一文件重复展示。
   */
  const mentionDoc = computed(() => {
    const doc = props.property?.docSchema;
    if (!doc) return undefined;
    const visibleDoc = omitArtifactTags(doc, binaryFiles.value);
    return visibleDoc.some(line => line.some(node => node.type === 'tag')) ? visibleDoc : undefined;
  });
  // 文本内容（统一为 string[]，兼容 content 为 string 或 InputContent[]）
  const textParts = computed((): string[] => {
    if (!props.content) return [];
    if (typeof props.content === 'string') return [props.content];
    return props.content
      .filter((item): item is TextInputContent => item.type === MessageContentType.Text && !!item.text?.trim())
      .map(item => item.text);
  });
  const handleAction = (tool: IToolBtn) => {
    if (!allowUserTool(tool)) return;
    if (tool.id === 'edit') {
      if (textParts.value.length) {
        // 有富文本文档时用它回填，否则编辑态会把已选资源退化成纯文本
        editContent.value = mentionDoc.value ?? textParts.value[0] ?? '';
        isEdit.value = true;
      }
      if (binaryFiles.value.length) {
        isEdit.value = true;
      }
      if (isEdit.value) {
        // 编辑态输入框此刻才开始渲染，等挂载完成再聚焦，光标落到已有内容末尾
        return nextTick().then(() => {
          chatInputRef.value?.focus?.();
          return props.onAction?.(tool);
        });
      }
    } else if (tool.id === 'copy') {
      copy(typeof props.content === 'string' ? props.content : JSON.stringify(props.content || ''));
    }
    return props.onAction?.(tool);
  };

  /** 本次新选的附件带本地 File；原消息回填只有 id/url，取消编辑后仍属于原消息 */
  const isNewlySelectedFile = (file: Partial<UploadFile>) => Boolean(file.file);

  const handleDraftDeleteFile = (file: Partial<UploadFile>) => {
    if (!isNewlySelectedFile(file)) {
      return;
    }
    globalConfig?.onDeleteFile?.(file);
  };

  const discardDraftUploads = () => {
    const files = chatInputRef.value?.getUploadFiles?.() ?? [];
    files.forEach(file => {
      if (isNewlySelectedFile(file)) {
        globalConfig?.onDeleteFile?.(file);
      }
    });
  };

  /**
   * 处理保存编辑
   * 调用 onAction 传递 edit-confirm 事件和编辑后的内容
   */
  const handleSave = async () => {
    if (!canEdit.value) return;
    const sent = await chatInputRef.value?.triggerSendMessage?.();
    if (sent) {
      isEdit.value = false;
    }
  };

  const handleCancel = () => {
    discardDraftUploads();
    isEdit.value = false;
  };

  const handleClose = () => {
    discardDraftUploads();
    isEdit.value = false;
  };
  /**
   * 处理快捷表单提交
   */
  const handleSubmit = async (formModel: Record<string, unknown>) => {
    if (!canEdit.value) return;
    props.onShortcutConfirm?.(formModel);
    isEdit.value = false;
  };
  const handleSendMessage = async (content: UserMessage['content'], docSchema: TagSchema) => {
    if (!canEdit.value) return;
    props.onInputConfirm?.(content, docSchema);
    isEdit.value = false;
  };
</script>
<style lang="scss">
  .ai-user-message {
    display: flex;
    flex-direction: column;
    gap: 6px;
    align-items: flex-end;
    font-size: var(--ai-font-size, 12px);
    line-height: var(--ai-line-height, 20px);
    color: #313238;

    &-content {
      display: flex;
      gap: 6px;
      width: fit-content;
      max-width: 100%;
      padding: 8px var(--ai-spacing-comfortable, 8px);
      word-break: break-all;
      background-color: #e1ecff;
      border-radius: 4px;

      .ai-text-content,
      .text-content {
        width: auto;
        padding: 0;
        background-color: transparent;
        border-radius: 0;
      }
    }

    &-loading {
      box-sizing: border-box;
      flex: none;
      align-self: center;
      width: 11px;
      height: 11px;
      border: 1px solid #3a84ff;
      border-left-color: transparent;
      border-radius: 50%;
      animation: ai-user-message-spin 1s linear infinite;
    }

    &-tools {
      visibility: hidden;
      justify-content: flex-end;

      // margin-top: 4px;
      &.is-loading {
        visibility: visible;
      }
    }

    .user-edit-input {
      align-items: flex-end;
      margin-bottom: 12px;

      // 编辑态输入框贴合内容高度，不沿用主输入区的 4 行最小高度
      .ai-slash-input {
        min-height: auto;
      }

      .user-edit-footer {
        display: flex;
        gap: 8px;
        align-items: center;
        justify-content: flex-end;
        width: 100%;
      }
    }

    .user-shortcut-render {
      margin-bottom: 12px;
    }

    &:hover {
      .ai-user-message-tools {
        visibility: visible;
      }
    }
  }

  @keyframes ai-user-message-spin {
    to {
      transform: rotate(360deg);
    }
  }
</style>
