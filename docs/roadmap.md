# molt 发展路线建议

2026-11-21（UTC+8），基于本地源码 `9568a60`、工作区文档和 Linux x86_64 rc8 候选包的既有验收记录。开源是可选择的发展方向，公开范围与发行时间由维护者决定。

> 文档职责：本文负责近期执行顺序、当前路线与明确延期项；当前阻塞、NEXT 与证据索引见 [DASHBOARD](../project-management/DASHBOARD.md)，阶段门槛与长期边界见 [长期架构](roadmap/long-term-architecture.md)，统一导航见 [docs/README.md](README.md)。除 §0 外，本文保留 2026-11-21 基线的建议与旧验收叙述，仅作历史参考，不构成当前授权或交付承诺。

## 0. 当前路线与状态摘要（2027-01-01）

P2-4 离线工程准备 **CLOSED（offline only）**，[生产接线及单次签令](operations/FINAL-EXECUTABLE-AUTHORIZATION.md)待独立验收，真实 Run 未授权、入口默认关闭；剩余差距见[收口记录](recovery/p2-4-offline-closure-2027-01-01.md)。M4 开放，Windows/KVM 延期至 Phase 2 完成。

> 本节只保留当前状态与近期执行路线；完整历史进展已归档到 [2026-12-31 进展归档](recovery/roadmap-progress-archive-2026-12-31.md)。当前阻塞、NEXT 与证据索引以 [DASHBOARD](../project-management/DASHBOARD.md) 为准；阶段门槛与长期边界以 [长期架构](roadmap/long-term-architecture.md) 为准。文档本身不授予实现、实验、部署或外部操作授权。

- **Phase 0 / Phase 1：** Phase 0 DONE；Phase 1 DONE（2026-12-29，[ADR-0031](decisions/0031-phase1-closure-2026-12-29.md)）。独立参与者条件 C-2 已移除；C-1/C-3/C-4/C-5 按该 ADR 收口，诊断与合成口径保留，C1–C10 原生能力行不因此升级。证据见 [Phase 1 收口记录](recovery/phase-1-closure-2026-12-29.md)。
- **Phase 2（Agent Platform）：IN PROGRESS**（[ADR-0038](decisions/0038-phase2-entry-and-m5-slice.md)）。冻结路线为 **P2-0 → P2-1 → P2-2 → P2-3 → P2-4 → P2-5**：
  - **P2-0 DONE / CLOSED — M5-S3 CLOSED**（`89388cd`，2026-12-31，[关闭记录](recovery/m5-s3-closure-2026-12-31.md)）：S3a–S3d 已合并，V1–V8 验收与独立复算有记录；真实模型调用、外部业务副作用、生产故障注入仍未授权，Router 沙箱不可用与未验证恢复能力 `unavailable` 等限制保留。[ADR-0045](decisions/0045-molt-responsibility-boundary-and-agent-facing-interface.md) 为 P2-0 范围裁决依据。
  - **P2-1 — M4 重评结论已获维护者接受（2027-01-01），M4 暂不关闭**。R1/R10 共用首条绑定证据已补并经非实现方独立复算通过，A 类证据缺口解除；R1/R10 仍为 `PARTIAL`，见 [M4 验收矩阵](recovery/m4-acceptance-matrix.md)。
  - **P2-2 DONE / merged** [Session 最小 fork/restore](decisions/0047-session-fork-restore.md)（PR #189，main `6c66a63`；切片范围与限制见 ADR-0047，M4 仍开放）；**P2-3 DONE / merged** [离线 proc.exec + 受控 model.invoke](decisions/0048-offline-proc-exec-model-invoke.md)（PR #191，main `f8f6390`；仅离线合成零实费切片，真实 bwrap 正向与真实模型/费用未验证）；**P2-4 离线准备** [ADR-0049](decisions/0049-bounded-real-run-offline-preparation.md) merged (`8b96e13`)，[离线接线验证](decisions/0050-bounded-run-harness-wiring-and-durable-gate.md) 已合并（#194），[最终路径离线整合](decisions/0051-bounded-execution-path-integration.md) Accepted / merged（PR #195，main `09342b9`），[真实传输离线准备](decisions/0052-bounded-transport-offline-preparation.md) 已合并（#197，71a5d09），[HTTPS 与身份隔离准备](decisions/0053-bounded-real-transport-and-isolation-preparation.md) 已合并（#199，0920b36）；P2-4 离线工程准备 **CLOSED（offline only）**，ThinkPad mock 部署验收通过，真实 Run 未授权、真实入口关闭，剩余差距见[收口记录](recovery/p2-4-offline-closure-2027-01-01.md)；Windows/KVM 延至 Phase 2 完成后，M4 开放，M6/M7 未启动；**P2-5 PENDING** Phase 2 CLOSE。
  - M5-S1/S2/S3a–S3d 已合并；Phase 2 完成条件尚未全部满足。
- **并行研究：** M6/M7 仅做 `pre-research` / `formal=false` 预研（[M6 派发评估预研](research/m6-dispatch-evaluation.md)、[Completion & Reflection 预研](research/completion-reflection.md)、[Collaborative Evolution 预研](research/collaborative-evolution.md)），不构成正式 M6/M7 验收、Phase 3 进入或实现承诺。
- **授权口径：** 早期 Adapter v0、L3 无模型探针、M3 独立试用材料与历次切片授权的原始记录见归档和各专门文档，仅作历史/可选产品记录，不自动延续为当前授权。Phase 5 及任何自治权限提升仍须逐项审批；真实模型调用、生产副作用、外围设施部署均未授权。
- **历史记录：** 2026-11-21 以来的建议与 R01–R04/I01–I07 等旧基线记录保留在本文后续章节，仅作历史参考；2026-12-30/31 的执行进展原文见 [2026-12-31 进展归档](recovery/roadmap-progress-archive-2026-12-31.md)。

## 当前候选包边界

I01–I07 已在本地 rc8 候选包上完成单用户安装、升级与恢复验收。rc8 的验收记录由维护者保管。开发者可按[构建与验包手册](operations/v2-release-checklist.md)从公开源码构建候选包，并记录所用源码和制品的 SHA-256。真实用户管理器中的 transient unit 已演练，持久启用、登录自启、多用户权限隔离和正式环境责任确认仍待专项验收。

**建议将 molt 定位为面向 Agent 工具开发者的本地状态版本与审计工具。** 一套配置、提示词或工具定义常常需要一起变更。molt 把它们和修改理由一起提交。作业在启动时固定一个版本，回退后，新作业可以读取旧配置，已经运行的作业可以继续读原来的版本。首个目标用户是需要回答“这次作业用了哪套文件、为什么改、怎样恢复”的开发者和工作流维护者。

## 项目已经能交付什么

| 使用者的任务 | 已有入口与边界 |
| --- | --- |
| 把已有作业接入版本管理 | `molt project` 支持编辑、预览、带理由保存和回退。`read-tree` 返回已提交快照的目录，读者可以是脚本、批处理作业或某个 Agent 运行时。程序负责加载文件。OpenCode 已有专用启动入口。当前工作区由一个本机 OS 用户独占。[项目级 CLI](operations/version-cli.md#项目级-cli) |
| 给自己的应用接入事务存储 | Rust kernel 通过 Unix socket 管理不透明对象和 manifest，提供单写者提交与恢复。调用方在写入前保存 request ID 和原参数，结果未知时据此查询或恢复。实际业务结果由业务系统核验。[集成契约](operations/external-integration.md) · [最小 Python 示例](../examples/opaque_client.py) |
| 审计和维护既有状态 | 操作者可按事件查询保存理由。可选的模型摘要区分原始记录、可重算事实与推断。当前产品入口和 Linux x86_64 候选包已退出 v1 只读语义审计与显式迁移，旧状态可用历史归档在独立副本上处理。[架构](architecture.md) · [发行记录](operations/v2-release-1.1.0.md) · [退出决定](decisions/0019-retire-v1-compatibility.md) |

## 1. 独立试用方法（可在 External Harness Conformance 前启动）

本节描述试用方法与记录方式；试用可以用现有材料先行启动，不改变页首的执行排序。

首次试用只需一个本地 Linux 工作区和一个能读文件的程序。[入门手册](operations/project-quickstart.md)给了从源码或候选包启动的步骤。[项目级 CLI 详细手册](operations/version-cli.md#项目级-cli)中的通用示例使用 Bash 和 jq，无需安装 OpenCode、配置模型或提供账号。

1. 在空工作区把 `settings.json` 和 `instructions.md` 作为一组文件，带理由保存 A、B 两版。作业启动时调用一次 `read-tree`，从返回的同一目录读取两份文件，并留存本次快照 ID。
2. 固定 B 后回退到 A。逐份核对新读者看到 A、原读者仍看到 B，并用 B 的事件 ID 找到修改理由。想从 A 接着编辑时，从 A 建分支。回退本身只切换活动快照。
3. 请一位没参与实现的开发者只凭可分享的文档，把同样的步骤用在自己的工具上。记录首次成功读回的耗时、需要口头解释的步骤，以及版本或理由实际帮他回答了什么问题。这个结果用来选下一次改动。首屏入口应与此顺序一致，后续同步中英文 README 时把 OpenCode 例子放在通用路径之后。

本次按当前手册，从源码和含项目 CLI 的 Linux 候选包（SHA-256 `13a09592c1e0f982ff697dbfbc820375bf33c54725881e83863d8aa21ed29930`）各跑了一遍合成示例。旧导出读到 B 的 `full`，新导出读到 A 的 `short`，审计读到 B 的保存理由。试用开始后，验收看独立开发者能否用自己的程序出示两组文件内容、快照 ID 和理由，并说明这解决了什么实际问题。

独立试用的记录格式见[独立试用记录](operations/independent-trial.md)。在维护者授权前，模板只用于合成或脱敏输入的本地演练，不要求接入真实账号或外部服务。

## 2. 让对外承诺进入常规回归

| 工作项 | 下一步与验收 |
| --- | --- |
| 项目 CLI 和安装包 | CI 接入项目 CLI 故障注入及安装版通用读者回归。已在本机隔离环境运行，并从仓库外用安装后的 wheel 和随包 kernel 核对文件字节、保存理由、原 ID 恢复与旧状态零写入。[项目 CLI 测试](../tests/test_project_cli.py) · [CI](../.github/workflows/ci.yml) · [验包脚本](../packaging/release/verify-bundle.sh) |
| 备份与迁址 | 已在隔离副本模拟源目录不可用，核对已提交快照、审计、未保存编辑、旧导出及两个断线点的未决请求。现有 CLI 配合手册即可恢复，编辑与导出目录需要另行备份。[工作区备份与恢复](operations/version-cli.md#工作区备份与恢复) |
| 用第二种读者检验接口 | 已提供 Node.js CLI reader 示例，可将固定快照和文件读入调用方作业，不需要 Molt SDK。尚无未参与实现者的真实作业试用和反馈；用其结果决定是否存在值得稳定化的共用接口。[Node.js 示例](../examples/project-reader.mjs) · [外部集成契约](operations/external-integration.md) |

### 工程执行顺序

以下为 2026-11-27 历史记录，保留原证据口径。

R01、R02 和 R03 的本地候选验收结果均为文档自述（未复核；绑定旧候选 commit `3e7d01bb1ea32f307fbb109553f7bf9b968861b6`；GitHub-hosted CI run `45972772110` 未取证；不得视为当前 main CI 结论）：本段原记录称该 run 的六个 job 全部成功。R04 仅在独立试用或后续复现不能由现有 CLI 和手册处理的恢复缺口时启动。未参与实现者的试用反馈尚未取得。

| 任务 | 改动入口 | 验收 |
| --- | --- | --- |
| R01 · 源码回归 | `ci.yml` 中用开启 `fault-injection` 的 debug kernel 运行 `tests/test_project_cli.py`，并保留现有普通 kernel 集成步骤。CI 接线已核对。 | 文档自述（未复核；绑定旧候选 `3e7d01bb1ea32f307fbb109553f7bf9b968861b6`；run `45972772110` 未取证；不得视为当前 main CI 结论）：本地 Linux UDS 于 2026-11-27 通过 7/7，覆盖固定读取、未保存编辑保护、丢失回执恢复，以及两个故障点和两种路径状态下用原 request ID 恢复并保留后续编辑。候选 commit `3e7d01bb1ea32f307fbb109553f7bf9b968861b6` 的 hosted run `45972772110` 中相关 CI jobs 成功。 |
| R02 · 安装包冒烟 | `verify-bundle.sh` 核对随包手册和示例，并从仓库外调用已安装 wheel 与随包 kernel。 | 文档自述（未复核；绑定旧候选 `3e7d01bb1ea32f307fbb109553f7bf9b968861b6`；run `45972772110` 未取证；不得视为当前 main CI 结论）：本地 Linux x86_64 于 2026-11-27 通过：归档 SHA 校验、安装器升级/回滚检查、8 项包外事务测试，以及解包后的 Bash 和 Node 示例。固定 B 后回退到 A，逐字节核对旧、新读者，并按事件取回 B 的保存理由；同时核对恢复后的工作区、编辑与旧导出。候选 hosted run `45972772110` 的 `kernel` job（含候选 bundle 构建和仓库外冒烟）成功。 |
| R03 · 迁址演练 | 从 `molt/project_cli.py` 的 `Project._load` 和 `project-session.json` 入手。独立保存已提交工作区、未保存编辑和旧导出，用恢复副本及新目录配置演练。另做带未决请求的副本。 | 文档自述（未复核；绑定旧候选 `3e7d01bb1ea32f307fbb109553f7bf9b968861b6`；run `45972772110` 未取证；不得视为当前 main CI 结论）：本地 synthetic 候选于 2026-11-27 通过。单独迁移 workspace 可续用原 session；分别迁移 workspace、edits、exports 会拒绝旧 session 重绑且保留备份。新工作副本核对活动快照、审计、旧导出及 add/modify/delete 草稿，generation 不变。两个 kernel 断线窗口均用原 ID 恢复，5 项迁址/恢复回归通过。迁移不自动重绑绝对路径，按手册用新工作副本和人工编辑恢复。 |
| R04 · 修复恢复缺口 | 仅在 R03 复现阻塞时实施。先判定是否能由安全的手工作业解决。若需要 CLI 操作，先明确哪些路径可重新绑定、哪些会话与未决事务必须拒绝。 | 用迁址回归证明恢复可重复，失败保留原文件、原请求及审计，原路径上的活跃作业和既有导出仍按各自版本读取。 |

中英文 README 已链接到同一份项目工作区快速开始。试用阶段的下一步是由未参与实现者独立完成该流程并记录反馈。公开制品命名与许可核对按下节单独处理。

## 3. 如果决定公开分发

- **确认发行范围和第三方声明。** 当前产品采用 MIT。rc8 的源码、wheel 和 Linux x86_64 候选包均需绑定项目许可证正文与 14 个运行时 Rust crate 的第三方许可文本。构建时用锁定依赖图核对声明清单，公开分发前仍需明确历史材料的公开范围。[MIT 许可证](../LICENSE) · [包元数据](../pyproject.toml) · [第三方声明](../packaging/release/THIRD-PARTY-LICENSES.txt) · [构建脚本](../packaging/release/build-linux-x86_64.sh)
- **让安装者能选对制品。** 既有 kernel 发行归档和后续含 `molt project` 的候选包都使用过 `1.1.0` 文件名。给首个拟公开构建分配唯一版本或构建标识，把源码版本、SHA-256、支持平台和可用入口列在同一份发行说明中。用该归档从仓库外完成安装、首次读回、审计和恢复演练。[构建与验证](operations/v2-release-checklist.md)
- **给首批反馈一个可复现的入口。** 沿用贡献指南、CODEOWNERS 和 PR 模板。在公开入口写清如何报告问题，建议附制品版本、最小合成配置、复现命令和期望读到的版本。用一份新检出按贡献指南运行相关测试，验证贡献者仅靠公开材料就能定位和复现问题。[贡献指南](../CONTRIBUTING.md) · [PR 模板](../.github/pull_request_template.md)

获得试用反馈后，下一轮开发优先修复独立接入中实际遇到的第一个障碍。若多个工具都需要程序化访问，再决定 SDK 的稳定范围。若出现跨主机、多人共享的需求，再单独设计身份、授权与部署边界。现有单用户工作区可以先服务于各自独立部署的团队项目。
