/*
 * Tencent is pleased to support the open source community by making
 * 蓝鲸智云PaaS平台 (BlueKing PaaS) available.
 *
 * Copyright (C) 2021 THL A29 Limited, a Tencent company.  All rights reserved.
 *
 * 蓝鲸智云PaaS平台 (BlueKing PaaS) is licensed under the MIT License.
 */

export interface ChatFeatures {
  /** 同时控制文件选择器、拖放、粘贴和历史消息编辑态的新增上传。 */
  fileUpload?: boolean;
  messageCollapse?: boolean;
  messageCopy?: MessageSides;

  messageDelete?: MessageSides;
  messageEdit?: boolean;
  messageFeedback?: boolean | { like?: boolean; unlike?: boolean };
  messageMinimap?: boolean;
  /** 消息栏观测入口（复制请求 ID / Agent 观测）。缺省关闭。 */
  messageObservability?: boolean;
  messageRebuild?: boolean;
  messageShare?: boolean;

  modelSelector?: boolean;
  /** 输入模板候选，不影响已有标签和其它资源。 */
  promptMenu?: boolean;
  /** 从本轮回复创建分支。已有分支回到来源会话的链接独立保留。 */
  sessionFork?: boolean;
  /** 生成期间追加引导，不影响停止操作。 */
  sessionSteer?: boolean;

  shortcuts?: boolean;
  stopGeneration?: boolean;
}

export type ChatInputFeatures = Pick<
  ChatFeatures,
  'fileUpload' | 'modelSelector' | 'promptMenu' | 'sessionSteer' | 'shortcuts' | 'stopGeneration'
>;

export type MessageContainerFeatures = Omit<ChatFeatures, 'messageMinimap' | 'modelSelector' | 'sessionSteer'>;

/** 布尔值同时控制两侧入口；分侧配置只影响入口位置，不改变一次操作的消息范围。 */
export type MessageSides = boolean | { assistant?: boolean; user?: boolean };
