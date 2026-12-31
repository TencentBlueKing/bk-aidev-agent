# 小鲸前端候选发布

## 维护者入口

在上游 [Actions → Release frontend candidates](https://github.com/TencentBlueKing/bk-aidev-agent/actions/workflows/frontend-release.yml) 点 **Run workflow**，分支选 `develop`，唯一字段 `version` 填本次 SDK 目标版本。发布期间可照常合入无关 PR，按需完成环境和 PR 审批。不要单独运行四个 Internal publish 工作流。无需手工改版本、提交、填 SHA、传 run ID 或刷新锁文件。

**可见性**　四个 npm 包都公开发布到 `rel-<表单 run ID>-stage`。候选可以按精确版本安装。候选表单不会移动 `beta`、`rc`、`latest` 等标签。正式提升须另走下文的人工审批。**PyPI 上传会立即公开**，没有对应的候选标签或事务回滚。下游步骤失败不会撤回已发文件。

## 版本与源提交

- 仅允许严格递增的稳定版或 `alpha.N`、`beta.N`、`rc.N`，拒绝前导零、构建元数据、preview、范围和前缀。Python 对应 `aN`、`bN`、`rcN`。精确查询 npm 和 PyPI，只把 404 视作空位，冲突或查询异常停止。即使版本已存在且内容相同，新批次也不能认领。
- 首次从核心三包 `3.2.0-beta.8`、ai 的 chat-x peer 和 web 三项 devDependencies `3.2.0-beta.7`、插件及两个内置模板 pin `3.2.0b8` 收敛到 `3.2.0-beta.9` / `3.2.0b9`。ai 的两个 SDK dependencies 保留 `workspace:*`，打包时展开为精确版本。此后要求原版本对齐；ai 若声明 `peerDependencies['@blueking/chat-x']` 则必须等于三包版本，未声明时表单不会补回。
- docs 按 `web/package.json` 自己的预发布序列计算。以首批为例，`3.2.1-beta.3` → `3.2.1-beta.4`，若已占用则依次尝试 .5 等，最多 100 次。正式版基线没有安全的自动递增规则，停止。版本在准备时固定，重试不重新选版。
- 表单启动时的 `github.sha` 为 B。prepare 将版本清单和锁文件变更提交到兼容的 develop 最新提交，得到准备提交 P。reserve 在上游 develop 调度四个子运行，核实四个真实 `head_sha` 一致后才授权。这个提交是发布来源 **S**。通常 S 等于 P。若排队期间仅合入 Adapter 等无关改动，S 可以是 P 的后继。每个子运行的 workflow、checkout、构建、OIDC 和证据都固定在 S。
- S 的 web importer 保留精确 specifier，三个 resolution 临时链接到同一工作区，并保留上一版 registry 快照。准备前检查旧摘要和依赖图，两套工作区分别冻结校验。docs 构建前根据三个已验收的 tarball 更新 web 解析、包条目、已声明的 peer、快照和 SHA-512，执行冻结安装。只有 SDK 版本和摘要可变；外部依赖图发生变化时，须先在普通开发 PR 更新 `src/frontend/pnpm-lock.yaml` 并通过冻结校验，表单刷新 SDK 快照时沿用锁文件里已有的外部解析，不会自行升级外部依赖。最终回写 job 从干净的 S 重算，只能提交 `src/frontend/pnpm-lock.yaml`。没有 push 发布入口。

文档站的导航和版本徽标读取 `web/package.json` 中三个 SDK 的精确依赖。通用安装命令只写包名，发布时不改 README、Wiki、示例或更新日志。builtin 和 remote 模板的 `aidev-ai-blueking` 依赖按同一 Python 版本更新。

### 并发合入与写入保护

- 准备前和选定 S 前，分别检查 B 到准备基线、P 到 S 的 Git 祖先关系与文件差异。前端目录、小鲸 Python 插件、模板、发布工作流、构建脚本及相关根配置变化会阻断选取新基线。当前任务只读取后继提交的 Git 对象，不切换工作区执行其代码。
- S 固定后，只要 develop 仍包含 S，普通业务代码可以继续合入，构建始终使用 S。构建前、写包前及回写时继续核对版本、依赖清单、锁文件、模板版本字段所在文件和发布控制文件。三个 SDK 的 `package.json` 允许后续提交只调整 `files` 打包列表，当前候选包仍按 S 的列表构建。锁文件或依赖变化会停止流程，避免覆盖新依赖。
- 仅 prepare 和 writeback 可以写仓库。对兼容的新基线，只在 Git 索引叠加白名单文件，重算完整 tree，调用 [createCommitOnBranch](https://docs.github.com/en/graphql/reference/commits#createcommitonbranchinput) 时指定 `expectedHeadOid`。并发前进时重新核验，最多尝试三次。准备只允许写 `PATHS`，回写只允许写前端锁文件。返回的提交必须以选定基线为唯一父节点，标题、批次和 tree 全部匹配。写入响应丢失时，在第一父链上按同样条件核实已落地的本批提交。严格 PR 回退仍执行下文的保护检查。
- 浅克隆按需取最多 256 层提交。祖先关系无法证明、历史改写、输入冲突或证据不全时停止。

## 权限与审批

1. 手动发起者和重跑人需要上游 write 以上权限。仅允许上游 `refs/heads/develop`。设置受保护的 `npm-release` 环境仅允许 develop，按仓库要求审批准备、各写包 job 及回写。准备先检查现有 `PYPI_TOKEN` 非空。仅 PyPI 上传步骤使用该项目的上传凭据。此流程保留原 PyPI token，未切换为 [PyPI Trusted Publishing](https://docs.pypi.org/trusted-publishers/using-a-publisher/)。
2. 允许工作流按 job 申请 `contents: read` / `actions: read`，调度 job 另需 `actions: write`，两个提交 job 需要 `contents: write` 和 PR 回退所需 `pull-requests: write`。若必须走 PR，允许 GitHub Actions 创建 PR、仓库允许 squash，并由有权人员完成必要审批和检查。机器人发起的 PR 可能还需点 **Approve workflows to run**。仅支持普通 squash 规则，强制 merge queue、禁止机器人写入等策略需维护者处理。不要授予绕过保护的权限。
3. 已知 develop 规则要求线性历史、禁止删除和非快进。经典保护和 Actions 权限设置曾返回 403，不能依此推断可写。提交权限由实际受限写验证，调度权限由首次 dispatch 验证，均在写包前。无权时看失败步骤的 API 路径与状态。无需增加 PAT。外部凭据有效性和 Trusted Publisher 配置无法靠一次只读请求保证。
4. 四个包保持下表同名 workflow 绑定，仓库 `TencentBlueKing/bk-aidev-agent`，环境 `npm-release`，允许 npm publish。用 GitHub 托管 runner、Node 24、npm 11.21.3，仅 npm 写 job 有 `id-token: write`，显式启用 provenance，无 `NPM_TOKEN`。按 [npm Trusted Publishers](https://docs.npmjs.com/trusted-publishers/) 的调用方身份限制，发布 job 留在各自独立的顶层 workflow，避免 workflow_call 改变身份。

### 必须走 PR 时的额外条件

[合并 API 的 sha](https://docs.github.com/en/rest/pulls/pulls#merge-a-pull-request) 只能锁定 PR head。准备和回写均要求这个 head 是以预期基线为唯一父节点的单提交，同时由 GitHub [严格必需检查](https://docs.github.com/en/repositories/configuring-branches-and-merges-in-your-repository/managing-protected-branches/about-protected-branches#require-status-checks-before-merging) 在合并时强制它包含最新 develop。这样即使最后一次查询后 develop 又快进，原 head 也无法通过服务端合并检查。

创建 PR 分支前和请求 squash 前，工作流必须能从 [GraphQL 分支保护规则](https://docs.github.com/en/graphql/reference/branches#branchprotectionrule) 读到 develop 的有效经典保护。必须至少指定一项能在发布 PR 上运行的必需检查，勾选要求分支保持最新、强制管理员也遵守保护，禁止强推和删除，PR 绕过名单为空。审批期间不要更改保护或 PR 的分支。若只有 ruleset、保护不可读、允许绕过或只启用宽松检查，自动 PR 路径在写 develop 前停止。由维护者核对策略后再从原 run 恢复，不能凭当前无冲突手动放行。允许直接受限提交的仓库仍走 `expectedHeadOid`，无需额外开启 PR 保护。

## 跟踪主运行与四个获授权的子运行

表单 run 全程持有 `frontend-release-batch`，不取消正在运行的批次。GitHub 默认只保留一个待运行批次，请勿重复提交。内部写 job 用独立的 `npm-release-write`，不抢父锁。主 run Summary 给出 B、P、S、版本和各子 run 链接。依据 [GitHub 触发语义](https://docs.github.com/en/actions/how-tos/write-workflows/choose-when-workflows-run/trigger-a-workflow)，显式用 GITHUB_TOKEN [dispatch develop](https://docs.github.com/en/rest/actions/workflows#create-a-workflow-dispatch-event)，API 版本 2026-03-10，记录返回的 workflow_run_id，不猜最新 run。

GitHub 调度接受分支或标签。reserve 连续调度四个 develop 工作流，逐一核实返回的 run ID、工作流、机器人身份、来源和 attempt。如果调度途中合入无关提交导致 SHA 不一致，该组没有授权，最多重新选取三组。旧组无法取得授权，会在构建前退出。父运行只上传一份不可拆分的 `grant-<B>-<P>-<S>-<父 attempt>-<helper ID>-<chat ID>-<ai ID>-<docs ID>`。只认本批唯一有效的授权，重复、过期、缺项、错误 ID 或其他 SHA 均拒绝。

子运行可以同时出现在 Actions 中。下游在只读 job 中等候上一包完成，最多约 300 分钟，不占用发布写锁。继续前重新核对所有前序运行均为同 S、同批且成功。每次授权还要核对父运行状态和发起者权限，核对准备提交、上游 develop 来源、子运行 ID 与 `github.sha`、`head_sha`、workflow SHA。每包仍按下表顺序构建和发布。

| 顺序 | 独立工作流 | 门禁和产物 |
| --- | --- | --- |
| 1 | publish-chat-helper.yml | @blueking/chat-helper 构建、声明、入口、实物摘要和标签 |
| 2 | publish-chat-x.yml | @blueking/chat-x 另验 MCP 构建、bin、生成索引和空目录 CLI 启动 |
| 3 | publish-ai-blueking.yml | 只接受父 run 指定的两份同 S 同批证据。验证依赖及 peer 精确版本，先用待发 tgz 跑独立 Vue 3 严格 peer、单实例、Vite、happy-dom ChatBot 冒烟，再发 @blueking/ai-blueking 并从 registry 按精确版本复跑。随后构建和发布 aidev-ai-blueking 的 wheel 与 sdist |
| 4 | publish-ai-blueking-docs.yml | 验证三包证据、刷新锁、冻结安装、测试和构建，检查 ai-blueking-docs 的 exports、静态入口和无 SDK 运行时依赖，再发候选 |
| 回到表单 | writeback | 复核四份证据，从 S 计算锁差异，保留兼容的后继提交，Summary 给出最终提交 |

工作流分页读取每个子 run 的 artifact，按固定名称分别要求唯一、有效且 ID 不同的构建物、写入记录和当前验收证据。下载原 tgz 重算 SHA-512，核对写入记录与证据中的构建 ID、原写入 attempt 和批次字段。核对每个子 run 的 tgz、`release-write-record-*` 和 `release-evidence-*-attempt-N`。原写入 attempt 与验收 attempt 可不同，证据必须匹配当前成功 attempt、构建 artifact ID、包名、版本、S、批次 tag 和 registry 实物 SHA-512。PyPI 核对 `ai-blueking-pypi-dist/manifest.json`、`pypi-receipts-*` 与 [精确版本 JSON](https://pypi.org/pypi/aidev-ai-blueking/3.2.0b9/json) 中两个文件的 SHA-256。最后检查四包的 npm provenance 和候选 tag，确认正式标签未移动。

### PyPI 上传确认

静态资源构建对两套工作区均启用冻结安装。只接受原清单中的 `py3-none-any.whl` 和 sdist，校验文件名、项目元数据和 SHA-256。通过 [PyPI Upload API](https://docs.pypi.org/api/upload/) 逐件提交，禁止重定向。相同文件的重复请求在 [Warehouse 实现](https://github.com/pypi/warehouse/blob/main/warehouse/forklift/legacy.py) 中也可能返回 200。每次请求在 `comment` 中附带一次性随机标识 `bk-release-…`，会公开出现在 [文件 JSON](https://docs.pypi.org/api/json/) 的 `comment_text`，不含令牌。只有完整收到 200 且回读文件名、标识和摘要都匹配，才生成该文件的成功回执。

## 失败恢复

在 **原表单 run → Re-run failed jobs** 恢复。保留全部 artifact（配置 30 天，受仓库策略限制），不要全量重跑或另开同版本表单。父流程按已授权 ID [仅重跑子 run 失败的 job](https://docs.github.com/en/rest/actions/workflow-runs#re-run-failed-jobs-from-a-workflow-run)，等待新 attempt，成功 run 不重发。 若前序失败，下游可能在只读等待阶段失败。恢复时按顺序继续原授权中的子运行。旧版流程的运行仍绑定原工作流，不能用本次改动接管旧批次。

- **等待审批或超时**　检查 Summary 中 PR / 子 run，完成审批。PR 等待约 150 分钟，子 run 约 162 分钟。超时后从原表单恢复。不要改自动分支、标题或另行合并。
- **npm 写入后验收失败**　成功写入后先保存记录。只读步骤可重复等候可见性、下载实物、核对 tag 和出证。若命令结果不明、记录丢失或存在无证据的版本，停止核查，不能据同名版本、相同字节或其他 run 继续。必要时用新版本开新批次。
- **冒烟或 docs 失败**　候选冒烟失败时 ai 尚未写入，helper / chat-x 已公开。registry 冒烟失败则不进入 PyPI。后续 docs 失败不会回滚 SDK 或 PyPI。排除临时故障后重跑原表单失败项，源码修复须换新版本。
- **PyPI 部分上传**　只下载本 run 原始构建物和历次上传记录。`.json` 为成功回执，`.pending` 代表已收 200 待核实，重跑只回读该文件。`.unknown` 表示响应丢失或不明，停止自动恢复。确认已上传的文件后，只补传明确未上传的缺件。重复上传、标识或摘要冲突、额外文件、缺少原回执或构建物均须停止核查。不可覆盖、删除或用重建产物替换。
- **锁回写失败**　四包已发，单独重跑原表单失败的 writeback 即可，无需重发。若发布输入或锁文件发生冲突，或提交树、批次、证据不匹配，流程拒写。维护者应核查差异，按正常 PR 审核解决冲突，禁止强推、混用批次或手动改正式标签。

## 正式提升 npm dist-tag

### 一次性配置

由包维护者逐包在 npm Settings → Trusted publishing **新增** GitHub Actions 绑定。组织填 `TencentBlueKing`，仓库填 `bk-aidev-agent`，环境填 `npm-release`，workflow 只填文件名。保留下表原绑定的直接发布权限。新绑定勾选 **Allow npm dist-tag**，不开启直接 `npm publish`。不要删除或替换原绑定。

| npm 包 | 保留 publish 绑定 | 新增 dist-tag 绑定 |
| --- | --- | --- |
| @blueking/chat-helper | publish-chat-helper.yml | promote-npm-dist-tag.yml |
| @blueking/chat-x | publish-chat-x.yml | promote-npm-dist-tag.yml |
| @blueking/ai-blueking | publish-ai-blueking.yml | promote-npm-dist-tag.yml |
| ai-blueking-docs | publish-ai-blueking-docs.yml | promote-npm-dist-tag.yml |

[npm 的 OIDC dist-tag 权限](https://docs.npmjs.com/trusted-publishers/#managing-dist-tags-with-trusted-publishing)独立于直接发布，默认关闭。每包最多 10 个绑定，npm stage publish 是平台基础权限。使用 GitHub 托管 runner、Node 24 和 npm 11.21.3（11.x 至少 11.21.0）。无需 npm 长效凭据，公开标签查询或 whoami 不能证明写权限。

保护上游 develop，限制能修改工作流和发布脚本的人员。按 [GitHub 环境保护](https://docs.github.com/en/actions/reference/workflows-and-actions/deployments-and-environments) 为 `npm-release` 选择 Selected branches and tags，只允许 **branch** `develop`，不添加 tag 规则。指定独立 required reviewers，防止自审，禁止管理员绕过。仅提升的 write job 申请 `id-token: write`，两个 job 都只有 `actions: read` 和 `contents: read` 的仓库权限。提升与候选写 job 共用 `npm-release-write`，按 [queue: max](https://docs.github.com/en/actions/reference/workflows-and-actions/workflow-syntax#concurrency) 串行，最多 100 个等待项，超限的新请求会取消。不要靠提交顺序推断执行次序。

### 操作

1. 在上游 [Actions → Promote npm dist-tags](https://github.com/TencentBlueKing/bk-aidev-agent/actions/workflows/promote-npm-dist-tag.yml) 选 **Run workflow → develop**。填成功的候选**表单** `batch_id`，选 `target_tag`，保持 `mode=plan`，`confirm` 留空。不能输入子运行、版本、SHA 或 stage。四包必须全部匹配渠道，`latest` 只接受稳定版，`beta`、`rc` 分别只接受 `-beta.N`、`-rc.N`。docs 用 S 的独立版本，若渠道不同则整批停止。
2. 核对 Summary 的 B、P、S、子运行和 attempt、四包摘要、完整标签快照和 PLAN。确认业务授权及四个 npm 绑定后，再从 develop 新开一次，填相同批次和渠道，`mode=write`，`confirm` 精确填写 `PROMOTE <batch_id> TO <target_tag>`。此运行先重新生成只读计划。审批人必须核对**本次**计划与预期一致再批准环境。审批后若 develop、证据或标签快照发生变化，停止并重新计划。
3. 例，批次 `51488430971` 选 `beta`，确认串 `PROMOTE 51488430971 TO beta`。预期三个 SDK 的 beta 从 `3.2.0-beta.8` 到 `3.2.0-beta.11`，docs 从 `3.2.1-beta.3` 到 `3.2.1-beta.6`。逐包更新目标后，先统一复读四包（包括已对齐而跳过的包），确认每包目标和 `rel-51488430971-stage` 均指向该包的精确版本。任一缺失、漂移或不可读时不开始清理。每次删除前仍复查该包，完成后回读四包并检查其余标签（含失败批次的 stage）。无需重发 npm 或 PyPI。此例同样受证据保留期和实时校验约束。

信任依据是上游受保护分支上的同批授权和 GitHub [运行记录](https://docs.github.com/en/rest/actions/workflow-jobs)、[不可变归档及摘要](https://docs.github.com/en/rest/actions/artifacts)，不依赖未验签的 provenance 文本。只接受统一授权协议生效后的表单。核对 B → 准备提交 P → S → 当前 develop、批次 prepare 和 lock 提交、授权内容与四个精确子 ID。要求原构建、原发布和当前验收的归档绑定正确的 run、SHA、成功上传步骤和时间窗。原授权或写入可来自较早 attempt，验收必须对应当前成功 attempt，子运行不能晚于表单验收。只读 job 按 GitHub SHA-256 验证 ZIP，核对记录、tgz 内清单和 registry 实物 SHA-512，不安装候选。写 job 重新查询授权、运行、归档 ID 和摘要、版本、npm 实物及标签并重算计划指纹，不解包 Actions 归档。缺失、过期、混批、旧协议或 stage 不符均拒绝。证据无法恢复时必须以新版本重新完成候选流程。

### 提升中断与恢复

- **先停写**。取消、超时、断连均可能发生在服务端生效之后。保留 plan 和 write 日志，暂停同包手工变更，查清排队请求。按四包的 `before`、PLAN、ISSUE、VERIFIED、RESTORED 与 UNRESOLVED 逐项列出包、标签、原值、预期和现值。`null` 表示标签不存在。强制取消可能没有回滚日志，即使最后一项没有 VERIFIED 也要查。
- **重新取证**。对四个包逐个运行只读的 `npm dist-tag ls <包名> --registry=https://registry.npmjs.org/`，等待可见性稳定，核对精确版本和摘要。网络异常、先旧值后超时或发现第三方改写时不要盲目重发。npm 没有跨包事务或标签条件写，整批复读是逐包进行的，无法完全排除读写间竞态、同值改写、缓存或延迟生效。
- **保留已见冲突**。从首次快照到最后复核，每次读包都核对目标和本批 stage，包括已对齐、跳过或尚未写入的标签。写入等待生效时允许该标签短暂返回写前值，其余标签须符合当前步骤的预期。发现冲突立即停止前向写入，禁止补偿冲突标签，其他标签仍逐项核实。UNRESOLVED 中的 `conflict` 记录首次冲突值，`observed` 记录末次复核结果。两者不一致时保留两份读数，不得据后一次读数解除冲突。
- **核对自动回滚**。失败后逆序复查已发命令。即使写入已 VERIFIED，补偿前读到原值也不能证明恢复。仅在未见外部冲突且间隔 3 秒连续两次读到本次写入值时才补偿，原来不存在才移除。每项补偿后回读，逆序处理结束再独立核对四包的目标与 stage 快照。按 UNRESOLVED 的 `from`、`to`、`observed` 和 `reason` 人工复核，`unreadable` 表示末次不可读，`untouched` 表示本次未写该标签。单项 RESTORED 不能代表整批恢复，末次读到原值也不能消除前面的未决项。
- **按实况处理**。全部目标已对齐且四个 stage 已清理时仅复核留档。若四个 stage 仍正确，可重新 plan，已对齐的目标会跳过，重新授权后新开 write。禁止重跑旧 write。若只清理了一部分或有未知项，流程拒绝继续。由维护者根据原快照、写入日志和 registry 审计确认归属后另行审批恢复，先逆序还原确属本次删除的 stage，再逆序恢复确属本次变更的目标。每项写前重新比对，出现其它值立即停止，写后再次回读全部四包，不能把同名候选手工改绑到别的批次。

## 本地回归

在仓库根目录运行 `node --test scripts/*.test.mjs` 和 `test-frontend-release.yml` 的 actionlint 命令。固定的 v1.7.12 尚不认识 queue，CI 仅忽略该键的旧语法误报，另用测试校验队列值。隔离演练使用临时 Git 仓库和模拟的 Actions、npm、PyPI，不验证线上权限、真实 OIDC 或注册表写入。当前 ChatBot 冒烟覆盖公开挂载和渲染，首次引入 features 接口时应同步增加可见行为正反例。

本地只读核验需要最新上游 develop 完整历史、Node 24、已具备上游只读权限的 gh、tar 和 unzip。例如 `BATCH_ID=51488430971 TARGET_TAG=beta node scripts/promote_npm_dist_tags.mjs plan`。本地不支持写入。
