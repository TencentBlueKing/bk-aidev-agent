import { describe, expect, it } from 'vitest';

import { RunInitializationOperation, RunInitializationStatus } from '../../event/type';
import { ActivityType, MessageRole, MessageStatus, MessageType } from '../../message/type';
import { transferMessage2MessageApi, transferMessageApi2Message } from './message';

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

describe('引用文档消息转换', () => {
  const source = 'https://docs.example.com/guide?next=/agent-develop/knowledgebase#api';
  const preview = '/app/agent-develop/knowledgebase?id=42';
  const activity: IActivityMessageApi = {
    role: MessageRole.Activity,
    activity_type: ActivityType.ReferenceDocument,
    status: MessageStatus.Complete,
    content: [],
  };

  it.each([
    { url: preview, origin_file_url: source },
    { url: preview, originFileUrl: source },
    { url: preview, originFile: source },
    { url: preview, originFileUrl: 'https://', originFile: source },
    { url: source, origin_file: preview },
    { url: preview, origin_file: source },
    { url: source, origin_file: preview, origin_file_url: '' },
  ])('快照与不同版本的历史能还原相同的原文和预览 %o', fields => {
    const item = { name: '文档', ...fields };
    const local = transferMessageApi2Message({ ...activity, content: [item] });
    expect(local.content).toMatchObject([{ name: '文档', url: preview, originFileUrl: source }]);
    expect(transferMessage2MessageApi(local).content).toEqual([
      { name: '文档', url: preview, origin_file_url: source },
    ]);
  });

  it('兼容 AG-UI 快照中已转为驼峰的知识检索引用', () => {
    const content = { content: '摘要', referenceDocument: [{ name: '文档', url: preview, originFileUrl: source }] };
    const local = transferMessageApi2Message({ ...activity, activity_type: ActivityType.KnowledgeRag, content });
    expect(local.content).toEqual(content);
  });

  it('旧历史只有预览地址时保留有效链接', () => {
    const local = transferMessageApi2Message({
      ...activity,
      content: [{ name: '上传文档', url: '', origin_file: preview }],
    });
    expect(local.content).toMatchObject([{ url: preview }]);
  });

  it('忽略夹在引用列表里的空值，保留可用文档', () => {
    const local = transferMessageApi2Message({
      ...activity,
      content: [null, { name: '文档', url: preview, origin_file_url: source }],
    });
    expect(local.content).toMatchObject([{ name: '文档', url: preview, originFileUrl: source }]);
  });

  it('历史里的两个预览地址不能被当作原文和预览', () => {
    const local = transferMessageApi2Message({
      ...activity,
      content: [{ name: '上传文档', url: '/app//agent-develop/knowledgebase?id=42', origin_file: preview }],
    });
    expect(local.content).toEqual([{ name: '上传文档', url: preview }]);
  });

  it('历史里的文件名不能覆盖原有的文档地址', () => {
    const local = transferMessageApi2Message({
      ...activity,
      content: [{ name: '文档', url: source, origin_file: 'guide.md' }],
    });
    expect(local.content).toMatchObject([{ url: source }]);
  });

  it('知识检索的嵌套引用在读写时也区分原文和预览', () => {
    const local = transferMessageApi2Message({
      ...activity,
      activity_type: ActivityType.KnowledgeRag,
      content: { content: '摘要', reference_document: [{ name: '指南', url: source, origin_file: preview }] },
    });
    expect(local.content).toMatchObject({
      content: '摘要',
      referenceDocument: [{ name: '指南', url: preview, originFileUrl: source }],
    });
    expect(transferMessage2MessageApi(local).content).toEqual({
      content: '摘要',
      reference_document: [{ name: '指南', url: preview, origin_file_url: source }],
    });
  });

  it('保存旧版实时消息时保留 originFile 中的原文', () => {
    const api = transferMessage2MessageApi({
      role: MessageRole.Activity,
      activityType: ActivityType.ReferenceDocument,
      status: MessageStatus.Complete,
      content: [{ name: '指南', url: preview, originFile: source }],
    });
    expect(api.content).toEqual([{ name: '指南', url: preview, origin_file_url: source }]);
  });
});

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
