import { describe, expect, it } from 'vitest';

import { GoalReason, GoalStatus, GoalStepStatus, RunInitializationOperation, RunInitializationStatus } from '../../event/type';
import { ActivityType, MessageRole, MessageStatus, MessageType } from '../../message/type';
import { transferMessage2MessageApi, transferMessageApi2Message } from './message';

import type { IGoalContent } from '../../event/type';
import type {
  IActivityMessage,
  IActivityMessageApi,
  IBinaryInputContent,
  IBinaryInputContentApi,
  IInfoMessage,
  IInfoMessageApi,
  IMessage,
  IMessageApi,
} from '../../message/type';

const binaryApi: IBinaryInputContentApi = {
  type: MessageType.Binary,
  id: 'files/report.pdf',
  output_id: 'files/report.pdf',
  filename: 'report.pdf',
  mime_type: 'application/pdf',
  size: 1909,
};

const binaryLocal: IBinaryInputContent = {
  type: MessageType.Binary,
  id: 'files/report.pdf',
  outputId: 'files/report.pdf',
  filename: 'report.pdf',
  mimeType: 'application/pdf',
  size: 1909,
};

const baseApi = {
  id: 1,
  message_id: 'msg-1',
  role: MessageRole.User,
  status: 'complete',
} as unknown as IMessageApi;

describe('user message binary content transform', () => {
  it('keeps output_id when converting from API', () => {
    const result = transferMessageApi2Message({ ...baseApi, content: [binaryApi] } as IMessageApi);

    expect((result.content as IBinaryInputContent[])[0]).toMatchObject({
      outputId: 'files/report.pdf',
      filename: 'report.pdf',
      mimeType: 'application/pdf',
    });
  });

  it('keeps outputId when converting to API', () => {
    const result = transferMessage2MessageApi({
      ...baseApi,
      messageId: 'msg-1',
      content: [binaryLocal],
    } as unknown as IMessage);

    expect((result.content as IBinaryInputContentApi[])[0]).toMatchObject({
      output_id: 'files/report.pdf',
      filename: 'report.pdf',
      mime_type: 'application/pdf',
    });
  });

  it('survives an API → local → API round trip', () => {
    const local = transferMessageApi2Message({ ...baseApi, content: [binaryApi] } as IMessageApi);
    const backToApi = transferMessage2MessageApi(local);

    expect((backToApi.content as IBinaryInputContentApi[])[0].output_id).toBe('files/report.pdf');
  });

  it('leaves output_id undefined for legacy attachments without it', () => {
    const { output_id: _omitted, ...legacy } = binaryApi;
    const result = transferMessageApi2Message({ ...baseApi, content: [legacy] } as IMessageApi);

    expect((result.content as IBinaryInputContent[])[0].outputId).toBeUndefined();
  });
});

describe('info message fork_info transform', () => {
  const forkInfo = {
    source_session_code: 'a1b2c3d4',
    source_content_id: 1052,
    last_copied_content_id: 1053,
  };

  const infoApi = {
    id: 2001,
    message_id: 'fork-1',
    role: MessageRole.Info,
    status: MessageStatus.Complete,
    content: '其他会话中继续',
    property: { fork_info: forkInfo },
  } as IInfoMessageApi;

  it('keeps property.fork_info when converting from API', () => {
    const result = transferMessageApi2Message(infoApi) as IInfoMessage;

    expect(result.property?.fork_info).toEqual(forkInfo);
    expect(result.content).toBe('其他会话中继续');
  });

  it('keeps property.fork_info when converting to API', () => {
    const result = transferMessage2MessageApi({
      id: 2001,
      messageId: 'fork-1',
      role: MessageRole.Info,
      status: MessageStatus.Complete,
      content: '其他会话中继续',
      property: { fork_info: forkInfo },
    } as IInfoMessage) as IInfoMessageApi;

    expect(result.property?.fork_info).toEqual(forkInfo);
  });

  it('survives an API → local → API round trip', () => {
    const local = transferMessageApi2Message(infoApi);
    const backToApi = transferMessage2MessageApi(local) as IInfoMessageApi;

    expect(backToApi.property?.fork_info).toEqual(forkInfo);
  });
});

describe('run.initialization activity message transform', () => {
  const initContent = {
    threadId: 's1',
    runId: 'r1',
    operation: RunInitializationOperation.ColdStart,
    status: RunInitializationStatus.Started,
    message: '正在启动沙箱…',
  };

  const initApi: IActivityMessageApi = {
    role: MessageRole.Activity,
    activity_type: ActivityType.RunInitialization,
    content: initContent,
    status: MessageStatus.Streaming,
  };

  it('survives an API → local → API round trip', () => {
    const local = transferMessageApi2Message(initApi) as IActivityMessage;
    expect(local.activityType).toBe(ActivityType.RunInitialization);
    expect(local.content).toEqual(initContent);

    const backToApi = transferMessage2MessageApi(local) as IActivityMessageApi;
    expect(backToApi.activity_type).toBe(ActivityType.RunInitialization);
    expect(backToApi.content).toEqual(initContent);
  });
});

describe('goal activity message transform', () => {
  const goalContent: IGoalContent = {
    goal_content: '排查线上 502 并完成修复验证',
    goal_id: 'goal-1',
    goal_status: GoalStatus.Running,
    goal_version: 2,
    reason: GoalReason.Revised,
    revision: 3,
    source_message_id: 'user-msg-1',
    tasks: [
      {
        task_id: 't1',
        subject: '拉取最近错误日志',
        description: '检索网关与上游错误栈',
        status: GoalStepStatus.Completed,
        owner: 'ops-agent',
      },
      {
        task_id: 't2',
        subject: '修复并回归测试',
        description: '提交修复补丁并跑通单测',
        status: GoalStepStatus.Running,
        active_form: '正在执行回归测试',
        blocked_by: ['t1'],
      },
    ],
  };

  const goalApi: IActivityMessageApi = {
    id: 'goal-row-1',
    message_id: 'goal-msg-1',
    role: MessageRole.Activity,
    activity_type: ActivityType.Goal,
    content: goalContent,
    status: MessageStatus.Complete,
  };

  it('survives an API → local → API round trip with full goal fields', () => {
    const local = transferMessageApi2Message(goalApi) as IActivityMessage;
    expect(local.activityType).toBe(ActivityType.Goal);
    expect(local.messageId).toBe('goal-msg-1');
    expect(local.content).toEqual(goalContent);

    const backToApi = transferMessage2MessageApi(local) as IActivityMessageApi;
    expect(backToApi.activity_type).toBe(ActivityType.Goal);
    expect(backToApi.message_id).toBe('goal-msg-1');
    expect(backToApi.content).toEqual(goalContent);
  });

  it('keeps empty goal_content for plain task groups', () => {
    const taskGroupContent: IGoalContent = {
      goal_content: '',
      goal_id: 'goal-plain-1',
      goal_status: GoalStatus.Running,
      goal_version: 1,
      revision: 1,
      source_message_id: 'user-msg-2',
      tasks: [
        {
          task_id: 't1',
          subject: '整理步骤',
          description: '拆分普通任务清单',
          status: GoalStepStatus.Pending,
        },
      ],
    };

    const local = transferMessageApi2Message({
      ...goalApi,
      message_id: 'goal-plain-msg-1',
      content: taskGroupContent,
    }) as IActivityMessage;
    expect((local.content as IGoalContent).goal_content).toBe('');
    expect(local.content).toEqual(taskGroupContent);
  });
});
