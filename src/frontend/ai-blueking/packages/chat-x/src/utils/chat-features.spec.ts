/*
 * Tencent is pleased to support the open source community by making
 * 蓝鲸智云PaaS平台 (BlueKing PaaS) available.
 *
 * Copyright (C) 2021 THL A29 Limited, a Tencent company.  All rights reserved.
 *
 * 蓝鲸智云PaaS平台 (BlueKing PaaS) is licensed under the MIT License.
 */
import { describe, expect, it } from 'vitest';

import { RenderMode } from '../common/constants';
import { isMessageToolEnabled, resolveChatFeatures } from './chat-features';

describe('resolveChatFeatures', () => {
  it('省略配置和空配置使用相同默认值，两个实例的分项互不影响', () => {
    const first = resolveChatFeatures();
    const second = resolveChatFeatures({});
    expect(first).toEqual(second);
    expect(first).toMatchObject({
      sessionSteer: false,
      stopGeneration: true,
      fileUpload: false,
      messageCollapse: true,
      messageMinimap: true,
      sessionFork: true,
      messageShare: true,
      messageObservability: false,
    });
    first.messageDelete.user = false;
    first.messageFeedback.like = false;
    expect(second.messageDelete.user).toBe(true);
    expect(second.messageFeedback.like).toBe(true);
  });

  it('分项补全各自的缺省值，整体关闭会同时关闭两侧', () => {
    const config = Object.freeze({
      messageDelete: Object.freeze({ user: false }),
      messageFeedback: Object.freeze({ unlike: false }),
      messageCopy: false,
    });
    const resolved = resolveChatFeatures(config);
    expect(resolved.messageDelete).toEqual({ user: false, assistant: true });
    expect(resolved.messageFeedback).toEqual({ like: true, unlike: false });
    expect(isMessageToolEnabled(resolved, 'assistant', { id: 'like' })).toBe(true);
    expect(isMessageToolEnabled(resolved, 'assistant', { id: 'unlike' })).toBe(false);
    expect(resolved.messageCopy).toEqual({ user: false, assistant: false });
    expect(resolveChatFeatures(resolved)).toEqual(resolved);
  });

  it('调试模式禁止创建分支和分享，切回聊天后恢复业务配置', () => {
    const config = Object.freeze({ sessionFork: true, messageShare: true });
    const test = resolveChatFeatures(config, RenderMode.Test);
    expect(test).toMatchObject({ sessionFork: false, messageShare: false });
    expect(resolveChatFeatures(config, RenderMode.Chat)).toMatchObject(config);
  });

  it('内置按钮始终按操作和消息侧过滤，自定义多选不受内置分享开关影响', () => {
    const features = resolveChatFeatures({
      messageDelete: { assistant: false },
      messageShare: false,
      messageFeedback: false,
    });
    expect(isMessageToolEnabled(features, 'assistant', { id: 'delete' })).toBe(false);
    expect(isMessageToolEnabled(features, 'user', { id: 'delete' })).toBe(true);
    expect(isMessageToolEnabled(features, 'assistant', { id: 'like' })).toBe(false);
    expect(isMessageToolEnabled(features, 'assistant', { id: 'unlike' })).toBe(false);
    expect(isMessageToolEnabled(features, 'assistant', { id: 'share' })).toBe(false);
    expect(isMessageToolEnabled(features, 'assistant', { id: 'collect', triggerSelection: true })).toBe(true);
  });

  it('观测入口缺省关闭，开启后 more / copyRequestId / agentObservation 同时放开', () => {
    const closed = resolveChatFeatures();
    expect(closed.messageObservability).toBe(false);
    expect(isMessageToolEnabled(closed, 'assistant', { id: 'more' })).toBe(false);
    expect(isMessageToolEnabled(closed, 'assistant', { id: 'copyRequestId' })).toBe(false);
    expect(isMessageToolEnabled(closed, 'assistant', { id: 'agentObservation' })).toBe(false);

    const opened = resolveChatFeatures({ messageObservability: true });
    expect(isMessageToolEnabled(opened, 'assistant', { id: 'more' })).toBe(true);
    expect(isMessageToolEnabled(opened, 'assistant', { id: 'copyRequestId' })).toBe(true);
    expect(isMessageToolEnabled(opened, 'assistant', { id: 'agentObservation' })).toBe(true);
  });
});
