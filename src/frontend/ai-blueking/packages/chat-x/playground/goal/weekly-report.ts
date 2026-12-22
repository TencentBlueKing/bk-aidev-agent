/*
 * Tencent is pleased to support the open source community by making
 * 蓝鲸智云PaaS平台 (BlueKing PaaS) available.
 *
 * Copyright (C) 2021 THL A29 Limited, a Tencent company.  All rights reserved.
 *
 * 蓝鲸智云PaaS平台 (BlueKing PaaS) is licensed under the MIT License.
 *
 * License for 蓝鲸智云PaaS平台 (BlueKing PaaS):
 *
 * ---------------------------------------------------
 * Permission is hereby granted, free of charge, to any person obtaining a copy of this software and associated
 * documentation files (the "Software"), to deal in the Software without restriction, including without limitation
 * the rights to use, copy, modify, merge, publish, distribute, sublicense, and/or sell copies of the Software, and
 * to permit persons to whom the Software is furnished to do so, subject to the following conditions:
 *
 * The above copyright notice and this permission notice shall be included in all copies or substantial portions of
 * the Software.
 *
 * THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR IMPLIED, INCLUDING BUT NOT LIMITED TO
 * THE WARRANTIES OF MERCHANTABILITY, FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
 * AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER LIABILITY, WHETHER IN AN ACTION OF
 * CONTRACT, TORT OR OTHERWISE, ARISING FROM, OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS
 * IN THE SOFTWARE.
 */
/** 演示用的两份原始记录。工具结果、对话摘要和最终交付共用这批数据。 */
const releases = [
  { date: '12/14', version: '3.8.1', change: '告警列表支持按服务筛选', rollout: 100 },
  { date: '12/16', version: '3.8.2', change: '修复跨天查询漏掉首个数据点的问题', rollout: 100 },
  { date: '12/18', version: '3.9.0', change: '大报表改为异步导出', rollout: 20 },
];
const gray = releases[2];
const metrics = {
  version: gray.version,
  window: '12/18 14:00–16:00',
  requests: 5000,
  failures: 16,
  timeouts: 14,
  p95Before: 41,
  p95After: 28,
  errorLimit: 0.2,
};
const rate = ((metrics.failures / metrics.requests) * 100).toFixed(2);
const limit = metrics.errorLimit.toFixed(2);
const summary = `本周发布 ${releases.length} 个版本，${releases.filter(r => r.rollout === 100).length} 个已全量。${gray.version} 的异步导出仍在 ${gray.rollout}% 灰度。`;
const risk = `导出失败率为 ${rate}%，超过 ${limit}% 的放量门槛。${metrics.failures} 次失败中有 ${metrics.timeouts} 次超时。`;

export const weekly = {
  goal: '整理 12 月 14 日至 18 日的发布周报，对照灰度监控标出风险，并列出下周要跟进的事。',
  steps: [
    ['汇总本周发布记录', '按版本核对发布单、变更内容和发布范围'],
    ['核对灰度数据', '对比导出耗时、失败率和放量门槛'],
    ['确认周报的阅读对象', '根据阅读对象决定需要保留的技术细节'],
    ['整理周报和下周安排', '复核数字，生成可下载的 Markdown 周报'],
  ],
  releases: {
    name: 'list_releases',
    description: '查询发布记录',
    args: { from: '2026-12-14', to: '2026-12-18' },
    result: releases,
  },
  metrics: {
    name: 'get_export_metrics',
    description: '核对异步导出灰度监控',
    args: { version: gray.version, window: metrics.window },
    result: metrics,
  },
  summary,
  risk,
  question: {
    header: '确认阅读对象',
    question: '周报主要给谁看？',
    multiSelect: false,
    options: [
      { label: '研发团队', description: '给研发团队，逐版列出变更、监控数据和排查项' },
      { label: '项目负责人', description: '给项目负责人，只保留交付结论、风险和下周安排' },
    ],
  },
};

export function weeklyReport(detailed: boolean) {
  const details = detailed
    ? [
        '| 版本 | 主要变更 | 发布范围 |',
        '| --- | --- | --- |',
        ...releases.map(r => `| ${r.version} | ${r.change} | ${r.rollout}% |`),
        '',
        `**灰度验证**　${metrics.window} 共记录 ${metrics.requests} 次导出，P95 耗时从 ${metrics.p95Before} 秒降至 ${metrics.p95After} 秒。`,
        '',
      ]
    : [];
  return [
    '## 发布周报 · 12 月 14 日至 18 日',
    '',
    summary,
    '',
    ...details,
    `**风险**　${risk}建议维持当前灰度比例，暂缓全量。`,
    '',
    '**下周安排**',
    '',
    `1. 周一由后端同学排查 ${metrics.timeouts} 条超时记录，核对任务排队时长。`,
    `2. 周二由测试同学复测大报表导出。失败率降到 ${limit}% 以下后，再评估扩大灰度范围。`,
  ].join('\n');
}
