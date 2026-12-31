<template>
  <main class="reference-demo" data-ai-size="normal">
    <article v-if="document">
      <p class="location">{{ isPreview ? '知识库预览' : '原文' }} · {{ document.site }}</p>
      <h1>{{ document.title }}</h1>
      <p>{{ document.excerpt }}</p>
      <p v-if="!isPreview">{{ document.detail }}</p>
      <a v-else-if="document.detail" :href="document.source" target="_blank" rel="noopener noreferrer">查看原文</a>
      <footer>这是 Playground 的本地示例文档。</footer>
    </article>

    <template v-else>
      <header>
        <h1>引用文档跳转</h1>
        <div role="group" aria-label="消息阶段">
          <button
            v-for="(label, key) in stages"
            :key="key"
            type="button"
            :aria-pressed="stage === key"
            @click="stage = key"
          >
            {{ label }}
          </button>
        </div>
      </header>
      <section aria-label="对话示例">
        <MessageRender
          :message="{ role: MessageRole.User, content: '部署时提示找不到启动命令，应该先检查什么？' }"
          :message-tools-status="MessageToolsStatus.Hidden"
        />
        <MessageRender
          :message="{
            role: MessageRole.Assistant,
            content: '先确认镜像里有这条命令 [1]，再检查发布钩子的工作目录 [2]。重新部署前核对清单 [3]。',
          }"
        />
        <MessageRender v-if="activity" :key="stage" :message="activity" />
      </section>
      <p class="hint">点击前两篇标题打开原文，悬停后可单独预览。第三篇只有知识库预览。所有链接均在本地打开。</p>
      <details>
        <summary>查看消息数据</summary>
        <div class="payloads">
          <div>
            <h2>{{ stages[stage] }} · 模拟输入</h2>
            <pre>{{ JSON.stringify(inputs[stage], null, 2) }}</pre>
          </div>
          <div>
            <h2>传给 MessageRender 的消息</h2>
            <pre>{{ JSON.stringify(activity, null, 2) }}</pre>
          </div>
        </div>
      </details>
    </template>
  </main>
</template>

<script setup lang="ts">
  import { computed, ref, watch } from 'vue';

  import {
    ActivityType,
    AGUIProtocol,
    type IActivityMessageApi,
    MessageRole as HelperRole,
    MessageStatus as HelperStatus,
    transferMessageApi2Message,
    useMediator,
    useMessage,
  } from '@blueking/chat-helper';

  import { type Message, MessageRender, MessageRole, MessageToolsStatus } from '../src';

  // 用可直接打开的本地页面区分原文和预览，不依赖知识库账号或外部站点。
  const base = '/?demo=reference-document#reference/';
  const documents = [
    {
      id: 'startup',
      title: '排查容器启动命令',
      site: 'iWiki',
      excerpt: '在部署使用的同一镜像中运行启动命令，确认可执行文件确实存在。',
      detail: '若绝对路径可以启动，请检查进程的 PATH 是否包含该文件所在目录。',
    },
    {
      id: 'hooks',
      title: '配置发布钩子',
      site: '文档站',
      excerpt: '发布钩子使用相对路径时，脚本位置取决于启动时的工作目录。',
      detail: '可在钩子中输出当前目录，并对照构建产物检查脚本路径和执行权限。',
    },
    {
      id: 'checklist',
      title: '部署自查清单.pdf',
      site: '上传文件',
      excerpt: '核对镜像版本、启动命令、工作目录和执行权限，再重新部署。',
      detail: '',
    },
  ].map((item, index) => ({
    ...item,
    name: `[${index + 1}] ${item.title} · ${item.site}`,
    source: item.detail ? `${base}source/${item.id}` : '',
    preview: `${base}preview/${item.id}`,
  }));
  const currentPath = location.pathname + location.search + location.hash;
  const document = documents.find(item => item.preview === currentPath || item.source === currentPath);
  const isPreview = document?.preview === currentPath;

  const stages = { live: '实时消息', snapshot: '回答结束', history: '刷新历史' };
  const stage = ref<keyof typeof stages>('snapshot');
  const display = documents.map(({ name, preview, source }) => ({ name, url: preview, originFile: source }));
  const row: IActivityMessageApi = {
    role: HelperRole.Activity,
    activity_type: ActivityType.ReferenceDocument,
    status: HelperStatus.Complete,
    content: display.map(item => ({ ...item, origin_file_url: item.originFile })),
  };
  const inputs = {
    live: [
      { type: 'CUSTOM', name: 'knowledge_rag_start', value: {} },
      { type: 'CUSTOM', name: 'knowledge_rag_result', value: display },
      { type: 'CUSTOM', name: 'knowledge_rag_end', value: {} },
    ],
    snapshot: [{ type: 'MESSAGES_SNAPSHOT', messages: [row] }],
    history: {
      ...row,
      // 原始历史的 url 是原文，origin_file 是预览，方向与展示快照相反。
      content: documents.map(({ name, source, preview }) => ({ name, url: source || preview, origin_file: preview })),
    },
  };

  const messages = useMessage(useMediator());
  const protocol = new AGUIProtocol();
  protocol.injectMessageModule(messages);
  const activity = computed(() => messages.list.value[0] as Message | undefined);
  watch(stage, value => {
    messages.reset();
    if (value === 'history') {
      messages.plusMessage(transferMessageApi2Message(inputs.history));
    } else {
      inputs[value].forEach(event => protocol.onMessage(event));
    }
  }, { immediate: true });
</script>

<style scoped>
  .reference-demo {
    box-sizing: border-box;
    width: min(800px, 100%);
    max-height: 100%;
    padding: 64px 24px 36px;
    overflow: auto;
    font: 14px/1.7 system-ui, 'PingFang SC', sans-serif;
    color: #313b51;
  }

  header {
    display: flex;
    flex-wrap: wrap;
    gap: 12px;
    align-items: center;
    justify-content: space-between;
    margin-bottom: 20px;
  }

  h1 { margin: 0; font-size: 23px; }
  h2 { margin: 16px 0 6px; font-size: 13px; }

  [role='group'] {
    display: flex;
    padding: 3px;
    background: #f0f3f8;
    border-radius: 6px;
  }

  button {
    padding: 5px 14px;
    font: inherit;
    color: #4d4f56;
    cursor: pointer;
    background: transparent;
    border: 0;
    border-radius: 4px;
  }

  button[aria-pressed='true'] {
    color: #155bc4;
    background: white;
    box-shadow: 0 1px 4px #273e6026;
  }

  section {
    display: grid;
    grid-template-columns: minmax(0, 1fr);
    gap: 20px;
    padding: 24px;
    border: 1px solid #dce3ee;
    border-radius: 8px;
  }

  .hint, footer { color: #63656e; font-size: 13px; }
  summary, .location, a, button:hover { color: #155bc4; }
  summary { cursor: pointer; width: fit-content; }
  .payloads { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 16px; }
  pre {
    max-height: 320px;
    padding: 14px;
    margin: 0;
    overflow: auto;
    font: 12px/1.6 ui-monospace, monospace;
    overflow-wrap: anywhere;
    white-space: pre-wrap;
    background: #f5f7fa;
  }
  footer { margin-top: 28px; padding-top: 12px; border-top: 1px solid #dce3ee; }

  @media (width <= 620px) {
    .reference-demo { padding: 86px 14px 24px; }
    section { padding: 16px; }
    button { padding-inline: 10px; }
    .payloads { grid-template-columns: minmax(0, 1fr); }
  }
</style>
