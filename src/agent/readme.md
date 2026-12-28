# BK AIDev 平台

## 多模态知识查询兼容性

SDK 可以先于平台升级。默认 `KnowledgeSettings.supports_multimodal_query=False`，
content 列表在构造 API 请求时沿用原来的文字提取：图文混合只提交文字，纯文字列表合并为字符串，
纯图片转为空字符串，空查询的处理仍由原平台规则决定。字符串查询不变。

新平台启用 `KNOWLEDGE_IMAGE_MODEL` 后，在智能体运行配置的 `knowledgebase_settings` 中下发
`supports_multimodal_query=true`；SDK 装配后的配置才允许透传原始图文列表。
旧平台缺少该字段时保持关闭。自定义装配配置的调用方，应在确认目标平台已支持多模态后显式设置该字段。
该标记只控制 SDK 请求编码，不加入知识查询 API 的请求字段，不增加探测请求或失败重试。

## PaaS 沙箱环境变量

在智能体部署环境中设置 `SBX_PAAS_ENV_ALLOWLIST=REGION,APP_URL`，重启智能体进程后生效。
默认白名单为空。变量名区分大小写，按完整名称匹配，不支持通配符。
只有技能在 `bkai_paas_sandbox.envs` 中将对应变量声明为 `null` 或空字符串时，才会读取白名单内的同名宿主变量。
技能显式填写的非空值优先。白名单外的 `null` 会被忽略，空字符串保持为空。

同一部署中的技能均可请求白名单中的变量，只应开放可共享的配置。需要在工具输出中脱敏的变量名可列入 `envs_mask`。
`ACCESS_TOKEN`、`SANDBOX_BP_ACCESS_TOKEN`、`BKAI_USERNAME` 和 `TENANT_ID` 不参与白名单读取，继续由平台单独处理。

## 动态命令检查

在 `security_settings.command` 中按执行方式配置。平台未指定的字段读取环境变量，例如
`BKAI_ENABLE_COMMAND_BLOCKLIST_DYNAMIC_SHELL`。环境变量名由 `BKAI_` 和大写字段名组成。

| 规则 | 检查范围 | 配置字段 | 默认检查 |
| --- | --- | --- | --- |
| `dynamic:shell` | Shell 脚本或选项含未知展开 | `enable_command_blocklist_dynamic_shell` | 开 |
| `dynamic:stdin` | Shell 从标准输入读取命令 | `enable_command_blocklist_dynamic_stdin` | 开 |
| `dynamic:wrapper` | 无法确定执行内容的包装命令，如 `source`、未支持的 `env` 或 `sudo` 参数 | `enable_command_blocklist_dynamic_wrapper` | 开 |
| `dynamic:file_operation` | 超出简单静态操作范围的 `awk`、`sed`、`tar`、`zip` | `enable_command_blocklist_dynamic_file_operation` | 开 |
| `dynamic:command_name` | 无法静态确定的命令名 | `enable_command_blocklist_dynamic_exec` | 关 |
| `dynamic:interpreter` | Python 等解释器的内联代码、标准输入或未知参数 | `enable_command_blocklist_dynamic_exec` | 关 |

旧开关关闭时，普通 `python3 -c` 可按允许列表通过，命令分析器不会检查内联代码的行为。
如需拦截此类调用，设置 `enable_command_blocklist_dynamic_exec=true`。旧规则 ID
`dynamic:execution_content` 已拆分，按旧 ID 禁用不会关闭新规则。静态 Shell 脚本内容仍递归检查。

启用的动态规则命中后默认拒绝。设置 `dynamic_execution_policy=review` 后，
与其他 `review` 共用 `command_review_disposition`，该字段默认值 `allow` 会自动放行。
如需逐条人工审批，请设置 `command_review_disposition=approval`，配置审批人，并保持
`enable_command_review_auto=false`。启用智能预分流后，模型可直接放行、拒绝或转人工审批。
关闭某一项检查后，危险命令、语法、解析失败和其他启用的规则仍独立生效。

### 包装命令

分析器用原始参数节点逐层定位内层命令。每层包装和每段静态 Shell 子脚本都占用一层
`max_reparse_depth`。包装层的拒绝和审批规则仍然生效，外层允许不能代替内层授权。
审批和执行使用完整原始命令。

- `env LANG=C timeout 30 python3 report.py` 沿用 `python3 report.py` 的检查。
  `env` 仅识别 `LANG`、`LC_ALL`、`LC_CTYPE`、`LC_MESSAGES`、`LC_TIME`、`LC_NUMERIC`
  的静态区域设置，例如 `C`、`C.UTF-8`、`POSIX` 和 `zh_CN.UTF-8`。
- `nice`、`ionice`、`timeout`、`stdbuf`、`sudo`、`command`、`exec` 仅识别已建模的静态形式。
  `command -v python3` 和 `command -V python3` 只查询名称，不触发解释器执行检查。
- 未知选项、动态参数、无内层命令、未识别的程序路径和未支持的环境变量继续由
  `dynamic:wrapper` 处理。`xargs`、`eval`、`source`、`.`、`su` 和 `builtin` 也走这条规则。
  关闭它不会关闭已解析内层命令的其他检查。

## 开发指南

### 初始化
1. 确认 uv 版本
    ```bash
    $ uv --version
    uv 0.7.14 (e7f596711 2025-06-23)
    ```
   
2. 初始化项目环境（虚拟环境位于项目根目录 `.venv` 下），此步骤将始化本地`pre-commit`组件
    ```bash
    $ make
    ```

### 依赖包管理
1. `AIDev` 通过 `uv` 管理项目依赖，不同的模块需要通过 `Group` 管理
   ```bash
   # 平台依赖
   uv add {package_name}~=1.0.0
   # 开发环境依赖
   uv add {package_name}~=1.0.0 -- dev
   ```
2. 可以通过以下命令导出依赖对应的 `requirements.txt`
   ```bash
   make requirements.txt
   ```

### 单元测试

可通过`.env`中配置项目所需的环境变量

1. 查看单测情况
    ```bash
    $ make test
    ```
2. 查看单测覆盖情况
    ```bash
    $ make ci-test
    ```
3. 可以通过`path`参数查看某个模块的单测情况
    ```bash
    $ make test path=./tests/xxx/
    ```

4. 如需指定网关或指定环境,可以配置环境变量`AIDEV_GATEWAY_NAME`(指定网关名)和`BK_APIGW_STAGE`(指定环境)
   ```bash
    AIDEV_GATEWAY_NAME=aidev-test
    BK_APIGW_STAGE=stag
   ```

### Redis Streams MessageHandler

多进程部署可显式切换到 Redis Streams：

```bash
MESSAGE_HANDLER_TYPE=redis
MESSAGE_REDIS_URL=redis://user:password@redis.example.com:6379/0
```

- 服务端最低版本为 Redis 6.2；版本、权限或必需数据命令校验失败时直接终止启动，不降级。
- 启动检查只使用 `HELLO` 和临时随机键上的普通数据命令，不调用管理类命令。
- 完成后的 Stream 默认保留 90 秒供其他活跃端回放，可用
  `MESSAGE_REDIS_COMPLETED_STREAM_TTL_SECONDS` 调整；异常兜底 TTL 继续使用 `QUEUE_EXPIRE_SECONDS`。
- Producer 提交 EOD 后直接启用完成态 TTL，不再启动 100ms 轮询清理；活跃 Consumer 心跳会在回放期间
  原子续期 Stream，释放后由 Redis TTL 自动回收。
- 跨进程取消信号的空结果最多缓存 200ms，限制高频 chunk 产生的 Redis `GET`，同进程 Stop 会立即失效缓存。

### RabbitMQ Stream MessageHandler

RabbitMQ handler 默认继续使用 Classic Queue。配置原生 Stream 协议端口后，控制面仍使用 AMQP 0.9.1，
SSE 事件日志自动切换到 RabbitMQ Stream：

```bash
MESSAGE_HANDLER_TYPE=rabbitmq
RABBITMQ_HOST=rabbitmq.example.com
RABBITMQ_PORT=5672
RABBITMQ_STREAM_PORT=5552
```

- RabbitMQ 服务端需启用内置 `rabbitmq_stream` 插件，并向客户端正确发布 advertised host/port。
- `RABBITMQ_STREAM_PORT` 一旦配置即严格启用 Stream；协议端口、插件或认证不可用时启动失败，不降级到 Classic Queue。
- SSE 事件使用原生 offset 独立回放，多端消费不会 `get/nack` 历史消息；生产使用命名 publisher、批量发送和 broker confirm。
- Stream 数据按 `QUEUE_EXPIRE_SECONDS` 设置 `max-age`，正常结束仍由最后一个消费者或孤儿清理任务删除 Stream 与控制资源。
- SDK 在创建会话 Stream 前向当前 vhost 的持久队列 `aidev_agent.stream_cleanup.v1` 登记回收任务。消费者异常退出或 worker 重启后，任一运行新版 Stream handler 的 worker 均可接手。消费者租约和生产者释放后的回放窗口使用 `QUEUE_EXPIRE_SECONDS`（默认 3600 秒）。任务到期时若仍有生产者、消费者、回放窗口或查询失败，会保留任务，经过一个保留周期再检查。
- 升级前的 Stream 没有回收任务。待旧 worker 及其在途会话退出后，从 broker 清单筛出 SDK 的专属 Stream，去掉完整前缀 `aidev_agent.stream.`，逐个调用已初始化 handler 的 `schedule_orphan_check(thread_id)` 补登记。补登记也经过延迟和验活检查。


## 构建
1. 生成`pip`包
    ```bash
    $ make build
    ```
2. 清理本地构建
    ```bash
    $ make clean
    ```
