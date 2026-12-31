# molt 发展路线建议

2026-11-21（UTC+8），基于本地源码 `9568a60`、工作区文档和 Linux x86_64 rc8 候选包的既有验收记录。开源是可选择的发展方向，公开范围与发行时间由维护者决定。

## 0. 当前状态（2026-12-31）

- **Phase 1（Universal Integration）为 DONE（2026-12-29，ADR-0031）。** 维护者移除独立参与者条件（C-2），并以双端 C1-IA 诊断矩阵 16/16、C-3 隔离测试 5 passed、C-4 Node Reader 6 passed 与 C-5 规则应用收口 C-1/C-3/C-4/C-5；诊断限制与 C1–C10 未升级声明保留。详见[ADR-0031](decisions/0031-phase1-closure-2026-12-29.md)、[收口证据](recovery/phase-1-closure-2026-12-29.md)与[长期架构](roadmap/long-term-architecture.md#phase-1--universal-integration)。
- **Adapter v0 已合并。** PR #83 的 squash merge 为 `9f1971200f79b9a2f42425ec335674deb600eba1`，必需 CI 检查 6/6 通过。OpenCode 与 Codex 各有 7 组 L1 与 20 项必需 L2；离线 L2 使用真实 kernel。该 SHA 标识此次合并和 M3 制品基线，不代表永远最新的 main；最新提交见 [main 提交历史](https://github.com/FeiSaMa/molt/commits/main)。
- **L3 无模型探针：两端均为 BLOCKED（退出码 `3`）。** OpenCode `v2.4.4` 与 Codex `0.174.0-alpha.17` 各自的 PASS 用例为 `01`、`02`、`06`、`07`、`PROCESS-SUBSTITUTION`、`MISSING-BINARY`、`OBSERVER-MISSING`、`L3-INDEPENDENCE`；BLOCKED 用例为 `00`、`03`、`04`、`05`、`RECORDER-CALIBRATION`，原因均为 `descendant_observer_unavailable`。独立 Verify 复现了两端相同的用例结果；**B7 尚未验收**。没有系统调用级后代观察器，endpoint 计数仅作诊断，不能证明零 provider 流量。OpenCode local-model 补充项仍为 BLOCKED：传输未实现，未尝试推理。fixture turn 不代表模型消费，正式 native C1–C10 能力行不升级。详见 [L3 逐端记录](operations/harness-adapters.md#2026-12-07-native-l3-probes)。2026-12-07 的观察器可行性门停在 OpenCode 多线程启动的 `clone3` 竞态（入口快照无法确定内核有效创建 flags），未建立后代覆盖，Codex 未启动；L3 仍为 partial/BLOCKED，`L3-ZERO-PROVIDER-R1` 文本已提出但未采纳。见 [L3 观察器环境要求](operations/l3-observer-requirements.md)。
- **M3：历史记录（独立试用材料就绪，2026-12-29 起不再作为 Phase 1 门槛）。** 合并后基线制品 `molt-harness-submit-recovery-9f19712.tar` 为 3,850,240 bytes，共 339 个成员；289 个普通文件的路径及 SHA-256 与源提交逐一匹配。制品 SHA-256 为 `de9c70dc9c24ed25dea45a55ea131a4965441edf0e8464e5b1d693475c07f1b7`。公开接收者块从相邻 `SHA256SUMS` 读取包名和摘要，不绑定固定源码版本。全新无 checkout、空缓存环境中 Bash 与 Node 均通过；篡改、错误摘要、畸形或多条校验和及不安全成员列表均以 `1` 退出，未解包、构建或运行示例。没有独立参与者或参与者反馈。详见 [M3 当前候选与接收者记录](operations/independent-trial.md)。2026-12-07 已刷新 `ac4eba4` 制品（3,952,640 bytes、355 成员，302/302 blob 匹配，11/11 负向样本拒绝），但其干净空缓存接收者复跑因国际出口不可用而 BLOCKED；`9f19712` 仍是最后完整验证候选，M3 仍为 `ready_for_independent_trial`，参与者字段留空。
- **2026-12-29 收口：** 独立参与者条件已从 Phase 1 删除；C-1/C-3/C-4/C-5 证据与限制见 [ADR-0031](decisions/0031-phase1-closure-2026-12-29.md)。
- **2026-12-30 推进路线（ADR-0032，D3 已于 2026-12-31 语义纠正）：** 工程主线先做 **M4 Run Binding**，M5 Session/Runtime 采用最小切片，再收口权限/审批/证据与 Phase 2 验收；M6/M7 研究支线并行积累 Miyu 真实任务集、observations 与评价函数实验，预研数据标 `pre-research`/`formal=false`，不冒充正式 M6 验收；正式 M6/M7 仍等 Phase 2 完成与真实 Run 证据。
- **2026-12-30 ADR-0033 裁决：** 维护者 FeiSaMa 裁决 ADR-0033 Accepted 并冻结最小 Binding v1 语义；实施顺序为 1 保留路径 → 2 裁决 ADR-0033（本轮） → 3 Snapshot 引用生命周期 → 4 Execution Descriptor → 5 Dispatch Intent + 恢复状态机 → 6 真实 Kernel/Harness 闭环。第 3–5 项具备必要保证前，不允许 Binding 驱动真实派发。
- **2026-12-30 ADR-0034/0035 接受：** 维护者 FeiSaMa 接受 ADR-0034 与 ADR-0035，冻结 Snapshot 引用保护与 Execution Descriptor 最小语义，并明确五项不变量：Descriptor 必须关联唯一且有效的 Binding；同一 Run 不允许静默替换已登记的 Descriptor；版本字符串、可变路径或 `latest` 不能独立证明输入固定；缺失或无法核验的必要输入明确标为 `unavailable`；输入不可用时不得进入真实 Dispatch。下一步为第 5 项 Dispatch Intent 与恢复状态机；派发边界不变，输入不可用不得进入真实 Dispatch。
- **2026-12-30 ADR-0036/0037 接受：** 维护者接受 ADR-0036（附两项限制：进程内一次性 IntentHandle 不构成跨进程恰好一次执行保证；确定性 dispatch_request_id 不等于外部 Harness 已支持幂等执行）；接受 ADR-0037 有限验证结论。暂停功能扩展，先对整个 `work/m4-run-binding` 分支进行跨切片整体审查。
- **Phase 2（Agent Platform）为 IN PROGRESS（2026-12-30，ADR-0038）：** 维护者正式启动 Phase 2；执行路线为 M4 补齐剩余不变量与正式验收（PARTIAL，并行追踪，真实派发所需安全与一致性保证在真实执行前解决）→ M5-S1 Session Metadata / Checkpoint（NEXT）→ M5-S2 Deny-first / 三态审批（PLANNED）→ M5-S3 外部执行最小接线（PLANNED）→ Phase 2 完整平台闭环验收（PENDING）；M6/M7 预研独立推进。
- **2026-12-31 ADR-0039 接受：** 维护者接受 M5-S1 Session Metadata / Checkpoint 设计方向（ADR-0039 Accepted）；`work/m5-s1-session` 推送为独立 PR 供评审，暂缓合并。M5-S1 尚未声明完成，Phase 2 仍 IN PROGRESS，M4 剩余项并行跟踪。
- **2026-12-31 M5-S2 IN PROGRESS（本地实现，未合并）：** 维护者接受 ADR-0040（Deny-first 判定、三态审批、24h TTL、`fs.read`/`fs.write` 首版范围）并在 `work/m5-s2-permissions` 进行本地实现。尚未提交、未合并、未验收，不改变 Phase 2 IN PROGRESS 与 M4/M5 其他状态；Runtime Enforcement、真实派发与 `always` 审批不在本切片。
- **2026-12-31 M5-S2 已合并（`e01efbe`）；M5-S3 设计提案（ADR-0041 Proposed）：** PR #178 squash 合并为 `e01efbe`（CI 12/12 pass），M5-S2 切片合入 main，不声明 M5 验收。维护者给出 M5-S3 目标架构与四切片路线（S3a Runtime Authorization Gate 纯离线 → S3b 一次性授权消费与隔离执行边界 合成任务 → S3c OpenCode 真实 Harness 最小接线 → S3d 故障注入与恢复验收），[ADR-0041](decisions/0041-m5-s3-runtime-enforcement.md) 作为首个设计提交；维护者随后裁决六项全部 ACCEPT 并附约束（有效期双检查+可信时间；仅 ASK+有效 APPROVED；持久化顺序 Intent→consumed→send_started 与崩溃窗口；狭窄隔离；回执字段；四片独立分支顺序交付），ADR-0041 Accepted，当时仅授权 S3a 离线实现；分支 `work/m5-s3-runtime-enforcement`。M5-S3 为当前开发主线但尚未实现；Phase 2 仍 IN PROGRESS。
- **2026-12-31 M5-S3 S3a IN PROGRESS（本地实现，未合并）：** 在独立分支 `work/m5-s3a-authorization-gate` 开始 S3a Runtime Authorization Gate 纯离线只读实现（`molt/authorization_gate.py`、契约文档与测试）：不含执行、派发、消费写入或真实 Harness，不改 kernel/schema/protocol。尚未提交、未合并、未验收，不改变 Phase 2 IN PROGRESS；S3b–S3d 未授权。
- **2026-12-31 M5-S3a 已合并并验收关闭（`19c28c7`）；M5-S3 仍 PARTIAL；S3b 未授权：** PR #180 squash 合并为 `19c28c7`（CI 12/12 pass；两轮 DSH Critic + 定向 Critic 修复后通过）。S3a 只提供离线只读门禁（`allowed` 仅代表通过授权门禁、可进入 S3b，不代表执行授权；`execution_authorized`/`dispatch_authorized`/`execution_proof` 恒 False）。维护者补记 S3b 三条前置不变量（Session–Run 身份绑定；审批绑定具体 Run/Descriptor/实际输入；消费账本区分首次不存在与历史丢失）并接受独立 `permission-state/consumptions.jsonl` 账本裁定（见 ADR-0041 补充裁决）；S3b–S3d 待另行授权。
- **2026-12-31 M5-S3b 设计定稿（ADR-0042 Accepted）：** 维护者裁决 Q1–Q6（Session–Run 绑定；`molt.approval/2` 必填 `execution_object_digest`，v1 可查不可执行不自动升级；锚点含账本身份/已知序号/末端摘要防尾部删除，非原子失败保守 fail-closed，不自动重建；消费记录升 `molt.approval-consumption/2` 加 `execution_object_digest`；隔离仅限固定合成任务处理函数、非通用沙箱；`recover_authorization(run_id)` 纯只读）。S3b 本地实现 **IN PROGRESS**（`work/m5-s3b-consumption-isolation`，仅合成任务，未合并、未验收）。见[身份绑定](operations/session-run-binding.md)、[消费与恢复](operations/consumption.md)和[隔离边界](operations/isolated-executor.md)。M5-S3 仍 PARTIAL，S3c/S3d 未授权。
- **2026-12-31 M5-S3b 已合并并正式 CLOSE（`4050b4b`）；S3c 设计与最小接线授权（ADR-0043 Proposed）：** PR #182 squash 合并为 `4050b4b`（CI 12/12；DSH Critic PASS-WITH-FINDINGS，两个 MEDIUM 作为有边界已知限制接受并补“无关 Run 异常不重开当前 Run 消费”测试）；S3b CLOSE，M5-S3 仍 PARTIAL。维护者授权 S3c 设计与最小接线实现：只接 OpenCode、OS 级隔离先于真实派发、先无模型路径、回执持久化、未验证恢复能力 unavailable、未知不自动重试；真实模型调用/外部副作用另行授权；S3d 暂不启动。分支 `work/m5-s3c-opencode` 上 [ADR-0043](decisions/0043-m5-s3c-opencode-wiring.md) 经维护者 Q1–Q6 裁决 **Accepted**（Q1/Q2/Q3 附约束：bwrap 首选非唯一后端/子进程隔离验证/ThinkPad 与 Router 能力分开记录；无模型四步须真实 OpenCode 不得 mock、无法触发须标未验证、写入仅临时工作区；回执账本 `run-state/execution-receipts.jsonl` `molt.execution-receipt/1` 四项冻结不变量）；真实模型调用仍未授权；单 PR 四步递进实现进行中。
- **2026-12-31 M5-S3c 已合并（`0e18434`）；S3d 一次性授权（ADR-0044 Accepted）：** PR #183 squash 合并为 `0e18434`（CI 12/12；ThinkPad 真实 bwrap+OpenCode 无模型四步矩阵通过）；M5-S3 仍 PARTIAL。维护者一次性授权 S3d 完整验收矩阵 V1–V8（含 V8 回执关联独立复算，不得仅调原实现）与范围（测试/故障注入/ThinkPad 无模型验收/局部缺陷修复/证据与文档；不含真实模型调用、生产故障注入、真实外部副作用、冻结契约变更、大型架构模块）；分支 `work/m5-s3d-acceptance`，完成后做 M5-S3 整体验收与 Phase 2 剩余条件盘点。
- **2026-12-31 长期架构规划整理（文档，ADR-0045 已 Accepted）：** 不改变 Phase 2 剩余路线（冻结为 **P2-0** M5-S3 CLOSE + 范围裁决 ADR（已完成）→ **P2-1** M4 正式验收重评（NEXT）→ **P2-2** Session 最小 fork/restore → **P2-3** proc.exec + 受控 `model.invoke` → **P2-4** 单独授权的有界真实 Run → **P2-5** Phase 2 CLOSE）。补充：Molt 职责边界（管理演化而无需实现智能行为）、演化对象 E1–E5 与声明式/可执行制品/运行时状态区分、 Agent-facing API 方向（与 M2 Adapter SDK 区分）、Completion & Reflection Plugin 外部预研与 Completion Evaluation 研究候选；纠正 ADR-0032 D3 进入/完成条件混用（原文保留）；同步 Phase 2 双执行路径范围（暂不要求自带执行端，保留为未来可选能力，不指定交付阶段；P2-0 直接引用 ADR-0045，不另立范围 ADR）。详见 [ADR-0045](decisions/0045-molt-responsibility-boundary-and-agent-facing-interface.md)、[Completion & Reflection 预研](research/completion-reflection.md) 与 [长期架构](roadmap/long-term-architecture.md)。
- **2026-12-31 M5-S3d 已合并（`89388cd`，PR #184）；M5-S3 已 CLOSED。** [V1–V8 组合验收](operations/s3d-acceptance.md)已合入 main，[关闭记录](recovery/m5-s3-closure-2026-12-31.md)已建。Router 沙箱不可用（预检 `sandbox_unavailable`）；ThinkPad 真实 bwrap+OpenCode 无模型矩阵已通过（修复后 `6c2ad86`：325 passed 0 skipped、8/8，证据 `~/.local/state/molt/work/2026-12-31-s3d-thinkpad/matrix-final.json`）。**P2-0 完成（2026-12-31）：M5-S3 CLOSED**（[关闭记录](recovery/m5-s3-closure-2026-12-31.md)；范围裁决直接引用 [ADR-0045](decisions/0045-molt-responsibility-boundary-and-agent-facing-interface.md)，不另立范围 ADR）；**P2-1 M4 正式验收重评 NEXT**。Phase 2 仍 IN PROGRESS。
- **2026-12-30 PR #176 与 M4 验收矩阵：** `work/m4-run-binding` 已推送为 PR #176，CI run 52767152372 全部 checks 通过（含 native packages 3 个发行版构建/安装检查）；[M4 验收矩阵](recovery/m4-acceptance-matrix.md)已建立（不声明 M4/Phase 2 完成）；[ADR-0038](decisions/0038-phase2-entry-and-m5-slice.md) 随后由维护者接受并正式启动 Phase 2 / M5-S1。Phase 1 保持 DONE。
- PR #62 已合并 #42 的 Project 树元数据与 `trees` 索引。此前 post-#81 的试用和 M2 原生生命周期调查见 [Harness 历史记录](operations/harness-adapters.md)；调查不升级正式能力。下文 R01–R04 是绑定旧候选 `3e7d01b` 和 run `45972772110` 的历史执行记录，不代表当前 main 的 CI 或验收结论。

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
