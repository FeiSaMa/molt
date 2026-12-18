# F07 D3 / D6 测试设计（prepared, not executed）

这些用例目前只是**手工设计记录**（manual procedures only），没有自动化测试模块，也不会被 `pytest` 收集。**D3、D6 仍 INCONCLUSIVE，直到在单独授权下执行并独立核验证据**（固定状态词汇 `UNVERIFIED`，证据等级 `NOT-RUN`；gate 分类见 `f07-stage-b-plan.md` 的「blocker 分类」：D3 `RESIDUAL_RISK`、D6 `REQUIRED_FOR_STAGE_B`）。不修改 B2 原始 evidence，不重跑、不补写原始 verdict。不得执行本文件所描述的 namespace 实验作为当前任务的一部分。先前的 inert pytest skip/fail 桩文件已删除以避免伪覆盖；本文件不声明任何 opt-in 环境变量或测试入口。若后续要自动化，必须先另行定义并文档化 opt-in marker/授权契约，且设置开关不得导致普通套件失败或声称执行了 lab 程序。

## D3：loopback / user namespace 变化

**基线控制**：使用已有 B2 的 M-C relay `PASS-relay` 记录作为对照：relay 的 loopback `sif` 返回 rc=0；cap-empty/NNP role 的 loopback `sif` 返回 EPERM(1)。这只是既存基线，不重做或改写。

**测试分支**（获单独授权后各自隔离执行，逐项保存精确 argv、namespace identity、capability sets 和操作阶段）：

1. `plain bwrap --unshare-net`：目标进程仍处于其原 user namespace；仅新建 network namespace。对比该进程和其所属 user namespace 的 capability，不能把“新 netns”解释成“角色获得 CAP_NET_ADMIN”。loopback mutation 是否成功按原始 syscall 结果记录。
2. `bwrap --unshare-net --cap-add CAP_NET_ADMIN`：记录 capability 是在哪个 user namespace 的进程凭证上生效，并确认所属 user namespace identity。只有确实观察到该分支增加 capability，才可说“该 bwrap 创建语义使进程在对应 userns 中获得 CAP_NET_ADMIN”；不得把 relay 的 capability 当成 role capability。
3. 外层隔离环境内执行 `unshare -Urn`（nested user+net）：记录新建 user namespace 与 network namespace 的 identity，以及 capability 相对该新 user namespace 的归属；预期区分为 capability 属于 nested userns，而非宿主 userns，也不应与 M-C relay 的能力混为一谈。成功/失败均保留实际阶段和 errno。

跨分支重点是 capability 所属 user namespace 和执行 loopback 操作的具体 role；不得从单一 `lo` 结果推断 capability 来源。**负向控制**：cap-empty 且 NNP 的 role `lo-down` 应保持 denied；若未拒绝或未能确认 role capability，实验 inconclusive，并须调查而不是调低断言。

**INCONCLUSIVE 条件**：任一分支未执行；无法识别进程/userns identity；capability 读数缺失/采样对象不明；命令在预期操作前失败；只有 relay 成功没有 role 侧证据；负控不成立；原始 stage/errno 丢失。记录状态而不推导 PASS。

## D6：未授权 peer 的拒绝

在单独授权实验中，由 N0 的 unprivileged synthetic peer 连接 witness-owned AF_UNIX path。只使用合成消息与隔离的临时路径，不接真实服务。

- **正向控制**：声明过的 relay 身份按策略被接受；保留实际 peer identity、接受决策和 operation stage。
- **负向控制**：与策略期望身份不匹配的 synthetic peer 被 DENIED，且能将拒绝归因到 policy，而非连接失败、路径权限或前置打开失败。记录 `stage`、raw errno（如有）和 decision。契约是“DENIED”，不固定 errno。
- 若操作是 `open(ns/net)` 且 errno=13，记录为 `stage=open, raw_errno=13`；这不是 setns 测试。只有实际调用 setns 时，才记录 `stage=setns` 与其原始 errno。绝不将 EACCES 改写成 EPERM。

**INCONCLUSIVE 条件**：未建立正控；负控只表现为无法连接且不能区分失败层；无法证实 mismatch peer identity；只有 errno 而无 policy decision；stage 缺失；路径或服务不是本次 witness 所有；输入并非合成/未隔离；证据链不完整。此时不得认定 D6 PASS。

## 执行授权与结论

以上执行不属于本次任务。D3/D6 在实际执行并由独立 Verify 核对之前一律 INCONCLUSIVE；不可用 B2 报告的 INC 或额外未封存运行替代新实验。本文件只保留手工步骤，不附带 pytest 用例；不得用 skip/fail 桩、环境变量开关或文档声明伪作覆盖。
