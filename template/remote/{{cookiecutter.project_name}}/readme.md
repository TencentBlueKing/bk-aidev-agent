# {{ cookiecutter.project_name }}

这个应用提供 AI 小鲸聊天页面，通过蓝鲸 API 网关将会话转发到 AIDev 的 Channel Gateway。智能体在平台上执行。开发前先将应用关联到目标空间，配置并发布协作智能体。

## 本地运行

先配置能下载本项目 `pyproject.toml` 中 AIDev 插件版本的 Python 包源。在项目根目录使用 Python 3.11（3.11.9 或更高补丁版本）、uv 和 make 执行以下命令。

```sh
make init
cp support-files/env.template .env
```

在开发者中心的「应用配置 → 密钥信息」获取本应用的密钥，填入本机 `.env` 的 `BKPAAS_APP_SECRET`。根据目标环境核对以下配置。`.env` 已加入 Git 忽略列表。

| 环境变量 | 用途 |
| --- | --- |
| `BKPAAS_APP_ID`、`BKPAAS_APP_CODE` | 同一个蓝鲸应用的编码，配合应用密钥访问网关 |
| `AIDEV_GATEWAY_NAME`、`BK_APIGW_STAGE` | 选择 AIDev 网关和已发布的环境 |
| `BK_APIGW_MANAGER_URL_TMPL` | 网关地址模板，保留 `{api_name}` 占位符 |
| `BK_APIGW_DEFAULT_TIMEOUT` | 等待网关流返回数据的读取超时，单位为秒 |
| `BKPAAS_BK_DOMAIN`、`BKPAAS_LOGIN_URL`、`BKPAAS_APIGW_OAUTH_API_URL` | 本地访问域名、登录和用户认证配置 |

将 `local.{{ cookiecutter.bkpaas_bk_domain }}` 解析到 `127.0.0.1`，再运行 `make dev`。命令加载 `.env`、执行数据库迁移并启动 Django。打开 [本地聊天窗口](http://local.{{ cookiecutter.bkpaas_bk_domain }}:8000/chat-window/) 登录并发起对话。本地发起真实对话需要能访问已发布的网关，应用须具备对应资源的调用权限。

## 测试与部署

- `make test` 运行 Channel Gateway 客户端测试，使用模拟响应覆盖流式事件、鉴权头和错误处理，可独立于真实网关运行。
- `app_desc.yml` 定义 PaaS 的 Web 进程、HTTP 服务入口（80 转发到 5000）和部署环境变量。部署时由 `bin/pre_release.sh` 运行数据库迁移、创建缓存表并同步插件网关。该模板的会话转发无需单独配置 Redis。
- 重新生成项目时可复用 `support-files/cookiecutter.yaml` 中的参数。在 SDK 仓库根目录执行 `cookiecutter template/remote --config-file /path/to/cookiecutter.yaml --no-input --output-dir /path/to/output`，将两个路径替换为配置文件和输出目录。

## 修改入口

| 路径 | 作用 |
| --- | --- |
| `bk_plugin/apis/chat.py` | 接收小鲸对话请求并转发 |
| `bk_plugin/services/channel_gateway.py` | 构造应用与用户鉴权头，调用 Channel Gateway 的 serving 接口并读取事件流 |
| `bk_plugin/patch/urls.py` | 注册聊天窗口及插件路由 |
| `bk_plugin/settings.py` | 配置 Django 插件和网关调用 |
