# F07 Stage B：合成离线 witness / closure 原型计划

## 范围与验收上限

Stage B 仅构建和验证 **synthetic、offline F07 witness/closure prototype**。不做 F03 admission，不执行真实 F03 invocation，不接 provider，不改变 incumbent disposition。离线结果永远不等于 F03 readiness，也不等于有效隔离。

**验收 ceiling：PARTIAL / BLOCKED-by-design。** Full C1–C8 closure PASS 在 C4 runtime-verified 之前不可能成立。C4 要求在单独授权下，运行时验证 delegated cgroup scope 与 `cgroup.kill` 可写；“process exited”不是 C4，也不能替代 scope/write 验证。除此之外，full pass 还必须满足 C1–C8 合取和独立 seal recheck。任何缺项、数据丢失或证据不完整均为 BLOCKED / incomplete / unknown。EOF 不等于 clean completion；unknown 不等于 zero。

## 域、端点与归因边界

- 每个 role 单独隔离七元组：`(mount, PID, net, user, IPC, UTS, cgroup)`。缺任一域、角色间复用或无法确认唯一性即不满足域契约。
- endpoint 唯一归属于 role 与 `(domain,address,port)` 三元组。不得用 shared-netns fallback 修复连接问题。
- connection attribution 仅可声称适用于已测 witness-owned relay AF_UNIX construction；不得外推为任意 TCP 的归因保证。
- B3 OFD/issuer 尚未解决。域 containment、peer credential、路径可见性或“进程已退出”均不得替代 OFD/issuer 证据。
- 保留 B1/B3 边界：不得 admission inversion；不得把域隔离或 peer-credential 结果当成 OFD/issuer 证明。

## C1–C8 闭包语义

必须逐项记录 C1、C2、C3、C4、C5、C6、C7、C8 的状态、输入证据身份和原因。只有八项全满足并由独立 Verify 重新计算证据身份、closure 与 seal，才可给 full pass。状态机任一点失去证据链、对象身份不明、步骤未完成、失败或未知，都不能静默归零或继承 producer 的 PASS 标签。

C4 是本阶段的显式硬门槛：delegated cgroup scope 及 verified `cgroup.kill` write 必须通过另行授权的 runtime 验证。当前计划和任何纯离线 prototype 都不得声称 C4 PASS。Stage B 的交付验收因此只能是 PARTIAL / BLOCKED-by-design。

## D6 错误契约

未授权 peer 的决策语义为 **DENIED**，不承诺固定 errno。测试记录保留 operation stage、raw errno 和 policy decision 三者；不将不同层级错误折叠成一个“权限错误”。`open(ns/net)=EACCES(13)` 是 open-stage 结果，不是 setns 测试。只有确实调用 setns 时才记录 setns errno；不得将观测到的 EACCES 改写成期望的 EPERM(1)。

## blocker 分类

### 标签图例（语义、gate、交付动作）

`分类` 列是 **gate 分类**，回答“该未决项阻塞哪个验收门”，不是仓库固定状态词汇的替代品。仓库固定状态词汇见 `docs/recovery/v8-repository-state.md:19`（位于 `main` 的恢复快照；本分支基线未包含该文件），固定集合为 IMPLEMENTED / DOCUMENTED / TESTED / INDEPENDENTLY_VERIFIED / DESIGN_ONLY / PARTIAL / UNVERIFIED / BLOCKED / DEFERRED；固定证据等级为 EXECUTED / SOURCE-READ / SELF-REPORTED / NOT-RUN / DIGEST-REPORTED。本计划在“当前状态/证据等级”中按该集合映射；本阶段验收上限 `PARTIAL / BLOCKED-by-design` 对应固定状态 `PARTIAL` + `BLOCKED`。

| 分类标签 | 语义 | 阻塞的 gate | 交付动作 | 固定状态词汇 / 证据等级映射 |
|---|---|---|---|---|
| `REQUIRED_FOR_F03_LIVE` | 未解决前，F03 live admission / live launcher 不得宣称通过或就绪；不阻塞 Stage B 的合成离线构建，但 Stage B 不得消解、反转或绕过它。 | F03 live admission；Stage B 范围内仅要求保留边界声明。 | 需要另行授权的 live 变更与验证（含 owner/评审门与 F03 admission suite 复跑），并把证据交独立 Verify；在未完成前持续标注未决。 | 当前为 `UNVERIFIED`（open）；对 F03 live 为 `BLOCKED`；证据等级 `NOT-RUN`（未执行）或 `DESIGN_ONLY`（仅设计记录）。 |
| `REQUIRED_FOR_STAGE_B` | 属于 Stage B 交付范围内必须建立/覆盖的契约；未解决前，Stage B 对应板块不得标为完成，也不得给出 full pass；Stage B 交付只能是 `PARTIAL` / `BLOCKED-by-design`。 | Stage B 完成/验收；以及依赖该契约的后续声明。 | 在 Stage B 的离线原型、错误边界适配器或 F1–F12 测试矩阵中实现并以离线测试/独立 Verify 覆盖；不得以文档声明或 skip/fail 桩替代。 | 当前为 `UNVERIFIED`；完成且实现方测试后至多 `TESTED`，独立核验后 `INDEPENDENTLY_VERIFIED`；未满足则 `PARTIAL` / `BLOCKED`。 |
| `RESIDUAL_RISK` | 不阻塞 Stage B 的离线构建，但属于仍存在的未消除风险；不得在任何 Stage B 结论或 live claim 中把它推导为已验证/已覆盖。 | 不阻塞 Stage B 验收；阻塞任何越出已测范围的 live/隔离声明。 | 在交付物和结论中保留 non-claim 与缺口记录；只有另行授权的实验/测量并独立 Verify 后才能消除。 | 当前为 `UNVERIFIED`；证据等级 `NOT-RUN`（未执行项）；已测的相邻结果（如 P2、P5）不能覆盖该行。 |
| `DEFERRED` | 当前计划/预算内明确不测；未知不等于零，也不等于 PASS 或 FAIL。 | 当前 Stage B 范围内不阻塞构建，但作为显式证据缺口保留。 | 在证据缺口与独立 Verify 报告中列出 `NOT-RUN`，不得从 closure 报告或聚合结果中归零/推断通过；若后续纳入需新授权与预算核算。 | `UNVERIFIED` / `DEFERRED`；证据等级 `NOT-RUN`。 |

### 项编号定义（B 项与探测项）

B1–B4 的权威定义在 `feat/codex-wire-admission` @ `64ca182` 的 `docs/research/runtime-isolation-witness-architecture.md` §13；探测项 P1–P9、D1–D8 的权威定义与 B2 测量结果在同分支 `docs/research/f07-b2-cross-domain-probe.md`。这两个文件不在本 PR 基线上，以下为自包含摘要并保留来源引用；其中引用的 `local_model.py:74-80`、`l3-observer-requirements.md:97`、`:43` 是定义来源锚点。

- **B1 — admission-contract inversion**：live admission 规则（`local_model.py:74-80`）要求角色共享 netns，而离线 corroboration oracle 要求四个两两不同的域（root/mnt/pid/net），两者不可同时权威。反转 admission 规则是提案，尚未执行；需要 owner @dong856 与重新运行 F03 admission suite 的评审门。Stage B 边界：不得反转 admission 顺序，也不得用离线 closure 消除该项。
- **B3 — OFD/issuer 级 peer 归因**：无 ptrace 的 OFD-level peer attribution 未验证（`l3-observer-requirements.md:97` 指出 FD 号、inode、port、`/proc` holder 不足）。role 侧 TCP 腿目前只有域级 containment，没有逐连接 issuer 级归因；domain containment、`SO_PEERCRED` 或“进程已退出”均不能替代 OFD/issuer 证据。
- **B4 — pidfd / identity-bound handle**：固定 3.12.13 解释器报告 `os.pidfd_open` 缺失（`l3-observer-requirements.md:43`），且原始 syscall 434 未尝试。需要 pidfd 或经验证的等价 identity-bound handle 来终止/回收成员并避免仅凭可重用 PID 指代进程身份（C3）；`kill(pid)` 不足。可用性检查与 syscall-434 回退均为强制项。
- **C4（非独立 B 项，closure-critical）**：delegated cgroup scope 可写性与 `cgroup.kill` write 未验证，已折入 C4；失败时 closure 不可满足、run 为 BLOCKED，不得降级为“process exited”。
- **D3 — loopback per mechanism**：对比 M-C relay 基线，分别测量 plain `bwrap --unshare-net`、`bwrap --unshare-net --cap-add CAP_NET_ADMIN`（privileged variant 须标注）与 nested `unshare -Urn` 下 loopback 操作和 capability 所属 user namespace；当前 INCONCLUSIVE。
- **D6 — unauthorized peer rejection, fail-closed**：受控正负用例验证未授权 synthetic peer 被策略 DENIED，并保留 `stage`、raw errno、decision 三者；契约是 DENIED，不固定 errno；open 阶段的 EACCES 不是 setns 结果。当前 INCONCLUSIVE。
- **P3**：veth 机制；**P4a/P4b**：传输变体（bubblewrap fd inheritance；fork+unshare `socketpair` relay）；**P5b/P5c**：AF_INET `SO_PEERCRED` errno 与 `SCM_CREDENTIALS` spoofing；**P6**：endpoint rebind（witness 侧 close/unlink/rebind 与 role 侧路径攻击）；**P8**：fail-closed witness 状态机（event × observer 表）。上述探针在 B2 中均 NOT RUN、无 verdict。

### D3 与 D6 分类差异依据

D3 与 D6 当前同为 INCONCLUSIVE（固定状态 `UNVERIFIED`、证据等级 `NOT-RUN`），但阻塞的 gate 不同：

- **D6 = `REQUIRED_FOR_STAGE_B`**：Stage B 的合成 edge 边界适配器与 F7 故障注入必须编码 D6 的拒绝契约（`decision=DENIED` + `operation_stage` + raw errno，无固定 errno；open=13 不伪装为 setns/EPERM），且 D6 自身的受控正负用例要建立“拒绝来自 policy 而非连接失败/路径权限”。在该契约尚未经测量建立前，Stage B 会把它当作已验证契约来生成合成预期，因此 D6 必须先作为 Stage B 的必需项建立并保留证据；当前 INCONCLUSIVE 使其保持阻塞。
- **D3 = `RESIDUAL_RISK`**：D3 测量的是宿主上 call loopback 与 user-namespace capability 变化（属于未来 live 隔离机制），而 Stage B 明确只构造 synthetic、offline 组件，不创建真实 namespace、不执行 loopback 或特权操作。D3 不是 Stage B 合成 closure 或离线验收的输入；但它是 live 隔离声明的残余风险，不能用 relay PASS 或理论推断消除，需另行授权实验后才能关闭。

| 项 | 分类 | 理由 / 保持的边界 |
|---|---|---|
| B1 | `REQUIRED_FOR_F03_LIVE` | 仍是 live admission 前置问题；Stage B 不得反转 admission 顺序或通过离线 closure 消除它。 |
| B3 | `REQUIRED_FOR_F03_LIVE` | OFD/issuer 归因未解决；domain containment / peer credential 不能替代。 |
| B4 | `REQUIRED_FOR_STAGE_B` | 需要 pidfd 或经验证的等价 identity-bound handle，避免仅凭可重用 PID 指代进程身份。 |
| D3 | `RESIDUAL_RISK` | loopback/userns capability 变化尚未执行；不能以 relay PASS 或理论推断消除。 |
| D6 | `REQUIRED_FOR_STAGE_B` | policy denial 必须由受控正负用例建立并保留 stage/raw errno/decision；没有固定 errno 契约。 |
| P3 | `DEFERRED` | B2 无此测量；不影响合成设计记录，但不得推断已验证。 |
| P4a/P4b | `DEFERRED` | 传输变体未测；P4c 单一 AF_UNIX 构造不替代它们。 |
| P5b/P5c | `RESIDUAL_RISK` | peercred/OFD 等未覆盖的归因边界仍在；不得从 P5 已有结果扩张结论。 |
| P6 | `REQUIRED_FOR_STAGE_B` | 测试矩阵必须验证特定 failure/loss 情况不会被 closure 当作完成。 |
| P8 | `REQUIRED_FOR_STAGE_B` | 必须覆盖证据链/closure 边界 failure；缺项不能转成成功或零。 |

## 组件与接口草案

以可替换、无副作用的离线组件组织，禁止执行命名空间或特权操作：

- `unit.py`（预算 170 行）：类型化事件/状态、七元组 identity、endpoint owner key、C1–C8 closure 合取与结构校验。输入和输出均为合成对象。
- `witness.py`（140 行）：纯函数 witness 构造器，生成角色、域、endpoint、合成资源/事件及预期 policy decision；不得创建真实 namespace、进程、socket 或 cgroup。
- `edge.py`（90 行）：纯函数边界适配器，将输入记录转成带 `stage`、raw errno、decision 的 typed events；没有默认 errno 映射。
- `tests/`（220 行）：单元/故障注入测试，确保状态机、闭包、证据链与拒绝语义正确。

建议纯数据接口：`WitnessInput -> SyntheticWitness`；`Event -> TypedEvent`；`TypedEvent[] + identity -> ClosureReport`。producer 的 `verdict` 字段只是数据，不能作为 Verify 依据。没有跨入真实执行适配器的接口。

## 状态转换

`plan -> preflight -> arm -> barrier -> steady -> shutdown -> seal verify`

每次转换以显式前态、必要输入、时序和证据事件为条件。转换事件含单调时钟值和递增 `seq`；遇到中断、丢事件、身份不匹配或未预期状态，进入 `blocked/unknown` 终止路径，不跳过状态或继续使用旧 PASS。

- `plan`：冻结 synthetic 场景定义和待检查条款。
- `preflight`：只校验输入结构、预算、必需证据项；离线不探测主机。
- `arm`：为 synthetic role/domain/endpoint 分配唯一 owner key。
- `barrier`：要求各参与者的 barrier event 和 identity 一致。
- `steady`：接受合成观察事件；拒绝重复 seq、链断裂或不匹配身份。
- `shutdown`：记录每个 synthetic role 的明确终态；EOF 或缺记录不算 clean shutdown。
- `seal verify`：生成 seal 后由独立 Verify 重算 identity、closure 和 seal；不信任 producer 标签。

## 故障注入矩阵（F1–F12）

所有用例只操作内存中的合成输入，不创建真实 OS 对象。每项至少断言输入故障可被保留、closure 不会误报 full PASS、失败原因可定位。

| ID | 注入 | 必须观察到的行为 |
|---|---|---|
| F1 | role 重复使用同一七元组域 | identity/域唯一性失败，BLOCKED。 |
| F2 | endpoint 被两个 role 认领 | owner-key 冲突，BLOCKED。 |
| F3 | shared-netns fallback 标记 | 明确拒绝，不自动回退。 |
| F4 | event 序号缺口/重复 | 链顺序无效，closure unknown。 |
| F5 | `prev_digest` 不匹配 | 链验证失败。 |
| F6 | 单调时间倒退 | 事件序列无效，BLOCKED。 |
| F7 | 未授权 peer，阶段为 `open`，errno=13 | 记录 DENIED/open/13，不伪装成 setns/EPERM。 |
| F8 | producer 报 PASS 但缺 C 项 | 独立重算结果非 full pass。 |
| F9 | C4 未 runtime-verified | 明确 PARTIAL / BLOCKED-by-design。 |
| F10 | seal 丢失或被修改 | seal recheck 失败，unknown。 |
| F11 | EOF 但无 clean shutdown event | 不视为 clean completion。 |
| F12 | 合成 evidence loss / 不完整 JSONL | 不把 unknown 变成 zero，阻断 closure。 |

F1–F12 共 160 行测试预算；其中 P6 预留 20 行，P8 预留 40 行，剩余 100 行用于其余 F 项。

## 证据格式与隐私

输出 typed JSONL。每行至少包含 schema/type、synthetic 标记、run/role/domain identity、`seq`、单调时间、`prev_digest`、事件字段；最终 seal 覆盖规范化事件序列及身份。身份和摘要编码规则应确定且可独立复算。禁止在 Stage B typed JSONL 证据中记录 raw bytes、credentials、prompts 或绝对 home paths（该规则针对 Stage B 证据输出；研究文档引用 host-local 证据时使用 `~/.local/state/...` 等仓库中立占位并标注 host-local、不可从仓库复验）。错误事件保存 `operation_stage`、整数 `raw_errno`（若实际有 errno）及 `decision`。不能从缺字段推断零值。

## 停止条件

任何超预算、身份歧义、证据链丢失、closure 前置条件缺失、未声明共享域/endpoint、需要真实 namespace/cgroup/provider 才能继续的步骤，均停止当前 offline 构建并报告缺项。不得通过删除测试、降低强制项或把未知降格为成功来达成预算/验收。若必需项装不进预算，停止并报 gap。

## 预算（估算，Build 必须核实）

**620 行是显式估算，不是已验证上限**：`unit.py` 170、`witness.py` 140、`edge.py` 90、测试 220。测试中 P6=20，P8=40，F1–F12 合计 160。Build 必须逐文件核实行数和必需覆盖。如任何必需项无法放入，不得删减或降级；停止并报告具体 gap。

## 独立 Verify 操作程序

1. 对输入文件和实现源码重新计算 identity/hash；固定所用路径和源码基线，忽略 producer 自报 digest/verdict。
2. 重新解析 typed JSONL，检查 synthetic 类型、字段、身份绑定、单调时间、严格 seq 与前链摘要；对缺失、重复和无法解析保留失败状态。
3. 独立重算 endpoint 唯一 owner、七元组隔离和 C1–C8 各项，不调用 producer closure 判定函数作为唯一 oracle。
4. 确认 C4 标记来自另行授权的 runtime 证据，验证 delegated scope 和 `cgroup.kill` write；没有该证据则停止于 PARTIAL / BLOCKED-by-design。
5. 重算 seal 并与存档 seal 比较。任何 mismatch/loss/incomplete => BLOCKED/incomplete/unknown。
6. 给出每项原始证据位置、复算命令/测试名和分类。不得把 EOF、process exited、空集合或 unknown 当作 clean/zero。

本计划仅准备离线原型开发边界，不授权任何 namespace、bwrap、特权探测、live launcher 或真实 F03 调用。
