import { z } from 'zod';

const alarmID = z.string().min(1).max(80).describe('实际查询结果中的告警 ID');

/** 浏览器注册组件和 Node 导出 Agent 契约共用这份声明。 */
export const monitorDefinition = {
  id: 'monitor',
  version: '1.0.0',
  components: {
    'monitor.AlarmSummary': {
      description: '显示单条告警的服务、指标实测值和阈值。',
      props: z.strictObject({
        service: z.string().min(1),
        metric: z.string().min(1),
        observed: z.string().min(1),
        threshold: z.string().min(1),
      }),
      example: { service: '支付网关', metric: 'P99 延迟', observed: '870 ms', threshold: '500 ms' },
    },
  },
  actions: {
    'monitor.openAlarm': { description: '在当前页面查看告警详情。', params: z.strictObject({ alarmId: alarmID }) },
    'monitor.analyzeAlarm': { description: '通过宿主继续询问此告警的原因。', params: z.strictObject({ alarmId: alarmID }) },
  },
};
