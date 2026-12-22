# 小鲸前端 npm 包发布手册（GitHub Actions）

适用于 `@blueking/chat-helper`、`@blueking/chat-x`、`@blueking/ai-blueking`、`ai-blueking-docs` 与 PyPI `aidev-ai-blueking`。

**原则**：`develop` 相当于 main，只有确定发布的内容才合入；正式来源只能是上游仓库 `TencentBlueKing/bk-aidev-agent` 的 `refs/heads/develop` + 固定 `github.sha`。三包使用同一个已合入 `develop` 的提交 S 构建，取消核心三包之间的 `chore(release)` 回写。全程使用 npm Trusted Publishing（OIDC），**不配置、不维护 `NPM_TOKEN`**。

## 工作流

| 工作流 | 用途 |
| --- | --- |
| `publish-chat-helper.yml` | 构建/发布 `@blueking/chat-helper` 到正式候选 tag，并产出同批发布证据 |
| `publish-chat-x.yml` | 构建/发布 `@blueking/chat-x` 到正式候选 tag，并产出同批发布证据 |
| `publish-ai-blueking.yml` | 校验 helper/chat-x 同批证据 → 构建/发布 `@blueking/ai-blueking` → 发布 PyPI `aidev-ai-blueking` → Vue 3 消费方冒烟 → 产出本包证据 |
| `publish-ai-blueking-docs.yml` | 测试/构建/打包并发布 `ai-blueking-docs`（仅独立 commit job 可回写 `src/frontend/web/package.json`） |
| `plan`（`promote-npm-dist-tag.yml`） | **过渡期只读**：运行 promote 脚本测试并输出 dist-tag 提升计划，不改 tag、无 OIDC/写权限/凭据 |

所有 npm 写 job 共用 job 级并发组 `npm-release-write`；只读 build / dry-run / 测试 job 不在该组内。

## 首次配置 / 权限

1. **受保护环境 `npm-release`**：GitHub 仓库 Settings → Environments 新建 `npm-release`，Deployment branches 仅允许 `develop`（可按需增加受信分支）；所有 publish workflow 的正式写 job 都声明 `environment: npm-release`。
2. **npm Trusted Publisher（全部走 OIDC；无 token）**：在 npmjs 为 4 个包配置 Trusted Publisher，仓库 `TencentBlueKing/bk-aidev-agent`，环境均为 `npm-release`，并显式勾选 **Allow npm publish**：
   - `@blueking/chat-helper` → workflow `publish-chat-helper.yml`
   - `@blueking/chat-x` → workflow `publish-chat-x.yml`
   - `@blueking/ai-blueking` → workflow `publish-ai-blueking.yml`
   - `ai-blueking-docs` → workflow `publish-ai-blueking-docs.yml`
   - 上线切换窗口内逐包完成绑定，并撤掉旧的“无环境/旧 workflow”直接发布绑定（旧绑定不能与新绑定并存）；过渡期不要发正式版本。切换完成后再启用新流程。
   - 后续“正式提升” PR 恢复写 job 时，再为 `promote-npm-dist-tag.yml` 增加 Trusted Publisher 绑定（环境 `npm-release`，仅勾选 Allow npm dist-tag，不需 publish 权限）；当前过渡期 `promote` 为只读，不需要配置该绑定。
3. **PyPI**：仓库 Secrets 保持现有 `PYPI_TOKEN`。
4. **分支保护**：允许 `github-actions[bot]`（GITHUB_TOKEN）向 `develop` 回写 `ai-blueking-docs` 的版本提交（核心三包已取消回写）。
5. **npm 版本**：正式写 job 固定安装 npm 11.21.3（provenance / dist-tag Trusted Publishing 兼容）。

## 标准发布流程

### 1. 发布准备 PR（普通 PR 到 develop）

```bash
# 一次生成三包版本、ai-blueking 的 chat-x 精确 peer、web devDeps、lockfile specifier、pyproject 与模板 pin
node scripts/frontend-release-version.mjs prepare --version 3.2.0-beta.9
node scripts/frontend-release-version.mjs check
```

规则（`scripts/frontend-release-version.mjs`）：

- 三包 `chat-helper / chat-x / ai-blueking` 版本一致，且只允许稳定版或可映射到 Python 的 `alpha.N` / `beta.N` / `rc.N`（拒绝 preview、自定义后缀、构建元数据、`v` 前缀与 prerelease 前导 0）；
- `ai-blueking` 的 `dependencies` 中 chat-helper/chat-x 继续 `workspace:*`，`peerDependencies['@blueking/chat-x']` 本轮保持**显式精确值**，等于三包版本（不允许 `workspace:*` 或范围）；
- `docs` 的 `src/frontend/web/package.json` devDependencies 中三包精确等于三包版本；`src/frontend/pnpm-lock.yaml` web importer 三包 specifier 等于三包版本；`src/plugins/aidev_ai_blueking/pyproject.toml`、内置模板两份 pin 对齐 Python 版本（`-beta.N` → `bN`）。
- `prepare` 目前只更新 web importer 的 specifier；新版本候选在 npm 可见后、发 docs 前，必须在 `src/frontend` 运行 `pnpm install --lockfile-only --ignore-scripts` 刷新 lockfile 的实际解析版本与 integrity 并核对。
- 版本号必须**未在 npm 占用**；写入 job 遇到已存在版本**一律拒绝**（即使字节/tag 相同；首次 dispatch 与 rerun 都不允许占版跳过），禁止把其他 run/提交的旧产物认领成本 run 证据。新提交/新批次必须用新版本。本次修复走新版本，不覆盖 `beta.8` 等旧版。
- docs 若 `version` 留空走自动选版，禁止在 `run_attempt>1` 重跑 build（会跳过已发布版本并多发一版）；重跑请显式填首次选定的 version，或只重跑原 run 中失败的后续 job。
- 注意当前 develop 源码本身版本漂移（core `.8` / peer/web devDeps `.7`）；在下一个独立准备 PR 用 `prepare` 统一前，新 workflow 的 `check` 会拦住四包手动发布入口（含 docs `dry_run`）；常规 PR CI 与 pages 部署不受影响。若期间必须独发 docs，只能单独验证其锁定的已发布 SDK 并保留三包门禁。

### 2. 同批发布三包（手动，按顺序）

所有 workflow 的触发 ref 与输入都必须是上游 `develop`，`github.sha` 即批次提交 S。每个 workflow 必须等**全部 job（含 evidence）结束**后再触发下一个。

1. `publish-chat-helper.yml`：`ref=develop`，填 `batch_id`（如 `3.2.0-beta.9` 或 `20261222-1`，仅小写字母数字 `. -`，不含 preview / 非 `pv-` 开头）。
   - 构建并校验 tarball（版本/声明/无 `workspace:`/`publishConfig`/入口文件/wildcard exports/bin）→ 上传 build artifact（记录 artifact ID）并输出 tgz SHA-512 → 发布 job 写入前比对预期 integrity、遇到已存在版本一律拒绝，发布到候选 tag `rel-<batch_id>-stage` → 校验 npm 实物 integrity 与 tag → 上传写入记录 `release-write-record-blueking-chat-helper`（绑定写入 run/attempt、S、包名版本、tag、build artifact ID、摘要）。
   - 独立验收 job 读取写入记录与 build artifact，回读 registry 实物核对后生成 `release-evidence-blueking-chat-helper-attempt-<evidenceAttempt>`（区分原写入 attempt 与出证 attempt）；仅允许重跑失败验收 job，写入 job 占版始终拒绝。
2. `publish-chat-x.yml`：同一 `batch_id`；build 会额外执行 `mcp:build` 并校验 `bin`（`dist/mcp/index.js`、`dist/mcp/generated/index.json`），还会从空目录安装实包验证 `chat-x-mcp` CLI 可启动；产出 `release-evidence-blueking-chat-x`。
3. `publish-ai-blueking.yml`：同一 `batch_id`，并填上两步的 `helper_run_id`、`chat_x_run_id`。
   - `verify-dependencies` 只读 job 通过 GitHub API 核对 helper / chat-x 的 run：上游仓库、`workflow_dispatch`、`develop`、`head_sha === 当前 github.sha`、成功结论、对应 workflow path、未过期证据 artifact；并下载 registry 实物核对 integrity 与证据一致。
   - 校验失败（缺证据、跨批、来源不同、摘要不一致、旧 attempt/多个同名 artifact、旧 sibling 等）直接停止，不会发布 ai-blueking。
   - 通过后构建并校验 `ai-blueking` tarball（要求 dependency chat-x = peer chat-x = helper = 计划版本，无 `workspace:`/本地协议）→ 无写权限的前置 `smoke-candidate` job 用 `AI_BLUEKING_TARBALL` 对待发 tgz 在独立 Vue 3 fixture（严格 peer、精确版本、无 alias/link/override、比对本地 tgz 与 lockfile integrity、宿主与 ai-blueking 解析同一 chat-x realpath/版本、Vite 构建 + happy-dom 挂载公开入口 `ChatBot`）冒烟；失败则零写入。
   - 通过后才发布到候选 tag，并上传写入记录；随后 `smoke-registry` job 从 registry 按精确版本复跑冒烟（校验 registry integrity 与本地 tgz 一致）；冒烟成功后 `build-pypi` 只读构建并保存原 wheel/sdist 与 sha256 清单 artifact，`publish-pypi` 只下载该原始 artifact（不重新构建）并幂等发布 PyPI（核对已上传 wheel/sdist 摘要，只补缺失文件，不一致直接失败，重试复用原 artifact）；最后证据 job 产出 `release-evidence-blueking-ai-blueking-attempt-<evidenceAttempt>`。
4. 可选 `publish-ai-blueking-docs.yml`：同一 `batch_id`，`version` 填文档版本（留空自动递增 prerelease）；只允许从 develop 发布，候选 tag 同为 `rel-<batch_id>-stage`；`commit-release` 在 publish 成功后检查 develop 未前进，仅提交 `src/frontend/web/package.json`。
5. 若 `develop` 在批次中途前进：后续 workflow 的 `head_sha` 不再是 S，ai-blueking 的证据校验会失败；必须停止混批，等新提交后重新走新一轮（新批次、新版本），不要复用旧证据。

### 3. 正式 dist-tag 提升（过渡期说明）

- 当前 PR 中 `promote-npm-dist-tag.yml` **仅只读计划**（`DRY_RUN=true`，无写 job、无 OIDC、无 npm 凭据），脚本会校验版本可见性、stage 归属、拒绝 preview tag/版本、校验 `latest` 仅稳定版 / `beta`/`rc` 仅预发布版，并输出计划。
- 正式自动提升（统一 release 编排 + GitHub artifact attestation 来源证明 + npm-release 审批 + dist-tag Trusted Publisher 绑定）在后续 PR 实现并验收后启用。
- 过渡期正式 `beta`/`latest` 切换由维护者按主人确认的人工方式处理；**不要**把未经验证或预览 `pv-*` 标签的版本提到正式渠道，也不要手工移动旧 `beta.8` 来掩盖 peers 声明错配。

## 验证与失败恢复

- **发布前失败**：修复后重跑；版本未写入 npm。
- **npm 已存在同版本**：写入 job 遇到占版一律拒绝（无论首次还是 rerun、即使字节相同也不复用），请换新版本；写入结果不明时停止自动恢复。写入成功后上传写入记录，验收 job 独立出证；仅可重跑失败的验收/发布后续 job。证据校验匹配当前 `run.run_attempt` 的 `release-evidence-...-attempt-<attempt>` artifact（旧新并存选新、仅旧或当次重复均拒）、要求 `evidence.evidenceAttempt == run.run_attempt`、`writeAttempt <= evidenceAttempt`、build artifact ID 属于该 run 且未过期、registry 实物摘要一致。
- **发布后回写失败（docs）**：publish 与 commit-release 分开排队；若 develop 前进或被其他写任务插入，commit-release 失败并提示。不要 force push；核对线上版本与 integrity 后，用新的普通提交补齐 `src/frontend/web/package.json` 版本。标准流程要求等回写结束再发下一包。若首次自动选版成功写入 npm 后失败，全量重跑 build 会被拦截（避免自动跳到下一版多发），请只重跑失败后续 job 或显式指定首次 version。
- **证据缺失/不一致**：不要绕过 `verify-dependencies`；检查是否用了同一 S、同一批次 `rel-<batch>-stage`、同一版本，是否重跑并保留 artifact；旧批次证据不能复用。
- **npm validating / 可见性延迟**：发布脚本与证据校验会轮询等待；超时先核对源站 `registry.npmjs.org`（不要看腾讯镜像缓存）。
- **不要**：unpublish、force push、`target_branch` 换源、直接向 `beta`/`latest`/`rc` 发布、把预览包纳入正式提升、用 `NPM_TOKEN` 绕过 OIDC。

## 其他分支 / 预览

- 新 publish workflow 仅允许上游 `develop`（`workflow_dispatch` + `refs/heads/develop` + `environment: npm-release`），旧维护分支不再直接使用这些 workflow 发布；如未来需要旧线发布，另做受控流程。
- 测试分支/未合入 develop 的内容需要发预览包时：暂用 Actions 构建产物 tgz 联调；同名 npm 预览入口另开 PR（`npm-preview/*` + `npm-staging` 环境 + `npm stage publish` 候审，维护者核对后放行到唯一 `pv-*` tag），预览版本永不直接提升为正式版本，合入 develop 后重建新版本走正式流程。


## 消费方冒烟补充

- 当前 develop 的公开 `ChatBot` / `chat-x` 还没有 `features` 接口，最小冒烟只断言公开入口挂载与 DOM 渲染、依赖解析 / 单实例 / lockfile integrity，不造假接口。
- 首个引入 `features` 的 PR 必须在此同步增加公开入口的可见行为正反例（确认旧实现即使改平 peer 也失败）。
