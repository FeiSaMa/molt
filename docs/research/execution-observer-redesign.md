# F04 执行观察器重设计：scope + event + fence

**状态：研究草案，不构成实现授权、验收结论、promotion 或 M3 完成声明。** 本文只描述设计、判据与不闭合范围。登记数字一律带证据标签（entry / return / total、work_ms / drain_ms），未实测项标 `pending`。基线 worktree `6c4cf52`（clean）；本文不改运行时代码、受保护启动块或任何既有判定。

## 1. 范围与术语

要解决的问题不是"把 310 行的观察器写短"，而是旧设计把**系统调用入口/返回账本 + 绑定对象身份**做成了承载证据。只要账本承载判定，体积、TOCTOU 与异步完成三处就无法同时闭合。

本文覆盖五项：生命周期与排空；exec 与直接子进程归因；封闭于显式枚举集 E 的输入可见性；边界 fd、中止与状态所有权；采集期证据保管。

本文不覆盖（逐条见 §9）：绑定对象与 OFD 清单、逐系统调用与异步完成观察、恶意/抗追踪保证、E 之外未知异步通道、共享内存旁路、继承 fd、失败 exec 操作数、dlopen 镜像、CLONE_UNTRACED 预防、页缓存时序、T01/T02/T11 功能验收、L3/provider 断言。

术语：**枚举集 E** 指异步提交通道的设计期枚举（首版 8 个成员，记 U1–U3、A1–A5，见 §4.2），与"事件"无关；**CP-1…CP-6** 指完成谓词的六条合取（§6.3）；**三件制品**指主证据、witness、run-summary；**三写者**指 observer、watchdog、harness。身份一律按 ID-1…ID-7 指称。

判定口径一句话：只有 CP-1…CP-6 全真才可读作完成；任一条不可判定即为假，运行按 `incomplete` 交付，不得给出权威计数。

判定链条固定为：制品行 → 制品内部完整性 → 跨制品一致 → CP-1…CP-6 → 结论（complete / incomplete）。任何一步缺失都直接落到 `incomplete`，不得跳过。链条上没有"人工判断"环节；人工只处理 `cleanup-unconfirmed` 的善后，不参与判定。

## 2. 失败分析（基于保留的 F04-A 证据）

**2.1 账本体积与语义。** 一次性合成标定在 `PTRACE_SYSCALL` 下记录 `syscall_1=45,768` 个 **entry stops**、`syscall_2=45,513` 个 **return stops**（合计 ≈91,281 stops），`open_entries=2,903`、`creation_return_56_ok=254`、`signal_17=248`、`work_ms=934`、`drain_ms=2,000`、`remaining=5`、`no_waitable=false`（`probe.jsonl:1365`；1,365 行 / 103,537 字节）。这是**合成短跑**；真实 cargo/Bash/Node S1 只会更大。体积不是实现粗糙，而是"每次入口与返回都要落一行"的语义直接产物。把 45,768 写成"总 stop"会把 entry 与 return 混为一谈。

**2.2 异步完成不可见，且入口策略误停。** 停止点 latch 在 syscall 425 的 **入口**（`calibrate.py:195–214`，`if raw == 425: raise` 在 213–214），该尝试从未 resume，因此**没有 errno、没有成功 setup、没有 libuv 归因**，`handoff.md` §3 明确不声称以合成观察推断生产行为。事件模式（`PTRACE_CONT` + fork/exec/exit）根本不产生 io_uring 完成事件，即便放行也在设计上不可见（`docs/operations/l3-observer-requirements.md:23–26`）。补充事实（**待标定复测，非已证生产同构**）：2026-12-08 的本机只读探针记录 Node `v26.14.0` 在单次 `readFileSync` 下 3 次采样均出现 3 个 `anon_inode:[io_uring]` fd，且手写 seccomp 对 425/426/427 返回 `ENOSYS` 后仍 `ok reads=200`。该探针只见于 Plan v1 正文，本仓未留存其日志与哈希；标定期须以命令、cwd、退出码复测，复测前不得把"生产 S1 使用 io_uring"写成已证事实。可确证的部分足以支撑结论：**"任何 425 入口即判拒绝"会把合法运行时误停，而继续账本永远无法关闭异步面。** 旧策略据此替换。

**2.3 入口快照天生有竞态。** L3 观察器已停在 `clone3` 的 TOCTOU：同级线程可在内核拷贝参数期间改写共享内存，入口快照无法确定生效 flags（`l3-observer-requirements.md:23–26`）。F04-A D2 随后要求入口/尝试配对加有限例外，等于把不可证的竞态写成契约，体积爆炸与漏配都由此而来。

**2.4 遏制依赖 tracer 的记忆。** 强制清理跑到 2,000 ms 截止仍有 5 个未回收 traced 任务，无 ECHILD/排空见证，disposition 为 `cleanup-unconfirmed`（`probe.jsonl:1365`、`calibrate.py:238–295`）。当时唯一的"作用域"是 tracer 内存里的 live pid 集合；没有任何独立边界能枚举整棵树，因此"干净结束"无法判定。

**2.5 行预算超支是结构性的。** `calibrate.py` 共 310 物理行 / 282 非空行，且只是**部分**观察器：65 行 import 与 proc 试探、26 行 env-entry 试探、65 行状态与启动、81 行 stop/syscall 诊断、73 行 wait/abort。在 D3/D4/D6 尚未存在时已越过 250 行门。

**2.6 状态所有权未分离。** wrapper 的 `status` 捕获撞上 zsh 只读变量（`limits.txt:3`），外层退出码未被独立保留；即使清理干净也无法把"observer 退出 0"与"包装器自身出错返回 1"区分开。新设计因此把外层状态交给 harness 单独持有（§5）。

| 失败面 | 结构原因 | 本版对策 | 证据锚点 |
|---|---|---|---|
| 合成即 ≈91,281 stops | 账本本身承载证据 | 事件模式，不建账本 | `probe.jsonl:1365` |
| 异步完成不可见 | syscall stop 不覆盖 io_uring 完成 | 枚举集 E 域内 ENOSYS，C2 只主张枚举内 | `calibrate.py:195–214` |
| 入口快照 TOCTOU | 入口参数快照被当事实 | 不取参数，只认生命周期事件 | `l3-observer-requirements.md:23–26` |
| 遏制依赖 tracer 记忆 | 无独立边界枚举整棵树 | cgroup v2 scope + pidfd + 排空五条 | `calibrate.py:238–295` |
| 310 行仍只是部分观察器 | 行预算与机制不匹配 | 250 行门保留，先换机制 | `calibrate.py` 310 行 |
| 外层状态丢失 | 状态所有权未分离 | 三写者分离，harness 独占外层状态 | `limits.txt:3` |

**2.7 为什么不是实现 bug。** 三处结构原因彼此独立：账本体积、异步不可见、遏制无独立边界。任何一处单独修补都不会改善另外两处——缩短行数不解决异步完成，加一条 io_uring 规则不解决入口 TOCTOU，补一个 wait 不解决整树枚举。所以本版换机制，而不是修脚本。这条判断也解释了为什么 250 行门必须保留：它是"没有把账本重新引回来"的可观测量，而不是风格偏好。

**2.8 证据强度分级（本文所有数字按此标注）：**

| 级别 | 含义 | 本文中的例子 |
|---|---|---|
| 实测 | 有命令、cwd、退出码与制品 | `probe.jsonl:1365` 的 stops 与毫秒数 |
| 既有证据 | 仓内或保留证据可核，本次未重跑 | `handoff.md` 的 fd=0/1/2、`calibrate.py` 310 行 |
| 推断 | 由前两者推出但未直接测 | "真实 S1 只会更大" |
| pending | 未测，不得当上限，也不得当实测 | Node 26 探针复测、§10 预算表全部值 |

分级用于防止两类错误：把推断写成实测（如把 45,768 写成总 stop），把 pending 写成上限。凡标 pending 的格子，在标定期结束前不得作为任何门的通过依据。

## 3. 候选机制矩阵与身份模型

### 3.1 六个候选 × 十个字段

评估口径：六个候选都按"能否承担**判定**"评分，而不是按"能否辅助诊断"评分。诊断工具（`/proc` 轮询、endpoint 汇总、样本）一律不进入矩阵，因为"未观察到"不能证明"不存在"（`l3-observer-requirements.md:23–26`）。矩阵只记录无特权可达的能力；任何需要 root/CAP 的格子写"需 CAP"，其能力再强也不改变结论。

字段定义：

- **F1 所需特权**：以 uid 1000 运行、不申请 cap 为前提。
- **F2 事件粒度**：该机制能产出的最小可判定事实。
- **F3 exec 与子进程归因**：能否把 exec 与创建关系归到具体任务代次。
- **F4 异步完成可见性**：能否看到不产生生命周期事件的完成。
- **F5 每运行开销**：事件量随 syscall 数增长还是随生命周期增长。
- **F6 对载荷侵入**：是否要求载荷配合或改变其运行时。
- **F7 宿主耦合**：对内核版本、BTF、sysctl 的依赖。
- **F8 fail-closed 可判定性**：缺失数据时能否明确判"不可建立"而不是给默认值。
- **F9 可复现性**：同机重跑是否得到可比的机制行为。
- **F10 证据可 attest 边界**：制品能证明到哪一层（机制事实 vs 对象身份 vs 内容）。

下表每格均填，60 格无空格；"选定 hybrid"行为结论行，不计入 6×10。

| 机制 | F1 所需特权 | F2 事件粒度 | F3 exec/子进程归因 | F4 异步完成可见性 | F5 每运行开销 | F6 对载荷侵入 | F7 宿主耦合 | F8 fail-closed 可判定性 | F9 可复现性 | F10 证据可 attest 边界 |
|---|---|---|---|---|---|---|---|---|---|---|
| ptrace 系统调用模式 | 无（祖先→后代） | 每次 syscall entry+return | 有（fork/exec/exit 事件） | 不可见（io_uring 完成无 stop） | 极高（合成 ≈91,281 stops / 934 ms） | 低 | 低 | 高（stop 缺失即知） | 高 | 仅 stop 可见面；参数与对象不可证 |
| ptrace 事件模式 | 无 | fork/vfork/clone/exec/exit 事件 | 有（配合 scope 交叉） | 不可见 | 低（O(生命周期事件)） | 低 | 低 | 中（需 scope 交叉补漏） | 高 | 生命周期事实；fd 与镜像是 /proc 抽样 |
| eBPF | 需 CAP_BPF/root（`unprivileged_bpf_disabled=2`） | kprobe/tracepoint，可带上下文 | 强（BTF 可绑对象） | 部分（须专钩，非全通道） | 高（加载 + ringbuf） | 低 | 高（内核/BTF 版本） | 中（lost 标志可判） | 中 | 强，但依赖 verifier/BTF 语义 |
| perf/tracepoints | 需 CAP_PERFMON/root（`perf_event_paranoid=2`） | sys_enter/sys_exit 计数与采样 | 部分 | 不可见 | 中 | 低 | 高 | 中（PERF_RECORD_LOST） | 中 | 采样非清单，不能当边界 |
| cgroup v2 | 用户委托即无特权（`user@1000.service/app.slice`） | 成员集合与事件，非 syscall | 无（不解释 exec） | 无 | 低 | 低 | 低 | 强（populated/events/procs/rmdir） | 高 | 成员关系与排空；不 attest 内容 |
| pidfd | 无（raw syscall 434） | 单进程存活/退出 | 无 | 无 | 低 | 低 | 低 | 强（单进程） | 高 | 单进程状态；不覆盖树 |
| **选定 hybrid**（scope + event + fence） | 无（uid 1000，不申请 cap） | 生命周期事件 + scope 成员 + 枚举集 ENOSYS 探针 | 有（事件模式 + scope 交叉） | 无，但 E 被 fence 置空，异步完成不产生观察需求 | 低（无 syscall 比例项） | 低（namespaces 已在 S1） | 中（依赖 bwrap/libseccomp/cgroup 版本） | 高（CP-1…CP-6 六条合取） | 高（全部本地可复跑） | 生命周期 + 边界快照 + 封印；对象/OFD/逐访问不 attest |

**排除依据。** eBPF 与 perf/tracepoints 都因本机 sysctl（`unprivileged_bpf_disabled=2`、`perf_event_paranoid=2`）需要 root/CAP，违反"不申请 cap"的前提，且内核耦合不可复现。audit、proc-connector、fanotify 同样需要 `CAP_AUDIT_READ`/root 或只能给出事件流而无法归一化，本版一并排除。`/proc` 轮询不是观察器：抽样不能证明不存在，且无法与生命周期事件配对（本文不把"未观察到"当"不存在"）。运行时 shim（LD_PRELOAD、NODE_OPTIONS、包装器）改变载荷行为，违反"不改 receiver 与公开面"。特权助手被排除的原因相同：任何提权都使"无特权、可复现"两项同时失效。纯 cgroup+pidfd 排空强但无 exec/Node 归因，故只作为 hybrid 的两个构件。

### 3.2 七类身份

| 身份类 | 语义 | 生效边界 | 不可证时的写法 |
|---|---|---|---|
| ID-1 进程 | Tgid + generation + 命名空间限定 NSpid + cgroup 成员 | 单次运行的单进程 | `generation` 不可导出 → 该运行 `incomplete` |
| ID-2 任务 | Tid，与 Tgid 分离 | 单线程 | 线程无独立记录即视为未归因 |
| ID-3 FD 槽位 | 仅编号，不是身份 | 单进程 fd 表 | 槽位复用不得改写归属 |
| ID-4 OFD | 打开文件描述，需内核级证明 | 内核对象 | 默认 `unavailable`，不声称绑定 |
| ID-5 文件系统对象 | mount + inode token | 单 namespace 视图 | 未构造绑定 → `sample` |
| ID-6 可执行体 | 操作数、实际 exec 文件、已加载镜像三态分离 | 单次 exec | 镜像不可证 → `unavailable` + reason |
| ID-7 逻辑角色 | 批准向量的精确匹配（normalized） | 单次运行 | 不匹配即不计数，不给默认角色 |

`generation` 有操作定义：由内核稳定量 `(Tgid, task start time)` 或等价 pidfd 身份导出；PID/TID 复用不得改写祖先或代次。事件模式不可见项（失败/被拒 exec、execve 的路径操作数、dlopen 的已加载镜像）一律记 `unavailable`（null + 类型化 reason），**不得**用 `/proc/<pid>/exe` 反推。

### 3.3 身份类与事件模式的交界

身份类不是标签集合，而是"哪件制品能证明到哪一层"的分工：

- ID-1/ID-2 由事件模式直接给出（fork/clone/exit 事件带 Tgid/Tid），是唯一可以不依赖 `/proc` 的身份。
- ID-3/ID-5 只在 exec 边界取一次 fd 表与 mount+inode token，取不到即 `sample`，不得用后续成功反推。
- ID-4/ID-6 的"已加载镜像"与"OFD"必须显式 `unavailable`：事件模式没有相应事件，任何替代推断都是把抽样当证明。
- ID-7 是纯逻辑判定（批准向量匹配），依赖 ID-1/ID-6 已成立；上游不成立时它只能为 `unavailable`，不得给默认角色。

因此"身份混淆"在本设计中不是靠算法解决，而是靠**不给不可证项赋值**解决。这也是 §9 中 R1、R7、R8 的来源。

## 4. 选定架构与两条闭包表述

### 4.1 六个构件

1. **namespaces + 启动注入 seccomp fence**：沿用 S1 已发布的 namespace/挂载形状（`runner.bash:8` 的 flag 集；逐可执行体的 `--symlink`/`--ro-bind` 分支见 `runner.bash:12–22`，`:19–20` 为 node-failure 分支），在启动路径注入过滤器，使 E 全成员在域内返回 `ENOSYS`。
2. **用户委托 cgroup v2 scope**：`user@1000.service/app.slice` 下的子树，成员由构造继承，提供枚举与排空。
3. **仅事件模式 ptrace**：`PTRACE_SEIZE` + fork/vfork/clone/exec/exit + `EXITKILL`，一律 `PTRACE_CONT`，**绝不** `PTRACE_SYSCALL`；不取参数、不建账本。
4. **pidfd 独立状态与回收**：raw syscall 434（pinned 3.12.13 无 `os.pidfd_open` 包装），用于根与孤儿的状态判定和信号。
5. **域外 watchdog**：独立叶、独立 PID namespace，负责 arming、活性、终局见证。
6. **采集期证据保管**：先归一化/脱敏再序列化（含失败路径），作者归属由三件制品拓扑承担。

**每个构件都是承载性的**——去掉任一项，某条判据立刻不可判定，这正是"没有阻塞点的检查是死代码"的应用：

- 去掉 namespaces：路径可见集无边界，C1(a) 不成立，mountinfo 摘要也没有可比对象。
- 去掉 seccomp fence：E 域内可成功提交异步 IO，C2 不成立，只能整体 `incomplete`。
- 去掉 cgroup scope：排空五条的 ②③④ 失去依据，树枚举退回 tracer 记忆（即 §2.4 的失败）。
- 去掉事件模式 ptrace：exec 与创建归因消失，ID-1/ID-2/ID-6 全部 `unavailable`。
- 去掉 pidfd：根与孤儿的存活/退出只能靠 PID 号，复用窗口内不可判。
- 去掉 watchdog：seal 只有自报，CP-2/CP-3/CP-4 全部没有右操作数。

### 4.2 闭包 C1：可达输入封闭（分三层）

- **(a) 路径层**：每次 exec 的 mountinfo 摘要与 namespace 集定义"路径可见集"；读不可能越过该集合，因为越界对象没有挂载点，由内核 mount namespace 保证。
- **(b) fd 通道层**：首个 exec 的 fd 表 attestation 定义"fd 通道"；通道内的读只来自已 attest 的 fd（本机首 exec 为 0/1/2 且均为 null 设备，见 `handoff.md` §2）。
- **(c) 不可证层**：来源不能由 (a)(b) 证明的 fd（继承、域外传入）与进程间共享内存**不计入 C1**，逐条落入 §9 残余。

C1 不得被读作"载荷读取内容可判定"，也不构成恶意边界。本文明确不声称穷尽：C1 只给到 (a)(b) 两层边界，C2 只给到枚举集 E；两者的补集是残余，不是被覆盖的空白。

分三层的理由：(a) 与 (b) 是两种不同的边界证明——路径由挂载构造，fd 由表快照；合成一句会让"路径内可达"与"通道内可读"互相借力，掩盖 (c) 类无法证明的来源。三层分开后，任何一层不成立都能单独指认，不必整段作废。

### 4.3 闭包 C2：异步通道封闭（枚举集 E）

E 是设计期显式枚举集，首版 8 个成员；fenced 域内每个成员必须返回 `ENOSYS`，每个成员各有独立正例探针（域内 ENOSYS）与 D4 限定的反例（独立探针程序，标定期一次，**不得**去掉过滤器重跑载荷）。

| 成员 | syscall | 域内期望 | 独立探针 | 未关闭时的判定 |
|---|---|---|---|---|
| U1 | io_uring_setup 425 | ENOSYS | 域内调用取 errno | 整条 C2 不成立 |
| U2 | io_uring_enter 426 | ENOSYS | 域内调用取 errno | 整条 C2 不成立 |
| U3 | io_uring_register 427 | ENOSYS | 域内调用取 errno | 整条 C2 不成立 |
| A1 | io_setup 206 | ENOSYS | 域内调用取 errno | 整条 C2 不成立 |
| A2 | io_destroy 207 | ENOSYS | 域内调用取 errno | 整条 C2 不成立 |
| A3 | io_getevents 208 | ENOSYS | 域内调用取 errno | 整条 C2 不成立 |
| A4 | io_submit 209 | ENOSYS | 域内调用取 errno | 整条 C2 不成立 |
| A5 | io_cancel 210 | ENOSYS | 域内调用取 errno | 整条 C2 不成立 |

**E 表与残余表的对应方向**：E 的每个成员只能映射到上表一条 closure 行（含探针证据类型）；§9 中"E 之外未知异步通道"是 E 的**补集**，不是任何成员的映射目标。某个成员未关闭时，C2 整体不成立，不得把它挪进残余表了事。E 因内核或运行时新增异步提交路径而需重新核定的，列为计划项，不是当前保证；当前保证的范围仅是"设计期枚举的 8 个成员在域内 ENOSYS"。

### 4.4 被替换的旧策略（逐条记录，不静默变更）

| 旧策略 | 它的问题 | 本版替换为 |
|---|---|---|
| 任何 io_uring setup 尝试即判拒绝并中止 | 合法运行时会误停；该尝试从未 resume，尝试本身不等于失败 | 域内返回 ENOSYS，尝试成为 fence 证据；正例由独立探针承担 |
| syscall 入口/返回账本承载覆盖 | 体积随 syscall 增长，入口参数 TOCTOU 不可解 | 生命周期事件 + C1/C2 两条边界陈述 |
| tracer 内存的 live pid 集合当作 scope | tracer 死亡即失去边界，无法枚举整棵树 | 用户委托 cgroup 子树（成员由内核维护） |
| wrapper 的 status 当作外层退出 | 与只读变量冲突，状态丢失 | harness 独占外层状态并写入 run-summary |
| 单一写者自报"seal 之后无事件" | 自报不可交叉核 | seal → arm 帧 → witness 终局的三段链 |

表中每一条都对应 §2 的一个失败面，因此"策略变更"不是风格调整，而是判据来源的替换。

## 5. 三写者、三件制品与 attestation

| 写者 | 制品 | 允许的行类型 | 硬约束 |
|---|---|---|---|
| observer | 主证据 JSONL | `run-start`、`scope-attach`、`birth/first-stop`、`exec`、`exit/status`、`scope-event`、`containment`、`loss/reason`、`seal` | `seal` 必须是最后一行 |
| watchdog | witness 文件（独立路径，arm 时打开的 append 句柄） | `arm-ack`、`seal-frame`、`watchdog-final` | `watchdog-final` 必须是最后一行；后两种行禁止出现在主证据 |
| harness | run-summary | 校验结果、外层退出状态、CP 各条布尔与 reason | 不写、不改写前两者任何字节；不得代写 seal 或 witness |

校验器只接受符合作者归属的行：跨作者行、主证据出现 witness 行类型、或 harness 制品被当作证据，一律拒收。因此不存在"事后补封 seal 判完成"的路径——那是把截断证据封成 complete。

**校验顺序（先拒收，再判定）**：① 作者归属与行类型合法；② 每件制品的内部完整性（链头、行数、末行完整、时间单调）；③ 跨制品一致（摘要、scope 身份、活动检查次数）；④ CP 六条。前三步任一不过即拒收，不进入 CP 判定——否则"证据不合规但六条碰巧为真"会被读成完成。

**主证据 `seal` 字段**：`chain_head`、`line_count`、`spec_hash`、`disposition`、`run_id`、`digest`；其中 `digest = SHA-256(chain_head ‖ line_count ‖ spec_hash ‖ disposition ‖ run_id)`。摘要覆盖面缺任一项即不具备判定力。`disposition` 取 `clean` / `incomplete`（latch 首个 loss reason）。arm 终局帧内容 = `digest ‖ line_count ‖ run_id`。

**run-summary 字段表**（CP-2 与 CP-6 的右操作数在此定义）：

| 字段 | 用途 |
|---|---|
| `run_id`、`candidate_rev`、`start_block_sha256`、`spec_hash` | 与主证据、witness 的交叉键 |
| `scope_path`、`scope_inode`、`scope_generation` | CP-2 比对 arm-ack 的 scope 身份 |
| `observer_cgroup`、`observer_pidns_inode`、`observer_pid` | 与 witness 的 watchdog 叶比对，判域分离 |
| `observer_direct_child`（bool） | CP-6 的"直接子进程"要件 |
| `observer_exit_status`、`observer_exit_signal` | CP-6 的状态要件；信号与 0 分开记 |
| `cp1…cp6`（bool）与 `cp_reason`（按条） | 判定结果与首个失败原因 |
| `arm_ack_seen`（bool）、`arm_ack_at`、`release_at` | 证明 arming 早于释放 |
| `outer_exit`、`started_at`、`ended_at` | 外层状态与墙钟边界 |

**attestation 边界**：`run-start`/`scope-attach` 绑定 harness argv 哈希、过滤器制品哈希、mountinfo 摘要、首个 exec 的 fd 表；每个 `exec` 行保留 `Seccomp`/`NoNewPrivs`/`CapEff`/`uid_map`。witness 侧：`arm-ack` 绑定 scope path/inode/generation、watchdog 自身 cgroup 路径与 PID ns inode；`seal-frame` 绑定收到的摘要与到达时刻（单调钟 + 墙钟各一份）；`watchdog-final` 绑定 arm-ack 引用、scope inode、收到的摘要（或显式 null + reason）、arm 通道 EOF/HUP 时刻、排空五条结果、disposition 与 `heartbeat_last_sent`。

**作者归属的可信基座**：seal 只证明"完整未截断"，不证明作者身份；作者身份由三写者拓扑与跨制品一致承担，其基座是本次编排代码（harness/watchdog/observer 本身）可信。本地证据不构成作者身份或对抗篡改的密码学证明，该残余在 §9 单列，不靠新增第 13 条回避。

不可用事实一律写 null + 类型化 reason，**永不为 0**；截断或缺失印章不得读作"0 事件"；独立 replay 只从行重建图，不使用 observer 汇总数，样本不得填补缺口。

**写失败与 close 失败一律 fail-closed。** 主证据写失败（ENOSPC、EPIPE、短写）⇒ 无法封 seal，运行 `incomplete`；witness 写失败 ⇒ `arm-ack` 或 final 缺失，CP-2 为假；seal 的 fsync 失败不得当作已封；close 失败按失败处理。不允许把行缓存在内存里等事后补写——事后补写与"observer 已退出"直接矛盾，正是 harness 代写路径要排除的形态。

**脱敏与 canary。** 采集期在序列化之前归一化：argv 中的敏感值、路径、fd 目标、错误串只按白名单字段落盘，原始值仅在运行期用于判定。标定期注入 canary（argv / path / fd / error 各一枚），运行结束后检查证据与诊断输出，发现原文或可逆计数即判不可采信。脱敏失败不是"少一条证据"，而是该运行整体不可用。

**replay 规则。** 独立 replay 只读制品、只从行重建图：不得调用 observer 的汇总函数，不得把 `sample` 当 `bound`，不得用后续成功补前一条缺失，不得在缺行时推测补行。replay 与 observer 结论不一致时以 replay 为准，且该运行 `incomplete`——两套实现不一致本身就说明判据没有被机械建立。

## 6. scope、排空、watchdog 与完成谓词

### 6.1 scope 与排空五条

scope 是首个 exec 之前创建、归 uid 1000 的 cgroup v2 子树，包含被启动树；沙箱内不可达 cgroupfs，也不可达祖先 `cgroup.procs`（无挂载、无 caps、无继承 fd）。释放前：launcher park，observer 就绪后写 `scope/cgroup.procs`。

scope 的创建失败路径必须显式：`mkdir`/`subtree_control`/成员写入任一步失败 ⇒ 不释放载荷，运行 `rejected-before-release`，不把"创建失败"降级为"用默认 cgroup 继续"——那会让排空五条落在一个不受控的祖先上，等于没有 scope。

排空是**五条有序合取**，全部须在有限 deadline（默认 5 s）内为真：① 根与启动器经独立 wait 真实回收（pidfd/waitid，或 exit 事件 + 真实 reap）；② `cgroup.events` 的 `populated=0`；③ `cgroup.procs`/`cgroup.threads` 为空；④ scope `rmdir` 成功；⑤ ptrace 侧无未回收的活 tracee。freeze 为**尽力**，不承载排空断言：freeze 失败记类型化 `freeze-failed`，本身不判 incomplete；kill 失败或 `populated≠0` 则判 `incomplete`。强制清理绝不算正常清理。

### 6.2 watchdog 协议（五项，缺一不可）

1. **域分离（可机械核）**：watchdog 与 observer 位于不同 cgroup 叶、不同 PID namespace；watchdog 不在载荷 scope 叶内，observer 在自有叶（不得在 scope 叶内，否则遏制会杀 observer）。`arm-ack` 记 watchdog 叶与 PID ns inode，run-summary 记 observer 的同两项，二者必须不同且互不为祖先，且见证早于释放。
2. **arming 握手**：释放前 watchdog 以 append 打开 witness、核对 scope 身份（path + inode/generation），写 `arm-ack` 并 fsync；observer 收到 ack 才可释放。无 ack ⇒ `rejected-before-release`，reason `watchdog-not-armed`，判 `incomplete`。
3. **活性检查（≥2 次）**：释放前与 seal 前各一次，以 pidfd 存活 + 心跳序号新鲜度共同判定。心跳由 watchdog 经 socketpair 回向发送，帧含单调递增 `seq`；observer 每次检查写一行 `containment`（`phase=pre-release|pre-seal`、`watchdog_pidfd_alive`、`heartbeat_seq`、`heartbeat_age_ms`），并把累计次数与最后序号写进 `seal.liveness_checks`/`seal.heartbeat_last_seq`。因此 CP 与 D5 的"≥2"由两类 `containment` 行加 seal 汇总双向可核；watchdog 在 `watchdog-final.heartbeat_last_sent` 给出自己发出的最后序号，供交叉核对。seal 前检查失败 ⇒ observer 以 `disposition=incomplete`（reason `watchdog-dead`）封 seal 并走自身 kill 路径。
4. **seal 帧传输**：observer 写 `seal` 并 fsync 之后、退出之前，经 arm 通道发送唯一终局帧，随后关闭通道退出。watchdog 阻塞读该通道：收到帧即记 `seal-frame`（摘要、到达时刻），继续观察 EOF/HUP；未收帧先见 EOF/HUP ⇒ `seal-frame` 记 null + reason `seal-absent`。两种情况下 watchdog 都继续 freeze（尽力）→ kill → 等 drained，**最后**写 `watchdog-final` 并 fsync+close。在协议遵守路径上（终局帧在约定窗口内到达）`watchdog-final` 必然晚于 `seal`；超时路径中 observer 可能晚于 final 才封 seal，此时 CP-3（摘要为 null 不等）与 CP-4（无帧）默认拒绝，结论不变，故不断言"恒晚于"。摘要由 observer 经通道传给 watchdog，而非事后回读主证据。
5. **通道方向**：socketpair 是**双向**的——watchdog→observer 承载 `arm-ack` 与心跳，observer→watchdog 承载终局帧与 EOF。harness 在 spawn 后立即关闭两端拷贝并置 `O_CLOEXEC`，否则 EOF 永不到达，全部运行按 `observer-eof-timeout` 判不完整（fail-closed 但白跑）。

**默认时序（实现起点，非门）**：arming ack 1 s；心跳 200 ms；活性判定 500 ms；终局帧 → EOF 窗口 2 s；遏制 deadline 5 s。唯一固定的是"窗口有限"与"deadline 有限"，具体数值须标定期实测后登记。注意 2 s 窗口与 5 s 遏制之和可达约 7 s，因此 ≤5 s 的"seal 帧 → final"门只对 CP-4 成立的运行比较，超时臂按"窗口 + 遏制"分别记录，不算门违规。

**observer 自有叶与双杀。** observer 不在 scope 叶内，scope 的 kill 不会连带杀死 observer；双杀必须对两个叶分别动手，这解释了为什么"双杀"是独立臂而不是 observer SIGKILL 的变体。observer 死亡由 watchdog 的活性检查加 EOF 见证，watchdog 死亡由 observer 的活性检查见证；两者互为对方的活体见证，缺一方即 CP 为假，而双方都死时没有任何一方还能写终局见证，只能由 harness 的外层状态与缺失制品判定不完整。

### 6.3 完成谓词 CP（默认拒绝）

六条全真才可读作完成；任一条不可判定即为假。

| 谓词 | 判据与校验动作（制品·字段） | 为假的典型形态 | 专用注入臂 |
|---|---|---|---|
| CP-1 主证据印章有效 | 行计数与链头等于 `seal` 声明、尾部无半行、`spec_hash` 与运行时 spec 一致、`disposition=clean` | 无 seal、半行、写失败 | 印章损坏臂；observer SIGKILL 臂 |
| CP-2 witness 终局有效 | 本 run `arm-ack` 存在且 scope 身份等于 run-summary；`watchdog-final` 完整末行自洽，`scope_inode` 同 arm-ack | watchdog 死、无 arm-ack | watchdog SIGKILL 臂；watchdog 起不来臂 |
| CP-3 摘要相等 | `watchdog-final.seal_digest` 与 `seal.digest` 字节相等 | 摘要被改、摘要为 null | 摘要不符臂 |
| CP-4 顺序成立 | 帧到达早于 arm 通道 EOF/HUP，且通道只有这一个终局帧；窗口内无 EOF 即假（`observer-eof-timeout`） | 写端泄漏、重复帧 | arm 通道写端泄漏臂 |
| CP-5 排空五条成立 | `watchdog-final.drain` 五条全真且在 deadline 内 | 后代存活、超时、`populated≠0` | 后代存活臂；排空超时臂 |
| CP-6 外层状态成立 | harness 记 observer 为直接子进程且退出状态 0（非信号、非包装器错误） | observer 非 0 退出、经包装启动 | **仅 CP-6 假臂**：seal 有效后 observer 以 exit 3 结束 |

双杀路径：observer 未封 seal ⇒ CP-1 假；watchdog 死 ⇒ CP-2 假、排空 `containment-unconfirmed`，交人工处置，不得自动重启或改判完成。harness 无代写权，故无"事后补封"路径。

六条的分工：CP-1 管主证据自身完整，CP-2 管 witness 存在且对齐，CP-3 管两件制品说的是同一次运行，CP-4 管时间顺序与通道卫生，CP-5 管树真的清空，CP-6 管外层状态没有被包装器掩盖。任意删一条都会留下"自报即可通过"的缺口——例如只有 CP-1+CP-5 时，watchdog 死亡不会反映在结论里；只有 CP-2+CP-3 时，被截断的主证据可以被当作完整。

**watchdog 生命周期五臂**：正常（须满足 CP 六条）、observer 死、watchdog 死、watchdog 起不来（不得释放）、双杀（CP-1 与 CP-2 同时为假）。另加注入臂：CLONE_UNTRACED 正控、证据写失败、印章损坏、摘要不符、arm 写端泄漏、后代存活、排空超时。任何臂不得把 force-kill 计作正常清理。

## 7. 丢失检测、高水位与失败语义

**丢失检测一律 fail-closed**，任一命中即 `incomplete`，绝不给权威计数：`ECHILD` 但仍有活 traced 集；scope 出现未 traced 任务（如 `CLONE_UNTRACED`）；`pids.peak` 超过 traced 并发；缺失 first-stop / exit / status；缺失 attestation；印章不符；写或 close 失败。检测到不等于阻止：`clone3` 的 flags 在内存结构内，seccomp 不可过滤，故 `CLONE_UNTRACED` 只能事后检测，**检测非预防**，须在标定注入一次正控证明检测器真会报。

**高水位比较语义**：`pids.peak` 只与"已处理完 pending first-stop 的静止点上的 traced 并发"比较；fork 之后、first-stop 处理之前的瞬时差不得判丢失。该语义不明确时，运行 `incomplete`。`ECHILD` 只说明"没有更多可等待子进程"，不说明"所有后代已回收"：若 tracee 集仍非空，说明有进程被他人收养，判丢失而不是完成。两者须一起看——高水位抓未 trace 的创建，`ECHILD` 抓已 trace 却未回收的退出。

**失败语义**：latch 首个 reason（后续不覆盖）；处置枚举 `rejected-before-release` / `forced-drained` / `cleanup-unconfirmed`；各通道状态分别记录，缺失为 unknown 而非成功。`incomplete` 不是错误码别名，它表示"判定不可建立"，因此不得携带计数，也不得被下游当 0 使用。

**replay 必须逐项报错**（否则视为判据未机械建立）：

1. creator-return 与 first-stop 乱序：拒绝该配对，不给"最接近"匹配。
2. 非 leader exec：以 `PTRACE_GETEVENTMSG` 的 former-TID 归到同一 Tgid/generation。
3. 线程 vs 进程：线程事件不得计入进程数，也不得独立成树节点。
4. PID/TID 复用：祖先与代次不得被新任务的号改写。
5. 缺失/重复行：缺 first-stop、缺 exit、缺 status、重复 `arm-ack` 均判不完整。
6. 样本当清单：`sample` 行不得参与"已绑定"判定，也不得参与任何计数。

## 8. 权限与主机前置

全部无特权：uid 1000、非 root；不用 sudo/pkexec；不申请 `CAP_BPF`/`CAP_PERFMON`/`CAP_SYS_ADMIN`/`CAP_AUDIT_READ`；不改全局 sysctl。

| 前置 | 本机状态 | 不可用时的行为 |
|---|---|---|
| `io_uring_disabled=0` | 0（`l3-observer-requirements.md:51`） | 无需该值；fence 与它无关，仍须 ENOSYS 探针 |
| `unprivileged_userns_clone=1` | 1 | `unavailable`，停止 |
| Yama `ptrace_scope=1` | 1（祖先→后代，既往已穿同嵌套拓扑） | `unavailable`，停止 |
| `unprivileged_bpf_disabled=2` | 2 | 与选型无关，仅解释 eBPF 被排除 |
| `perf_event_paranoid=2` | 2 | 同上 |
| cgroup v2 用户委托 | `user@1000.service/app.slice` 归 uid 1000，controllers `cpu memory pids`，`subtree_control=memory pids`，`cgroup.kill/freeze/events/pids.*` 在位 | `unavailable`，停止 |
| pidfd | raw syscall 434（pinned 3.12.13 无 `os.pidfd_open`，见 `harness-adapters.md:384`） | `unavailable`，停止 |
| setuid/setgid | 由内核不变量 fence 覆盖（不映射 host root + caps 清零 + `no_new_privs`/等价） | 每运行写 `uid_map`/`CapEff`；候选尝试策略为"记录且不提权" |

不含 Landlock（本设计不依赖它）。任一前置不可用 ⇒ 显式 `unavailable`，fail closed，不提权、不扩范围。

**提权禁令的理由**：本设计的可复现性来自"同机、同 uid、同一套 sysctl 即可重跑"。任何一次 `pkexec` 都会把证据绑到当次授权状态与桌面会话，后续无法在无交互环境复跑；同时提权会把"观察器不可用"这一可判定结论变成"观察器可用但不可审计"。因此需要 root/CAP 的通道在本设计中永远是 `unavailable`，而不是"以后加权限补上"。setuid/setgid 候选按"记录且不提权"处理：内核不变量 fence 保证凭据不变，若某次 exec 真会改变凭据，则以不可采信结束。

## 9. 残余、不闭合范围与覆盖映射

| # | 残余项 | 为什么不能关闭 | 记录方式 |
|---|---|---|---|
| R1 | 绑定对象与 OFD 清单 | 无内核级证明，`pidfd_getfd` 不采用 | ID-4 默认 `unavailable` |
| R2 | 逐系统调用与异步完成观察 | 事件模式不取参数；E 被置空而非观察 | 由 C2 的 ENOSYS 探针替代，非账本 |
| R3 | 恶意/抗追踪保证 | 无特权、非 LSM 边界，`CLONE_UNTRACED` 不可阻止 | 明确不声称 |
| R4 | E 之外未知异步通道 | 枚举集只能枚举已知成员 | 补集行；版本化重核为计划项 |
| R5 | fenced 域内进程间共享内存旁路 | 共享映射不经 fd 通道，C1(b) 不覆盖 | 记 (c) 层，运行 `incomplete` 或单列 |
| R6 | 继承 fd | 首 exec 之外传入的 fd 无法追溯来源 | 记 (c) 层，attestation 缺项即拒收 |
| R7 | 失败/被拒 exec 的操作数 | 事件模式在失败 exec 后无路径操作数 | `unavailable` + reason，不得反推 |
| R8 | dlopen 已加载镜像 | 无 exec 事件，只有映射 | `unavailable` |
| R9 | CLONE_UNTRACED 预防 | flags 在内核内存结构内 | 仅事后检测（高水位/scope 交叉） |
| R10 | 页缓存与 writeback 完成时序 | 内核内部时序不产生生命周期事件 | 不声称 |
| R11 | 原 T01/T02/T11 功能验收与 receipt | 本文是设计文档，无运行 | 由另行授权任务承担 |
| R12 | L3/provider 断言 | 本设计不覆盖 provider 网络面 | 明确不声称，沿用既有 BLOCKED |

**覆盖映射（F04-A D1–D6 / 原 F04 D5 → 覆盖者 → 残余/不闭合）**：

| 旧决策 | 关注点 | 本版覆盖者 | 覆盖不到的残余 |
|---|---|---|---|
| F04-A D1 | 可选 Verify 观察器、精确启动、有限 scope | §4.1、§6.1；启动字节沿用 `runner.bash:8` 形状 | 启动块字节比较仍由既有 drift 检查承担（R11） |
| F04-A D2 | 封闭任务与 syscall 账本 | §4.2 C1、§5 主证据、§7 丢失检测 | 账本语义整体废弃：R1/R2 |
| F04-A D3 | 请求路径、绑定对象、非证明样本分离 | §4.2、§3.2 ID-5/ID-6、§5 attestation | 绑定对象不可证：R1、R7 |
| F04-A D4 | Node 调用、继承镜像组、线程、reader 子进程 | §3.2 ID-6/ID-7、§5 exec 行（三态分离） | dlopen 与继承镜像：R6、R8 |
| F04-A D5 | env-entry fd 门、状态所有权、中止、采集期保管 | §4.2(b)、§5 三写者、§6.3 CP-1/CP-6 | 页缓存时序与外部副作用：R10、R11 |
| F04-A D6 | 同 run T01 与原始 F04 验收边界 | §6.3 CP、§9 覆盖映射、§10 硬停止 | T01/T11 功能验收、L3：R11、R12 |
| 原 F04 D5 | 250 行门与产品验收 | §10 预算表保留真停止门 | 本文只量门与规则，不改门（R11） |

**局限声明**：本地证据不构成作者身份或抗篡改的密码学证明，可信基座是本次编排代码；"未观察到"不等于"不存在"；`sample` 与 `bound` 必须分开读，样本永远不能当清单。

**"关闭"与"不闭合"的判定口径**：一项被称为"能关闭"，需要同时满足三条——有机械判据、有专用注入臂、有明确制品承载；缺任一条就只是"设计意图"，按不闭合处理。不闭合本身不是失败：它是把主张收缩到证据能支撑的范围。反过来，把不闭合项写成"已由 fence 覆盖"才是失败——那会把 C2 的枚举边界偷换成"所有异步路径"。

**残余如何影响完成判定**：R1–R10 只影响各自那一层的断言，不改变 CP 六条的逻辑；但任何一条在当次运行中落到"无法证明"时，运行按 `incomplete` 交付，而不是按"其余都通过"交付。R11/R12 不在本设计的判定范围内，不得被本文的通过与否连带修改。

## 10. 标定预算与硬停止

预算表 = 硬上限/门 + 方法 + 当前值。表中每个登记值必须在标定期**实测**并记录命令、cwd、退出码；未测格写 `pending`，不得把投影写成上限或写成实测。

| 指标 | 硬上限/门 | 方法 | 当前 |
|---|---|---|---|
| `packaging/offline/observe-run.py` 物理行 | ≤ 250（含未终止末行） | `awk 'END{print NR; exit(NR>250)}'` | pending |
| 未解决/丢失事件 | = 0 | 丢失检测器 + 注入正控 | pending |
| 证据写/缓冲丢失 | = 0 | 写失败注入 | pending |
| 主证据每运行行数 | O(生命周期事件)，无 syscall 比例项 | 行数 / 事件数比 | pending |
| witness 每运行行数 | 常数级（arm-ack + seal-frame + final） | 行计数 | pending |
| 根退出后排空 | ≤ 5 s | 五条合取时间戳 | pending |
| 中止/kill | ≤ 5 s | 注入臂 | pending |
| watchdog arming ack | ≤ 1 s | `arm-ack` 时间戳 | pending |
| seal 帧 → `watchdog-final` | ≤ 5 s（**仅 CP-4 成立的运行**） | 两时间戳；超时臂按 2 s 窗口 + 5 s 遏制分别记，不计入门违规 | pending |
| observer 活性检查次数 | ≥ 2（release 前、seal 前） | `containment` 行 + `seal.liveness_checks` | pending |
| 每运行证据字节与墙钟开销 | 实测后登记上限 | 标定 | pending |
| 合成标定墙钟 | ≤ 120 s | 计时 | pending |

行数 accounting 可外移的仅限 fence/launcher 环境构造（含 watchdog 遏制助手）；accounting、rejection、redaction、abort、封 seal 不得外移，也不得靠压缩/混淆达标。

**必需控制（任一不可用 ⇒ 硬停止，不重试、不降级、不扩范围、不升 cap）**：seccomp 过滤器覆盖 E 全成员；cgroup 委托与 scope；精确嵌套启动下的事件模式 ptrace；pidfd 与回收见证；watchdog 域分离 + arming + 活性检查 + `watchdog-final`；seal→arm 帧→witness 的摘要链（CP-3/CP-4）。

顺序规则：先量物理行再谈实现；先 printer 后机制；只测机制，不写正式 observer。若标定证明拒绝 E 会破坏正例或正常 S1 行为 ⇒ 硬停止并进新 plan/critic；不得静默允许某个成员，不得以"该通道影响可忽略"作理由；不得以"新机制更小"默认放宽 250 行。

**测量复刻规则**：每次核验行数都记录命令、cwd 与退出码（`awk 'END{print NR; exit(NR>250)}'` 的退出码就是门的结论）；空格与注释不计入豁免，物理行含未终止末行；不靠 minify、长行拼接或把逻辑塞进配置来达门。吞吐/墙钟测量须记录同一台机、同一 pin、同一 payload，跨机数字不得拼成一条曲线。

**门的不可协商性**：250 行是**停止门**而不是目标值。若机制确实需要更多行，结论是"该机制不可行，进新 plan"，不是"放宽门"。这条与 §2.7 一致：门的可观测量正是"有没有把账本引回来"。

## 11. 原型范围、故障注入与未来测试

原型范围：off-tree、私有、无特权；控制未全成立前只用合成载荷；之后至多一次对未改动正例的有界观察；fail closed；`unavailable` 显式、永不为 0；原型不构成验收、promotion 或 M3 完成。

**原型的最小可判集合**（按此顺序推进，前一步不成立不进入下一步）：

1. fence + scope 只跑合成短跑：验证 E 八成员 ENOSYS、scope 成员枚举、排空五条。
2. 加事件模式 ptrace：验证 exec 三态分离与 Tgid/generation 归因。
3. 加 watchdog 与摘要链：验证 CP-1…CP-4，含 arm 写端泄漏臂与摘要不符臂。
4. 加 harness 外层状态：验证 CP-6 与"仅 CP-6 假"臂。
5. 前四步全部可判后，才允许一次未改动正例的有界观察。

故障注入矩阵（与 §6.3 对应，逐臂要求类型化非零 reason 且无权威计数）：

| 臂 | 注入点 | 期望判据 |
|---|---|---|
| 正常 | 无 | CP-1…CP-6 全真 |
| observer SIGKILL | seal 前 | CP-1 假；witness 记 `seal-absent` + 排空结果 |
| watchdog SIGKILL | 运行中 | CP-2 假；`witness-missing`、`containment-unconfirmed` |
| watchdog 起不来 | 释放前 | `rejected-before-release`，不释放载荷 |
| 双杀 | 两者 | CP-1 与 CP-2 同时假 |
| 仅 CP-6 假 | seal 有效后 observer exit 3 | CP-1…CP-5 真、CP-6 假 |
| CLONE_UNTRACED | 载荷创建未 trace 后代 | 高水位/scope 交叉报丢失 |
| 印章损坏 | seal 后追加半行 | CP-1 假 |
| 证据写失败 | 写路径注入 ENOSPC | CP-1 假，无法封 seal |
| 摘要不符 | 篡改 final 摘要 | CP-3 假 |
| arm 写端泄漏 | harness 不关拷贝 | CP-4 假（`observer-eof-timeout`），仍写 final |
| 后代存活 | 载荷留活子进程 | CP-5 假（`populated≠0`） |
| 排空超时 | 不响应 SIGKILL 的替身 | CP-5 假，`forced-drained` 或 `cleanup-unconfirmed` |

未来实现测试在 `tests/test_offline_observer.py` 定义矩阵（~200–350 行），至少覆盖：合成磁带重放（creator-return/first-stop 乱序、vfork、非 leader exec、线程 vs 进程、PID 复用、三写者串流、样本当清单）、E 八成员独立探针与反例、setuid/setgid 臂、`pids.peak` 正控、CP 六条各一臂、摘要链一致性。本任务不加运行时测试；只允许新增 ≤60 行 doc-contract 测试校验本文结构与词表，不得编码运行时声明。doc-contract 测试的作用是让"文档退化"先失败：若后续修订删掉 CP 之一、残余之一或矩阵一格，测试立即报错，而不必等到 Verify 逐条比对。既有 `packaging/offline/check-receiver-doc.sh:7–17` 与 `tests/test_offline_kit_contract.py`（41 passed 为标定前基线）必须继续通过。

## 12. 下一步与被否决的备选

顺序：本文（研究草案）→ Verify 按 D1–D6、CP 六条与残余表逐项复核 → 另行授权的 synthetic prototype calibration（按 §10 硬停止）→ 通过后才谈 `observe-run.py` 实现。文档通过不等于验收、promotion 或 M3 完成。

被否决的备选及原因：

- **让 harness 事后写复合 seal，或把 witness 终局并入主证据流。** 前者使"observer 退出在 seal 之后"与"无 seal 即不完整"同时失效，且 harness 无法证明 observer 未在封前被杀；后者要求 observer 写自己死后才产生的事件，拓扑上不可能。本版改为"observer 写 seal → 经 arm 通道回传摘要 → watchdog 写 final"，两处矛盾同时消失。
- **保留系统调用账本并提高上限。** 合成即 ≈91,281 stops / 934 ms；异步与 TOCTOU 仍不闭合，提 cap 只改变失败时间。
- **eBPF / perf-tracepoints / audit / proc-connector / fanotify。** 本机 sysctl 与权限不符，需 root/CAP，内核耦合不可复现。
- **只 cgroup + pidfd。** 排空强，但无 exec/Node/子进程归因。
- **LD_PRELOAD / NODE_OPTIONS / 包装器。** 改变载荷行为，违反"不改 receiver 与公开面"。
- **允许 Linux AIO 作显式残余。** 那会让 C2 对一个已实测可用的通道为假，文档只能整体降为 `incomplete`；拒绝成本对 Node/CPython 极低。若标定证明拒绝会破坏正例，按 §10 停止进新 plan/critic。

**已知风险与缓解**：

- arm 通道句柄泄漏 ⇒ EOF 不到，全部运行判 `observer-eof-timeout`（fail-closed 但白跑）；缓解是 fd 卫生加专用注入臂。
- watchdog 增加行数与失败面；缓解是证据侧助手保持约 ≤80 行 bash，`observe-run.py` 只负责 arm/活性/framing/reason 类型化。
- 过滤器改变 S1 行为：标定必须证明未改动正例仍通过，否则硬停止，不静默放宽。
- cgroup 委托或 `pids.peak` 不可得：需等价的独立高水位见证，否则 `incomplete`。
- 事件模式穿透 userns/bwrap 失败：既往 syscall 模式已穿同嵌套拓扑，事件模式须重测，失败即停止。
- fence 不是恶意安全边界：只对受控 S1 成立，抗追踪不声称。
