# 小鲸前端候选发布

## 维护者入口

在上游 [Actions → Release frontend candidates](https://github.com/TencentBlueKing/bk-aidev-agent/actions/workflows/frontend-release.yml) 点 **Run workflow**，分支选 `develop`，唯一字段 `version` 填本次 SDK 目标版本。发布时预留 develop 的变更窗口，等待环境和必要的 PR 审批。不要单独运行四个 Internal publish 工作流。无需手工改版本、提交、填 SHA、传 run ID 或刷新锁文件。

**可见性**　四个 npm 包都公开发布到 `rel-<表单 run ID>-stage`。候选可以按精确版本安装。不会移动 `beta`、`rc`、`latest` 等标签，`promote-npm-dist-tag.yml` 仍只读。**PyPI 上传会立即公开**，没有对应的候选标签或事务回滚。下游步骤失败不会撤回已发文件。首次 docs Trusted Publisher 尚待真实验证，告知的期限为 **2026-12-24 11:33 UTC**，届时请核实绑定状态，不要为验证提前发包。

## 版本与源提交

- 仅允许严格递增的稳定版或 `alpha.N`、`beta.N`、`rc.N`，拒绝前导零、构建元数据、preview、范围和前缀。Python 对应 `aN`、`bN`、`rcN`。精确查询 npm 和 PyPI，只把 404 视作空位，冲突或查询异常停止。即使版本已存在且内容相同，新批次也不能认领。
- 首次从核心三包 `3.2.0-beta.8`、ai 的 chat-x peer 和 web 三项 devDependencies `3.2.0-beta.7`、插件及两个内置模板 pin `3.2.0b8` 收敛到 `3.2.0-beta.9` / `3.2.0b9`。ai 的两个 SDK dependencies 保留 `workspace:*`，打包时展开为精确版本。此后要求原版本对齐。
- docs 按 `web/package.json` 自己的预发布序列计算。以首批为例，`3.2.1-beta.3` → `3.2.1-beta.4`，若已占用则依次尝试 .5 等，最多 100 次。正式版基线没有安全的自动递增规则，停止。版本在准备时固定，重试不重新选版。
- 表单 run 的 `github.sha` 是基线 B。仅准备和回写 job 有仓库写权限。用 [createCommitOnBranch 的 expectedHeadOid](https://docs.github.com/en/graphql/reference/commits#createcommitonbranchinput) 比较 HEAD，准备只写 `scripts/frontend-release-version.mjs` 的 `PATHS` 中列出的清单和锁文件。若规则明确拒绝直接提交，先验证下述严格保护，通过后才创建同仓库分支和 PR，等待检查和审批，仅对原 PR head 请求 squash。提交必须只有一个父节点 B、批次标题正确且完整 tree 与本地白名单结果一致。此提交为 **S**。不强推，不绕过保护。
- S 的 web importer 保留精确 specifier，三个 resolution 临时链接到同一工作区，并保留上一版 registry 快照。准备前检查旧摘要和依赖图，两套工作区分别冻结校验。docs 构建前根据三个已验收的 tarball 更新 web 解析、包条目、peer、快照和 SHA-512，执行冻结安装。只有 SDK 版本和摘要可变，若外部依赖图发生变化，先在普通开发 PR 中处理依赖升级。最终回写 job 从干净的 S 重算，只能提交 `src/frontend/pnpm-lock.yaml`。没有 push 发布入口。

文档站的导航和版本徽标读取 `web/package.json` 中三个 SDK 的精确依赖。通用安装命令只写包名，发布时不改 README、Wiki、示例或更新日志。builtin 和 remote 模板的 `aidev-ai-blueking` 依赖按同一 Python 版本更新。

## 权限与审批

1. 手动发起者和重跑人需要上游 write 以上权限。仅允许上游 `refs/heads/develop`。设置受保护的 `npm-release` 环境仅允许 develop，按仓库要求审批准备、各写包 job 及回写。准备先检查现有 `PYPI_TOKEN` 非空。仅 PyPI 上传步骤使用该项目的上传凭据。此流程保留原 PyPI token，未切换为 [PyPI Trusted Publishing](https://docs.pypi.org/trusted-publishers/using-a-publisher/)。
2. 允许工作流按 job 申请 `contents: read` / `actions: read`，调度 job 另需 `actions: write`，两个提交 job 需要 `contents: write` 和 PR 回退所需 `pull-requests: write`。若必须走 PR，允许 GitHub Actions 创建 PR、仓库允许 squash，并由有权人员完成必要审批和检查。机器人发起的 PR 可能还需点 **Approve workflows to run**。仅支持普通 squash 规则，强制 merge queue、禁止机器人写入等策略需维护者处理。不要授予绕过保护的权限。
3. 已知 develop 规则要求线性历史、禁止删除和非快进。经典保护和 Actions 权限设置曾返回 403，不能依此推断可写。提交权限由实际受限写验证，调度权限由首次 dispatch 验证，均在写包前。无权时看失败步骤的 API 路径与状态。无需增加 PAT。外部凭据有效性和 Trusted Publisher 配置无法靠一次只读请求保证。
4. 四个包保持下表同名 workflow 绑定，仓库 `TencentBlueKing/bk-aidev-agent`，环境 `npm-release`，允许 npm publish。用 GitHub 托管 runner、Node 24、npm 11.21.3，仅 npm 写 job 有 `id-token: write`，显式启用 provenance，无 `NPM_TOKEN`。按 [npm Trusted Publishers](https://docs.npmjs.com/trusted-publishers/) 的调用方身份限制，发布 job 留在各自独立的顶层 workflow，避免 workflow_call 改变身份。

### 必须走 PR 时的额外条件

[合并 API 的 sha](https://docs.github.com/en/rest/pulls/pulls#merge-a-pull-request) 只能锁定 PR head。准备和回写均要求这个 head 是以预期基线为唯一父节点的单提交，同时由 GitHub [严格必需检查](https://docs.github.com/en/repositories/configuring-branches-and-merges-in-your-repository/managing-protected-branches/about-protected-branches#require-status-checks-before-merging) 在合并时强制它包含最新 develop。这样即使最后一次查询后 develop 又快进，原 head 也无法通过服务端合并检查。

创建 PR 分支前和请求 squash 前，工作流必须能从 [GraphQL 分支保护规则](https://docs.github.com/en/graphql/reference/branches#branchprotectionrule) 读到 develop 的有效经典保护。必须至少指定一项能在发布 PR 上运行的必需检查，勾选要求分支保持最新、强制管理员也遵守保护，禁止强推和删除，PR 绕过名单为空。审批期间不要更改保护或 PR 的分支。若只有 ruleset、保护不可读、允许绕过或只启用宽松检查，自动 PR 路径在写 develop 前停止。由维护者核对策略后再从原 run 恢复，不能凭当前无冲突手动放行。允许直接受限提交的仓库仍走 `expectedHeadOid`，无需额外开启 PR 保护。

## 跟踪五个 run

表单 run 全程持有 `frontend-release-batch`，不取消正在运行的批次。GitHub 默认只保留一个待运行批次，请勿重复提交。内部写 job 用独立的 `npm-release-write`，不抢父锁。主 run Summary 给出 B、S、版本和各子 run 链接。依据 [GitHub 触发语义](https://docs.github.com/en/actions/how-tos/write-workflows/choose-when-workflows-run/trigger-a-workflow)，显式用 GITHUB_TOKEN [dispatch develop](https://docs.github.com/en/rest/actions/workflows#create-a-workflow-dispatch-event)，API 版本 2026-03-10，记录返回的 workflow_run_id，不猜最新 run。

每步只授权父 run 中唯一未过期的 `grant-<包短名>-<S>-<子 run ID>`。子 run 在构建前及写包前校验授权、父 run 在执行、发起者权限、提交父节点与批次、上游仓库、事件、工作流路径、机器人身份、develop HEAD 和真实 `github.sha` / `head_sha` / workflow SHA。仅在前一步 run 完整成功后继续。源码、构建、OIDC 与证据都对应 S。

| 顺序 | 独立工作流 | 门禁和产物 |
| --- | --- | --- |
| 1 | publish-chat-helper.yml | @blueking/chat-helper 构建、声明、入口、实物摘要和标签 |
| 2 | publish-chat-x.yml | @blueking/chat-x 另验 MCP 构建、bin、生成索引和空目录 CLI 启动 |
| 3 | publish-ai-blueking.yml | 只接受父 run 指定的两份同 S 同批证据。验证依赖及 peer 精确版本，先用待发 tgz 跑独立 Vue 3 严格 peer、单实例、Vite、happy-dom ChatBot 冒烟，再发 @blueking/ai-blueking 并从 registry 按精确版本复跑。随后构建和发布 aidev-ai-blueking 的 wheel 与 sdist |
| 4 | publish-ai-blueking-docs.yml | 验证三包证据、刷新锁、冻结安装、测试和构建，检查 ai-blueking-docs 的 exports、静态入口和无 SDK 运行时依赖，再发候选 |
| 回到表单 | writeback | 复核四份证据，比较 S 并回写锁。Summary 给出最终提交 |

工作流分页读取每个子 run 的 artifact，按固定名称分别要求唯一、有效且 ID 不同的构建物、写入记录和当前验收证据。下载原 tgz 重算 SHA-512，核对写入记录与证据中的构建 ID、原写入 attempt 和批次字段。核对每个子 run 的 tgz、`release-write-record-*` 和 `release-evidence-*-attempt-N`。原写入 attempt 与验收 attempt 可不同，证据必须匹配当前成功 attempt、构建 artifact ID、包名、版本、S、批次 tag 和 registry 实物 SHA-512。PyPI 核对 `ai-blueking-pypi-dist/manifest.json`、`pypi-receipts-*` 与 [精确版本 JSON](https://pypi.org/pypi/aidev-ai-blueking/3.2.0b9/json) 中两个文件的 SHA-256。最后检查四包的 npm provenance 和候选 tag，确认正式标签未移动。

### PyPI 上传确认

静态资源构建对两套工作区均启用冻结安装。只接受原清单中的 `py3-none-any.whl` 和 sdist，校验文件名、项目元数据和 SHA-256。通过 [PyPI Upload API](https://docs.pypi.org/api/upload/) 逐件提交，禁止重定向。相同文件的重复请求在 [Warehouse 实现](https://github.com/pypi/warehouse/blob/main/warehouse/forklift/legacy.py) 中也可能返回 200。每次请求在 `comment` 中附带一次性随机标识 `bk-release-…`，会公开出现在 [文件 JSON](https://docs.pypi.org/api/json/) 的 `comment_text`，不含令牌。只有完整收到 200 且回读文件名、标识和摘要都匹配，才生成该文件的成功回执。

## 失败恢复

在 **原表单 run → Re-run failed jobs** 恢复。保留全部 artifact（配置 30 天，受仓库策略限制），不要全量重跑或另开同版本表单。父流程按已授权 ID [仅重跑子 run 失败的 job](https://docs.github.com/en/rest/actions/workflow-runs#re-run-failed-jobs-from-a-workflow-run)，等待新 attempt，成功 run 不重发。

- **等待审批或超时**　检查 Summary 中 PR / 子 run，完成审批。PR 等待约 150 分钟，子 run 约 162 分钟。超时后从原表单恢复。不要改自动分支、标题或另行合并。
- **npm 写入后验收失败**　成功写入后先保存记录。只读步骤可重复等候可见性、下载实物、核对 tag 和出证。若命令结果不明、记录丢失或存在无证据的版本，停止核查，不能据同名版本、相同字节或其他 run 继续。必要时用新版本开新批次。
- **冒烟或 docs 失败**　候选冒烟失败时 ai 尚未写入，helper / chat-x 已公开。registry 冒烟失败则不进入 PyPI。后续 docs 失败不会回滚 SDK 或 PyPI。排除临时故障后重跑原表单失败项，源码修复须换新版本。
- **PyPI 部分上传**　只下载本 run 原始构建物和历次上传记录。`.json` 为成功回执，`.pending` 代表已收 200 待核实，重跑只回读该文件。`.unknown` 表示响应丢失或不明，停止自动恢复。确认已上传的文件后，只补传明确未上传的缺件。重复上传、标识或摘要冲突、额外文件、缺少原回执或构建物均须停止核查。不可覆盖、删除或用重建产物替换。
- **锁回写失败**　四包已发，单独重跑原表单失败的 writeback 即可，无需重发。若 develop 前进，或提交树、批次、证据有漂移，流程拒写。维护者应核查差异，按正常 PR 审核解决冲突，禁止强推、混用批次或手动改正式标签。

## 本地回归

在仓库根目录运行 `node --test scripts/*.test.mjs` 和 `actionlint .github/workflows/frontend-release.yml .github/workflows/publish-*.yml .github/workflows/promote-npm-dist-tag.yml`。隔离演练使用临时 Git 仓库和模拟的 Actions、npm、PyPI，不验证线上权限、真实 OIDC 或注册表写入。当前 ChatBot 冒烟覆盖公开挂载和渲染，首次引入 features 接口时应同步增加可见行为正反例。
