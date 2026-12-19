# C-1 原生证据范围决策备忘录

| 项 | 值 |
|---|---|
| 状态 | 建议稿（维护者已于 2026-12-19 裁决采用 B2） |
| 日期 | 2026-12-18 |
| 基线 | `origin/main@dae1f6f7ac7336fdf2c66e12c5653a40a64af53f` |
| 分支 | `docs/v8r-12-c1-narrowing-adr` |
| 关联 | [ADR-0028](../decisions/0028-c1-native-evidence-scope.md)、[长期架构路线图](../roadmap/long-term-architecture.md)、[Adapter v0 contract](adapter-v0-contract.md)、[Harness 实测记录](harness-adapters.md)、[L3 观察器环境要求](l3-observer-requirements.md)、[独立试用记录](independent-trial.md)、[Workspace Reader 契约](workspace-reader-contract.md) |

本备忘录比较路线 A（取得系统调用级后代观察器）与路线 B（收窄 C-1 主张并记录限制）。维护者已于 2026-12-19 采用 B2，具体裁决见第 4 节；本备忘录保留原选项分析，不改变既有状态行、能力矩阵或验收结论。

## 1. 现状事实与引用锚点

- **C-1 要求**：`docs/roadmap/long-term-architecture.md:103-107` 要求至少两个不同的外部 Harness 在无副作用路径上各自实测通过（读取固定快照、提交状态、处理错误与未知结果），且窄范围试用、窄用例与固定输入复用不计入“通用接入”证据。
- **Adapter v0 现状**：PR #83 合并于 `9f1971200f79b9a2f42425ec335674deb600eba1`；OpenCode `v2.4.4` 与 Codex `0.174.0-alpha.17` 各 L1 7/7 组、L2 20/20 项（离线 synthetic harness + 真实 kernel，公开 CLI），离线入口 `1 passed`、子套件 `88 passed / 0 skipped`（含共享契约套件）。锚点：`docs/operations/adapter-v0-contract.md:206-235`、`docs/operations/harness-adapters.md:348-374`。
- **L3 现状**：两端探针均为 `BLOCKED`（exit `3`，`descendant_observer_unavailable`）；各 8 PASS / 5 BLOCKED（`00`、`03`、`04`、`05`、`RECORDER-CALIBRATION` 为 BLOCKED）。独立 Verify 在 `3c6b83b` 复现相同判定；B7 尚未验收；local-model 补充项 BLOCKED（transport 未实现，未推理）。锚点：`docs/operations/harness-adapters.md:360-394`。
- **观察器可行性门**：无特权路径已证明不能建立无竞态 `clone3` / 后代覆盖；特权路径（root `pkexec`、`CAP_BPF`/`CAP_PERFMON`（必要时 `CAP_SYS_PTRACE`）、观察器在 `unshare -Ur` 沙箱外、eBPF/ftrace 挂 `kernel_clone`/`copy_process`）只是**未验证候选前置条件**；root 侧挂载与事件丢失记账未测，OFD 级 issuer 归因（要求 4）须单独解决，seccomp 归约等价性未决。锚点：`docs/operations/l3-observer-requirements.md:90-142`。
- **未采纳修订**：`L3-ZERO-PROVIDER-R1` 已提出但未采纳、未应用；端点计数仅作诊断，原生计数与 escaped-producer 总数为 `null`（未测），不是 0。
- **其余 Phase 1 条件**：M3 保持 `ready_for_independent_trial`（当前就绪材料为 `9f19712` 加公开接收者勘误；干净缓存接收者复跑与参与者反馈未取得，M3 未 DONE，见 [independent-trial.md](independent-trial.md)）。跨语言 Reader 条件（`docs/roadmap/long-term-architecture.md:106`）有 [Workspace Reader 契约](workspace-reader-contract.md)、Node 示例/测试记录，但本备忘录不将其标为 Phase 1 已满足；C-1 裁决不替代其验收。

## 2. 证据边界：成立 / 不成立

### 证据成立（仅在已记录范围）

1. **L1/L2 离线 synthetic-harness + real-kernel 结果**：两端各 7/7 L1 组、20/20 L2 项，经公开 CLI、真实 fault-injection kernel；仅证明 synthetic harness 与真实 kernel 的适配层行为。
2. **L3 已 PASS 的 8 个用例（限已记录范围）**：两端在 OpenCode `v2.4.4`、Codex `0.174.0-alpha.17` 的已记录隔离/命令下 PASS，独立 Verify 复现：
   - `01` fixture 拒绝后被真实 harness 处理并记录原生终态失败；
   - `02` fixture 新 challenge 与原生答案、独立重读、持久 record 摘要一致（固定 fixture / 合成 provider，不是模型消费证据）；
   - `06` caller-mediated 本地合成状态写入（授权应用于固定 inventory）；
   - `07` 真实陈旧冲突并保留竞争者字节（Molt CLI exit `3` 与探针 exit `3` 不同义）；
   - `PROCESS-SUBSTITUTION` 进程绑定拒绝替换；
   - `MISSING-BINARY` 缺失原生可执行文件启动前拒绝；
   - `OBSERVER-MISSING` 覆盖不完整时零 provider 断言拒绝；
   - `L3-INDEPENDENCE` 独立进程且不加载 L1/L2 测试模块。
3. **未注入断线的 CLI 恢复用例**：既有 `tests/test_project_cli.py::test_project_recovers_lost_reply_with_release_kernel` 与 `test_project_recovers_exact_request_and_retains_later_edits` 覆盖 CLI/broker 在已有可归因原 request ID 下的恢复路径；该批运行未注入断线或其他未知提交结果。

### 证据不成立 / 不得推定

- **无原生模型消费证明**：fixture answer / 重读不是模型消费；E3 BLOCKED；local-model 补充项 transport 未实现、未尝试推理。
- **无原生 submit / 写权限证明**：caller-mediated commit / 冲突不建立原生写权限或外部效果。
- **无原生原 request ID 查询证明**：`harness_request_id` 为 null；服务端 assistant/thread/turn id 等不是原执行请求身份。
- **无原生幂等重放证明**：原生重放未验证；`not_found` 不是重放许可，禁止换新 ID 盲重试；完成后重读不等于恢复。
- **无确认未发证明**：确认未派发/未发送未验证；本地 claim / 标记不是原生确认证据。
- **无输入证明**：无 `execution_input_attestation`；读取事件、seed 命中或摘要不等于模型消费了声明输入。
- **接入级未知结果恢复未验证**：a（仅查询）、b（仅获准恢复）、c（无路径即停）与 LK 均未验证；`request-status` 的 kernel 侧恢复不等于 Harness 恢复。
- **不升级任何 C1–C10 行**：全部保持 `unverified`，L3 保持 partial/BLOCKED，B7 尚未验收。
- **不宣称 native support**：现有证据不构成原生能力支持声明。
- **固定输入 / 合成 provider 不算通用接入**：固定输入复用、合成 provider、synthetic harness 与窄范围试用均不计入通用接入证据；M3 未 DONE。

## 3. 路线 A 与路线 B 对比

| 维度 | 路线 A：取得系统调用级后代观察器 | 路线 B：收窄 C-1 主张并记录限制 |
|---|---|---|
| 核心动作 | 建立满足第 6 节 8 项能力的观察器，重跑 L3 并取得新绑定原生证据 | 由维护者裁决是否以已记录证据（L1/L2、L3 8 个 PASS 用例、未注入断线 CLI 恢复用例）作为收窄后的 C-1 范围，显式记录全部限制 |
| 成本 | 高且不确定：无特权不可行；特权候选需 root `pkexec`、`CAP_BPF`/`CAP_PERFMON`/必要时 `CAP_SYS_PTRACE`、沙箱外 eBPF/ftrace、未测挂载/事件丢失记账；OFD 归因与 8 项能力、34 leg 矩阵（14+14+6）+ 独立 repeat + 独立 Verify；可能投入后仍 BLOCKED | 低：不新增特权/内核工具链或运行矩阵；主要是书面 ADR、维护者裁决与限制记录；若后续同步路线图/状态行，需另行授权 |
| 可验证性 | 若完整建立则证据强度高（系统调用级、归因完整、paired + live-control、独立复算）；但当前均未证明，root 路径、事件丢失记账、OFD 归因与 clone3 TOCTOU 均未闭合，失败/继续 BLOCKED 风险高 | 可核查的是“证据范围与限制记录是否与既有记录一致”，复用已被独立 Verify 复核的既有结果；不产生原生模型消费/写/原请求/未知结果恢复的新证据，规范意义需维护者裁定 |
| 对 Phase 1 其余条件的影响 | 只针对 C-1 原生观察器；不产生 M3 独立参与者反馈，也不推进跨语言 Reader 验收；高投入可能推迟 M3 / Reader 或占用维护窗口 | 同样不产生 M3 反馈或 Reader 证据；若 B1 获准，可减少 C-1 上的投入并转向 M3/Reader，但 Phase 1 仍须另行满足它们；若 B2，则 C-1 未满足继续阻塞 Phase 1 |
| 主要风险 | 技术/环境风险高（特权候选未验证、事件丢失与 OFD 归因未解、内核/工具版本绑定、34 leg 与独立复跑成本、失败后静态）；需严格隔离与授权；但保有 C-1“真实原生实测”的原意 | 收窄可能使 C-1 实质失效：只证明适配层经公开 CLI 与真实 kernel 的行为及有限的真实二进制无模型控制/拒绝/本地合成观察，不证明原生消费/提交/恢复；与 `long-term-architecture.md:107` 的通用接入限定及“模拟结果只作对应环境证据”存在张力，必须由维护者在 B1 中正面承担并由 B2 兜底 |

### 成本细项

- **路线 A**：门槛不是“补一个工具”。需满足 `l3-observer-requirements.md` 第 6 节全部 8 项能力，并跑满 34 leg 矩阵与相同资源/时限边界的独立 repeat（每 leg 一次尝试，超限、丢失、未知即停），由独立 Verify 重新计算；要求 4 的 OFD issuer 归因必须单独解决，无“声明接受缺失”的路径；root 侧挂载与 ring buffer 事件丢失记账在 E4 中未测；seccomp 归约改变被观察路径且是否可作要求 1 等价证明未决。任何一项不满足，相关断言仍为 BLOCKED。
- **路线 B**：主要成本是维护者裁决与后续记录维护；不需要新增特权观察器，不改变 kernel/schema/protocol。但它不能免除 M3 独立试用与跨语言 Reader 仍须各自完成的 Phase 1 条件，也不能自动升级 C1–C10。

### 可验证性细项

- **路线 A**：理论上可用系统调用级覆盖对账创建/派发/入站与接收端事实，并给出可复算的 paired 证据。但当前可行性门已停在 `clone3` TOCTOU 且无特权路径关闭，特权路径仅候选；在完整能力满足前，所有相关计数仍为 `null`（不是 0），不能以 endpoint 计数替代。
- **路线 B**：可验证性是文档性的——必须逐项保留第 2 节“成立/不成立”边界，任何被省略或写成正面能力的表述都会使范围失真。B1 的“满足”是维护者的规范判定，不是新的技术证据；B2 则维持现有未满足状态。

### 对 Phase 1 其余条件（独立试用 M3、跨语言 Reader）的影响

- **两条路线都不直接产生 M3 独立参与者反馈**：M3 仍为 `ready_for_independent_trial`，试用者元数据/反馈留空，M3 未 DONE；合成重跑、维护者接收者视角复跑或固定输入复用均不等于独立试用。
- **两条路线都不直接补齐跨语言 Reader 的 Phase 1 验收**：已有 Reader 契约与 Node 示例/测试记录，但本备忘录不把该条件标为已完成，也不以 C-1 的收窄代替 Reader 的非 Python 程序读取固定快照与核对版本标识要求。
- **差别在资源与排序**：路线 A 的高不确定投入可能挤占 M3/Reader 的推进；路线 B（尤其 B1）可把 C-1 争议收敛为书面限制记录，让后续工作集中在 M3 与 Reader，但若维护者选 B2 或认为原义不可收窄，则 Phase 1 仍保持 DOING 并需另行决定 A 或豁免。

### 风险：收窄是否让 C-1 实质失效

- **实质失效风险成立的一面**：C-1 原文要求“至少两个不同的外部 Harness 在无副作用路径上各自实测通过：读取固定快照、提交状态、处理错误与未知结果”。收窄后可用于 C-1 的证据只有 synthetic harness + real kernel 的 L1/L2、L3 的 8 个非 provider 拒绝/控制/本地合成用例，以及未注入断线的 CLI 恢复用例；它们不证明真实 Harness 原生消费固定输入、原生提交/写权限、原 request ID 查询、幂等重放、确认未发、输入证明或接入级未知结果恢复。若维护者认为这些正是 C-1“真实 Harness 实测”的核心，B1 会使 C-1 只剩适配层与有限控制用例，不能代表原目标。
- **不必然失效的一面**：C-1 的“无副作用路径”本身允许 fixture/no-model 观察；已记录的真实二进制 L3 PASS 用例与真实 kernel 的 CLI 恢复确实提供了一部分“实测”事实，且公开契约已把证据等级分开。若维护者接受“已记录的有限真实二进制 + 真实 kernel 证据”作为收窄后的门槛，并把全部不成立项作为显式限制，则 B1 仍可作为阶段性验收决定——但这必须由维护者明确裁决，不能由本备忘录代替。
- **共同底线**：无论 B1/B2 还是 A，都不得把收窄结果写成 native support，不得把固定输入/合成 provider 写成通用接入，不得升级 C1–C10，不得省略未知结果恢复与输入证明的缺口。

## 4. 建议与维护者裁决（2026-12-19）

**原建议（仅供裁决的非约束分析）：选择路线 B。** 理由：

1. 无特权观察器已被实测关闭，特权路径仍是未验证候选且存在事件丢失记账、OFD 归因、clone3 竞态等等待解决项，投入高且可能继续 BLOCKED；在缺乏明确授权与完整可行性前，不应把 Phase 1 押在它能成功上。
2. 现有证据已足够清晰地划定“成立/不成立”边界；以 ADR/备忘录显式固定范围与限制，可避免把 L1/L2、L3 8 PASS 或 CLI 恢复误读为原生支持或通用接入。
3. 路线 A 可作为后续独立立项保留；若维护者坚持 C-1 原义必须包含完整原生实测，则应选 B2（维持 C-1 未满足）并另行决定是否启动 A，而不是用 B1 变相宣称原生能力。

维护者于 2026-12-19 采用 B2：C-1 维持未满足，Phase 1 保持 DOING，直至路线 A 的合格观察器或等价原生证据完成。不授权观察器探测，不采用收窄范围作为满足依据。上文 B1/B2 与路线 A 分析保留为历史决策依据，所有限制及不成立项继续有效。

## 5. 若维护者选路线 A 的前置清单

- [ ] 维护者明确授权路线 A 及其测试边界（含 root `pkexec`、`CAP_BPF`/`CAP_PERFMON`/必要时 `CAP_SYS_PTRACE`、沙箱外观察器、隔离测试目录；不改正式服务、用户 state 或冻结契约）。
- [ ] 先测量并记录 root 侧 kprobe/ftrace 是否可挂载、ring buffer 事件丢失记账与容量/超限策略（E4 未测，不能当作已验证能力）。
- [ ] 解决要求 1 的无竞态 `clone3` / 创建覆盖（含多线程、peer 可写共享内存、内核有效 flags、birth/first-stop/creator-return/失败对账）；若考虑 seccomp 归约，先完成等价性证明与独立评审（当前未决，不能替代）。
- [ ] 满足 `l3-observer-requirements.md` 第 6 节全部 8 项能力：无竞态创建覆盖、任务生命周期与终态、独立 kill/reap fence、OFD 级 socket 归因、`io_uring`/`SQPOLL`/`SCM_RIGHTS`/`CLONE_FILES` 处理、native intake → provider handoff 见证、receiver-before-log 对账、固定边界独立复跑。
- [ ] 单独解决要求 4 的 OFD issuer 归因；未解决时 `04`/`05` 等依赖该归因的断言保持 BLOCKED，无声明缺失豁免路径。
- [ ] 跑满 34 leg 矩阵（14 traced + 14 paired + 6 live-control）并在完全相同资源/时限边界下完成独立 repeat；由独立 Verify 复算；超限、丢失、结果未知即停止，不重试、不放宽。
- [ ] 绑定精确 kernel（含当前 `7.3.6-zen1-2-zen` 基线）、harness 版本、adapter 修订、观察器与制品哈希和证据目录；保持证据脱敏与权限，不复用历史未绑定结果。
- [ ] 不追溯重判历史用例；不把新证据外推到未测内核/版本/范围；`L3-ZERO-PROVIDER-R1` 如需应用须另行评审与采纳；不宣称超出已验证范围的模型消费、外部效果或通用接入。
- [ ] 任一项能力不满足时保持 L3 partial/BLOCKED 并记录停止；不得静默降级回 B1，须由维护者再次裁决。

## 6. 未覆盖项

- 未重跑测试、未构建或验证观察器、未进入 root/kernel 插桩环境、未取得独立参与者反馈。
- 未修改 roadmap、contract、harness 记录或状态行；未修改代码、kernel、schema 或 protocol。
- 维护者已于 2026-12-19 裁决采用 B2；Phase 1 保持 DOING，C-1 不视为通过，且未授权观察器探测。
