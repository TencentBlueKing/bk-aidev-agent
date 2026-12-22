import { MessageRole, MessageStatus, useMessage } from '@blueking/chat-helper';
import { MessageContentType, type UserMessage } from '@blueking/chat-x';
import { describe, it, expect, vi } from 'vitest';
import { nextTick, ref, shallowRef, computed } from 'vue';

import {
  createErrorReporterParams,
  createMockChatBusinessManager,
  createMockChatHelper,
  createMockEmit,
} from '../../../__tests__/helpers';

import { useMessageSender } from '../use-message-sender';
import type { UseMessageSenderParams } from '../use-message-sender';
import type { IRequestOptions } from '../../../types';

function createParams(overrides: Partial<UseMessageSenderParams> = {}): UseMessageSenderParams {
  const emit = overrides.emit ?? createMockEmit();
  return {
    emit,
    reportError: createErrorReporterParams(emit).reportError,
    chatHelper: shallowRef(createMockChatHelper()),
    chatBusinessManager: shallowRef(createMockChatBusinessManager()),
    selectedShortcut: ref(null),
    ...overrides,
  };
}

describe('useMessageSender', () => {
  describe('doSendMessage', () => {
    it('should clear input and cite after sending', async () => {
      const params = createParams();
      (params.chatHelper.value!.session.current as any).value = { sessionCode: 'session-1' };
      const { doSendMessage, userInput, cite } = useMessageSender(params);

      userInput.value = 'hello';
      cite.value = 'some cite';

      await doSendMessage('hello');

      expect(userInput.value).toEqual([[]]);
      expect(cite.value).toBe('');
    });

    it('should emit send-message event', async () => {
      const params = createParams();
      (params.chatHelper.value!.session.current as any).value = { sessionCode: 'session-1' };
      const { doSendMessage } = useMessageSender(params);

      await doSendMessage('hello');

      expect(params.emit).toHaveBeenCalledWith('send-message', 'hello');
    });

    it('should call chatBusinessManager.sendMessage', async () => {
      const params = createParams();
      (params.chatHelper.value!.session.current as any).value = { sessionCode: 'session-1' };
      const { doSendMessage } = useMessageSender(params);

      await doSendMessage('hello', { property: { extra: { cite: 'test' } } });

      expect(params.chatBusinessManager.value!.sendMessage).toHaveBeenCalledWith('hello', 'session-1', {
        property: { extra: { cite: 'test' } },
      });
    });

    it('should throw when chatHelper is null', async () => {
      const params = createParams({ chatHelper: shallowRef(null) });
      const { doSendMessage } = useMessageSender(params);

      await expect(doSendMessage('hello')).rejects.toThrow('chatBusinessManager not initialized');
    });

    it('should throw when no active session', async () => {
      const params = createParams();
      (params.chatHelper.value!.session.current as any).value = null;
      const { doSendMessage } = useMessageSender(params);

      await expect(doSendMessage('hello')).rejects.toThrow('no active session');
    });
  });

  describe('handleSendMessage', () => {
    it('should write docSchema at property top-level with cite/command, without extra.resources', async () => {
      const params = createParams();
      (params.chatHelper.value!.session.current as any).value = { sessionCode: 'session-1' };
      params.selectedShortcut = ref({ id: 'cmd-1' }) as any;

      const sender = useMessageSender(params);
      sender.cite.value = 'cited text';

      const docSchema = [
        [
          { type: 'text', text: '分析 ' },
          {
            type: 'tag',
            data: { type: 'knowledgebase', label: '运维知识库', value: '58', icon: '', description: '' },
          },
        ],
      ];

      await sender.handleSendMessage('分析 @运维知识库', docSchema as any);

      expect(params.chatBusinessManager.value!.sendMessage).toHaveBeenCalledWith('分析 @运维知识库', 'session-1', {
        property: {
          extra: {
            cite: 'cited text',
            command: 'cmd-1',
          },
          docSchema,
        },
      });
      const sent = (params.chatBusinessManager.value!.sendMessage as any).mock.calls[0][2];
      expect(sent.property.extra.resources).toBeUndefined();
    });

    it('should send plain text without property when there is no tag', async () => {
      const params = createParams();
      (params.chatHelper.value!.session.current as any).value = { sessionCode: 'session-1' };

      const sender = useMessageSender(params);
      await sender.handleSendMessage('普通文本', [[{ type: 'text', text: '普通文本' }]] as any);

      expect(params.chatBusinessManager.value!.sendMessage).toHaveBeenCalledWith('普通文本', 'session-1', {});
    });

    it('should emit error on failure', async () => {
      const params = createParams({ chatHelper: shallowRef(null), chatBusinessManager: shallowRef(null) });
      const { handleSendMessage } = useMessageSender(params);

      await handleSendMessage('test', [] as any);

      expect(params.emit).toHaveBeenCalledWith('error', expect.any(Error));
    });

    it('should pass artifact tags injected by chat-x through without re-deriving them', async () => {
      const params = createParams();
      (params.chatHelper.value!.session.current as any).value = { sessionCode: 'session-1' };
      const sender = useMessageSender(params);

      const artifactTag = {
        type: 'tag',
        data: {
          type: 'artifact',
          label: 'bk_apigw_resources_bp-aidev-develop (7).yaml',
          value: 'files/bk_apigw_resources_bp-aidev-develop_7.yaml',
          icon: '',
          description: '',
        },
      };
      const content = [
        {
          type: 'binary',
          id: 'upload-id',
          outputId: 'files/bk_apigw_resources_bp-aidev-develop_7.yaml',
          filename: 'bk_apigw_resources_bp-aidev-develop (7).yaml',
          mimeType: 'application/x-yaml',
        },
        { type: 'text', text: '分析这个文件' },
      ];
      const docSchema = [[{ type: 'text', text: '分析这个文件' }], [artifactTag]];

      await sender.handleSendMessage(content as any, docSchema as any);

      const sent = (params.chatBusinessManager.value!.sendMessage as any).mock.calls[0][2];
      expect(sent.property.docSchema).toEqual(docSchema);
    });

    it('存在 ask-user-question options 时应走 resumeUserQuestionWithInput', async () => {
      const resumeUserQuestionWithInput = vi.fn().mockResolvedValue(undefined);
      const params = createParams({ resumeUserQuestionWithInput });
      const sender = useMessageSender(params);
      sender.cite.value = 'cited text';
      sender.userInput.value = '保留输入';

      const options = {
        payload: {
          interruptId: 'interrupt-1',
          reason: 'user_question',
          status: 'cancelled',
          payload: { answers: [] },
        },
      };

      await sender.handleSendMessage('自由文本', [] as any, options as any);

      expect(resumeUserQuestionWithInput).toHaveBeenCalledWith('自由文本', options);
      expect(sender.userInput.value).toEqual([[]]);
      expect(sender.cite.value).toBe('');
      expect(params.chatBusinessManager.value!.sendMessage).not.toHaveBeenCalled();
    });
  });

  describe('handleUpload', () => {
    it('should call session.uploadFiles once and return results', async () => {
      const params = createParams();
      (params.chatHelper.value!.session.current as any).value = { sessionCode: 'session-1' };
      const fileA = new File(['a'], 'a.png');
      const fileB = new File(['b'], 'b.png');
      (params.chatHelper.value!.session.uploadFiles as any).mockResolvedValue([
        { download_url: 'https://example.com/a.png' },
        { download_url: 'https://example.com/b.png' },
      ]);
      const { handleUpload } = useMessageSender(params);

      const result = await handleUpload([fileA, fileB]);

      expect(params.chatHelper.value!.session.uploadFiles).toHaveBeenCalledTimes(1);
      expect(params.chatHelper.value!.session.uploadFiles).toHaveBeenCalledWith('session-1', [fileA, fileB]);
      expect(params.chatHelper.value!.session.uploadFile).not.toHaveBeenCalled();
      expect(result).toEqual([
        { download_url: 'https://example.com/a.png' },
        { download_url: 'https://example.com/b.png' },
      ]);
    });

    it('should accept pv_files success without download_url', async () => {
      const params = createParams();
      (params.chatHelper.value!.session.current as any).value = { sessionCode: 'session-1' };
      (params.chatHelper.value!.session.uploadFiles as any).mockResolvedValue([
        {
          type: 'file',
          id: 'files/doc.pdf',
          path: 'files/doc.pdf',
          name: 'doc.pdf',
          mime_type: 'application/pdf',
          size: 10,
          status: 'success',
        },
      ]);
      const { handleUpload } = useMessageSender(params);

      const result = await handleUpload([new File(['pdf'], 'doc.pdf')]);

      expect(result).toEqual([
        expect.objectContaining({ id: 'files/doc.pdf', status: 'success' }),
      ]);
    });

    it('should return failed items without aborting the batch', async () => {
      const params = createParams();
      (params.chatHelper.value!.session.current as any).value = { sessionCode: 'session-1' };
      (params.chatHelper.value!.session.uploadFiles as any).mockResolvedValue([
        {
          type: 'file',
          id: 'files/ok.pdf',
          path: 'files/ok.pdf',
          name: 'ok.pdf',
          mime_type: 'application/pdf',
          size: 2,
          status: 'success',
        },
        {
          type: 'file',
          id: 'files/bad.exe',
          path: 'files/bad.exe',
          name: 'bad.exe',
          mime_type: 'application/octet-stream',
          size: 1,
          status: 'failed',
          error: 'extension not allowed',
        },
      ]);
      const { handleUpload } = useMessageSender(params);

      const result = await handleUpload([new File(['ok'], 'ok.pdf'), new File(['x'], 'bad.exe')]);

      expect(result[0]).toMatchObject({ status: 'success' });
      expect(result[1]).toMatchObject({ status: 'failed', error: 'extension not allowed' });
    });

    it('should throw when no active session', async () => {
      const params = createParams();
      (params.chatHelper.value!.session.current as any).value = null;
      const { handleUpload } = useMessageSender(params);

      const file = new File(['content'], 'test.png');
      await expect(handleUpload([file])).rejects.toThrow('no active session');
    });
  });

  describe('handleArtifactClick', () => {
    it('should call session.getPvFileDownloadUrl and return download_url/preview_url', async () => {
      const params = createParams();
      (params.chatHelper.value!.session.current as any).value = { sessionCode: 'session-1' };
      const { handleArtifactClick } = useMessageSender(params);

      const file = {
        name: 'report.pdf',
        outputId: 'outputs/report.pdf',
        size: 1024,
        type: 'pdf',
      };
      const result = await handleArtifactClick(file as any);

      expect(params.chatHelper.value!.session.getPvFileDownloadUrl).toHaveBeenCalledWith(
        'session-1',
        'outputs/report.pdf',
      );
      expect(result).toEqual({
        download_url: 'https://example.com/download',
        preview_url: 'https://example.com/preview',
      });
    });

    it('should throw when no active session', async () => {
      const params = createParams();
      (params.chatHelper.value!.session.current as any).value = null;
      const { handleArtifactClick } = useMessageSender(params);

      await expect(
        handleArtifactClick({
          name: 'report.pdf',
          outputId: 'outputs/report.pdf',
          size: 1024,
          type: 'pdf',
        } as any),
      ).rejects.toThrow('no active session');
    });
  });

  describe('handleDeleteFile', () => {
    it('should call session.deletePvFile with outputId', async () => {
      const params = createParams();
      (params.chatHelper.value!.session.current as any).value = { sessionCode: 'session-1' };
      const { handleDeleteFile } = useMessageSender(params);

      await handleDeleteFile({ outputId: 'files/report.pdf', id: 'upload-id' });

      expect(params.chatHelper.value!.session.deletePvFile).toHaveBeenCalledTimes(1);
      expect(params.chatHelper.value!.session.deletePvFile).toHaveBeenCalledWith(
        'session-1',
        'files/report.pdf',
      );
    });

    it('should fall back to id when outputId is missing', async () => {
      const params = createParams();
      (params.chatHelper.value!.session.current as any).value = { sessionCode: 'session-1' };
      const { handleDeleteFile } = useMessageSender(params);

      await handleDeleteFile({ id: 'files/report.pdf' });

      expect(params.chatHelper.value!.session.deletePvFile).toHaveBeenCalledWith(
        'session-1',
        'files/report.pdf',
      );
    });

    it('should skip when path is missing', async () => {
      const params = createParams();
      (params.chatHelper.value!.session.current as any).value = { sessionCode: 'session-1' };
      const { handleDeleteFile } = useMessageSender(params);

      await handleDeleteFile({ url: 'https://example.com/file.png' });

      expect(params.chatHelper.value!.session.deletePvFile).not.toHaveBeenCalled();
    });

    it('should skip when no active session', async () => {
      const params = createParams();
      (params.chatHelper.value!.session.current as any).value = null;
      const { handleDeleteFile } = useMessageSender(params);

      await handleDeleteFile({ outputId: 'files/report.pdf' });

      expect(params.chatHelper.value!.session.deletePvFile).not.toHaveBeenCalled();
    });

    it('should reportError when deletePvFile fails', async () => {
      const params = createParams();
      (params.chatHelper.value!.session.current as any).value = { sessionCode: 'session-1' };
      (params.chatHelper.value!.session.deletePvFile as any).mockRejectedValue(new Error('delete failed'));
      const { handleDeleteFile } = useMessageSender(params);

      await handleDeleteFile({ outputId: 'files/report.pdf' });

      expect(params.emit).toHaveBeenCalledWith('error', expect.any(Error));
    });

    it('should DELETE after upload returns if cancelled while pending', async () => {
      const params = createParams();
      (params.chatHelper.value!.session.current as any).value = { sessionCode: 'session-1' };
      let resolveUpload!: (value: unknown) => void;
      (params.chatHelper.value!.session.uploadFiles as any).mockImplementation(
        () =>
          new Promise(resolve => {
            resolveUpload = resolve;
          }),
      );
      const { handleDeleteFile, handleUpload } = useMessageSender(params);
      const file = new File(['pdf'], 'report.pdf', { type: 'application/pdf' });

      const uploadPromise = handleUpload([file]);
      await handleDeleteFile({ file });

      expect(params.chatHelper.value!.session.deletePvFile).not.toHaveBeenCalled();

      resolveUpload([
        {
          type: 'file',
          id: 'files/report.pdf',
          path: 'files/report.pdf',
          name: 'report.pdf',
          mime_type: 'application/pdf',
          size: 3,
          status: 'success',
        },
      ]);
      await uploadPromise;

      expect(params.chatHelper.value!.session.deletePvFile).toHaveBeenCalledTimes(1);
      expect(params.chatHelper.value!.session.deletePvFile).toHaveBeenCalledWith(
        'session-1',
        'files/report.pdf',
      );
    });

    it('should only DELETE the cancelled file in a pending batch', async () => {
      const params = createParams();
      (params.chatHelper.value!.session.current as any).value = { sessionCode: 'session-1' };
      let resolveUpload!: (value: unknown) => void;
      (params.chatHelper.value!.session.uploadFiles as any).mockImplementation(
        () =>
          new Promise(resolve => {
            resolveUpload = resolve;
          }),
      );
      const { handleDeleteFile, handleUpload } = useMessageSender(params);
      const kept = new File(['a'], 'kept.pdf', { type: 'application/pdf' });
      const cancelled = new File(['b'], 'gone.pdf', { type: 'application/pdf' });

      const uploadPromise = handleUpload([kept, cancelled]);
      await handleDeleteFile({ file: cancelled });
      resolveUpload([
        {
          type: 'file',
          id: 'files/kept.pdf',
          path: 'files/kept.pdf',
          name: 'kept.pdf',
          mime_type: 'application/pdf',
          size: 1,
          status: 'success',
        },
        {
          type: 'file',
          id: 'files/gone.pdf',
          path: 'files/gone.pdf',
          name: 'gone.pdf',
          mime_type: 'application/pdf',
          size: 1,
          status: 'success',
        },
      ]);
      await uploadPromise;

      expect(params.chatHelper.value!.session.deletePvFile).toHaveBeenCalledTimes(1);
      expect(params.chatHelper.value!.session.deletePvFile).toHaveBeenCalledWith(
        'session-1',
        'files/gone.pdf',
      );
    });

    it('should not DELETE when pending cancel then upload fails without path', async () => {
      const params = createParams();
      (params.chatHelper.value!.session.current as any).value = { sessionCode: 'session-1' };
      (params.chatHelper.value!.session.uploadFiles as any).mockRejectedValue(new Error('network'));
      const { handleDeleteFile, handleUpload } = useMessageSender(params);
      const file = new File(['pdf'], 'report.pdf', { type: 'application/pdf' });

      await handleDeleteFile({ file });
      await expect(handleUpload([file])).rejects.toThrow('network');

      expect(params.chatHelper.value!.session.deletePvFile).not.toHaveBeenCalled();
    });
  });

  describe('handleUpdateModelValue', () => {
    it('should update userInput and ignore the selected resource list', () => {
      const params = createParams();
      const { handleUpdateModelValue, userInput } = useMessageSender(params);

      handleUpdateModelValue('new input');

      expect(userInput.value).toBe('new input');
    });
  });

  describe('setInputContent', () => {
    const hostDoc = () => [
      [
        { type: 'text' as const, text: '帮我分析 ' },
        {
          type: 'tag' as const,
          data: {
            description: '上海机房',
            icon: '',
            label: '生产服务器',
            type: 'hostxxx',
            value: 'host-001',
          },
        },
      ],
    ];

    it('writes a clone so later edits to the caller document do not change the input', () => {
      const params = createParams();
      const { setInputContent, userInput } = useMessageSender(params);
      const doc = hostDoc();

      setInputContent(doc);
      doc[0].push({ type: 'text', text: '尾部' });

      expect(userInput.value).toEqual(hostDoc());
      expect(userInput.value).not.toBe(doc);
    });

    it('updates again when the same document reference is mutated and passed back', () => {
      const params = createParams();
      const { setInputContent, userInput } = useMessageSender(params);
      const doc = hostDoc();

      setInputContent(doc);
      doc[0].push({ type: 'text', text: '尾部' });
      setInputContent(doc);

      expect(userInput.value).toEqual(doc);
      expect(userInput.value).not.toBe(doc);
    });

    it('still clears the input after send', async () => {
      const params = createParams();
      (params.chatHelper.value!.session.current as any).value = { sessionCode: 'session-1' };
      const { doSendMessage, setInputContent, userInput } = useMessageSender(params);

      setInputContent(hostDoc());

      await doSendMessage('帮我分析');

      expect(userInput.value).toEqual([[]]);
    });
  });

  describe('stopGeneration', () => {
    it('should call chatBusinessManager.stopGeneration and emit stop', async () => {
      const params = createParams();
      const { stopGeneration } = useMessageSender(params);

      await stopGeneration();

      expect(params.chatBusinessManager.value!.stopGeneration).toHaveBeenCalled();
      expect(params.emit).toHaveBeenCalledWith('stop');
    });

    it('should not throw when chatBusinessManager is null', async () => {
      const params = createParams({ chatBusinessManager: shallowRef(null) });
      const { stopGeneration } = useMessageSender(params);

      await expect(stopGeneration()).resolves.toBeUndefined();
    });

    it('should emit error instead of stop when the stop request fails', async () => {
      const params = createParams();
      const failure = new Error('stop failed');
      (params.chatBusinessManager.value!.stopGeneration as any).mockRejectedValue(failure);
      const { stopGeneration } = useMessageSender(params);

      await stopGeneration();

      expect(params.emit).toHaveBeenCalledWith('error', failure);
      expect(params.emit).not.toHaveBeenCalledWith('stop');
    });

    it('should wrap non-Error rejections into an Error', async () => {
      const params = createParams();
      (params.chatBusinessManager.value!.stopGeneration as any).mockRejectedValue('boom');
      const { stopGeneration } = useMessageSender(params);

      await stopGeneration();

      expect(params.emit).toHaveBeenCalledWith('error', expect.any(Error));
    });
  });

  describe('context merging', () => {
    it('should merge requestOptions.context into property', async () => {
      const params = createParams({
        getRequestOptions: () => ({ context: { env: 'prod', region: 'ap-guangzhou' } }),
      });
      (params.chatHelper.value!.session.current as any).value = { sessionCode: 'session-1' };
      const { doSendMessage } = useMessageSender(params);

      await doSendMessage('hello', { property: { extra: { command: 'cmd-1' } } });

      const sentOptions = (params.chatBusinessManager.value!.sendMessage as any).mock.calls[0][2];
      expect(sentOptions.property.extra.command).toBe('cmd-1');
      expect(sentOptions.property.extra.context).toHaveLength(2);
      expect(sentOptions.property.extra.context[0]).toMatchObject({
        env: 'prod',
        context_type: 'input',
        __key: 'env',
        __value: 'prod',
      });
      expect(sentOptions.property.extra.context[1]).toMatchObject({
        region: 'ap-guangzhou',
        context_type: 'input',
        __key: 'region',
        __value: 'ap-guangzhou',
      });
    });

    it('should merge context with existing shortcut context', async () => {
      const params = createParams({
        getRequestOptions: () => ({ context: { env: 'prod' } }),
      });
      (params.chatHelper.value!.session.current as any).value = { sessionCode: 'session-1' };
      const { doSendMessage } = useMessageSender(params);

      const shortcutContext = [
        { input: 'hello', context_type: 'textarea', __label: 'Input', __key: 'input', __value: 'hello' },
      ];
      await doSendMessage('hello', { property: { extra: { context: shortcutContext } } });

      const sentOptions = (params.chatBusinessManager.value!.sendMessage as any).mock.calls[0][2];
      expect(sentOptions.property.extra.context).toHaveLength(2);
      expect(sentOptions.property.extra.context[0]).toMatchObject({ __key: 'input' });
      expect(sentOptions.property.extra.context[1]).toMatchObject({ __key: 'env' });
    });

    it('should override shortcut context entries with same __key', async () => {
      const params = createParams({
        getRequestOptions: () => ({ context: { input: 'new value' } }),
      });
      (params.chatHelper.value!.session.current as any).value = { sessionCode: 'session-1' };
      const { doSendMessage } = useMessageSender(params);

      const shortcutContext = [
        { input: 'old value', context_type: 'textarea', __label: 'Input', __key: 'input', __value: 'old value' },
      ];
      await doSendMessage('hello', { property: { extra: { context: shortcutContext } } });

      const sentOptions = (params.chatBusinessManager.value!.sendMessage as any).mock.calls[0][2];
      expect(sentOptions.property.extra.context).toHaveLength(1);
      expect(sentOptions.property.extra.context[0]).toMatchObject({ __key: 'input', input: 'new value' });
    });

    it('普通发送在 send-message 回调之后读取本轮最新的 requestOptions.context', async () => {
      const contextValue = ref('initial');
      const requestOptions = computed<IRequestOptions>(() => ({ context: { env: contextValue.value } }));
      const params = createParams({
        emit: (event: string, text: string) => {
          if (event === 'send-message') contextValue.value = text;
        },
        getRequestOptions: () => requestOptions.value,
      });
      params.chatHelper.value!.session.current.value = { sessionCode: 'session-1', sessionName: '测试' };
      const { doSendMessage } = useMessageSender(params);

      for (const env of ['prod', 'staging']) {
        await doSendMessage(env);
        expect(params.chatBusinessManager.value!.sendMessage).toHaveBeenLastCalledWith(env, 'session-1', {
          property: { extra: { context: [expect.objectContaining({ env })] } },
        });
      }
    });

    it('should not modify property when getRequestOptions is not provided', async () => {
      const params = createParams();
      (params.chatHelper.value!.session.current as any).value = { sessionCode: 'session-1' };
      const { doSendMessage } = useMessageSender(params);

      await doSendMessage('hello', { property: { extra: { command: 'cmd-1' } } });

      const sentOptions = (params.chatBusinessManager.value!.sendMessage as any).mock.calls[0][2];
      expect(sentOptions.property.extra.command).toBe('cmd-1');
      expect(sentOptions.property.extra.context).toBeUndefined();
    });
  });

  describe('session change', () => {
    it('should clear cite when the current session changes', async () => {
      const params = createParams();
      (params.chatHelper.value!.session.current as any).value = { sessionCode: 'session-1' };
      const { cite } = useMessageSender(params);

      cite.value = '引用内容';
      (params.chatHelper.value!.session.current as any).value = { sessionCode: 'session-2' };
      await nextTick();

      expect(cite.value).toBe('');
    });

    it('should keep cite when the current session stays the same', async () => {
      const params = createParams();
      (params.chatHelper.value!.session.current as any).value = { sessionCode: 'session-1' };
      const { cite } = useMessageSender(params);

      cite.value = '引用内容';
      (params.chatHelper.value!.session.current as any).value = { sessionCode: 'session-1', sessionName: 'renamed' };
      await nextTick();

      expect(cite.value).toBe('引用内容');
    });
  });

  describe('agent steering', () => {
    it('flow 生成中不改道、不另发普通消息且保留草稿，结束后可以正常发送', async () => {
      const params = createParams({ enableSteer: () => true });
      const { agent, session } = params.chatHelper.value!;
      (session.current as any).value = { sessionCode: 's1' };
      agent.info.value = { agentType: 'flow' };
      agent.isChatting.value = true;
      const manager = params.chatBusinessManager.value!;
      const sender = useMessageSender(params);
      sender.userInput.value = '草稿';
      await sender.handleSendMessage('草稿', []);

      expect(sender.isSteerEnabled.value).toBe(false);
      expect(manager.steerMessage).not.toHaveBeenCalled();
      expect(manager.sendMessage).not.toHaveBeenCalled();
      expect(sender.userInput.value).toBe('草稿');
      agent.isChatting.value = false;
      await sender.handleSendMessage('草稿', []);
      expect(manager.sendMessage).toHaveBeenCalledWith('草稿', 's1', {});
    });

    it.each(['single', 'claw', undefined])('agentType 为 %s 时生成中仍允许改道', async agentType => {
      const params = createParams();
      const { agent, session } = params.chatHelper.value!;
      (session.current as any).value = { sessionCode: 's1' };
      agent.info.value = { agentType };
      agent.isChatting.value = true;
      const sender = useMessageSender(params);
      await sender.handleSendMessage('补充', []);
      expect(sender.isSteerEnabled.value).toBe(true);
      expect(params.chatBusinessManager.value!.steerMessage).toHaveBeenCalledWith('补充', 's1', {});
    });

    it('session_steer 为 false 时生成中不改道', async () => {
      const params = createParams({ enableSteer: () => true });
      const { agent, session } = params.chatHelper.value!;
      session.current.value = { sessionCode: 's1', sessionName: '测试' };
      agent.info.value = { agentType: 'single', capabilities: { sessionSteer: false } };
      agent.isChatting.value = true;
      const sender = useMessageSender(params);
      await sender.handleSendMessage('补充', []);
      expect(sender.isSteerEnabled.value).toBe(false);
      expect(params.chatBusinessManager.value!.steerMessage).not.toHaveBeenCalled();
      expect(params.chatBusinessManager.value!.sendMessage).not.toHaveBeenCalled();
    });

    it('flow 且 session_steer 为 true 时生成中允许改道', async () => {
      const params = createParams();
      const { agent, session } = params.chatHelper.value!;
      session.current.value = { sessionCode: 's1', sessionName: '测试' };
      agent.info.value = { agentType: 'flow', capabilities: { sessionSteer: true } };
      agent.isChatting.value = true;
      const sender = useMessageSender(params);
      await sender.handleSendMessage('补充', []);
      expect(sender.isSteerEnabled.value).toBe(true);
      expect(params.chatBusinessManager.value!.steerMessage).toHaveBeenCalledWith('补充', 's1', {});
    });

    it('迟到的 flow 信息隐藏失败条目，并阻止已保存的重试回调', async () => {
      const params = createParams();
      const { agent, session } = params.chatHelper.value!;
      (session.current as any).value = { sessionCode: 's1' };
      agent.isChatting.value = true;
      const manager = params.chatBusinessManager.value!;
      vi.mocked(manager.steerMessage).mockRejectedValueOnce(new Error('steer failed'));
      const sender = useMessageSender(params);
      const sending = sender.handleSendMessage('A', []);
      sender.userInput.value = '新草稿';
      await sending;
      const { retry } = sender.failedSteers.value[0];

      agent.info.value = { agentType: 'flow' };
      expect(sender.failedSteers.value).toEqual([]);
      await retry();
      agent.isChatting.value = false;
      await retry();
      expect(manager.steerMessage).toHaveBeenCalledTimes(1);
      expect(manager.sendMessage).not.toHaveBeenCalled();
      expect(sender.userInput.value).toBe('新草稿');
    });

    it('生成中且启用 steer 时走 steerMessage 并清空输入框，不调用 sendMessage', async () => {
      const params = createParams();
      (params.chatHelper.value!.session.current as any).value = { sessionCode: 'session-1' };
      (params.chatHelper.value!.agent.isChatting as any).value = true;

      const sender = useMessageSender(params);
      sender.userInput.value = [[{ type: 'text', text: 'ToB 改成 ToC' }]] as any;

      await sender.handleSendMessage('ToB 改成 ToC', [[{ type: 'text', text: 'ToB 改成 ToC' }]] as any);

      expect(params.chatBusinessManager.value!.steerMessage).toHaveBeenCalledWith('ToB 改成 ToC', 'session-1', {});
      expect(params.chatBusinessManager.value!.sendMessage).not.toHaveBeenCalled();
      expect(sender.userInput.value).toEqual([[]]);
    });

    it('第一轮已结束（agent.isChatting 为 false）即使 manager.isGenerating 仍为 true，下一次发送也走普通 sendMessage 而非 steerMessage', async () => {
      const params = createParams();
      (params.chatHelper.value!.session.current as any).value = { sessionCode: 'session-1' };
      (params.chatHelper.value!.agent.isChatting as any).value = false;
      (params.chatBusinessManager.value!.isGenerating as any).value = true;

      const sender = useMessageSender(params);
      await sender.handleSendMessage('第二轮提问', [[{ type: 'text', text: '第二轮提问' }]] as any);

      expect(params.chatBusinessManager.value!.steerMessage).not.toHaveBeenCalled();
      expect(params.chatBusinessManager.value!.sendMessage).toHaveBeenCalledWith('第二轮提问', 'session-1', {});
    });

    it('steerMessage 失败时回填输入框与引用并上报错误', async () => {
      const params = createParams();
      (params.chatHelper.value!.session.current as any).value = { sessionCode: 'session-1' };
      (params.chatHelper.value!.agent.isChatting as any).value = true;
      (params.chatBusinessManager.value!.steerMessage as any).mockRejectedValueOnce(new Error('steer failed'));

      const sender = useMessageSender(params);
      const originalDoc = [[{ type: 'text', text: 'ToB 改成 ToC' }]] as any;
      sender.userInput.value = originalDoc;
      sender.cite.value = '保留引用';

      await sender.handleSendMessage('ToB 改成 ToC', originalDoc);

      expect(sender.userInput.value).toEqual(originalDoc);
      expect(sender.cite.value).toBe('保留引用');
      expect(params.emit).toHaveBeenCalledWith('error', expect.any(Error));
    });

    it.each([false, true])('迟到的失败不覆盖新草稿（切会话 %s）', async switchSession => {
      const params = createParams();
      const helper = params.chatHelper.value!;
      (helper.session.current as any).value = { sessionCode: 'session-1' };
      helper.agent.isChatting.value = true;

      let rejectSteer!: (error: unknown) => void;
      vi.mocked(params.chatBusinessManager.value!.steerMessage).mockImplementationOnce(
        () => new Promise((_, reject) => { rejectSteer = reject; }),
      );
      const sender = useMessageSender(params);
      sender.userInput.value = 'A';
      sender.cite.value = '引用 A';
      const sending = sender.handleSendMessage('A', [[{ type: 'text', text: 'A' }]]);
      if (switchSession) {
        (helper.session.current as any).value = { sessionCode: 'session-2' };
        await nextTick();
      }
      sender.userInput.value = 'B';
      sender.cite.value = '引用 B';
      rejectSteer(new Error('steer failed'));
      await sending;

      expect([sender.userInput.value, sender.cite.value]).toEqual(['B', '引用 B']);
      expect(sender.failedSteers.value.map(item => item.content)).toEqual(switchSession ? [] : ['A']);
      if (switchSession) {
        (helper.session.current as any).value = { sessionCode: 'session-1' };
      }
      expect(sender.failedSteers.value.map(item => item.content)).toEqual(['A']);
    });

    it('文字与附件改道失败后可以原样重试，且不覆盖新草稿', async () => {
      const params = createParams();
      (params.chatHelper.value!.session.current as any).value = { sessionCode: 'session-1' };
      params.chatHelper.value!.agent.isChatting.value = true;
      const manager = params.chatBusinessManager.value!;
      vi.mocked(manager.steerMessage).mockRejectedValueOnce(new Error('steer failed'));
      const sender = useMessageSender(params);
      const content: UserMessage['content'] = [
        { type: MessageContentType.Binary, id: 'file-id', outputId: 'files/a.txt', filename: 'a.txt', mimeType: 'text/plain' },
        { type: MessageContentType.Text, text: 'A' },
      ];
      const doc = [[
        { type: 'text' as const, text: 'A' },
        { type: 'tag' as const, data: { type: 'artifact', label: 'a.txt', value: 'files/a.txt', icon: '', description: '' } },
      ]];

      sender.userInput.value = [[{ type: 'text', text: 'A' }]];
      await sender.handleSendMessage(content, doc);
      expect(sender.failedSteers.value.map(item => item.content)).toEqual([content]);
      sender.userInput.value = 'B';
      params.chatHelper.value!.agent.isChatting.value = false;
      await sender.failedSteers.value[0].retry();

      expect(manager.sendMessage).toHaveBeenCalledWith(content, 'session-1', { property: { docSchema: doc } });
      expect(sender.userInput.value).toBe('B');
      expect(sender.failedSteers.value).toEqual([]);
    });

    it('重试时若正在生成且已关闭改道，保留失败条目并不发请求', async () => {
      const enabled = ref(true);
      const params = createParams({ enableSteer: () => enabled.value });
      (params.chatHelper.value!.session.current as any).value = { sessionCode: 'session-1' };
      params.chatHelper.value!.agent.isChatting.value = true;
      const manager = params.chatBusinessManager.value!;
      const sender = useMessageSender(params);
      vi.mocked(manager.steerMessage).mockRejectedValueOnce(new Error('steer failed'));

      const sending = sender.handleSendMessage('A', []);
      sender.userInput.value = '新草稿';
      await sending;
      enabled.value = false;
      await sender.failedSteers.value[0].retry();

      expect(manager.steerMessage).toHaveBeenCalledTimes(1);
      expect(manager.sendMessage).not.toHaveBeenCalled();
      expect(sender.failedSteers.value.map(item => item.content)).toEqual(['A']);

      enabled.value = true;
      await sender.failedSteers.value[0].retry();
      expect(manager.steerMessage).toHaveBeenCalledTimes(2);
      expect(sender.failedSteers.value).toEqual([]);
    });

    it('宿主关闭改道时即使能力开启，生成中也不另发普通消息或清空草稿和引用', async () => {
      const params = createParams({ enableSteer: () => false });
      const { agent, session } = params.chatHelper.value!;
      session.current.value = { sessionCode: 'session-1', sessionName: '测试' };
      agent.info.value = { capabilities: { sessionSteer: true } };
      agent.isChatting.value = true;

      const sender = useMessageSender(params);
      sender.userInput.value = '普通发送';
      sender.cite.value = '原引用';
      await sender.handleSendMessage('普通发送', []);

      expect(params.chatBusinessManager.value!.steerMessage).not.toHaveBeenCalled();
      expect(params.chatBusinessManager.value!.sendMessage).not.toHaveBeenCalled();
      expect(params.emit).not.toHaveBeenCalled();
      expect(sender.userInput.value).toBe('普通发送');
      expect(sender.cite.value).toBe('原引用');

      agent.isChatting.value = false;
      await sender.handleSendMessage('普通发送', []);
      expect(params.chatBusinessManager.value!.sendMessage).toHaveBeenCalledTimes(1);
    });

    it.each([true, false])('enableSteer 为 %s 时 HITL 恢复负载始终优先走中断作答', async enableSteer => {
      const resumeUserQuestionWithInput = vi.fn().mockResolvedValue(undefined);
      const params = createParams({ resumeUserQuestionWithInput, enableSteer: () => enableSteer });
      (params.chatHelper.value!.session.current as any).value = { sessionCode: 'session-1' };
      (params.chatHelper.value!.agent.isChatting as any).value = true;

      const sender = useMessageSender(params);
      await sender.handleSendMessage('回答中断', [[]] as any, {
        payload: { status: 'cancelled' } as any,
      });

      expect(resumeUserQuestionWithInput).toHaveBeenCalledTimes(1);
      expect(params.chatBusinessManager.value!.steerMessage).not.toHaveBeenCalled();
    });

    it('P2-7: 提交纯文本改道后仅添加附件（未改文字和引用）时，迟到的失败不得回填原文本与引用，而应保留为失败条目', async () => {
      for (const trigger of ['handleUpload', 'handleUploadFilesChange'] as const) {
        const params = createParams();
        const helper = params.chatHelper.value!;
        (helper.session.current as any).value = { sessionCode: 'session-1' };
        helper.agent.isChatting.value = true;

        let rejectSteer!: (error: unknown) => void;
        vi.mocked(params.chatBusinessManager.value!.steerMessage).mockImplementationOnce(
          () =>
            new Promise((_, reject) => {
              rejectSteer = reject;
            }),
        );
        const sender = useMessageSender(params);
        sender.userInput.value = '原纯文本 A';
        sender.cite.value = '原引用 A';
        const sending = sender.handleSendMessage('原纯文本 A', [[{ type: 'text', text: '原纯文本 A' }]]);

        // 用户未输入任何文字或修改引用，仅上传/添加了新附件
        const file = new File(['data'], 'next.pdf', { type: 'application/pdf' });
        if (trigger === 'handleUpload') {
          await sender.handleUpload([file]);
        } else {
          sender.handleUploadFilesChange([{ file }]);
        }

        rejectSteer(new Error('late steer failed'));
        await sending;

        expect(sender.userInput.value).toEqual([[]]);
        expect(sender.cite.value).toBe('');
        expect(sender.failedSteers.value.map(item => item.content)).toEqual(['原纯文本 A']);
      }
    });

    it('P2-5: 改道失败时若当前会话已出现活跃 HITL 用户提问中断，不回填输入框而保留为失败条目', async () => {
      const params = createParams();
      const helper = params.chatHelper.value!;
      (helper.session.current as any).value = { sessionCode: 'session-1' };
      helper.agent.isChatting.value = true;

      let rejectSteer!: (error: unknown) => void;
      vi.mocked(params.chatBusinessManager.value!.steerMessage).mockImplementationOnce(
        () =>
          new Promise((_, reject) => {
            rejectSteer = reject;
          }),
      );
      const sender = useMessageSender(params);
      sender.userInput.value = '改道指令';
      const sending = sender.handleSendMessage('改道指令', [[{ type: 'text', text: '改道指令' }]]);

      (helper.message.list as any).value = [
        {
          role: 'interrupt',
          status: 'pending',
          content: {
            outcome: {
              type: 'interrupt',
              interrupts: [{ id: 'uq-1', reason: 'aidev:user_question', metadata: { questions: [] } }],
            },
          },
        },
      ];
      rejectSteer(new Error('blocked by HITL'));
      await sending;

      expect(sender.userInput.value).toEqual([[]]);
      expect(sender.failedSteers.value.map(item => item.content)).toEqual(['改道指令']);
    });

    it('P2-8: 清空会话历史（clearRevision 或同会话列表置空）清理失败条目并使旧 retry 闭包失效，且不误伤活会话切回', async () => {
      const clearRevision = ref(0);
      const params = createParams();
      const helper = params.chatHelper.value!;
      (helper.message as any).clearRevision = clearRevision;
      (helper.message.list as any).value = [{ id: 'm1', role: 'user', content: 'hi', status: 'complete' }];
      (helper.session.current as any).value = { sessionCode: 'session-1' };
      helper.agent.isChatting.value = true;
      vi.mocked(params.chatBusinessManager.value!.steerMessage).mockRejectedValueOnce(new Error('steer failed'));

      const sender = useMessageSender(params);
      const sending = sender.handleSendMessage('指令 A', []);
      sender.userInput.value = '新草稿';
      await sending;

      expect(sender.failedSteers.value).toHaveLength(1);
      const staleRetry = sender.failedSteers.value[0].retry;

      // 活会话切换到 session-2（含清空 list 模拟 chooseSession(s2, { loadMessages: false })）再切回 session-1，保留失败条目
      (helper.session.current as any).value = { sessionCode: 'session-2' };
      (helper.message.list as any).value = [];
      (helper.session.current as any).value = { sessionCode: 'session-1' };
      (helper.message.list as any).value = [{ id: 'm1', role: 'user', content: 'hi', status: 'complete' }];
      expect(sender.failedSteers.value.map(item => item.content)).toEqual(['指令 A']);

      // 清空当前会话历史（触发 clearRevision）
      clearRevision.value += 1;
      expect(sender.failedSteers.value).toEqual([]);

      // 旧 retry 闭包调用必须是 no-op，不能重放已清空历史中的改道
      await staleRetry();
      expect(params.chatBusinessManager.value!.steerMessage).toHaveBeenCalledTimes(1);
      expect(params.chatBusinessManager.value!.sendMessage).not.toHaveBeenCalled();

      // 同一会话直接置空 message.list（不经 clearRevision 的 mock 场景）也能清理失败条目
      vi.mocked(params.chatBusinessManager.value!.steerMessage).mockRejectedValueOnce(new Error('steer failed 2'));
      const sending2 = sender.handleSendMessage('指令 B', []);
      sender.userInput.value = '草稿 2';
      await sending2;
      expect(sender.failedSteers.value.map(item => item.content)).toEqual(['指令 B']);

      (helper.message.list as any).value = [];
      expect(sender.failedSteers.value).toEqual([]);
    });

    it('P2-8: 删除会话仅清理被删会话的失败条目，保留其他活会话的失败条目', async () => {
      const deletedSessionsEvent = ref<{ seq: number; sessionCodes: string[] }>({ seq: 0, sessionCodes: [] });
      const params = createParams();
      const helper = params.chatHelper.value!;
      (helper.session as any).deletedSessionsEvent = deletedSessionsEvent;
      (helper.session.list as any).value = [{ sessionCode: 'session-1' }, { sessionCode: 'session-2' }];
      (helper.session.current as any).value = { sessionCode: 'session-1' };
      helper.agent.isChatting.value = true;

      const sender = useMessageSender(params);
      vi.mocked(params.chatBusinessManager.value!.steerMessage)
        .mockRejectedValueOnce(new Error('fail s1'))
        .mockRejectedValueOnce(new Error('fail s2'));

      const p1 = sender.handleSendMessage('s1 失败', []);
      sender.userInput.value = 'edit1';
      await p1;

      (helper.session.current as any).value = { sessionCode: 'session-2' };
      const p2 = sender.handleSendMessage('s2 失败', []);
      sender.userInput.value = 'edit2';
      await p2;

      // 删除 session-1
      (helper.session.list as any).value = [{ sessionCode: 'session-2' }];
      deletedSessionsEvent.value = { seq: 1, sessionCodes: ['session-1'] };

      // session-2 仍保留
      expect(sender.failedSteers.value.map(item => item.content)).toEqual(['s2 失败']);
      // 切回 session-1 已被清理
      (helper.session.current as any).value = { sessionCode: 'session-1' };
      expect(sender.failedSteers.value).toEqual([]);
    });

    it('P2-8: 替换 helper 或原地 reset 均清理失败条目，且清理/删除/重置前发起的在途失败迟到后不会复活旧条目', async () => {
      // 场景 1：在途失败跨越 clearRevision 围栏
      const clearRevision = ref(0);
      const resetRevision = ref(0);
      const params = createParams();
      const helper1 = params.chatHelper.value!;
      (helper1.message as any).clearRevision = clearRevision;
      (helper1.session as any).resetRevision = resetRevision;
      (helper1.session.current as any).value = { sessionCode: 'session-1' };
      helper1.agent.isChatting.value = true;

      let rejectLate!: (error: unknown) => void;
      vi.mocked(params.chatBusinessManager.value!.steerMessage).mockImplementationOnce(
        () =>
          new Promise((_, reject) => {
            rejectLate = reject;
          }),
      );
      const sender = useMessageSender(params);
      sender.userInput.value = '清前改道';
      const inFlight = sender.handleSendMessage('清前改道', []);

      // 清空历史后再迟到失败
      clearRevision.value += 1;
      rejectLate(new Error('late after clear'));
      await inFlight;

      expect(sender.userInput.value).toEqual([[]]);
      expect(sender.failedSteers.value).toEqual([]);

      // 场景 2：原地 resetRevision 清理失败条目
      vi.mocked(params.chatBusinessManager.value!.steerMessage).mockRejectedValueOnce(new Error('fail before reset'));
      const pBeforeReset = sender.handleSendMessage('重置前失败', []);
      sender.userInput.value = '草稿';
      await pBeforeReset;
      expect(sender.failedSteers.value).toHaveLength(1);

      resetRevision.value += 1;
      expect(sender.failedSteers.value).toEqual([]);

      // 场景 3：替换 helper 实例并再切回原 helper 时，原 helper 旧条目已被彻底清理（未残留）
      vi.mocked(params.chatBusinessManager.value!.steerMessage).mockRejectedValueOnce(new Error('fail before swap'));
      const pBeforeSwap = sender.handleSendMessage('换实例前失败', []);
      sender.userInput.value = '草稿2';
      await pBeforeSwap;
      expect(sender.failedSteers.value).toHaveLength(1);

      const helper2 = createMockChatHelper();
      (helper2.session.current as any).value = { sessionCode: 'session-1' };
      params.chatHelper.value = helper2;
      expect(sender.failedSteers.value).toEqual([]);

      params.chatHelper.value = helper1;
      expect(sender.failedSteers.value).toEqual([]);
    });

    it('R2 P1: 带目标 sessionCode 的 clearedMessagesEvent 迟到完成时仅清理对应会话，不得清除新会话的失败条目', async () => {
      const clearedMessagesEvent = ref<{ seq: number; sessionCode: string | null }>({ seq: 0, sessionCode: null });
      const clearRevision = ref(0);
      const params = createParams();
      const helper = params.chatHelper.value!;
      (helper.message as any).clearedMessagesEvent = clearedMessagesEvent;
      (helper.message as any).clearRevision = clearRevision;
      (helper.session.current as any).value = { sessionCode: 'session-A' };
      helper.agent.isChatting.value = true;

      const sender = useMessageSender(params);
      vi.mocked(params.chatBusinessManager.value!.steerMessage)
        .mockRejectedValueOnce(new Error('fail A'))
        .mockRejectedValueOnce(new Error('fail B'));

      const pA = sender.handleSendMessage('A 失败', []);
      sender.userInput.value = 'edit A';
      await pA;

      // 切到会话 B，B 也产生一条失败条目
      (helper.session.current as any).value = { sessionCode: 'session-B' };
      const pB = sender.handleSendMessage('B 失败', []);
      sender.userInput.value = 'edit B';
      await pB;
      expect(sender.failedSteers.value.map(item => item.content)).toEqual(['B 失败']);

      // 会话 A 之前发起的 clearMessages 此时才完成并派发 session-A 清空事件
      clearRevision.value += 1;
      clearedMessagesEvent.value = { seq: 1, sessionCode: 'session-A' };

      // 会话 B 的失败条目必须完好保留
      expect(sender.failedSteers.value.map(item => item.content)).toEqual(['B 失败']);

      // 切回会话 A，A 的失败条目已被精准清理
      (helper.session.current as any).value = { sessionCode: 'session-A' };
      expect(sender.failedSteers.value).toEqual([]);
    });

    it('R2 P2-4: 分页刷新 getSessions 仅返回第 1 页时不得误删第 2 页活会话的失败条目；仅显式删除事件才清理', async () => {
      const deletedSessionsEvent = ref<{ seq: number; sessionCodes: string[] }>({ seq: 0, sessionCodes: [] });
      const params = createParams();
      const helper = params.chatHelper.value!;
      (helper.session as any).deletedSessionsEvent = deletedSessionsEvent;
      // 模拟已加载第 1 页 + 第 2 页
      (helper.session.list as any).value = [{ sessionCode: 'page1-s1' }, { sessionCode: 'page2-s2' }];
      (helper.session.current as any).value = { sessionCode: 'page2-s2' };
      helper.agent.isChatting.value = true;

      const sender = useMessageSender(params);
      vi.mocked(params.chatBusinessManager.value!.steerMessage).mockRejectedValueOnce(new Error('fail page2'));
      const sending = sender.handleSendMessage('第 2 页改道失败', []);
      sender.userInput.value = '草稿';
      await sending;
      expect(sender.failedSteers.value.map(item => item.content)).toEqual(['第 2 页改道失败']);

      // 模拟正常分页刷新 getSessions()，list 被替换为仅包含第 1 页（严格子集）
      (helper.session.list as any).value = [{ sessionCode: 'page1-s1' }];
      expect(sender.failedSteers.value.map(item => item.content)).toEqual(['第 2 页改道失败']);

      // 显式删除 page2-s2 后才真正清理
      deletedSessionsEvent.value = { seq: 1, sessionCodes: ['page2-s2'] };
      expect(sender.failedSteers.value).toEqual([]);
    });

    it('R3 P2-3: helper 提供 clearedMessagesEvent 时，乐观清空变空后接口失败回滚不得误丢失败改道条目；仅收到成功事件后才清理', async () => {
      const clearedMessagesEvent = ref<{ seq: number; sessionCode: string | null }>({ seq: 0, sessionCode: null });
      const params = createParams();
      const helper = params.chatHelper.value!;
      (helper.message as any).clearedMessagesEvent = clearedMessagesEvent;
      const originalMessages = [{ id: 'm1', role: 'user', content: 'hi', status: 'complete' }];
      (helper.message.list as any).value = [...originalMessages];
      (helper.session.current as any).value = { sessionCode: 'session-1' };
      helper.agent.isChatting.value = true;

      const sender = useMessageSender(params);
      vi.mocked(params.chatBusinessManager.value!.steerMessage).mockRejectedValueOnce(new Error('steer failed'));
      const sending = sender.handleSendMessage('待重试改道', []);
      sender.userInput.value = '新草稿';
      await sending;
      expect(sender.failedSteers.value.map(item => item.content)).toEqual(['待重试改道']);

      // 模拟 clearMessages 乐观清空 list -> []，但随后 DELETE 接口失败并回滚恢复 list（未触发 clearedMessagesEvent）
      (helper.message.list as any).value = [];
      (helper.message.list as any).value = [...originalMessages];

      // 失败条目及其重试闭包必须保持完好
      expect(sender.failedSteers.value.map(item => item.content)).toEqual(['待重试改道']);

      // 真正删除成功后触发 clearedMessagesEvent 才清理
      clearedMessagesEvent.value = { seq: 1, sessionCode: 'session-1' };
      expect(sender.failedSteers.value).toEqual([]);
    });

    it('two real clearMessages calls while A is empty optimistically share one A event; failure keeps retry, success clears A', async () => {
      let rejectDelete!: (error: Error) => void;
      const batchDeleteMessages = vi.fn(
        () =>
          new Promise<void>((_resolve, reject) => {
            rejectDelete = reject;
          }),
      );
      const helper = createMockChatHelper();
      (helper.session.current as { value: { sessionCode: string } }).value = { sessionCode: 'session-A' };
      const realMessage = useMessage({
        http: { message: { batchDeleteMessages } },
        session: { current: helper.session.current },
      } as never);
      (helper as { message: unknown }).message = realMessage;
      helper.agent.isChatting.value = true;
      realMessage.list.value = [
        { id: 'a-1', messageId: 'ma-1', role: MessageRole.User, status: MessageStatus.Complete, content: 'A', sessionCode: 'session-A' },
      ];

      const params = createParams({ chatHelper: shallowRef(helper) });
      vi.mocked(params.chatBusinessManager.value!.steerMessage).mockRejectedValueOnce(new Error('steer failed'));
      const sender = useMessageSender(params);
      const sending = sender.handleSendMessage('待重试改道', []);
      sender.userInput.value = '草稿';
      await sending;
      expect(sender.failedSteers.value.map(item => item.content)).toEqual(['待重试改道']);

      const first = realMessage.clearMessages();
      const second = realMessage.clearMessages();
      expect(batchDeleteMessages).toHaveBeenCalledTimes(1);
      expect(sender.failedSteers.value.map(item => item.content)).toEqual(['待重试改道']);
      rejectDelete(new Error('delete failed'));
      await expect(first).rejects.toThrow('delete failed');
      await expect(second).rejects.toThrow('delete failed');
      expect(sender.failedSteers.value.map(item => item.content)).toEqual(['待重试改道']);
      expect(sender.failedSteers.value[0].retry).toEqual(expect.any(Function));

      batchDeleteMessages.mockResolvedValueOnce(undefined);
      await realMessage.clearMessages();
      expect(sender.failedSteers.value).toEqual([]);
    });

    it('B failed steer survives A clear settlement; subset-only success and ownerless clear leave failed steer intact', async () => {
      const batchDeleteMessages = vi.fn().mockResolvedValue(undefined);
      const helper = createMockChatHelper();
      (helper.session.current as { value: { sessionCode: string } }).value = { sessionCode: 'session-A' };
      const realMessage = useMessage({
        http: { message: { batchDeleteMessages } },
        session: { current: helper.session.current },
      } as never);
      (helper as { message: unknown }).message = realMessage;
      helper.agent.isChatting.value = true;
      realMessage.list.value = [
        { id: 'a-1', messageId: 'ma-1', role: MessageRole.User, status: MessageStatus.Complete, content: 'A', sessionCode: 'session-A' },
        { id: 'a-2', messageId: 'ma-2', role: MessageRole.Assistant, status: MessageStatus.Complete, content: 'reply', sessionCode: 'session-A' },
      ];

      const params = createParams({ chatHelper: shallowRef(helper) });
      vi.mocked(params.chatBusinessManager.value!.steerMessage).mockRejectedValue(new Error('steer failed'));
      const sender = useMessageSender(params);
      const sendingA = sender.handleSendMessage('A 失败', []);
      sender.userInput.value = '草稿';
      await sendingA;
      (helper.session.current as { value: { sessionCode: string } }).value = { sessionCode: 'session-B' };
      const sendingB = sender.handleSendMessage('B 失败', []);
      sender.userInput.value = '草稿 B';
      await sendingB;
      expect(sender.failedSteers.value.map(item => item.content)).toEqual(['B 失败']);

      (helper.session.current as { value: { sessionCode: string } }).value = { sessionCode: 'session-A' };
      await realMessage.clearMessages();
      (helper.session.current as { value: { sessionCode: string } }).value = { sessionCode: 'session-B' };
      expect(sender.failedSteers.value.map(item => item.content)).toEqual(['B 失败']);

      const helper2 = createMockChatHelper();
      (helper2.session.current as { value: { sessionCode: string } }).value = { sessionCode: 'session-A' };
      const realMessage2 = useMessage({
        http: { message: { batchDeleteMessages } },
        session: { current: helper2.session.current },
      } as never);
      (helper2 as { message: unknown }).message = realMessage2;
      (helper2.session.current as { value: { sessionCode: string } }).value = { sessionCode: 'session-A' };
      helper2.agent.isChatting.value = true;
      realMessage2.list.value = [
        { id: 'u1', messageId: 'm-u1', role: MessageRole.User, status: MessageStatus.Complete, content: 'u1', sessionCode: 'session-A' },
        { id: 'a1', messageId: 'm-a1', role: MessageRole.Assistant, status: MessageStatus.Complete, content: 'a1', sessionCode: 'session-A' },
      ];
      const params2 = createParams({ chatHelper: shallowRef(helper2) });
      vi.mocked(params2.chatBusinessManager.value!.steerMessage).mockRejectedValueOnce(new Error('steer failed'));
      const sender2 = useMessageSender(params2);
      const sending = sender2.handleSendMessage('子集失败改道', []);
      sender2.userInput.value = '草稿';
      await sending;
      await realMessage2.deleteMessages([realMessage2.list.value[0]]);
      expect(sender2.failedSteers.value.map(item => item.content)).toEqual(['子集失败改道']);

      realMessage2.list.value = [{ id: 'plain', role: MessageRole.User, status: MessageStatus.Complete, content: 'x' }];
      await realMessage2.clearMessages();
      expect(sender2.failedSteers.value.map(item => item.content)).toEqual(['子集失败改道']);
    });
  });
});
