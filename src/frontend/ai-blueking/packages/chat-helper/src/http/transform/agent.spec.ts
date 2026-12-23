/*
 * Tencent is pleased to support the open source community by making
 * 蓝鲸智云PaaS平台 (BlueKing PaaS) available.
 *
 * Copyright (C) 2021 THL A29 Limited, a Tencent company.  All rights reserved.
 *
 * 蓝鲸智云PaaS平台 (BlueKing PaaS) is licensed under the MIT License.
 */
import { describe, expect, it } from 'vitest';

import type { IAgentInfoApi } from '../../agent/type';

import { transferAgentInfoApi2AgentInfo } from './agent';

describe('transferAgentInfoApi2AgentInfo', () => {
  it('maps agent_type to agentType', () => {
    const result = transferAgentInfoApi2AgentInfo({
      agent_name: '验证devops-skill',
      agent_type: 'claw',
    });
    expect(result.agentType).toBe('claw');
  });

  it('leaves agentType undefined when agent_type is absent', () => {
    const result = transferAgentInfoApi2AgentInfo({
      agent_name: '验证devops-skill',
    });
    expect(result.agentType).toBeUndefined();
  });

  it('maps agent_type single without special handling', () => {
    const result = transferAgentInfoApi2AgentInfo({
      agent_name: '验证devops-skill',
      agent_type: 'single',
    });
    expect(result.agentType).toBe('single');
  });

  it('maps agent_sdk_version to agentSdkVersion', () => {
    const result = transferAgentInfoApi2AgentInfo({
      agent_name: 'AIDEV助手',
      agent_sdk_version: '2.2.2rc17',
    });
    expect(result.agentSdkVersion).toBe('2.2.2rc17');
  });

  it('maps enable_word_selection_popup false to enableWordSelectionPopup', () => {
    const result = transferAgentInfoApi2AgentInfo({
      agent_name: 'AIDEV助手',
      conversation_settings: {
        enable_word_selection_popup: false,
      },
    });
    expect(result.conversationSettings?.enableWordSelectionPopup).toBe(false);
  });

  it('maps enable_word_selection_popup true to enableWordSelectionPopup', () => {
    const result = transferAgentInfoApi2AgentInfo({
      agent_name: 'AIDEV助手',
      conversation_settings: {
        enable_word_selection_popup: true,
      },
    });
    expect(result.conversationSettings?.enableWordSelectionPopup).toBe(true);
  });

  it('leaves enableWordSelectionPopup undefined when enable_word_selection_popup is absent', () => {
    const result = transferAgentInfoApi2AgentInfo({
      agent_name: 'AIDEV助手',
      conversation_settings: {
        enable_chat_session: true,
      },
    });
    expect(result.conversationSettings?.enableWordSelectionPopup).toBeUndefined();
  });

  it('maps capabilities object keys and keeps unused fields', () => {
    const result = transferAgentInfoApi2AgentInfo({
      agent_name: 'AIDEV助手',
      capabilities: {
        session_steer: false,
        msg_edit: true,
        msg_delete: true,
        msg_rebuild: false,
        session_fork: false,
        tool_approval: true,
        ask_user_question: false,
      },
    });
    expect(result.capabilities).toEqual({
      sessionSteer: false,
      messageEdit: true,
      messageDelete: true,
      messageRebuild: false,
      sessionFork: false,
      tool_approval: true,
      ask_user_question: false,
    });
  });

  it('maps msg_observability onto msgObservability and keeps it false when unset', () => {
    const enabled = transferAgentInfoApi2AgentInfo({
      agent_name: 'AIDEV助手',
      capabilities: { msg_observability: true },
    });
    expect(enabled.capabilities).toEqual({ msgObservability: true });

    const disabled = transferAgentInfoApi2AgentInfo({
      agent_name: 'AIDEV助手',
      capabilities: { msg_observability: false, session_steer: true },
    });
    expect(disabled.capabilities).toEqual({ msgObservability: false, sessionSteer: true });
  });

  it('omits capabilities when the payload is not an object', () => {
    const result = transferAgentInfoApi2AgentInfo({
      agent_name: 'AIDEV助手',
      capabilities: ['session_fork'] as unknown as IAgentInfoApi['capabilities'],
    });
    expect(result.capabilities).toBeUndefined();
  });

  it('leaves mapped capability keys undefined when they are absent from the object', () => {
    const result = transferAgentInfoApi2AgentInfo({
      agent_name: 'AIDEV助手',
      capabilities: { session_steer: true },
    });
    expect(result.capabilities).toEqual({ sessionSteer: true });
  });
});
