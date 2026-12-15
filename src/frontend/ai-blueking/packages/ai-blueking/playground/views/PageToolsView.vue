<template>
  <div class="example-view">
    <div class="view-header">
      <h2>页面工具 Page Tools</h2>
      <p class="view-desc">
        对小鲸说：打开高级设置，把助手改名为「值班助手」，欢迎语设为「今天需要什么帮助？」，然后核对。小鲸会打开真实菜单、展示 diff，确认后才写入，再读回并总结。未传 pageTools 时请求体与今天一致。
      </p>
      <p class="view-gap">
        联调需要支持原生 tool calling 的模型 + AG-UI V2 SSE。若当前环境没有 tool-capable 模型，请用左侧表单手动操作，并用单元测试覆盖协议路径。
      </p>
    </div>

    <DemoRequestOptionsBar
      :token="token"
      :app-id="appId"
      :tenant-id="tenantId"
      :preview-json="previewJson"
      @rotate-token="rotateToken"
      @rotate-app-id="rotateAppId"
      @rotate-tenant-id="rotateTenantId"
    />

    <div class="page-split">
      <section class="page-panel">
        <nav class="menu-tabs">
          <button
            type="button"
            :class="{ active: form.menu === 'basic' }"
            @click="openMenu('basic', 'human')"
          >
            基础设置
          </button>
          <button
            type="button"
            :class="{ active: form.menu === 'advanced' }"
            @click="openMenu('advanced', 'human')"
          >
            高级设置
          </button>
        </nav>

        <div
          v-if="form.menu === 'basic'"
          class="menu-body"
        >
          <p>基础设置无可写字段。切换到高级设置以修改助手名称和欢迎语。</p>
        </div>

        <form
          v-else
          class="menu-body"
          @submit.prevent="submitForm"
        >
          <label>
            助手名称
            <input
              v-model="draft.name"
              maxlength="32"
              @blur="applyHumanPatch"
            />
          </label>
          <p
            v-if="errors.name"
            class="field-error"
          >
            {{ errors.name }}
          </p>
          <label>
            欢迎语
            <textarea
              v-model="draft.welcome"
              maxlength="200"
              rows="3"
              @blur="applyHumanPatch"
            />
          </label>
          <p
            v-if="errors.welcome"
            class="field-error"
          >
            {{ errors.welcome }}
          </p>
          <div class="form-actions">
            <button
              type="button"
              @click="applyHumanPatch"
            >
              保存到表单
            </button>
            <button type="submit">
              提交（仅人工，Agent 无此工具）
            </button>
          </div>
          <p class="form-status">
            已填名称：{{ form.name || '（空）' }}；欢迎语：{{ form.welcome || '（空）' }}；提交状态：{{
              form.submitted ? '已提交' : '未提交'
            }}
          </p>
        </form>

        <div class="action-log">
          <h3>操作日志</h3>
          <ul>
            <li
              v-for="(item, index) in logs"
              :key="index"
            >
              <span class="log-source">{{ item.source }}</span>
              {{ item.text }}
            </li>
          </ul>
        </div>
      </section>

      <section class="chat-panel">
        <ChatBot
          height="640px"
          :page-tools="pageTools"
          :request-options="requestOptions"
          :url="apiUrl"
        />
      </section>
    </div>
  </div>
</template>

<script setup lang="ts">
  import { reactive, ref, watch } from 'vue';

  import { ChatBot } from '@blueking/ai-blueking';

  import DemoRequestOptionsBar from '../components/DemoRequestOptionsBar.vue';
  import { useDemoRequestOptions } from '../composables/use-demo-request-options';
  import {
    applyPatch,
    createDemoPageTools,
    createEmptyDemoForm,
    type DemoActionLog,
    type DemoFormState,
    type DemoMenu,
    validateName,
    validateWelcome,
  } from '../page-tools/create-demo-page-tools';

  const apiUrl = import.meta.env.VITE_API_URL || '/dev-api/';
  const { token, appId, tenantId, requestOptions, previewJson, rotateToken, rotateAppId, rotateTenantId } =
    useDemoRequestOptions();

  const form = reactive<DemoFormState>(createEmptyDemoForm());
  const draft = reactive({ name: '', welcome: '' });
  const logs = ref<DemoActionLog[]>([]);
  const errors = reactive({ name: undefined as string | undefined, welcome: undefined as string | undefined });

  const pushLog = (entry: Omit<DemoActionLog, 'at'>) => {
    logs.value = [{ at: new Date().toISOString(), ...entry }, ...logs.value].slice(0, 20);
  };

  const setForm = (next: DemoFormState) => {
    form.menu = next.menu;
    form.name = next.name;
    form.welcome = next.welcome;
    form.submitted = next.submitted;
    draft.name = next.name;
    draft.welcome = next.welcome;
  };

  const pageTools = createDemoPageTools(
    () => ({ ...form }),
    next => setForm(next),
    pushLog,
  );

  const openMenu = (menu: DemoMenu, source: 'agent' | 'human') => {
    form.menu = menu;
    if (source === 'human') {
      pushLog({ source, text: `打开菜单 ${menu}` });
    }
  };

  const applyHumanPatch = () => {
    errors.name = validateName(draft.name);
    errors.welcome = validateWelcome(draft.welcome);
    if (errors.name || errors.welcome) {
      return;
    }
    const result = applyPatch({ ...form }, { name: draft.name, welcome: draft.welcome });
    if (result.error || !result.next) {
      return;
    }
    setForm({ ...result.next, menu: 'advanced' });
    pushLog({ source: 'human', text: '已写入表单（未提交）' });
  };

  const submitForm = () => {
    applyHumanPatch();
    if (errors.name || errors.welcome) {
      return;
    }
    form.submitted = true;
    pushLog({ source: 'human', text: '已提交表单' });
  };

  watch(
    () => [form.name, form.welcome],
    () => {
      draft.name = form.name;
      draft.welcome = form.welcome;
    },
  );
</script>

<style scoped>
  .view-header {
    margin-bottom: 24px;
  }

  .view-header h2 {
    margin: 0 0 8px;
    font-size: 20px;
    font-weight: 600;
    color: #313238;
  }

  .view-desc,
  .view-gap {
    margin: 0 0 12px;
    font-size: 13px;
    color: #979ba5;
  }

  .page-split {
    display: grid;
    grid-template-columns: minmax(280px, 1fr) minmax(360px, 1.2fr);
    gap: 16px;
    min-height: 640px;
  }

  .page-panel,
  .chat-panel {
    min-width: 0;
    padding: 16px;
    background: #fff;
    border: 1px solid #dcdee5;
    border-radius: 4px;
  }

  .menu-tabs {
    display: flex;
    gap: 8px;
    margin-bottom: 16px;
  }

  .menu-tabs button {
    padding: 6px 12px;
    cursor: pointer;
    background: #f5f7fa;
    border: 1px solid #dcdee5;
    border-radius: 2px;
  }

  .menu-tabs button.active {
    color: #fff;
    background: #3a84ff;
    border-color: #3a84ff;
  }

  .menu-body {
    display: flex;
    flex-direction: column;
    gap: 12px;
  }

  .menu-body label {
    display: flex;
    flex-direction: column;
    gap: 4px;
    font-size: 13px;
  }

  .menu-body input,
  .menu-body textarea {
    padding: 6px 8px;
    border: 1px solid #c4c6cc;
    border-radius: 2px;
  }

  .field-error {
    margin: 0;
    font-size: 12px;
    color: #ea3636;
  }

  .form-actions {
    display: flex;
    gap: 8px;
  }

  .form-status,
  .action-log {
    font-size: 12px;
    color: #63656e;
  }

  .action-log ul {
    padding-left: 16px;
  }

  .log-source {
    margin-right: 6px;
    color: #3a84ff;
  }
</style>
