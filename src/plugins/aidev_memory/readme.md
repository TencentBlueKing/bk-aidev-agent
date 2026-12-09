# aidev-memory

独立、零框架依赖的 AIDev 记忆算法包（分发包名 `aidev-memory`，导入名 `aidev_memory`，MIT 协议，Python `>=3.11`）。

> **当前状态**：本目录当前为**纯空包架构脚手架**（不含预写逻辑类与业务实现），用于确立包边界、目录规范、端口契约与独立构建发布能力。具体领域模型、端口定义、原子方法、纯算子与提示词模板，由算法同学按本文档架构约定分批迁入。

---

## 1. 定位与边界红线

### 1.1 零框架依赖

- 运行时核心仅保留轻量基础依赖（默认 `pydantic`、`PyYAML`），不引入 `django`、`aidev-agent`、`aidev-bkplugin`、`aidev-wxbot`、`aidev-ai-blueking` 或任何特定数据库/向量库驱动（如 `pymilvus`、`redis`、`celery`）。
- 仓库单测 `tests/test_package.py` 内置 AST 依赖守卫，禁止包内代码导入上述宿主框架模块。
- 所有 Python 代码遵守顶层 `import` 规范，避免函数内动态导入绕过循环依赖。

### 1.2 平台托管态与单机态职责切分

| 运行形态 | 调用链路 | 职责边界 |
|---|---|---|
| **平台托管智能体** | `aidev-agent` 运行时 → HTTP / APIGW / MCP → 平台独立记忆服务（`bk-aidev/src/memory`）→ 安装并调用 `aidev-memory` | 智能体模板**不在本地运行**算法包；平台服务负责多租户隔离、三类语义桶（`user` / `agent_private` / `shared`）权限治理、全量审批闸门、人工编辑保护锁、异步队列与配额限流，通过单桶适配器驱动本包 |
| **脱离平台的单机 / 离线评测** | 本地运行时 / 评测脚本 → 直接装配 `aidev-memory` + 本地内存或轻量存储端口 | 按可选依赖在本地运行记忆算法，用于算法效果评测、回归基准与单机原型验证 |

---

## 2. 核心架构设计

### 2.1 单桶 5 端口依赖反转（写入与治理主路径）

算法包**只感知单用户 / 单桶视角**（如 `user_id`），不感知平台多租户坐标、跨桶路由、审批流或底层数据库实现；全部存储与模型能力通过 5 个抽象端口由宿主注入：

| 端口 | 职责定位 | 宿主实现示例（平台 / 本地） |
|---|---|---|
| `MemoryStore` | 记忆记录与行为记录的读写、软失效与原子版本变更（支持人工编辑保护与未审核隔离） | 平台单桶 ORM 适配器 / 本地内存实现 |
| `VectorAndLexicalIndex` | 向量检索（Dense）与词法检索（BM25 / Lexical）的索引写入、删除与单桶查询 | 平台 Milvus + 词法索引适配器 / 本地内存实现 |
| `CatalogStore` | 领域 / 主题目录快照（`CatalogSnapshot`）的读取与原子更新 | 平台目录表适配器 / 本地内存实现 |
| `LLMClient` | 结构化与文本 LLM 推理调用 | 平台模型网关适配器 / 评测用客户端 |
| `Embedder` | 文本向量化调用 | 平台 Embedding 网关适配器 / 本地评测客户端 |

> **单轨约束**：平台服务通过这 5 个端口将自身底层落盘原语注入算法包，避免算法包与平台侧并存两套互不相通的内核契约。

### 2.2 读写切分与纯无状态算子复用

- **单桶写与治理**（会话预处理、抽取、消解、写入、更新、合并、行为提取、Dream 派生与复核、单桶目录整理）：走上述 **5 端口反转**，由算法包完整主导策略。
- **多桶联合读**（平台侧跨 `user` / `agent_private` / `shared` 多桶并发召回与权限裁剪）：由平台服务编排路由与空桶跳过，但**直接复用 `aidev-memory` 导出的纯无状态算子**，保证排序与裁剪行为单一事实源、避免两边漂移：
  - UTF-8 字节预算与截断算子（用于检索结果与目录视图的严格字节预算控制）
  - 加权 RRF 融合算子（Dense 与 BM25 / 多路召回融合）
  - 近似同分活跃度重排算子（例如 5% 近似同分带内按访问活跃度重排）

---

## 3. 推荐目录架构与迁移清单

建议算法同学按如下分层迁入代码，并在 `aidev_memory/__init__.py` 统一导出公共稳定接口：

```text
src/plugins/aidev_memory/
├── pyproject.toml                  # 独立包元数据、依赖与 ruff/pytest 配置
├── uv.lock                         # uv 依赖锁文件
├── Makefile                        # 本地 init / test / lint / build 入口
├── readme.md                       # 本架构与迁移说明
├── aidev_memory/
│   ├── __init__.py                 # __version__ 与公共 API 导出入口
│   ├── config.py                   # 算法可调参数配置（阈值、预算、语言等）
│   ├── models.py                   # Pydantic v2 领域模型与状态枚举（严格不可变）
│   ├── ports.py                    # 5 个宿主端口 Protocol 与组合容器 AlgorithmPorts
│   ├── operators.py                # 无状态纯算子（字节预算、加权 RRF、活跃度重排）
│   ├── prompts/                    # 中英文 YAML Prompt 模板（随 wheel 一并打包）
│   │   ├── zh/
│   │   └── en/
│   ├── tools/                      # 原子方法实现目录（按职责分模块）
│   │   ├── session.py              # preprocess_session / extract_session / extract_behavior
│   │   ├── write.py                # memory_resolve / memory_write / memory_update / merge_memories
│   │   ├── read.py                 # memory_search / memory_read
│   │   ├── catalog.py              # catalog_browse / catalog_render / catalog_update
│   │   └── dream.py                # dream_cluster_in_domain / dream_cluster_cross_domain / dream_derive / dream_review
│   └── adapters/                   # 可选：零依赖内存版参考端口，供单测与离线评测使用
└── tests/
    ├── test_package.py             # 包版本与零框架依赖 AST 守卫（已内置）
    └── ...                         # 算法单测、纯算子测试与 5 端口契约回归测试
```

### 原子方法迁移对照（16 项）

| 分组 | 建议模块 | 迁移原子方法 |
|---|---|---|
| 会话与行为 | `tools/session.py` | `preprocess_session`、`extract_session`、`extract_behavior` |
| 写入与消解 | `tools/write.py` | `memory_resolve`、`memory_write`、`memory_update`、`merge_memories` |
| 检索与精读 | `tools/read.py` | `memory_search`、`memory_read` |
| 目录渐进披露 | `tools/catalog.py` | `catalog_browse`、`catalog_render`、`catalog_update` |
| Dream 派生与复核 | `tools/dream.py` | `dream_cluster_in_domain`、`dream_cluster_cross_domain`、`dream_derive`、`dream_review` |

> **迁移注意点**：
> 1. 若原算法仓代码声明 `requires-python >= 3.12`，迁入时需确认兼容 **Python 3.11+**（避免使用仅 3.12+ 语法如 `type X = ...` 语句）。
> 2. 若需打包非 `.py` 的 YAML Prompt 文件，保持模板文件位于 `aidev_memory/prompts/` 内，Hatchling 会自动随 wheel 分发。

---

## 4. 协作边界、评审门禁与版本发布

### 4.1 独立版本与解耦发版

- 本包已排除在仓库根 `make release_versions VERSION=...` 批量升版之外，避免与 `aidev-agent` / 模板强绑定。
- 单独升版命令（在仓库根目录执行）：

```bash
make release_versions aidev_memory_version=0.0.1rc1
```

- 对应脚本 `scripts/update_versions.py --aidev-memory-version <version>` 仅同步更新 `src/plugins/aidev_memory/pyproject.toml` 与 `src/plugins/aidev_memory/aidev_memory/__init__.py` 中的 `__version__`。
- 发布走独立 CI 流水线（测试 → 构建 wheel → 归档 → 按开关发布），基线版本与 `rc` 预发布号独立递增，平台侧按精确版本号升级与按版本号快速回退止血。

### 4.2 两档评审门禁

1. **纯策略与 Prompt 迭代**（不改动 5 端口签名、不破坏持久化模型字段与枚举兼容）：
   - 算法侧自主评审、合入并触发独立发包；通过离线基准测试与单测门禁即可。
2. **契约与持久化模型变更**（修改 5 端口方法签名、增删/改名持久化字段或状态枚举）：
   - 须**算法 + 平台工程联合评审**，遵守向后兼容两步发布（先兼容旧字段/签名，待平台适配升级后再清理）；
   - 须通过平台侧安装真实 wheel 的 5 端口契约回归测试。

### 4.3 权责闭环

- **效果质量**：召回率、抽取准确率、去重/合并质量、Dream 派生价值与 Prompt 策略由算法侧负责。
- **线上 SLA 与治理**：延迟、可用性、租户/桶隔离、全量审批、配额/成本闸门与故障回退由平台工程负责；异常时平台优先按包版本回退止血，再协同定位算法问题。

---

## 5. 本地开发与验证

```bash
cd src/plugins/aidev_memory

# 安装开发依赖（Python >= 3.11）
make init

# 代码检查与格式校验
make lint

# 运行单元测试（含零框架依赖 AST 守卫）
make test

# 构建 sdist 与 wheel 产物
make build
```
