# ADR-0028：C-1 原生证据范围与收窄候选

| 项 | 值 |
|---|---|
| 状态 | Accepted（2026-12-19，维护者裁决 B2） |
| 日期 | 2026-12-19 |
| 基线 | `origin/main@bff5eb6` |
| 关联 | [长期架构路线图](../roadmap/long-term-architecture.md)、[Adapter v0 contract](../operations/adapter-v0-contract.md)、[Harness 实测记录](../operations/harness-adapters.md)、[L3 观察器环境要求](../operations/l3-observer-requirements.md)、[决策备忘录](../operations/c1-native-evidence-memo.md) |

## 摘要

本 ADR 记录 Phase 1 完成条件 C-1 在“系统调用级后代观察器不可用”现状下的两条候选路线：

- **路线 A**：取得满足现有断言要求的系统调用级后代观察器，补齐原生 L3 证据。
- **路线 B**：由维护者裁决是否收窄 C-1 的证据范围并显式记录限制；路线 B 内含 **B1**（收窄后判 C-1 满足并记录限制）与 **B2**（维持 C-1 未满足或由维护者另行明确豁免）两种判定选项（维护者 2026-12-19 裁决采用 B2，见“裁决记录”）。

本 ADR 记录的候选路线分析不改变原有状态行、能力矩阵或验收结论。维护者已于 2026-12-19 裁决采用 B2，具体内容见“裁决记录”。

## Context（上下文）

### C-1 的条件原文

`docs/roadmap/long-term-architecture.md:103` 要求：

> 至少两个不同的外部 Harness 在**无副作用路径**上各自实测通过：读取固定快照、提交状态、处理错误与未知结果。实测记录包含所用版本、输入、命令和结果。

同一节第 107 行同时限定：

> 既有窄范围试用不能替代本节验收；窄用例和固定输入复用属于非约束情形，不计入“通用接入”证据。

路线图还规定完成条件中的验证必须来自实际运行与可复核记录，而不是设计说明。修改该路线图的条件文本不属于本 ADR 的授权范围。

### 当前已记录事实

- **Adapter v0 已合并**：PR #83 合并于 `9f1971200f79b9a2f42425ec335674deb600eba1`。OpenCode `v2.4.4` 与 Codex `0.174.0-alpha.17` 各自有 L1 7 组和 L2 20 项（离线 synthetic harness + 真实 kernel，经公开 CLI 访问）。离线入口与子套件记录为 `1 passed`、`88 passed / 0 skipped`（含共享契约套件）；范围仅限 synthetic harness + real kernel。见 [adapter-v0-contract.md](../operations/adapter-v0-contract.md) 的 Implementation status 与 [harness-adapters.md](../operations/harness-adapters.md) 的 2026-12-07 记录。
- **L3 原生探针现状**：两端的探针均为 `BLOCKED`（exit `3`，`descendant_observer_unavailable`）；各记录 **8 PASS / 5 BLOCKED**。独立 Verify 在 `3c6b83b` 复现了两端相同用例判定（报告见 `~/.local/state/molt/work/2026-12-07-l3-verify-105321/VERIFY-REPORT.md`）；B7 尚未验收。`00`、`03`、`04`、`05`、`RECORDER-CALIBRATION` 全部仍为 BLOCKED。见 [harness-adapters.md](../operations/harness-adapters.md) 的“2026-12-07 native L3 probes”与“2026-12-07 L3 observer feasibility”。
- **观察器可行性门**：无特权环境已证明无法建立无竞态的 `clone3` / 后代覆盖（E4 能力矩阵：`unprivileged_bpf_disabled=2`、tracefs 仅 root、userns 不可挂载 tracefs、`perf_event_paranoid=2`、缺 `bpftrace`/`strace` 等；入口快照不能确定内核有效创建 flags，存在 TOCTOU）。特权路径（root `pkexec`、`CAP_BPF` + `CAP_PERFMON`（必要时 `CAP_SYS_PTRACE`）、观察器位于 `unshare -Ur` 沙箱外、eBPF/ftrace 挂 `kernel_clone`/`copy_process`）只是**未验证候选前置条件**：root 侧能否挂载、事件丢失如何记账均未测；要求 4 的 OFD 级 issuer 归因必须单独解决；seccomp 归约能否作为要求 1 等价证明仍属未决且改变被观察路径。见 [l3-observer-requirements.md](../operations/l3-observer-requirements.md) 第 6 节与“附：能力矩阵复核留档”。
- **受支持观察器门槛**：需满足第 6 节全部 8 项能力（无竞态 `clone3` / 创建覆盖、任务生命周期与终态记账、独立 kill/reap fence、OFD 级 socket 归因、`io_uring`/`SQPOLL`/`SCM_RIGHTS`/`CLONE_FILES` 排除或观察、native intake → provider handoff 见证、receiver-before-log 对账、固定边界独立复跑），并跑满 34 leg 矩阵（14 traced + 14 paired + 6 live-control）及同资源/时限边界的独立 repeat，由独立 Verify 复算；超限、丢失、结果未知即停止，不重试、不放宽。
- **未采纳的修订**：`L3-ZERO-PROVIDER-R1` 文本已提出但**未采纳、未应用**；历史判定与旧断言文本保持不变。原生 dial/submission/ingress 计数与 escaped-producer 总数均为 `null`（未测），不是 0；endpoint 计数仅作诊断，不能证明零 provider 流量或零增量。
- **全部 C1–C10 原生能力行仍为 `unverified`**：`harness_request_id` 为 null（OpenCode `no_verified_original_request_identity`；Codex `original_request_identity_unverified`）。接入级未知结果恢复（a 仅查询、b 仅获准恢复、c 无路径即停）与 LK 均未验证；`request-status` 的 kernel 侧恢复不等于 Harness 恢复。见 [adapter-v0-contract.md](../operations/adapter-v0-contract.md) 的 Capability profile 与 [harness-adapters.md](../operations/harness-adapters.md) 的“接入级未知结果缺口”。

### 证据边界：成立 / 不成立

#### 证据成立（仅在已记录范围）

1. **L1/L2 离线 synthetic-harness + real-kernel 结果**：两端各 L1 7/7 组、L2 20/20 项，离线入口经公开 CLI 驱动 synthetic harness 与真实 fault-injection kernel，子套件 88 passed / 0 skipped。此结果只覆盖合成 harness 与真实 kernel 的适配层行为，不是真实外部 Harness 的原生能力证据，也不是通用接入证据。
2. **L3 已 PASS 的 8 个用例（限已记录范围）**：两端在已记录版本（OpenCode `v2.4.4`、Codex `0.174.0-alpha.17`）、已记录隔离与命令下均记录为 PASS，并由独立 Verify 复现判定：
   - `01`：真实 harness 处理 fixture 拒绝并记录原生终态失败；
   - `02`：fixture 新 challenge 与原生答案、独立重读、持久 record 摘要一致（使用固定 fixture / 合成 provider，不是模型消费证明）；
   - `06`：caller-mediated 的本地合成状态写入（授权应用于固定 inventory）；
   - `07`：真实陈旧冲突并保留竞争者字节（Molt CLI exit `3` 与探针 exit `3` 含义不同）；
   - `PROCESS-SUBSTITUTION`：进程绑定处拒绝替换；
   - `MISSING-BINARY`：缺失原生可执行文件在启动前被拒绝；
   - `OBSERVER-MISSING`：缺少完整覆盖时强制零 provider 断言被拒绝；
   - `L3-INDEPENDENCE`：独立进程且未加载 L1/L2 测试模块。
   以上用例不改变 `00`、`03`、`04`、`05`、`RECORDER-CALIBRATION` 的 BLOCKED 状态。
3. **未注入断线的 CLI 恢复用例**：既有 `tests/test_project_cli.py::test_project_recovers_lost_reply_with_release_kernel` 与 `test_project_recovers_exact_request_and_retains_later_edits` 覆盖 CLI/broker 在已有可归因原 request ID 时的恢复路径。该记录明确说明没有注入断线或其他未知提交结果；它不等于接入级未知结果恢复，也不等于真实 Harness 原生恢复。

#### 证据不成立 / 不得推定

- **无原生模型消费证明**：fixture turn 的答案与重读不是模型消费证据；E3 仍为 BLOCKED；OpenCode local-model 补充项因 transport 未实现而 BLOCKED，未尝试推理。
- **无原生 submit / 写权限证明**：`06`/`07` 的 caller-mediated commit 与冲突不建立原生写权限或外部效果。
- **无原生原 request ID 查询证明**：`harness_request_id` 为 null；仅服务端 assistant/thread/turn id 等本地/服务端标识，不证明原始执行请求身份，也不可作为原请求查询依据。
- **无原生幂等重放证明**：原生重放未验证；`not_found` 不是重放许可，禁止换新 ID 盲重试；完成后的重读不等于恢复。
- **无确认未发证明**：确认未派发/未发送未验证；本地 claim 与标记不是原生确认证据。
- **无输入证明**：两端均无 `execution_input_attestation`；读取事件、seed 命中或摘要不等于模型消费了声明输入。
- **接入级未知结果恢复未验证**：a/b/c 三种处置与 LK 均未验证；接口层恢复与 kernel 侧 `request-status` 恢复不能混同。
- **不升级任何 C1–C10 行**：两端能力 profile 的 C1–C10 全部保持 `unverified`，L3 保持 partial/BLOCKED，B7 尚未验收；本 ADR 不修改任何行。
- **不宣称 native support**：现有证据不构成原生能力支持声明，不成立 `native support`。
- **固定输入 / 合成 provider 不算通用接入**：固定输入复用、合成 provider、synthetic harness 与窄范围试用均不计入“通用接入”证据；M3 仍只有 `ready_for_independent_trial` 材料，参与者反馈留空，M3 未 DONE。

以下 Decision 章节及其裁决前状态段落保留原始候选路线分析；它们描述裁决前的备选，不代表当前状态。当前生效裁决见文末“裁决记录”。

## Decision（裁决前候选路线分析）

**本 ADR 不自行选定任何选项，也不将任何选项视为已生效决定。** 以下为提交维护者裁决的路线及边界。

### 选项 A：取得系统调用级后代观察器

- 目标：建立满足 [l3-observer-requirements.md](../operations/l3-observer-requirements.md) 第 6 节全部能力的观察器，并以新的绑定证据重跑 L3 与独立复算，以原生证据支撑 C-1。
- 现有边界：无特权路径已被判定不可行；特权路径（root `pkexec` + `CAP_BPF`/`CAP_PERFMON`/必要时 `CAP_SYS_PTRACE`，观察器位于 `unshare -Ur` 沙箱外，eBPF/ftrace 挂 `kernel_clone`/`copy_process`）仅是未验证候选前置条件。root 侧挂载能力与事件丢失记账未测；要求 4 的 OFD issuer 归因必须单独解决，不能靠“声明接受缺失”解除阻塞；seccomp 归约作为要求 1 等价证明仍属未决，且会改变被观察路径。
- 若选 A：须先由维护者明确授权并完成未测项，再满足 8 项能力、跑满 34 leg 矩阵与同资源/时限边界的独立 repeat，并由独立 Verify 复算；超限、丢失或结果未知即停止，不重试、不放宽。任何能力未满足时相关断言继续保持 BLOCKED。不得据此追溯重判历史用例，也不得在未另行评审的情况下应用 `L3-ZERO-PROVIDER-R1`。
- 结果边界：只有新绑定的完整证据通过后，才可能改变 L3/C1–C10 的相关判定；在此之前 L3 仍为 partial/BLOCKED，C1–C10 仍全部 `unverified`。

### 选项 B：收窄 C-1 主张并记录限制

- 目标：不把“系统调用级全窗口可归因零 provider 覆盖”作为 C-1 当前证据门槛；以已记录、可复核的证据范围提交维护者裁决，并强制记录全部限制。
- 可提交的证据范围仅限上文“证据成立”三项：L1/L2 离线 synthetic-harness + real-kernel 结果、L3 已 PASS 的 8 个用例（限已记录范围）、未注入断线的 CLI 恢复用例。其余“证据不成立”条目必须作为限制一并记录，不得省略或改写。
- 路线 B 不自动提升任何 C1–C10 行，不宣称 native support，不把固定输入/合成 provider 当作通用接入，不改写冻结协议或既有状态行。

#### 路线 B 的两种判定选项

- **B1（收窄后判满足并记录限制）**：维护者明确认可上述收窄范围可用于 Phase 1 的 C-1 判定，并同时记录全部证据限制与不成立项后，C-1 在该收窄范围内判为满足。B1 仅在维护者作出明确裁决并留下记录后成立；本 ADR 不自行判定满足，也不预填该裁决。
- **B2（维持未满足或需维护者豁免）**：维护者不认可收窄范围可作为 C-1 的满足依据（或要求保持 C-1 原义），则 C-1 维持未满足，Phase 1 保持 DOING，直至路线 A 或等价原生证据完成。若维护者希望在该状态下离开 DOING，只能另行给出明确的豁免/路线图决定并记录依据，不能由本 ADR、实现者或收窄草稿自动推定。

#### 裁决前的默认状态

在维护者明确裁决前：

- Phase 1 保持 **DOING**；
- C-1 **不视为通过**；
- B1 与 B2 均未生效；
- 本 ADR 不得作为 C-1 满足、Phase 1 完成、能力行升级或任何 native support 声明的依据。

### 共性边界

无论选择 A 还是 B，以下边界不变：

- 不修改 `docs/roadmap/long-term-architecture.md` 的条件文本或状态段，除非维护者另行明确授权；
- 不修改 `docs/operations/adapter-v0-contract.md`、`docs/operations/harness-adapters.md` 等现有状态行与历史记录；
- 不修改 kernel、schema、protocol 或业务代码；
- 不把历史 L3 判定、endpoint 诊断计数或 `L3-ZERO-PROVIDER-R1` 提议当作已生效证据；
- 固定输入/合成 provider 不算通用接入，合成结果只作为对应模拟环境的证据。

## Consequences（后果）

- **裁决前**：Phase 1 仍为 DOING；M3 保持 `ready_for_independent_trial`（独立参与者反馈尚未取得，M3 未 DONE）；跨语言 Reader 条件与 C-1 条件均不因本 ADR 自动满足。C1–C10 全部保持 `unverified`，L3 保持 partial/BLOCKED。
- **若选路线 A**：需要额外的特权/隔离观察器工作、8 项能力建设、34 leg 矩阵与独立 repeat、OFD 归因与未测项补齐，并可能因事件丢失、挂载失败或归因缺口继续保持 BLOCKED；它不直接推进 M3 独立试用或跨语言 Reader 条件。路线 A 若失败，不得静默退回 B1，仍须由维护者另行裁决。
- **若选路线 B 的 B1**：C-1 可仅在明确记录的收窄范围和限制下判为满足；但原生模型消费、原生 submit/写权限、原 request ID 查询、幂等重放、确认未发、输入证明、接入级未知结果恢复仍不成立，C1–C10 仍为 `unverified`，且不得宣称 native support 或通用接入。这可能使 C-1 实质不再承担“真实原生 Harness 实测”的原意，需由维护者在 B1 裁决中正面确认接受该风险。
- **若选路线 B 的 B2**：C-1 维持未满足；Phase 1 保持 DOING。若要推进 Phase 1，仍需另行完成路线 A、等价原生证据或维护者明确的豁免/路线图决定。

## Non-claims（不主张）

本 ADR 及其引用的当前证据均不主张：

- 不主张任何 C1–C10 行已 `supported`、`not_applicable` 或已升级；全部仍为 `unverified`；
- 不主张 native support，不主张真实 Harness 原生模型消费、推理、外部效果或业务结果；
- 不主张原生 submit、写权限、原生原 request ID、查询、幂等重放、确认未发或输入证明；
- 不主张接入级未知结果恢复（a/b/c 与 LK）已通过；
- 不主张零 provider 流量、零增量、观察器可用或 `L3-ZERO-PROVIDER-R1` 已生效；
- 不主张 B7 已验收、Phase 1 已完成、M3 已 DONE 或跨语言 Reader 条件已完成；
- 不把 L1/L2 离线结果、L3 已 PASS 的 8 个用例、未注入断线的 CLI 恢复用例、固定输入或合成 provider 当作真实外部 Harness 通用接入或原生能力证据；
- 维护者已于 2026-12-19 裁决采用 B2；本 ADR 不授权观察器探测。

## Open questions（裁决前记录的未决问题）

1. 维护者对路线 A / 路线 B 的选择，以及若选路线 B 时 B1 与 B2 的裁决结果。（已由 2026-12-19 裁决确定：B2。）
2. C-1 是否必须在 Phase 1 内以原生证据闭环，还是允许在明确限制下收窄/豁免；若允许，最低必须保留哪些不成立项与限制记录。（已由 B2 裁决确定：维持 C-1 未满足，不以收窄作为满足依据。）
3. 若选路线 A，是否授权特权观察器候选路径（root `pkexec`、eBPF/ftrace、沙箱外观察器）及其资源/时限边界；seccomp 归约能否作为要求 1 的等价证明，仍需独立评审。
4. 后续若要升级任一 C1–C10 行，所需的最小绑定证据集合与独立验收方式；是否需要为各能力行另立 ADR。
5. 跨语言 Reader 与 M3 独立试用的现有/待补证据如何与 C-1 裁决排序；维护者是否要求二者先于或并行于 C-1 的最终判定。
6. 本 ADR 在未来证据变化后的更新/替代规则，以及是否保留历史草案文本作为决策依据。

## 考虑过的备选（未采用）

| 备选 | 未采用原因 |
|---|---|
| 直接修改路线图把 C-1 标为通过或改写完成条件 | 越权验收；起草阶段本 ADR 仅可提交选项，须维护者另行决定；B2 裁决亦未授权修改路线图。 |
| 把 C1–C10 行标为 `supported` 或 `not_applicable` | 与现有证据等级及契约冲突；固定输入/合成 harness 不构成原生支持。 |
| 把本草案写成已生效决定 | 起草阶段尚无维护者裁决，若据此升级 Phase 1/能力状态会造成越权验收；裁决后仅“裁决记录”生效，不得改写历史选项分析。 |
| 用端点计数或声称观察器可用替代系统调用级覆盖 | 端点计数仅作诊断；`null` 不是 0，不能证明零 provider 流量或零增量。 |

A/B 两路线的成本、可验证性、对 Phase 1 其余条件的影响与风险对比见 [决策备忘录](../operations/c1-native-evidence-memo.md)。

## 裁决记录（2026-12-19）

维护者采用 **B2**：C-1 维持未满足，不采用收窄范围作为满足依据；Phase 1 保持 DOING，直至路线 A 的合格观察器或等价原生证据完成。本裁决不授权观察器探测，不改写历史选项分析与证据边界，保留全部限制及不成立项；不升级任何 C1–C10 行，也不宣称 native support。

## 2026-12-29 追加记录（ADR-0031）

维护者 FeiSaMa 于 2026-12-29 指示删除 Phase 1 独立参与者条件并授权收口 C-1/C-3/C-4/C-5。C-1 现按 [ADR-0031](0031-phase1-closure-2026-12-29.md) 以 OpenCode 2.6.7 与 Codex 0.179.0 的 C1-IA/1 诊断矩阵 16/16 记录接受为 Phase 1 依据；B2 的历史裁决与全部限制保留，但不再阻断 Phase 1 收口。C1–C10 原生能力行、B7、系统调用级观察器与 native support 均不因此升级。
