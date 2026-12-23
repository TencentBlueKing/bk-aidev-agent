/*
 * Tencent is pleased to support the open source community by making
 * 蓝鲸智云PaaS平台 (BlueKing PaaS) available.
 *
 * Copyright (C) 2021 THL A29 Limited, a Tencent company.  All rights reserved.
 *
 * 蓝鲸智云PaaS平台 (BlueKing PaaS) is licensed under the MIT License.
 */
import { describe, expect, it } from 'vitest';

import { isAgentCapabilityEnabled, isMsgObservabilityEnabled, isSessionSteerEnabled } from './capabilities';

describe('isSessionSteerEnabled', () => {
  it('uses the explicit sessionSteer boolean when present', () => {
    expect(isSessionSteerEnabled({ agentType: 'flow', capabilities: { sessionSteer: true } })).toBe(true);
    expect(isSessionSteerEnabled({ agentType: 'single', capabilities: { sessionSteer: false } })).toBe(false);
  });

  it('falls back to closing flow agents when sessionSteer is absent', () => {
    expect(isSessionSteerEnabled({ agentType: 'flow' })).toBe(false);
    expect(isSessionSteerEnabled({ agentType: 'single' })).toBe(true);
    expect(isSessionSteerEnabled({ agentType: 'flow', capabilities: {} })).toBe(false);
    expect(isSessionSteerEnabled(null)).toBe(true);
  });
});

describe('isAgentCapabilityEnabled', () => {
  it('defaults missing message capabilities to enabled', () => {
    expect(isAgentCapabilityEnabled(undefined, 'messageEdit')).toBe(true);
    expect(isAgentCapabilityEnabled({ capabilities: {} }, 'messageDelete')).toBe(true);
    expect(isAgentCapabilityEnabled({ capabilities: { messageRebuild: false } }, 'messageRebuild')).toBe(false);
    expect(isAgentCapabilityEnabled({ capabilities: { sessionFork: true } }, 'sessionFork')).toBe(true);
  });
});

describe('isMsgObservabilityEnabled', () => {
  it('defaults missing or non-true values to disabled', () => {
    expect(isMsgObservabilityEnabled(undefined)).toBe(false);
    expect(isMsgObservabilityEnabled(null)).toBe(false);
    expect(isMsgObservabilityEnabled({ capabilities: {} })).toBe(false);
    expect(isMsgObservabilityEnabled({ capabilities: { msgObservability: false } })).toBe(false);
  });

  it('enables only when msgObservability is true', () => {
    expect(isMsgObservabilityEnabled({ capabilities: { msgObservability: true } })).toBe(true);
  });
});
