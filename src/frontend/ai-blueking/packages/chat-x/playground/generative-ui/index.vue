<template>
  <main class="monitor-chat">
    <header>
      <label
        >传输方式
        <select v-model="transport">
          <option value="markdown">Markdown</option>
          <option value="ag-ui">AG-UI Snapshot</option>
        </select>
      </label>
      <button
        type="button"
        @click="restoreHistory"
      >
        回放历史
      </button>
      <label
        ><input
          v-model="share"
          type="checkbox"
        />
        分享预览</label
      >
    </header>
    <section
      v-if="detail"
      aria-label="告警详情"
      class="incident-detail"
    >
      <strong>{{ detail }} · 支付网关</strong>
      <span>负责团队：交易 SRE　最近采样：提交订单接口</span>
      <button
        type="button"
        @click="detail = ''"
      >
        关闭详情
      </button>
    </section>
    <ChatContainer
      v-model="input"
      :aside-collapsed="true"
      :generative-ui="runtime"
      :messages="messages"
      :on-send-message="sendFollowup"
      :render-mode="share ? RenderMode.Share : RenderMode.Chat"
      :support-upload="false"
    />
  </main>
</template>
<script setup lang="ts">
  import { computed, ref, watch } from 'vue';

  import {
    AGUIProtocol,
    EventType,
    MessageRole,
    MessageStatus,
    transferMessage2MessageApi,
    useMediator,
    useMessage,
  } from '@blueking/chat-helper';

  import { type Message, type TagSchema, type UserMessage, ChatContainer, RenderMode } from '../../src';
  import { bkuiCatalog } from '../../src/generative-ui/bkui/catalog';
  import { bkuiRegistry } from '../../src/generative-ui/bkui/vue';
  import { defineUICatalog } from '../../src/generative-ui/catalog';
  import { createGenerativeUI } from '../../src/generative-ui/runtime';
  import card from './alarm-card.json';
  import AlarmSummary from './alarm-summary.vue';
  import { monitorDefinition } from './monitor-definition.mts';

  const transport = ref<'ag-ui' | 'markdown'>('markdown');
  const share = ref(false);
  const input = ref<string | TagSchema>('');
  const detail = ref('');
  const store = useMessage(useMediator());
  const protocol = new AGUIProtocol();
  protocol.injectMessageModule(store);
  // chat-helper 消费事件并拥有可变消息列表，ChatContainer 消费同一份 UI 消息。
  const messages = computed(() => store.list.value as unknown as Message[]);
  const catalog = defineUICatalog({ ...monitorDefinition, extends: [bkuiCatalog] });
  const runtime = createGenerativeUI({
    catalog,
    presets: [bkuiRegistry],
    components: { 'monitor.AlarmSummary': AlarmSummary },
    actions: {
      'monitor.openAlarm': ({ alarmId }) => {
        detail.value = alarmId;
      },
      'monitor.analyzeAlarm': ({ alarmId }) => sendFollowup('分析告警 ' + alarmId + ' 的原因'),
    },
  });

  function addUser(text: string) {
    const messageId = crypto.randomUUID();
    store.plusMessage({
      id: messageId,
      messageId,
      role: MessageRole.User,
      content: text,
      status: MessageStatus.Complete,
    });
  }

  // 本地样例 Agent 将响应交给 chat-helper 的真实事件入口，无需远程服务。
  function assistantText(...chunks: string[]) {
    const messageId = crypto.randomUUID();
    protocol.onMessage({ type: EventType.TextMessageStart, role: 'assistant', messageId });
    for (const delta of chunks) protocol.onMessage({ type: EventType.TextMessageContent, messageId, delta });
    protocol.onMessage({ type: EventType.TextMessageEnd, messageId });
  }

  async function sendFollowup(content: UserMessage['content']) {
    if (share.value || typeof content !== 'string' || !content.trim()) return;
    input.value = '';
    addUser(content);
    assistantText('示例采样显示，提交订单接口在访问支付网关时延迟升高。可以先对照最近一次发布和上游请求耗时。');
  }

  watch(
    transport,
    mode => {
      store.list.value = [];
      detail.value = '';
      input.value = '';
      addUser('查看支付网关的告警');
      const intro = '发现一条超阈值告警。';
      const outro = '可以查看详情或继续分析该告警。';
      if (mode === 'ag-ui') {
        assistantText(intro);
        protocol.onMessage({
          type: EventType.ActivitySnapshot,
          activityType: 'generative_ui',
          messageId: 'alarm-view-1',
          replace: true,
          content: card,
        });
        assistantText(outro);
      } else {
        assistantText(intro + '\n\n```chat-x-ui\n', JSON.stringify(card), '\n```\n\n' + outro);
      }
    },
    { immediate: true },
  );

  function restoreHistory() {
    const records = store.list.value.map(transferMessage2MessageApi);
    detail.value = '';
    protocol.onMessage({ type: EventType.MessagesSnapshot, messages: JSON.parse(JSON.stringify(records)) });
  }
</script>
<style scoped>
  .monitor-chat {
    display: flex;
    flex-direction: column;
    gap: 12px;
    width: min(960px, 100%);
    height: calc(100dvh - 56px);
    padding: 0 16px;
    margin-top: 38px;
  }

  .monitor-chat > header,
  .incident-detail {
    display: flex;
    flex-wrap: wrap;
    gap: 14px;
    align-items: center;
  }

  .monitor-chat > .ai-chat-container {
    flex: 1;
    min-height: 0;
  }

  .monitor-chat select,
  .monitor-chat header button,
  .incident-detail button {
    padding: 3px 8px;
  }

  .incident-detail {
    padding: 12px;
    background: #f1f6ff;
  }
</style>
