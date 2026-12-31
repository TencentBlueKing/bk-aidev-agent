<template>
  <main class="monitor-chat">
    <header>
      <button
        :disabled="streaming || share"
        type="button"
        @click="streamExample"
      >
        重播文本流
      </button>
      <button
        :disabled="streaming"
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
      :key="playback"
      v-model="input"
      :aside-collapsed="true"
      :message-status="messageStatus"
      :messages="messages"
      :on-send-message="sendFollowup"
      :on-stop-sending="stopStream"
      :render-mode="share ? RenderMode.Share : RenderMode.Chat"
      :support-upload="false"
    />
  </main>
</template>
<script setup lang="ts">
  import { computed, onMounted, onScopeDispose, reactive, ref } from 'vue';

  import {
    type AssistantMessage,
    type Message,
    type TagSchema,
    type UserMessage,
    ChatContainer,
    MessageRole,
    MessageStatus,
    RenderMode,
  } from '../../src';
  import { baseCatalog, defineUICatalog } from '../../src/generative-ui/agent';
  import { GENERATIVE_UI_FENCE } from '../../src/generative-ui/protocol';
  import { createGenerativeUI, provideGenerativeUI } from '../../src/generative-ui/runtime';
  import spec from './alarm-spec.json';
  import { monitorDefinition } from './monitor-definition.mts';

  const share = ref(false);
  const input = ref<string | TagSchema>('');
  const detail = ref('');
  const messages = ref<Message[]>([]);
  const playback = ref(0);
  const messageStatus = computed(() => messages.value.at(-1)?.status ?? MessageStatus.Complete);
  const streaming = computed(() => messageStatus.value === MessageStatus.Streaming);
  let timer: number | undefined;
  const catalog = defineUICatalog({ ...monitorDefinition, extends: [baseCatalog] });
  const runtime = createGenerativeUI({
    catalog,
    actions: {
      'monitor.openAlarm': ({ alarmId }) => {
        detail.value = alarmId;
      },
      'monitor.analyzeAlarm': ({ alarmId }) => sendFollowup('分析告警 ' + alarmId + ' 的原因'),
    },
  });

  provideGenerativeUI(() => runtime);

  function addAssistant(content: string, status = MessageStatus.Complete) {
    const id = crypto.randomUUID();
    const message = reactive<AssistantMessage>({ id, messageId: id, role: MessageRole.Assistant, content, status });
    messages.value.push(message);
    return message;
  }

  function addUser(text: string) {
    const messageId = crypto.randomUUID();
    messages.value.push({
      id: messageId,
      messageId,
      role: MessageRole.User,
      content: text,
      status: MessageStatus.Complete,
    });
  }

  function restoreHistory() {
    detail.value = '';
    // 历史记录仅需保存消息原文。经过序列化回放后，围栏仍由 chat-x 解析。
    messages.value = JSON.parse(JSON.stringify(messages.value));
    playback.value++;
  }

  async function sendFollowup(content: UserMessage['content']) {
    if (share.value || streaming.value || typeof content !== 'string' || !content.trim()) return;
    input.value = '';
    addUser(content);
    addAssistant('示例采样显示，提交订单接口在访问支付网关时延迟升高。可以先对照最近一次发布和上游请求耗时。');
  }

  async function stopStream() {
    window.clearInterval(timer);
    const message = messages.value.at(-1);
    if (message?.status === MessageStatus.Streaming) message.status = MessageStatus.Stop;
  }

  function streamExample() {
    detail.value = '';
    messages.value = [];
    input.value = '';
    addUser('查看支付网关的告警');
    const message = addAssistant(
      '支付网关 P99 延迟为 870 ms，已超过 500 ms 阈值。告警 ALM-2048。\n\n',
      MessageStatus.Streaming,
    );
    // 模拟后台分段追加同一条 Assistant 文本，包括 JSON 到齐但结束围栏尚未到达的时刻。
    const chunks = [
      '```' + GENERATIVE_UI_FENCE + '\n',
      JSON.stringify(spec),
      '\n```\n',
      '\n可以查看详情或继续分析该告警。',
    ];
    timer = window.setInterval(() => {
      message.content += chunks.shift();
      if (!chunks.length) {
        window.clearInterval(timer);
        message.status = MessageStatus.Complete;
      }
    }, 400);
  }

  onMounted(streamExample);
  onScopeDispose(() => window.clearInterval(timer));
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

  .monitor-chat header button,
  .incident-detail button {
    padding: 3px 8px;
  }

  .incident-detail {
    padding: 12px;
    background: #f1f6ff;
  }
</style>
