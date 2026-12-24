/*
 * Tencent is pleased to support the open source community by making
 * 蓝鲸智云PaaS平台 (BlueKing PaaS) available.
 *
 * Copyright (C) 2021 THL A29 Limited, a Tencent company.  All rights reserved.
 *
 * 蓝鲸智云PaaS平台 (BlueKing PaaS) is licensed under the MIT License.
 */
import type { IAgentCapabilities, IAgentInfo } from './type';

export type AgentMessageCapability = 'messageDelete' | 'messageEdit' | 'messageRebuild' | 'sessionFork';

const isBoolean = (value: unknown): value is boolean => typeof value === 'boolean';

/** 明确给出 session_steer 时只看该值；缺失时 flow 关闭，其它类型开启。 */
export const isSessionSteerEnabled = (info?: IAgentInfo | null): boolean => {
  const sessionSteer = info?.capabilities?.sessionSteer;
  if (isBoolean(sessionSteer)) return sessionSteer;
  return info?.agentType !== 'flow';
};

/** 消息编辑、删除、重新生成和分支在字段缺失时视为开启。 */
export const isAgentCapabilityEnabled = (
  info: IAgentInfo | null | undefined,
  key: AgentMessageCapability,
): boolean => {
  const value = info?.capabilities?.[key];
  return isBoolean(value) ? value : true;
};

export const pickBooleanCapability = (value: unknown): boolean | undefined =>
  isBoolean(value) ? value : undefined;

/** 消息栏观测入口缺省关闭；仅 capabilities.msg_observability === true 时开启。 */
export const isMsgObservabilityEnabled = (info?: IAgentInfo | null): boolean =>
  info?.capabilities?.msgObservability === true;

export const transferAgentCapabilities = (raw: unknown): IAgentCapabilities | undefined => {
  if (!raw || typeof raw !== 'object' || Array.isArray(raw)) return undefined;
  const { session_steer, msg_edit, msg_delete, msg_rebuild, session_fork, msg_observability, ...rest } = raw as Record<
    string,
    unknown
  >;
  const capabilities: IAgentCapabilities = { ...rest };
  const sessionSteer = pickBooleanCapability(session_steer);
  const messageEdit = pickBooleanCapability(msg_edit);
  const messageDelete = pickBooleanCapability(msg_delete);
  const messageRebuild = pickBooleanCapability(msg_rebuild);
  const sessionFork = pickBooleanCapability(session_fork);
  const msgObservability = pickBooleanCapability(msg_observability);
  if (sessionSteer !== undefined) capabilities.sessionSteer = sessionSteer;
  if (messageEdit !== undefined) capabilities.messageEdit = messageEdit;
  if (messageDelete !== undefined) capabilities.messageDelete = messageDelete;
  if (messageRebuild !== undefined) capabilities.messageRebuild = messageRebuild;
  if (sessionFork !== undefined) capabilities.sessionFork = sessionFork;
  if (msgObservability !== undefined) capabilities.msgObservability = msgObservability;
  return capabilities;
};
