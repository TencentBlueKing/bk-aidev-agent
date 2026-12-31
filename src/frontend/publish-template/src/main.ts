import {
  createApp,
} from 'vue'
import BkUserDisplayName from '@blueking/bk-user-display-name';

import { buildUserDisplayApiBaseUrl } from './utils/user-display-name';

import './css/index.css';

import bkui from 'bkui-vue';
// 全量引入 bkui-vue 样式
import 'bkui-vue/dist/style.css';

import router from './router';

import App from './app.vue';

BkUserDisplayName.configure({
  tenantId: window.BK_TENANT_ID || '',
  apiBaseUrl: buildUserDisplayApiBaseUrl(window.BK_API_URL_TMPL || ''),
});

createApp(App)
  .use(bkui)
  .use(router)
  .mount('.app');
