# 小鲸前端 npm 包发布手册（GitHub Actions）

适用于 `@blueking/chat-helper`、`@blueking/chat-x`、`@blueking/ai-blueking`、`ai-blueking-docs` 与 PyPI `aidev-ai-blueking`。所有发布与 dist-tag 操作统一在 GitHub Actions 执行，不在本地 `npm login` / `npm publish`。

## 工作流

| 工作流 | 用途 | 说明 |
| --- | --- | --- |
| `publish-chat-helper.yml` | 发布 `@blueking/chat-helper` | workflow_dispatch；`target_branch` 默认 `develop` |
| `publish-chat-x.yml` | 发布 `@blueking/chat-x` | 同上 |
| `publish-ai-blueking.yml` | 发布 `@blueking/ai-blueking` + PyPI `aidev-ai-blueking` + 模板回写 | 发布前会校验 `chat-helper` / `chat-x` 已在 npm 可见且 peer 版本对齐 |
| `publish-ai-blueking-docs.yml` | 测试/构建/打包并发布 `ai-blueking-docs` | 只允许从上游 `develop` 触发；只允许发布到临时 dist-tag |
| `promote-npm-dist-tag.yml` | 把已发布的版本提升到 `beta` / `latest` / `rc`，并清理临时 tag | 支持 `dry_run`；失败自动回滚本次改动 |

所有 npm 写操作使用同一个 job 级 Actions concurrency group `npm-release-write`，默认串行执行（同一时刻只跑一个写任务；多个待运行请求只保留最新的一个）。只读的 `build` / `dry_run` / 测试 job 不在该并发组内，不会替换排队中的正式写任务。

## 首次配置 / 权限

1. **受保护环境 `npm-release`**：在 GitHub 仓库 Settings → Environments 新建 `npm-release`，把 Deployment branches 限制为仅 `develop`（可按需增加受信任发布分支）；docs / promote 的正式写 job 都声明 `environment: npm-release`，只有该环境的部署会拿到写权限与凭据。
2. **npm Trusted Publisher**（推荐，免长期 token；OIDC 优先）：
   - 在 npmjs 为 4 个包配置 Trusted Publisher，仓库均填 `TencentBlueKing/bk-aidev-agent`：
   - `@blueking/chat-helper` → workflow `publish-chat-helper.yml`（现有旧 workflow 未声明 environment，绑定环境保持留空，不要改成 `npm-release`，除非后续给这三个 workflow 也加 environment）
   - `@blueking/chat-x` → workflow `publish-chat-x.yml`（环境留空）
   - `@blueking/ai-blueking` → workflow `publish-ai-blueking.yml`（环境留空）
   - `ai-blueking-docs` → workflow `publish-ai-blueking-docs.yml`，环境填 `npm-release`，并显式勾选 **Allow npm publish**
   - 所有新建的直接发布绑定都要显式勾选 **Allow npm publish**；四包 `promote-npm-dist-tag.yml` 各自单独配置绑定（环境填 `npm-release`），并勾选 **Allow npm dist-tag**（不需要给 promote 开 publish；dist-tag 的 OIDC 需要 npm 11 系列 >= 11.21.0 或 12 系列 >= 12.2.0，workflow 已固定安装 npm 11.21.3）。
   - 备选 fallback：如未配置 Trusted Publisher，可在 **`npm-release` 环境 Secret**（不要配成仓库级 Secret）配置 `NPM_TOKEN`（具备对应包 publish 权限）；docs publish / promote job 会把 `secrets.NPM_TOKEN` 注入为 fallback，npm 会优先尝试 OIDC，再回退到 token。
3. **PyPI**：仓库 Secrets 中需有 `PYPI_TOKEN`（`publish-ai-blueking.yml` 使用）。
4. **分支保护**：允许 `github-actions[bot]`（GITHUB_TOKEN）向 `develop` 回写 `chore(release): ...` 提交；否则发布 job 成功但回写 job 会失败，需手工补齐版本提交（见下）。
5. **npm 版本**：docs publish / promote 的正式写 job 会固定安装 npm 11.21.3 以支持 Trusted Publishing 的 provenance 与 dist-tag。

## 标准发布流程

1. 确认待发布代码已合入上游 `develop`，记录当前 SHA（workflow 固定 checkout `github.sha`）。
2. 按顺序手动触发，`ref` 选择 `develop`，`target_branch` 填 `develop`（每个 workflow 必须等全部 job（包括 `commit-release` 回写）结束后，再触发下一个）：
   1. `publish-chat-helper.yml`（`version`、`npm_tag`=临时 tag 如 `steer-next`）
   2. `publish-chat-x.yml`（同一版本与临时 tag）
   3. `publish-ai-blueking.yml`（同一版本与临时 tag；同一次也会发 PyPI 并更新模板 pin）
   4. 如需发文档：`publish-ai-blueking-docs.yml`（`version` 如 `3.2.1-beta.4`，`npm_tag`=临时 tag 如 `steer-next`）
3. 每个 workflow 都会在发布前/后校验依赖与产物：
   - docs workflow 分三段：`build`（只读权限，checkout 固定 SHA，test/build/pack 并上传 tgz + bumped package.json）→ `publish`（`id-token: write`，核对 tgz 内 package.json、integrity、tag，发布并轮询 registry 直到可见）→ `commit-release`（`contents: write`，确认目标分支未前进后只提交 `src/frontend/web/package.json`）。
   - ai-blueking workflow 会等待 sibling 包在 npm 可见（最长约 900s，处理 validating 延迟），并校验 peer 精确对齐。
4. 全部包发布并确认可见后，运行 `promote-npm-dist-tag.yml`：
   - 先 `dry_run=true` 检查计划（不需要任何凭据，只读 registry）；
   - 再 `dry_run=false`，填 `target_tag`（`beta` / `latest` / `rc`）、`stage_tag`（如 `steer-next`）与各包版本（留空表示跳过），脚本会：
     1) 等齐所有目标版本可见；
     2) 校验 `stage_tag` 在所有包上都指向输入版本（防止误删其他批次或正式 tag）；
     3) 先逐包把 `target_tag` 提升到目标版本，再清理 `stage_tag`；
     4) 写入后轮询核对；任一步失败只回滚本次确认写入的改动，不覆盖他人并发改动，并输出未恢复清单。
5. 线上验证（源站为准，不要被镜像缓存误导）：

```bash
R=https://registry.npmjs.org/
npm dist-tag ls @blueking/chat-helper --registry $R
npm dist-tag ls @blueking/chat-x --registry $R
npm dist-tag ls @blueking/ai-blueking --registry $R
npm dist-tag ls ai-blueking-docs --registry $R
npm view '@blueking/ai-blueking@beta' version --registry $R
```

`mirrors.tencent.com/npm` 刷新有延迟，若源站已正确而镜像仍显示旧 tag，等待镜像刷新即可。

## 版本号与 dist-tag 规则

- `version` 留空时仅支持自动递增 prerelease 号（如 `3.2.1-beta.3` → `3.2.1-beta.4`）；正式版必须显式指定版本号，否则 bump 脚本会报错，不会误发 `latest`。版本号必须是严格 semver（不含 `v` 前缀、prerelease 数字段不带前导 0）。
- `publish-ai-blueking-docs.yml` 的 `npm_tag` 必填且只能是 `^[a-z][a-z0-9._-]*-(next|stage|canary)$` 形式的临时 tag（如 `steer-next` / `docs-next`）；`beta` / `latest` / `rc` 必须通过 `promote-npm-dist-tag.yml` 提升。
- `promote` 脚本保护 `latest` / `beta` / `rc` / `alpha` / `dev` / `tui` / `next` 不被作为 `stage_tag` 删除；`target_tag` 仅允许 `beta` / `latest` / `rc`。
- npm 同版本不可覆盖：如果线上已存在同版本，docs workflow 会核对线上 `dist.integrity` 与本次 tgz 是否一致；不一致直接失败并提示换新版本号。

## 旧分支 / 其他分支

- GitHub 的 `workflow_dispatch` 使用触发时所选 ref 下的 workflow 定义；三个核心包 workflow 的 `target_branch` 默认值已从 `2.0.0` 改为 `develop`。旧维护线（如 `2.0.0`、`2.2`）发布时：
  - 在包含该 workflow 定义的旧分支上触发（“Use workflow from” 选择该旧分支），并显式填写 `target_branch` 为同一个旧分支，确保触发 ref 与目标分支一致；
  - 不要在 `develop` 触发后填旧 `target_branch`；
  - `publish-ai-blueking-docs.yml` 与 `promote-npm-dist-tag.yml` 仅允许上游 `develop`（并受 `npm-release` 环境保护），不用于旧分支。

## 失败与恢复

- **发布前失败**：修复后重跑即可；目标版本尚未写入 npm。
- **npm 已写入但回写提交失败/被取消**（分支保护 / 分支前进 / push 被拒 / 排队请求被替换）：
  - 不要 force push；
  - docs 包：`publish` 与 `commit-release` 是分开排队的 job，若在两者之间插入了其它发布或 `commit-release` 被新请求替换/取消，版本可能已发布但版本提交未回写；请先核对线上版本与 integrity，再用新的普通提交补齐 `src/frontend/web/package.json` 版本，或在分支前进后用同版本重跑 workflow（会核对线上 integrity、跳过发布，再尝试回写）；
  - 核心三包：按回写失败提示手工补提交版本/fixtures 变更，不要覆盖已发布版本；
  - 因此标准流程要求等当前 workflow 的回写 job 结束（成功或失败处理完）再触发下一包。
- **npm 显示 validating / 暂时 404**：promote workflow 会等待 `version_wait_seconds`（默认 900s）；docs publish 会等待 `verify_timeout_seconds`（默认 900s）。超时后先核对源站版本是否存在与 integrity，再决定同版本重跑还是换新版本。
- **promote 部分失败**：脚本自动回滚本次确认的改动；未确认恢复的条目（包括写后读标签失败的情况）会打印恢复清单，此时日志不会声称已全部恢复。若回滚因权限/网络失败，按清单人工核对，不要盲目重复执行。
- **不要**：unpublish、force push 回写、复用已存在的版本号发布不同产物、直接删未确认归属的 dist-tag。
