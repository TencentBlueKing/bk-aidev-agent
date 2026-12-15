# 更新日志

## v3.2.1-beta.3

文档 npm 包打包调整：运行时不再安装 SDK。宿主可将 `ai-blueking-docs` 与任意版本的 `@blueking/ai-blueking` 并列安装；在线 Demo 仍为本文档发布时预构建的快照。

### 变更

- `ai-blueking-docs` 不再把 `@blueking/ai-blueking`、`@blueking/chat-x`、`@blueking/chat-helper`、`vue`、`bkui-vue`、`x-mavon-editor` 列为运行时依赖。这些包仅用于 VitePress Demo 构建；宿主无需对齐 SDK 版本。
- 文档站 Demo 依赖升级到 `3.2.0-beta.7`。

---

## v3.2.0-beta.7

v3.2.0-beta.7 配套 `@blueking/chat-helper` `3.2.0-beta.7`、`@blueking/chat-x` `3.2.0-beta.7`、`@blueking/ai-blueking` `3.2.0-beta.7`，`aidev-ai-blueking` `3.2.0b7`。文档站交互示例使用已发布的 `3.2.0-beta.7`。

### 新功能

- **Agent Steering（运行中改道）**（≥ v3.2.0-beta.7）：默认 `enableSteer: true`。生成中（`Streaming` / `Pending` / `Fetching`）输入框为空时右下角显示停止按钮；输入内容或添加附件后切换为发送按钮，点击或回车先在输入框上方 `SteerPendingList` 展示待插入列表（最多 5 行，超出滚动），待本轮收到 `RUN_STARTED` 后调用 `POST chat_steer/` 提交改道指令；正在监听的 `chat_completion` SSE 返回 `role: 'user'` 消息事件（`TEXT_MESSAGE_START` / `TEXT_MESSAGE_CHUNK`，支持 `CUSTOM run_input_status` 映射及 `CUSTOM steer_accepted` / `MESSAGES_SNAPSHOT` 兜底）后移出列表并插入用户消息；本轮收到终态事件（`RUN_FINISHED` / `RUN_ERROR`）即清空待插入列表（无需等 EOF）；返回 `409 STEER_RUN_ENDED` 时在无 HITL 门控前提下按 FIFO 顺序自动降级为新轮，降级启动期间的新提交与同批后续请求保持有序。其它失败不覆写已编辑或已增附件的草稿，无法安全回填的指令（含附件或 HITL 门控期间）保留为失败条目支持重试或移除（`Disabled` / HITL / `StopLoading` 下禁用重试；清空历史、删除会话或替换 helper 自动清理）。详见 [chat-helper SDK](/api/chat-helper/sdk#agent-模块) 与 [ChatBot](/api/ai-blueking/chatbot)

### 修复

- `agent_type` 为 `flow` 的流程化智能体不支持 Steering：即使开启 `enableSteer`，生成中也只显示停止按钮，不展示待插入/失败列表，不重试、不触发 409 降级；`single` / `claw` 等其它类型保持支持。
- 改道失败提示「发送失败」改用 BKUI 危险色 `#ea3636`。

### 说明

- 此前误升到 3.3 线发布的 `3.3.0-beta.1`（npm 四个包）与 `aidev-ai-blueking` `3.3.0b1`（PyPI）不再沿 3.3 线继续发版；本次回到 3.2.0-beta.x 发版线，`3.2.0-beta.7` / `3.2.0b7` 为包含上述能力的版本。

---

## v3.2.0

v3.2.0 配套 `@blueking/chat-x` `3.2.0-beta.2`、`@blueking/chat-helper` `3.2.0-beta.2`。文档站交互示例使用已发布的 `3.2.0-beta.2`。

### 新功能

- **悬浮球自定义大小与位置**：`nimbusSize` 除 `'small' | 'normal' | 'large'` 外支持像素直径（钳制 28–120）。新增 `nimbusPosition` 按视口边缘定位（`left` 优先于 `right`，`top` 优先于 `bottom`；偏移支持 px / `%`）。浮球仍只竖向拖拽，按水平中心自动左/右贴边最小化。详见 [UI 定制](/guide/core-features/ui-customization#nimbus-size-position)
- **分支会话（Fork）**（≥ v3.2.0）：AI 消息工具栏新增「新建分支会话」。`ChatBot` / `AIBlueking` 内置处理：`POST session/{session_code}/fork/`，body `{ content_id }`，新会话插入历史列表顶部并切换。分叉点为 `role: info` + `property.fork_info`，渲染「从其他会话中继续」分隔线；点击按 `source_session_code` 切回来源会话，来源已删除或请求失败时进入新会话欢迎页。`fork` **不**走 `agent-action`。隐藏：`:message-tools="[{ id: 'fork', hidden: true }]"`。详见 [分支会话](/guide/core-features/session-management#分支会话)
- **提问吸附置顶**（≥ v3.2.0）：聊天态下本轮用户提问在所在问答轮次内吸附置顶。分享态、多选态不吸附。无新增开关。详见 [聊天交互 · 提问吸附置顶](/guide/core-features/chat-interaction#提问吸附置顶)

### 优化

- **分叉点样式与吸顶阴影**：分隔线文案使用主题色；吸附提问底色为 `var(--ai-message-sticky-bg, #fff)`，宿主消息区背景不同时可覆盖
- **模型选择器箭头**：走查对齐设计稿

### 修复

- 产物侧栏「在对话中定位」滚到回答时，若同一轮用户提问正在吸附，滚动位置扣掉提问高度，回答开头不再被挡住
- 分享态（`RenderMode.Share`）分叉点不可点击；未传入 `onForkSourceClick` 时分隔线没有按钮语义

### 文档

- 更新 [会话管理](/guide/core-features/session-management)、[聊天交互](/guide/core-features/chat-interaction)、[UI 定制](/guide/core-features/ui-customization)、[AIBlueking 浮窗](/guide/integration-modes/aiblueking-floating)、[消息自定义渲染](/guide/core-features/custom-message-rendering)、[原子组件组装](/guide/integration-modes/atomic-composition)
- 更新 [ChatBot](/api/ai-blueking/chatbot)、[AIBlueking](/api/ai-blueking/aiblueking)、[业务管理器](/api/ai-blueking/managers)、[类型定义](/api/ai-blueking/types)、[chat-x 组件](/api/chat-x/components)、[chat-x 类型](/api/chat-x/types)、[chat-helper SDK](/api/chat-helper/sdk)、[FAQ](/faq)

### 升级建议

- 不需要分支会话：`:message-tools="[{ id: 'fork', hidden: true }]"`
- 自定义 `#message` 时用 `<MessageRender v-bind="slotProps" />` 或 `renderDefault()`，否则分叉点分隔线无法点击
- 原子组装要自己处理 `onAgentAction`（`tool.id === 'fork'`）和 `onForkSourceClick`
- 宿主消息区不是白底时，覆盖 `--ai-message-sticky-bg`

---

## v3.1.1

v3.1.1 配套 `@blueking/chat-x` `3.1.2-beta.2`、`@blueking/chat-helper` `3.1.0`。文档站交互示例使用已发布的 `3.1.1`。

### 优化

- **思考档位「关闭」回显「关闭思考」**（≥ v3.1.1）：触发器和当前模型选项在档位为 `none` 时固定显示「关闭思考」（英文 Thinking Off），不再直接拼接口展示名「关闭」；其余档位仍用接口下发的 `value`。模型不支持思考深度时不回显。详见 [模型选择 · 思考深度](/guide/core-features/model-selection#思考深度)
- **侧栏打开时保住主聊天区最小宽度**（≥ v3.1.1）：`ChatContainer` 的 `resizeProps.mainMin` 默认 400。浮窗另有 `minWidth`（默认 400）：侧栏打开后浮窗下限 = `minWidth` + 当前侧栏宽度；同时传了 `mainMin` 时以 `mainMin` 为准。视口放不下时才允许主栏小于该值。详见 [AIBlueking 浮窗模式](/guide/integration-modes/aiblueking-floating#主聊天区最小宽度)
- **浮层内提示不再被挡住**（≥ v3.1.1）：`AIBlueking` 在浮窗内提供 toast 挂载点，复制成功、附件校验等提示挂进浮层。chat-x 通过 `useToastContainerProvider` 接收容器，不再感知 AIBlueking 浮层。原子组装若把对话放进更高层级的浮层，需要自行注入。详见 [原子组件组装 · 浮层内的提示](/guide/integration-modes/atomic-composition#浮层内的提示)

### 变更

- **模型选择器下拉默认向下展开**：默认 `placement` 由 `top-end` 改为 `bottom-end`，下方空间不足时自动翻转到上方。接入方通过 `tippyOptions.placement`（经 `ChatContainer` 时为 `commonTippyOptions.placement`）指定的方向仍优先生效。详见 [模型选择 · 下拉方向](/guide/core-features/model-selection#下拉方向)

### 修复

- 内容生成中消息工具栏的复制按钮保持可用，可复制已输出内容；其余按钮在 `disabled` 态仍不可点。详见 [UI 定制 · 消息工具栏](/guide/core-features/ui-customization#消息工具栏扩展messagetools--updatetools)
- 消息定位器预览气泡圆角与阴影对齐设计稿

### 文档

- 更新 [模型选择](/guide/core-features/model-selection)、[UI 定制](/guide/core-features/ui-customization)、[AIBlueking 浮窗模式](/guide/integration-modes/aiblueking-floating)、[原子组件组装](/guide/integration-modes/atomic-composition)
- 更新 [ChatBot](/api/ai-blueking/chatbot)、[AIBlueking](/api/ai-blueking/aiblueking)、[类型定义](/api/ai-blueking/types)、[chat-x 组件](/api/chat-x/components)、[FAQ](/faq)

### 升级建议

- 若以前依赖模型选择器默认向上展开、又没有传 `placement`，升级后会先向下开；需要固定方向时传入 `tippyOptions.placement`
- 浮窗展开侧栏后主栏被挤窄：调 `minWidth` 或 `resizeProps.mainMin`
- 自建高层级浮层时，用 `useToastContainerProvider` 把提示挂进自己的层叠上下文；`AIBlueking` / 嵌入式 `ChatBot` 无需改动

---

## v3.1.0

v3.1.0 正式版整合 3.1.0-beta.1 至 beta.10 的功能与修复。配套 `@blueking/chat-x` `3.1.0`、`@blueking/chat-helper` `3.1.0`。文档站交互示例使用已发布的 `3.1.0`。

### 新功能

- **消息顶层折叠可关闭**（`enableMessageCollapse`）：`AIBlueking` / `ChatBot` 透传 chat-x `ChatContainer`。默认 `true`，终态折叠本轮过程消息并展示过程状态栏（处理中 / 已完成 / 失败 / 已停止 / 已禁用及耗时）。设为 `false` 后完整展示每组消息，并隐藏整个过程状态栏；工具栏和消息内部的折叠不变。分享模式同样遵循此配置。详见 [聊天交互 · 消息折叠](/guide/core-features/chat-interaction#消息折叠)
- **模型描述气泡**：模型 `description` 去空白后非空时，选项悬停约 300ms 后用气泡展示纯文本，不再用原生 `title`。详见 [模型选择 · 模型描述](/guide/core-features/model-selection#模型描述)
- **`setInputContent` 写入标签**：`ChatBot` / `AIBlueking` 可用一份 `TagSchema` 整篇替换输入框，标签显示为芯片，不发送。自定义 `data.type` 必须由自己的 Agent 解析；官方 Agent 遇到不认识的类型会报 `docSchema tag type 非法`。详见 [写入输入框标签](/demos/set-input-content)
- **思考深度**（≥ v3.1.0）：模型 `property.reasoning.supported_efforts` 非空时，在选项 hover 卡片里调节。进入会话用详情 `effective_reasoning_effort` 回显；切换档位单独写会话；每轮 `chat_completion` 带当前档。详见 [模型选择 · 思考深度](/guide/core-features/model-selection#思考深度)
- **消息定位器**（≥ v3.1.0）：`ChatContainer` 默认在主栏左侧挂定位器（`enableMessageMinimap`，默认 `true`）。提问超过 4 条且未替换默认消息列表时出现；hover 预览问答，点击只滚动消息列表。`ChatBot` / `AIBlueking` 走默认开启，没有单独开关。详见 [聊天交互 · 消息定位器](/guide/core-features/chat-interaction#消息定位器)

### 优化

- **停止生成立即生效**：点击停止后前端立即封口，后续流式内容不再写入界面，不再等后端真正停下。有助手正文时过程状态栏为「已停止」；尾段没有助手正文时补一条「用户已取消」，过程状态栏为「失败」。同会话下一轮生成会先等停止请求落定（等待期间可再次停止取消）。刷新后内容仍以服务端历史为准，可能比点击瞬间更长。详见 [聊天交互 · 停止生成](/guide/core-features/chat-interaction#停止生成)
- **思考块支持停止态**：停止生成时正在进行的思考显示「思考已停止」，不再停留在「思考中」
- **删除助手回复会清掉整轮**：从对应的用户消息起，直到下一条用户消息之前（含未进工具栏分组的 tool 消息）一并删除。对不上唯一一轮时放弃删除，避免删错。接口仍只提交用户消息 id。详见 [原子组件组装](/guide/integration-modes/atomic-composition#工具栏回调)
- **上传**：附件按钮常驻，不跟随 `support_vision`。单文件须严格小于 20MB。取消待发送附件时 ChatBot 会删除远端文件
- **模型列表请求合并**：初始化时合并重复的 `GET llms/`
- **模型描述卡片**：出现在列表上方时划过中间项不再立刻关闭；键盘滚动后再展示；思考深度滑块即时选中

### 修复

- 消息定位器与消息列表共用可见分组过滤；定位器遮罩按消息正文判断
- `#message` 插槽作用域补齐用户消息工具回调，并提供 `renderDefault`

### 变更

- **侧栏内建「执行情况」Tab 已下线**（chat-x 3.0.0）：常驻默认 Tab 改为「文件产物」。`executionTabVisible` 仍留在 `ChatBot` / `AIBlueking` 类型上，但 `ChatContainer` 已不读取，设置后没有效果。`useMessageGroup` 不再返回 `executionGroups`，也不再接收 `keyword`。对话流里的执行统计、失败节点重试 / 跳过仍在。详见 [侧栏 Tab 自定义渲染](/guide/core-features/side-render-customization#execution-tab-visible)、[FAQ](/faq#为什么-executiontabvisible-不生效)

### 文档

- 更新 [聊天交互](/guide/core-features/chat-interaction)、[模型选择](/guide/core-features/model-selection)、[消息自定义渲染](/guide/core-features/custom-message-rendering)、[侧栏 Tab 自定义渲染](/guide/core-features/side-render-customization)、[原子组件组装](/guide/integration-modes/atomic-composition)
- 更新 [ChatBot](/api/ai-blueking/chatbot)、[AIBlueking](/api/ai-blueking/aiblueking)、[业务管理器](/api/ai-blueking/managers)、[类型定义](/api/ai-blueking/types)、[chat-x 组件](/api/chat-x/components)、[chat-helper SDK](/api/chat-helper/sdk)、[FAQ](/faq)

### 升级建议

- 自定义 `#message` 时可用 `renderDefault()` 回退默认渲染，并用 `onAction` / `onInputConfirm` 接用户消息工具栏
- 原子组装要关掉定位器：给 `ChatContainer` 传 `:enable-message-minimap="false"`。`ChatBot` / `AIBlueking` 没有这个 prop，默认开启
- 思考深度：每轮 `agent.chat` 第 7 个参数传当前档；不要和 `model` 写在同一次会话更新里

---

## v2.4.1

### 修复

- **`enableChatSession` 只隐藏入口**（≥ v2.4.1）：宿主 prop 或 info `conversationSettings.enableChatSession` 为 `false` 时，只隐藏 Header 历史 / 新建会话入口，不再拦截 `createSession` / `loadRecentSession`。调试页带 `alwaysCreateNewSession` 时初始化仍会建立当前会话。详见 [会话管理](/guide/core-features/session-management#历史会话开关)、[FAQ](/faq#如何关闭多会话或划词弹窗为什么设了-prop-还不生效)

### 文档

- 更新 [会话管理](/guide/core-features/session-management)、[AIBlueking 浮窗模式](/guide/integration-modes/aiblueking-floating)、[AIBlueking API](/api/ai-blueking/aiblueking)、[类型定义](/api/ai-blueking/types)、[FAQ](/faq)

---

## v2.4.0

配套 `@blueking/chat-x` `2.4.0`、`@blueking/chat-helper` `2.4.0`。ChatBot / AIBlueking 仍保留 `prompts` / `resources`（ChatBot 另有 `skills`），内部映射为 `menuSources`。

### 变更

- **输入菜单统一**（≥ v2.4.0）：`/` Skill·MCP·工具，`@` 知识库·产物，`\` Prompt，`+` 全部分组。Prompt 触发符是 `\` 不是 `/`。
- **资源引用协议**（≥ v2.4.0）：发送写 `property.docSchema`（与 `extra` 同级），**不再发送** `extra.resources`。无标签的纯文本不带 `docSchema`。上传文件额外补 `artifact` 标签。详见 [提示词与资源](/guide/core-features/prompts)
- **宿主零改动**：`prompts` 仍是 `string[]`；`AIBlueking` 不新增 `skills`。类型改为本地 `IHostResourceItem` / `IHostSkillItem`（旧字段形状）。

### 文档

- 更新 [提示词与资源](/guide/core-features/prompts)、[ChatBot API](/api/ai-blueking/chatbot)、[AIBlueking API](/api/ai-blueking/aiblueking)、[类型定义](/api/ai-blueking/types)、[chat-x 组件](/api/chat-x/components)

---

## v2.2.4

v2.2.4 正式版整合 2.2.4-beta.1 至 beta.10 的功能与修复。配套 `@blueking/chat-x` `0.0.51`、`@blueking/chat-helper` `0.0.12`。

### 新功能

- **Header `#headerActions` 插槽**（≥ v2.2.4）：仅 `AIBlueking`。插在右侧工具栏内（历史/转人工之后、压缩/关闭之前），用于自定义图标按钮；与 `showHistoryIcon` 独立。详见 [UI 定制](/guide/core-features/ui-customization#headerleft--headeractions-自定义-header)
- **通用文件附件**（≥ v2.2.4）：输入区与消息态支持图片 / 文档 / 文本 / 代码；一次可多选，待发送上限 9。系统选择框带 `accept` 过滤，拖拽 / 粘贴仍会再按扩展名校验。默认走 `pv_files/upload`（旧 agent SDK 仍逐个 `upload/{fileName}/`）。详见 [聊天交互 · 文件上传](/guide/core-features/chat-interaction#文件上传)
- **Claw 协作智能体工具栏**（≥ v2.2.4）：`agent_type: 'claw'` 时自动隐藏用户消息的编辑/删除，以及 AI 消息的重新生成与删除。详见 [UI 定制](/guide/core-features/ui-customization#消息工具栏扩展messagetools--updatetools)
- **动态输入框 placeholder**（≥ v2.2.4）：未传 `placeholder` 时按是否有 Skill / Prompt / 资源生成换行提示；显式传入（含空字符串）不改写。详见 [UI 定制 · placeholder](/guide/core-features/ui-customization#placeholder-输入框占位符)

### 优化

- **chat_completion `stream_mode`**：新开对话默认 `start`；刷新 / 切会话 / 静默重连走 `attach`，只接管已有流，避免误开新生产者。ChatBot / AIBlueking 无新 Props。详见 [chat-helper SDK · stream_mode](/api/chat-helper/sdk#stream-mode)
- **会话开关与划词弹窗跟随 info**：`enableChatSession` / `enablePopup` 与 `conversationSettings.enableChatSession` / `enableWordSelectionPopup` 联动，宿主或智能体任一为 `false` 则关闭。shortcut 为空时划词弹窗回退「问问小鲸」
- **浮窗侧栏收起位置**：右侧空间不足时展开仍先左移再扩宽；收起回到**挪窗前**的位置。右侧空间充足时仍只扩宽/缩宽。展开后若用户手动拖动或缩放浮窗，收起只缩宽、不自动挪窗。详见 [AIBlueking 浮窗模式](/guide/integration-modes/aiblueking-floating)
- **侧栏执行情况面板**：不展示 FlowAgent 节点「重试 / 跳过」（对话流内仍展示）。详见 [侧栏 Tab 自定义渲染](/guide/core-features/side-render-customization)
- **ToolCall 按类型区分前缀**：调用工具 / 调用 MCP / 读取 Skill
- 新建会话时清除输入框引用内容
- 输入框最大高度 280px、未激活灰色边框、容器底距 16px；small/normal 主题下上传按钮与工具栏尺寸对齐
- 文件产物 Tab 图标改为设计稿线性文档；引用条 hover 色

### 修复

- 侧栏展开时顶栏分割线贯穿全宽
- 生产环境输入框 focus 渐变描边被蓝色铺满
- Tippy 浮层 `appendTo` 默认值导致遮挡（可用 `messageToolsTippyOptions` 覆盖）
- 批量上传重复提示；空 / 缺省 `agent_sdk_version` 分流到 `pv_files`

### 文档

- 更新 [UI 定制](/guide/core-features/ui-customization) Header 插槽、Claw、placeholder
- 更新 [聊天交互](/guide/core-features/chat-interaction#文件上传) 文件上传、[刷新 / 切会话续流](/guide/core-features/chat-interaction#刷新--切会话续流)
- 更新 [内容引用](/guide/core-features/content-referencing)、[AIBlueking 浮窗模式](/guide/integration-modes/aiblueking-floating)
- 更新 [chat-helper SDK](/api/chat-helper/sdk#stream-mode)、[StreamMode](/api/chat-helper/types#streammode)、[chat-x ChatInput](/api/chat-x/components#chatinput)

### 升级建议

- 自定义 `streamRequest` 时，续流请传 `stream_mode: "attach"`，不要用 `last_message_id` 推断语义
- 关闭多会话或划词弹窗：宿主 prop 与智能体 info **任一为 `false` 即关闭**
- 原子组装 `ChatInput` 时，`onUpload` 现为 `(files: File[]) => Promise<...>`，一次多选只回调一次
- 需要在 Header 加自定义图标时使用 `#headerActions`，不要改 `showHistoryIcon` 语义

---

## v2.2.3

v2.2.3 正式版整合 2.2.3-dev 与 2.2.3-beta.3 的功能与修复。配套 `@blueking/chat-x` `0.0.49-beta.12`、`@blueking/chat-helper` `0.0.12-beta.24`。

### 新功能

- **消息时间展示**（≥ v2.2.3）：用户消息与 AI 回复在工具栏旁展示创建时间。历史消息取 `session_contents.created_at`；本轮流式在 `RUN_FINISHED.timestamp` 转成 ISO 后写入。四档格式：今天 `12:00`、昨天 `昨天 12:00`、今年内 `3-12 12:00`、跨年 `2025-3-12 12:00`。`AIBlueking` / `ChatBot` / `ChatContainer` 新增 `timezone`（IANA 名，如 `Asia/Shanghai`），未配置时按浏览器时区。详见 [聊天交互 · 消息时间展示](/guide/core-features/chat-interaction#消息时间展示)

### 优化

- **浮窗右侧侧栏新 UI**：展开侧栏时先腾出右侧空间再扩宽面板（两阶段动画）；`AIHeader` 提供展开/收起开关（`showAsideToggle`）。空会话欢迎态也可打开侧栏，「文件产物」Tab 常驻，无数据时展示空态
- 欢迎区顶距只作用在主栏，避免空态展开侧栏时主栏与侧栏错位
- 修正会话分享勾选框与消息首行的垂直对齐

### 文档

- 补充 [聊天交互](/guide/core-features/chat-interaction#消息时间展示) 消息时间与时区说明
- 更新 [UI 定制](/guide/core-features/ui-customization#字号与消息时间)、[AIBlueking 浮窗模式](/guide/integration-modes/aiblueking-floating) 侧栏开关与扩宽行为
- 更新 [chat-x UI 组件](/api/chat-x/components#messagetime) `MessageTime` API

### 升级建议

- 需要统一时区时传入 `timezone="Asia/Shanghai"`；不传则跟随浏览器时区
- 嵌入式 `ChatBot` 仍须业务 Header 绑定 `v-model:asideCollapsed`（与 2.2.2 一致）

---

## v2.2.2

v2.2.2 正式版整合了未对外发布的 2.2.1-beta 与 2.2.2-beta.1 至 beta.11 的功能与修复。

### 新功能

- **模型选择（Model Select）**（≥ v2.2.2）：`ChatBot` / `AIBlueking` 新增 `enableModelSelect`（默认 `true`）与 `models` prop；初始化并行拉取 `GET llms/`，列表非空时展示 ModelSelector。抽出 `ModelSelectionManager`：切换历史会话时用 `session.model` 同步选中，用户切换模型会写回当前会话；新建会话统一经 `resolveModelForSession` 写入合法 `model`。发送时 `chat_completion` 携带 `llm_code`。详见 [模型选择](/guide/core-features/model-selection)
- **文件产物预览 / 下载**（≥ v2.2.2）：AI 回复中的文件卡片可打开侧栏「文件产物」Tab；`AIBlueking` / `ChatBot` 已接入 `onArtifactClick`，点击时经 `pv_files/download_url` 取链后预览或下载
- **字号主题 `size`**（≥ v2.2.2）：`AIBlueking` / `ChatBot` 透传 `size`（`'small'` 12px / `'normal'` 14px）至 `ChatContainer`
- **自动重命名 `rename` 事件**（≥ v2.2.2）：首条消息后 AI 自动重命名成功时对外抛出 `@rename(newName, sessionCode)`，与手动改名一致

### 优化

- 附件按钮跟随选中模型 `property.support_vision`（快捷指令 `supportUpload.vision` 优先）
- 切换会话时消息列表瞬时贴底，避免长距离平滑滚动
- 停止生成改为请求 stop 接口、不 abort SSE；加固非用户路径误触发 `stopChat`
- 会话重命名补充 `session_name` 参数

### 修复

- `executionTabVisible` 未传时与 `ChatContainer` 对齐为默认 `true`（Vue boolean 缺省会被收成 `false`）
- `ask-user-question` 自由文本作答不再伪造 `others` 答案
- 修复 `chat_completion` 报错未弹出提示的问题
- 兼容 `MessageStatus.completed`，并校准输入区控件尺寸样式

### 变更

- **侧栏固定右侧**：`ChatBot` / `AIBlueking` 已移除 `placement`；折叠态由 `v-model:asideCollapsed` 驱动。浮窗由 `AIHeader` 提供开关；嵌入式 ChatBot 须业务方自行实现 Header（会话名称 + 展开/收起）

### 文档

- 补充嵌入模式业务 Header 说明：[ChatBot 页面嵌入](/guide/integration-modes/chatbot-embedded#业务-header会话名称--侧栏开关)、[自定义会话列表](/guide/advanced-usage/external-session-list)、[侧栏 Tab 自定义渲染](/guide/core-features/side-render-customization)

### 升级建议

- 从 **v2.2.0** 升级时注意新增模型选择：默认开启，选中态跟随 `session.model` 并写回当前会话
- 嵌入式 `ChatBot` 不要再传 `placement`；工作台类页面请自建 Header 并绑定 `v-model:asideCollapsed`
- 详细 API 见 [模型选择](/guide/core-features/model-selection)、[AIBlueking Props](/api/ai-blueking/aiblueking)、[ChatBot Props](/api/ai-blueking/chatbot)

---

## v2.2.0

### 新功能

- **「执行情况」Tab 显隐配置**（≥ v2.2.0-beta.11）：`ChatBot` / `AIBlueking` 新增 `executionTabVisible` prop（缺省 `true`），可将默认的「执行情况」Tab 从侧栏 Tab 栏隐藏。该 Tab 始终存在、不可关闭、`order` 固定 `0`；置 `false` 时若其为当前选中项会自动切到首个可见 Tab，详见 [侧栏 Tab 自定义渲染 · 执行情况 Tab 显隐](/guide/core-features/side-render-customization#execution-tab-visible)

## v2.1.4

v2.1.4 正式版整合了 beta.2 至 beta.25 的所有功能与修复，以下是面向用户的核心更新摘要。

### 新功能

- **消息自定义渲染**（≥ v2.1.4-beta.2）：支持在 AI 对话中嵌入自定义组件（图表、iframe、表单等），通过 `parseCustomBlocks` 解析 `custom-component` 代码块，详见 [消息自定义渲染](/guide/core-features/custom-message-rendering)
- **蓝鲸行内富文本**（≥ v2.1.4-beta.6）：AI 消息支持 `::bk{属性}正文:/bk::` 语法渲染颜色、加粗、背景色、字号等样式，无需开启 HTML 解析，详见 [蓝鲸行内富文本](/guide/core-features/markdown-inline-style)
- **侧栏 Tab 自定义渲染**（≥ v2.1.4-beta.7）：`ChatBot` / `AIBlueking` 支持 `getSideRenderComponent`、`getSideTabRenderComponent`、`onCustomTabChange`，用于自定义 FlowAgent 节点详情等内容区与 Tab 标签
- **Standalone 非 Vue 宿主集成**（≥ v2.1.4-beta.8）：新增 `@blueking/ai-blueking/standalone` 子入口，内联 Vue 3 runtime，供 React、Angular、纯 HTML 等非 Vue 宿主通过 `mountAIBlueking`、`mountChatBot` 挂载小鲸，详见 [Standalone 非 Vue 宿主集成](/guide/integration-modes/standalone-bundle)
- **`requestOptions` 响应式增强**（≥ v2.1.4-beta.8）：`headers` / `data` 支持普通对象、函数、`ref`、`computed`；外层 `requestOptions` 可为 `ref` / `computed`，切换 token 或租户无需重建组件
- **`requestOptions.context` 业务上下文**（≥ v2.1.4-beta.15）：新增 `context` 字段，支持将业务上下文自动合并到消息的 `property.extra.context`，详见 [自定义请求](/guide/advanced-usage/custom-requests)
- **`ChatBot.whenReady()` / `isReady`**（≥ v2.1.4-beta.13）：独立嵌入场景下，`await chatBotRef.whenReady()` 在初始化完成后 resolve；`isReady` 为只读响应式状态
- **`updateAgentInfo` 方法**（≥ v2.1.4-beta.14）：可主动刷新 agent 信息并自动同步 shortcuts 等内部状态
- **错误处理增强**（≥ v2.1.4-beta.25）：新增 `reportSdkError` 方法、`errorToast` prop、`ignoreErrors` prop，支持更灵活的错误控制

### 优化

- **`show()` 会话就绪 Promise**（≥ v2.1.4-beta.9）：`await show()` 在 `sessionList` 加载完成后 resolve，面板仍立即打开
- **HTTP 错误统一处理**（≥ v2.1.4-beta.25）：`@blueking/chat-helper` 的 `FetchClient` 新增 `onError` 全局错误处理器
- **`sdk-error` 事件增强**（≥ v2.1.4-beta.25）：payload 新增 `source` 和 `action` 字段，便于区分错误类型

### 修复

- **中文文件名上传**（≥ v2.1.4-beta.25）：修复上传包含中文等非 ASCII 字符的图片时编码失败的问题
- **会话初始化幂等**（≥ v2.1.4-beta.20）：修复 `AIBlueking` 在 `v-show` 隐藏挂载后再次调用 `show()` 时可能重复初始化的问题
- **空会话切换优化**（≥ v2.1.4-beta.20）：空会话切换时跳过历史消息加载

### 升级建议

- 若业务方使用 `^2.1.4-beta.12` 等 semver 范围，建议锁定明确版本号或升级到 **2.1.4**
- 详细变更记录请参考下方各 beta 版本说明

---

## v2.1.4-beta.25

### 新功能

- **`reportSdkError` 方法**（**≥ v2.1.4-beta.25**）：`AIBlueking` 暴露 `reportSdkError(options)` 方法，供业务方在自定义拦截器或扩展逻辑中统一上报错误；自动触发 `sdk-error` 事件并可选弹出 toast，同一 Error 实例去重避免重复上报
- **`errorToast` prop**（**≥ v2.1.4-beta.25**）：接口错误时是否自动弹出 Message 提示，默认 `true`；设为 `false` 可自行通过 `sdk-error` 事件处理
- **`ignoreErrors` prop**（**≥ v2.1.4-beta.25**）：忽略的接口错误 URL 模式（字符串包含匹配或正则），匹配的接口错误不会弹出 toast

### 优化

- **HTTP 错误统一处理**（**≥ v2.1.4-beta.25**）：`@blueking/chat-helper` 的 `FetchClient` 新增 `onError` 全局错误处理器，所有 HTTP 错误（普通请求与 SSE 流）均经过统一分发；支持 `ignoreErrors` 配置跳过特定 URL 模式的错误处理，便于业务方自定义错误展示（如 toast、日志上报）
- **`sdk-error` 事件增强**（**≥ v2.1.4-beta.25**）：payload 新增 `source`（错误来源：`http` / `protocol` / `business`）和 `action`（可选业务动作标识），便于业务方区分错误类型并做差异化处理

### 修复

- **中文文件名上传**（**≥ v2.1.4-beta.25**）：修复上传包含中文等非 ASCII 字符的图片时，因 URL path 或 `Content-Disposition` 编码失败导致上传报错的问题。上传接口现在使用 ASCII 安全的随机文件名（保留原扩展名），原始文件名仍作为展示名传递给消息组件

---

## v2.1.4-beta.20

### 修复

- **会话初始化幂等**（**≥ v2.1.4-beta.20**）：修复 `AIBlueking` 在 `v-show` 隐藏挂载后再次调用 `show()` 时，可能重复初始化当前空会话的问题。新建空会话后不再额外请求 `session/{code}/` 会话详情，已有当前会话时也不会重复执行最近会话加载，避免部分后端返回“GET 不被允许”并导致后续消息发送中断。
- **空会话切换优化**：当最近会话或 `initialSessionCode` 对应会话明确为空（`sessionContentCount === 0`）时，切换会话会跳过历史消息加载；未返回 `sessionContentCount` 的旧接口仍保持原有加载行为。

### 升级建议

- 若业务方使用 `^2.1.4-beta.12` 等 semver 范围，可能解析到 `2.1.4-dev.*` 等非预期版本，建议锁定明确版本号或升级到 **2.1.4-beta.20**。

---

## v2.1.4-beta.15

### 新功能

- **`requestOptions.context`**（**≥ v2.1.4-beta.15**）：`requestOptions` 新增 `context` 字段，支持将业务上下文（如表单数据、用户信息）自动合并到消息的 `property.extra.context`。支持两种输入格式：
  - `Record<string, unknown>`：简单 KV，自动转换为结构化条目
  - `Array<Record<string, unknown>>`：数组，已有 `__key` 的结构化条目直接透传，简单 KV 自动转换
- `context` 同样支持 `MaybeRequestValue`（普通对象、零参函数、`ref`、`computed`），与 `headers` / `data` 一致
- 普通消息发送（`doSendMessage`）与快捷指令确认（`handleUserShortcutConfirm`）均自动合并 `context`；key 冲突时 `requestOptions.context` 覆盖快捷指令同名条目

### 文档

- 更新 [自定义请求](/guide/advanced-usage/custom-requests) 新增 `context` 用法与合并策略说明
- 更新 [类型定义](/api/ai-blueking/types) `IRequestOptions` 接口增加 `context` 字段

---

## v2.1.4-beta.14

### 新功能

- **`updateAgentInfo` 方法**（**≥ v2.1.4-beta.14**）：`ChatBot` / `AIBlueking` 均暴露 `updateAgentInfo()`，可主动刷新 agent 信息并自动同步 shortcuts 等内部状态；返回 `Promise<IAgentInfo | null>`

### 文档

- 更新 [ChatBot API](/api/ai-blueking/chatbot)、[AIBlueking API](/api/ai-blueking/aiblueking)、[类型定义](/api/ai-blueking/types)、[编程式控制](/guide/advanced-usage/programmatic-control)

---

## v2.1.4-beta.13

### 新功能

- **`ChatBot.whenReady()` / `isReady`**（**≥ v2.1.4-beta.13**）：独立嵌入场景下，`await chatBotRef.whenReady()` 在 `getAgentInfo`、`getSessions` 与 `loadRecentSession` 完成后 resolve，语义对齐 `AIBlueking` 的 `show()` / `ensureSessionReady`；`isReady` 为只读响应式状态。集成模式（传入 `chatHelper`）下 `whenReady` 立即 resolve，会话就绪仍由父级 bootstrap 或 `show()` 保证
- **`url` / `chatHelper` 变更重初始化**：进行中的 `whenReady()` 以 `ChatBotInitStaleError` reject，需重新 `await whenReady()`

### 文档

- 更新 [ChatBot API](/api/ai-blueking/chatbot)、[类型定义](/api/ai-blueking/types)、[编程式控制](/guide/advanced-usage/programmatic-control)、[会话管理](/guide/core-features/session-management) 与 [常见问题](/faq)

---

## v2.1.4-beta.9

### 优化

- **`show()` 会话就绪 Promise**：`await show()` 在 `sessionList` 加载完成后 resolve；`loadRecentSessionOnMount` 为 `true` 时还会等待最近会话选定或创建完成。面板仍立即打开，初始化在后台进行；失败时 Promise reject，并触发 `sdk-error`（`apiName: 'init'`）
- **`requestOptions` 响应式落地**：`headers` / `data` 支持普通对象、零参函数、`ref`、`computed`；外层 `requestOptions` 可为 `MaybeRefOrGetter`（`AIBlueking` / `ChatBot` / `useChatBootstrap`），整体替换后后续请求自动生效，切换 token 或租户无需重建组件
- **`data` 按 HTTP 方法分流**：POST/PUT/PATCH/DELETE 合并进 body；GET/HEAD/OPTIONS 合并进 query（`params`）；body 为 FormData / Blob 等非 plain object 时跳过合并并输出警告
- **`@blueking/chat-helper`**：新增 `resolveRequestValue`、`MaybeRequestValue` 类型，在 `requestData` 拦截器层统一解析
- **`useChatBootstrap` 初始化并发**：`initialize()` 复用进行中的 Promise；`retry` / `updateConfig` 使用 `initGeneration` 丢弃过期初始化结果，避免 URL 切换后旧请求写回 `READY` 状态

### 文档

- 更新 [编程式控制](/guide/advanced-usage/programmatic-control)、[会话管理](/guide/core-features/session-management)、[AIBlueking 浮窗模式](/guide/integration-modes/aiblueking-floating)
- 更新 [自定义请求](/guide/advanced-usage/custom-requests)、[ChatBot](/api/ai-blueking/chatbot)、[AIBlueking](/api/ai-blueking/aiblueking)、[类型定义](/api/ai-blueking/types) 与 [chat-helper 类型](/api/chat-helper/types)

---

## v2.1.4-beta.8

### 新功能

- **`requestOptions` 响应式增强**：`headers` / `data` 支持普通对象、函数、`ref`、`computed`；外层 `requestOptions` 也可为 `ref` / `computed`，替换后后续请求自动生效。`data` 对 POST/PUT/PATCH/DELETE 写入 body，对 GET/HEAD/OPTIONS 自动转为 query 参数。能力在 `@blueking/chat-helper` 的 `requestData` 层统一实现，小鲸与直接使用 chat-helper 的业务均可受益
- **Standalone 子入口**（`@blueking/ai-blueking/standalone`）：内联 Vue 3 runtime 与 chat-x，供非 Vue 宿主（React、Angular、纯 HTML 等）通过 `mountAIBlueking`、`mountChatBot` 挂载小鲸，无需宿主安装 Vue
- 导出同源 `h`、`render`、`createApp`，支持自定义 VNode / 侧栏渲染；提供 `updateProps`、`expose` / `getExpose`、`unmount` 等挂载句柄 API
- 构建产物：`dist/standalone/`（ES / UMD / IIFE），IIFE 全局名 `AIBluekingStandalone`

### 文档

- 新增 [Standalone 非 Vue 宿主集成](/guide/integration-modes/standalone-bundle) 指南
- 新增 [Standalone API](/api/ai-blueking/standalone) 参考

---

## v2.1.4-beta.7

### 新功能

- **侧栏 Tab 自定义渲染**：`ChatBot` / `AIBlueking` 支持 `getSideRenderComponent`、`getSideTabRenderComponent`、`onCustomTabChange`，用于自定义 FlowAgent 节点详情等内容区与 Tab 标签；未传 `onCustomTabChange` 时，Flow 节点 Tab 仍走内置 `getFlowAgentTaskNodeInfo`
- 导出类型 `GetSideRenderComponent`、`GetSideTabRenderComponent`、`OnCustomTabChange`

### 文档

- 新增 [侧栏 Tab 自定义渲染](/guide/core-features/side-render-customization) 指南（含 composable 示例与 Playground 对照）
- 更新 [ChatBot](/api/ai-blueking/chatbot)、[AIBlueking](/api/ai-blueking/aiblueking)、[类型定义](/api/ai-blueking/types) API 说明

---

## v2.1.4-beta.6

### 新功能

- **蓝鲸行内富文本**：AI 消息支持 `::bk{属性}正文:/bk::` 语法，在安全白名单内渲染颜色、加粗、斜体、背景色、字号（1–72px），无需开启 HTML 解析
- 行内正文仍支持标准 Markdown（加粗、链接、行内代码等）

### 变更

- Markdown 渲染**不再**解析任意 HTML 标签；行内样式请使用蓝鲸行内富文本语法，详见 [蓝鲸行内富文本](/guide/core-features/markdown-inline-style)

### 文档

- 新增 [蓝鲸行内富文本](/guide/core-features/markdown-inline-style) 指南，含 LLM / 系统提示词配置示例

---

## v2.1.4-beta.2

### 新功能

- **消息自定义渲染**: 支持在 AI 对话中嵌入自定义组件，包括图表、iframe、表单等任意自定义内容
- 新增 `parseCustomBlocks` 工具函数，将消息内容解析为文本块与自定义组件块的混合列表
- 通过 `#message` 插槽集成自定义渲染器，业务方可灵活扩展组件类型
- 支持混合展示文本与多个自定义组件，AI 可在一条消息中输出多种组件

### 文档

- 新增[消息自定义渲染](/guide/core-features/custom-message-rendering)功能指南

---

## v2.0.0-beta.1

### 重大变更

- **三层模块化架构**: 从单体组件重构为 `ai-blueking` + `chat-x` + `chat-helper` 三个独立包
- **新增 ChatBot 组件**: 可独立使用的轻量聊天组件
- **Manager 模式**: 引入 6 个业务管理器，提高代码可维护性和可扩展性
- **AG-UI 流式协议**: 基于 `AGUIProtocol` 的全新流式响应处理
- **TypeScript 全覆盖**: 所有组件和 SDK 均提供完整类型定义

### 新功能

- ChatBot 组件支持独立模式和集成模式
- AIBlueking 组件支持悬浮球、拖拽、划词选择
- `useChatBootstrap` 自动初始化生命周期
- 消息分享功能（内置 + 自定义两种模式）
- 批量删除会话 (`batchDeleteSessions`)
- 会话重命名 (`renameSession`)
- 消息反馈系统（like/unlike + 原因选择）
- 文件上传支持
- 提示词（`/` 触发）和资源（`@` 触发）快捷输入
- 快捷操作支持表单字段配置

### 包结构

| 包名 | 说明 |
| --- | --- |
| `@blueking/ai-blueking` | 业务集成层，提供 AIBlueking 和 ChatBot 组件 |
| `@blueking/chat-x` | UI 组件层，提供 ChatInput、MessageContainer 等原子组件 |
| `@blueking/chat-helper` | 核心 SDK 层，提供 useChatHelper、AGUIProtocol 等 |

### 迁移指南

从 v1.x 迁移请参考 [迁移指南](/guide/migration-2.0)。

---

## v1.3.2 <Badge type="info" text="2026-01-09" />

### 新功能
- 快捷指令新增 `alias` 字段，支持显示与原始名称不同的别名
- 组件级别新增 `fillBack` 和 `fillRegx` 字段，支持更细粒度的文本填充控制
- 新增 `agentInfo` 属性暴露，可通过组件 ref 访问智能体的完整配置信息

### 优化
- 划词弹窗支持从智能体配置的 `conversationSettings.enableWordSelectionPopup` 动态控制
- 优化划词选择的事件监听器管理，使用 watch 动态添加/移除监听器
- 移除 motion-v 动画库依赖，简化输入框组件渲染逻辑，提升性能
- 重构问候语高度计算逻辑，优化输入框位置的联动计算

### 修复
- 修复从历史会话恢复时会话切换的状态问题
- 修复输入框在某些情况下定位不准确的问题

---

## v1.3.1 <Badge type="info" text="2026-01-06" />

### 新功能
- 核心架构重构：提取聊天核心逻辑到独立的 `use-chat-core` composable
- 新增 `use-iframe-drag-resize` composable，优化 iframe 内的拖拽和调整大小体验
- Props 类型系统增强：新增独立的 Props 类型定义和默认值配置模块
- 快捷方式编辑功能修复：支持 shortcut 消息的编辑和重新发送
- 新增 `init-session-finished` 事件

### 优化
- 优化快捷方式功能，动态合并当前快捷方式与原始快捷方式数据
- 重构模板条件判断顺序，编辑模式优先于显示模式
- 更新 dayjs 和 markdown-it 依赖版本

### 修复
- 修复 shortcut 消息编辑功能无法显示的问题
- 修复 useChatCore 中 TypeScript 类型定义问题

---

## v1.3.0 <Badge type="info" text="2025-12-12" />

::: warning 重要提醒
小鲸 1.3.0 版本必须与后端 SDK 版本 1.0.5.post3 或更高版本匹配使用。
:::

### 新功能
- 新增分享会话功能，支持选择对话内容进行分享
- `dropdownMenuConfig.showShare` 默认启用
- 新增 Cmd/Ctrl + I 快捷键，支持快速切换面板显示/隐藏
- 快捷指令支持动态更新

### 优化
- 修复 iframe 上拖拽失效的问题
- 修复 HTTP 协议下剪切板操作失败的问题
- 改进 Vue2 样式兼容性

---

## v1.2.9 <Badge type="info" text="2025-10-23" />

### 新功能
- 优化小鲸指令配置，支持 simple 配置模式
- 无权限页面优化，添加权限检查机制
- 新增 `showCompressionIcon`、`showMoreIcon`、`defaultChatInputPosition`、`maxWidth` 等 props 配置项

---

## v1.2.8 <Badge type="info" text="2025-10-17" />

::: warning 重要提醒
小鲸 1.2.8 版本必须与后端 SDK 版本 1.0.0b48 或更高版本匹配使用。
:::

### 新功能
- 新增会话创建参数配置
- 新增 feedback 功能，优化反馈交互体验
- 新增 `iconRender` 支持以自定义图标渲染
- 优化 markdown-viewer 组件的 cite 文本处理
- 新增更新位置和大小的功能

---

## v1.2.7 <Badge type="info" text="2025-10-14" />

### 新功能
- 新增 `hideDefaultTrigger` 属性，支持隐藏默认触发按钮
- 新增 `dropdownMenuConfig` 属性，自定义会话操作下拉菜单
- 新增 `placeholder` 属性，自定义输入框占位符
- `handleShow` 方法新增 `forceNewSession` 参数
- 新增 `updatePosition`、`updateSize`、`updatePositionAndSize` 方法
- 新增 `drag-stop`、`resize-stop`、`dragging`、`resizing` 事件
- 历史会话面板新增时间分组

---

## v1.2.6 <Badge type="info" text="2025-09-18" />

::: warning 重要提醒
小鲸 1.2.6 版本必须与后端 SDK 版本 1.0.0b42 或更高版本匹配使用。
:::

### 新功能
- 新增 `setCiteText` 方法，支持编程式设置引用文本
- 群聊咨询用户名支持
- 动态群聊名称生成

---

## v1.2.5 <Badge type="info" text="2025-09-12" />

### 新功能
- 新增 `loadRecentSessionOnMount` 属性
- 新增 403 错误页面支持
- 新增人工反馈功能
- 新增选择模式功能

---

## v1.2.4 <Badge type="info" text="2025-09-03" />

### 新功能
- 新增 `beforeRequest` 钩子支持
- 划选过滤增强，改进划选文本检测逻辑
- 新增 `hide` 属性，支持动态控制快捷操作表单组件的显示/隐藏
- 新增 `shortcutFilter` 属性，支持根据选中文本内容动态过滤快捷操作

---

## v1.2.3 <Badge type="info" text="2025-08-12" />

### 新功能
- 新增会话自动命名功能
- 增强快捷指令功能，支持自定义表单交互
- 新增 `extCls` 属性

---

## v1.2.2 <Badge type="info" text="2025-08-06" />

### 新功能
- 新增编程式会话管理 API
- 新增 `addNewSession`、`updateSessionName`、`switchToSession`、`getSessionList` 方法
- 新增 `initialSessionCode` 和 `autoSwitchToInitialSession` 属性

---

## v1.2.0 <Badge type="info" text="2025-07-30" />

### 新功能
- 新增自定义表单输入功能
- 快捷操作接口从 `ShortCut` 升级为 `IShortcut`
- 新增 `components` 组件配置

### 破坏性变更
- 快捷操作接口由 `ShortCut` 更改为 `IShortcut`
- 快捷操作改为将表单数据发送到后端，需要后端适配

---

## v1.1.0 <Badge type="info" text="2025-07-07" />

### 新功能
- 多会话管理功能
- 动态标题显示
- 新增 `showHistoryIcon` 和 `showNewChatIcon` 属性

### 破坏性变更
- 会话管理架构重构，后端 SDK 需要更新至最新版

---

## v1.0.0 <Badge type="info" text="2025-05-27" />

### 新功能
- 全新架构设计
- 增强的界面适配能力
- 优化交互体验

### 破坏性变更
- 不再暴露 `sendChat` 方法，请使用 `sendMessage`
- 预设对话内容不再支持 `defaultMessages`，需在平台配置

---

## v0.5.0 <Badge type="info" text="2025-03-28" />

### 新功能
- 全新 UI 设计，界面彻底重构
- 支持窗口拖拽和调整大小
- 新增 Nimbus 支持，内置弹出式交互
- 新增预设提示词列表功能
