# L3 观察器环境要求（2026-12-07）

本文件记录 L3 零 provider 断言的**观察器前置条件**、可行性门的停止结论，以及一个已提出但**未采纳**的判定文本修订。它不改变任何既有判定，也不构成能力升级。

## 1. 目的

L3 的 opt-in 原生无模型探针必须满足当前 contract 的强制断言（见 [adapter v0 contract](adapter-v0-contract.md) 末尾）：在全案窗口内，对 harness 及其后代的 provider attempts，以及 enabled transports 上的 ingress，建立完整、可归因的覆盖，并且可归因 ingress 计数为零，断言才 PASS；完整性、归因或观察器完整性任一无法建立，断言即 BLOCKED。endpoint 计数只能作诊断。「全案窗口内没有 provider 尝试或入站（attempt=0）」这类表述属于提议中的 R1，不是当前判定文本。

2026-12-07 的可行性门（G3 v1 及续跑）尝试为 OpenCode 与 Codex 建立这样一个无特权观察器。本文件说明它停在哪里、为什么既有 BLOCKED 用例不能重判、以及一个受支持的观察器必须提供什么。

## 2. 观察分类与边界

判定必须区分以下事实，不能互相替代：

- **attempt（尝试）**：候选 provider 连接发起或数据提交，包括 syscall 时失败、预上线失败，以及复用既有连接继续发送。connect 与 submit 分开计数，总数为两者之和。
- **ingress（入站）**：接收端实际发生的 HTTP 请求，而不是包数、连接数、发送次数或响应数。
- **local dispatch**：adapter 记录的本地派发事实，不等于 provider 请求，也不等于入站。
- **baseline / additional**：baseline/additional 的拆分，以及 case 03/04/05 的「唯一 baseline + 之后零增量」允许量，都属于**提议中的 R1**（见第 5 节，**未采纳、不在生效**）。当前 contract 下，任何完整、可归因的零入站要求都必须按**未改动的原判定文本**评估，不得套用尚未采纳的 baseline 豁免。
- **unknown 与 zero**：不可测、不可归因、覆盖缺口一律记 `unknown`/`null`，不得写成 0；该规则是既有判定要求，不依赖 R1 是否采纳。

边界：

- syscall 入口快照不等于内核实际取值；兄弟线程可在内核拷贝参数期间改写共享内存（TOCTOU）。
- 「未观察到」不等于「已证明不存在」。抽样 `/proc` 快照、无记录行、endpoint 汇总都不能排除异步、逃逸或导入路径。
- 入口/退出快照相同不能排除内核在拷贝期间改变参数或目标。
- 本观察器是窄范围可行性工具，不是 Linux 安全边界；不声称对恶意进程完备。

## 3. 可行性门结果

原始证据保存在：

```
~/.local/state/molt/work/2026-12-07-phase1-closure/l3-observer-feasibility/
├── README.md     宿主/内核/二进制绑定与停止说明
├── raw.sha256    覆盖 raw/ 全部文件的 SHA-256 清单
└── raw/          /tmp/opencode/l3-r1-prespike.0ECMco 的逐字节副本
```

`raw/` 内保留两份作者报告：`G3-REPORT.md`（首次停止）与 `G3-RESUME-REPORT.md`（同一 ticket 的续跑，不替代首次记录）。校验方式见证据根 `README.md`（即 `l3-observer-feasibility/README.md`，位于 `raw/` 上一级）。

| 槽位 | 结果 | 证据与含义 |
| --- | --- | --- |
| D1 / S1 | **PASS（仅合成控制）** | 受 pin 的 Python 3.12.13 首次缺少 `os.pidfd_open`，一次合成验证 exit `3`；授权续跑后用 syscall 434 直接建立 pidfd，独立 untraced subreaper 对 PID namespace init 与独立 session 孙进程完成 `Pid`/`NSpid` 校验、signal 9、pidfd 可读轮询、回收 launcher（exit `137`）与 `ECHILD`。`raw/s1-control.log`、`raw/s1-fence-resume.log`。合成控制 945 entries / 941 paired / 4 已解释 unpaired。 |
| D2 / S2 | **STOP / BLOCKED** | `/usr/bin/opencode` 已 exec。第一个原生线程 `clone3` 快照 flags `4001536`（含 `CLONE_VM`、`CLONE_FILES`、`CLONE_THREAD`），有匹配的 creator return 与子进程首次停止。第二个原生 `clone3`（TID `85062`）在另一原生 peer 存活时停在入口，构成一个**未解决的参数竞态（TOCTOU）**：入口快照无法确定内核在拷贝参数时实际生效的 flags，因此不能建立该次创建的可证明覆盖。该调用未 resume；本次运行未观察到逃逸（这不等于证明不存在逃逸）。Codex 未启动。`raw/s2-opencode-traced/ptrace.jsonl:16603,17411-17417,17450-17451`、`raw/s2-opencode-traced/path-projection.txt`。 |
| D3 / S3 | **未到达** | 没有 traced/untraced case-00 投影对，也没有原生 create/重读/ID/dispatch/exit 的配对比较。 |
| D4 / S4 | **未到达** | 没有 native job → outbound handoff 见证，H1 缺口未被实验。 |
| D5 / S5 | **BLOCKED** | 资格矩阵 **0/34** leg 完成；1 次 OpenCode S2 尝试、0 次 Codex/S3/S4 尝试，无独立 repeat。已尝试 leg 的清理有记录（`raw/s2-opencode-traced/launch.log`），但这不是矩阵可行性测量。 |

原生 dial/submission/ingress、baseline/additional、escaped-producer 总数均为 `null`（未测），不是 0。

宿主与绑定摘要：ThinkPad，Arch Linux x86-64，kernel `7.3.6-zen1-2-zen`，boot `1c62665d-a386-4075-83b2-030f63cf221c`，Yama `ptrace_scope=1`，`unprivileged_userns_clone=1`，`io_uring_disabled=0`，LSM `capability,landlock,lockdown,yama,bpf`，外层 `Seccomp=0`。二进制：`/usr/bin/opencode` SHA-256 `1224552c…581058`；`/usr/local/bin/codex` → `/usr/lib/chatgpt/resources/codex` SHA-256 `e18b4d03…af670`。源码 checkout HEAD `ac4eba44838fc38ac1035dc426128c07445e5b50`，scoped fingerprint `05f6b77c…ac69a7`。完整绑定见 `l3-observer-feasibility/README.md`（证据根，位于 `raw/` 上一级）与 `raw/binding*.log`。

## 4. 为什么 00 / 03 / 04 / 05 / RECORDER-CALIBRATION 仍是 BLOCKED

两端历史判定（各 8 PASS / 5 BLOCKED）保持不变。上述用例的 BLOCKED 原因是 `descendant_observer_unavailable`：既有的 endpoint 计数与本地记录无法建立全窗口完整、可归因的覆盖。本次可行性门**没有**为任何一个用例建立完整观察器，因此：

| 用例 | 历史事实 | 为什么仍 BLOCKED |
| --- | --- | --- |
| `00` | 观察到原生创建/重读，无记录的 HTTP 请求行（recorder 仅有启动标记） | 全窗口（`[arm, close]`）的完整、可归因覆盖未建立，未改动的断言无法评估，按 BLOCKED 处理；recorder 无行只是诊断，不等于零。 |
| `03` | 有发送/声明的本地记录与有记录的 fixture 请求行（1 条 generation） | 全窗口的完整、可归因覆盖未建立，未改动的断言无法评估，按 BLOCKED 处理；本地记录、fixture 请求行与 endpoint 增量只是诊断。 |
| `04` | 同 `03`，另有 contender/重启/owner-death | 全窗口的完整、可归因覆盖未建立，未改动的断言无法评估，按 BLOCKED 处理；本地 `sent_unknown` 也只是诊断。 |
| `05` | 同 `03`，另有 corrupt-pin/new-record/new-caller 拒绝 | 拒绝路径与清理路径的全窗口覆盖未建立，未改动的断言无法评估，按 BLOCKED 处理。 |
| `RECORDER-CALIBRATION` | 3 条 fixture 请求行，其中 2 条标记 generation:true | 用例窗口内 attempt 与 ingress 的完整、可归因覆盖未建立，未改动的断言无法评估，按 BLOCKED 处理；3 条 fixture 请求行（其中 2 条 generation:true）只是诊断。 |

`generation` 标记只证明 fixture 路由被匹配并发出响应，不证明推理或真实 provider 行为。

R1 特有的用例要求在第 5 节的提议中描述，不在生效范围。

这些用例不会因为观察器停止而变成 PASS，也不会因 R1 文本被提出而重判。

## 5. 提议的 L3-ZERO-PROVIDER-R1 文本（proposed, NOT adopted）

以下文本来自 2026-12-07 的 Plan v3 修订稿（设计文本指纹 `0f4b835dfefd74e51f4061857c93d52222b2e08f30980b9a4b24a1d4eec498c1`），逐字引用为**提议**。它**没有被采纳、没有被应用**，因为观察器前置条件未满足，没有任何 case 可按新标准重评。旧断言文本保持原样。

> L3-ZERO-PROVIDER-R1 (2026-12-07) applies prospectively to the opt-in native no-model probes for OpenCode and Codex cases 00, 03, 04, 05, and RECORDER-CALIBRATION. It changes no historical verdict or other assertion. Each case requires complete, attributable coverage before case activity starts through cleanup, producer exit, and final drain. The enclosing run accounts separately for launch, preflight, and other activity outside case windows. An unresolved attempt, ingress, attribution or coverage gap prevents PASS; endpoint-only counts cannot establish PASS. A witnessed forbidden attempt or ingress fails its assertion.
>
> Case 00 requires zero provider attempts and zero provider ingress for the entire case. Cases 03, 04, and 05 require exactly one generation request ingress from the case's own attested causal dispatch; only provider operations proven necessary to convey that request qualify as its baseline. From baseline ingress through cleanup, no additional attempts or ingress are allowed. No unexpected pre-baseline operations are allowed either, including during the case 04 contender. All applicable restarts, refusals and the case 04 pre-send owner death remain in scope. Report baseline, additional, and whole-case counts separately; the whole case did not have zero provider activity.
>
> RECORDER-CALIBRATION requires a tagged positive window with one GET and two POST requests, generation flags [false, true, true], with only the fixture connection and request operations needed to convey those three requests. The one expected refused-connect check is a separate tagged control. A distinct quiet window, including child and grandchild activity and teardown, permits zero provider attempts and ingress. Other injected faults run in separate declared controls and never offset quiet-window activity. Report positive, quiet, control and whole-run counts separately. These assertions do not establish real-provider acceptance, model consumption, inference, request-to-inference correlation or any external effect.

采纳 R1 需要单独的评审与记录：在 contract 的旧断言旁增加独立日期的修订节，旧文本逐字保留；历史上已记录的 BLOCKED 不得重算为 PASS。**当前仓库未采纳 R1。**

### 决策记录（2026-12-07）

- (a) 用户授权 R1 修订**前瞻性**生效（prospective），未授权把历史用例按新文本追溯重判。
- (b) Plan v3 独立建议采纳 R1。
- (c) 可行性门失败后，Macro 决定 **DEFER（暂缓采纳）**：没有任何 case 可按新标准重评，也不存在新的绑定证据；授权范围不含追溯重判，采纳需要另外起一次评审与记录。
- (d) 本次 OpenCode S2 启动发生在 H1 witness 前置条件建立之前，因此它只是一段「未满足前提的诊断前缀（unqualified diagnostic prefix）」，不是在全部前置条件满足后释放的资格 leg；据此资格矩阵为 **0/34**，该次运行不满足任何 leg。

## 6. 受支持的观察器必须提供什么

一个受支持的环境至少要能提供以下能力；缺少任一项，相关断言保持 BLOCKED：

1. **无竞态的 clone3 / 创建覆盖**：在多线程、peer 可写共享内存的真实启动路径上，取得内核实际生效的创建 flags，或提供经验证的非竞态等价证明；并把创建请求与实际 birth/首次停止、creator return、失败结果对账，包含可能的未受 trace birth。
2. **任务生命周期与终态记账**：从可信 pre-exec 到最终 drain，覆盖 thread/clone/vfork、non-leader exec、reparent、PID 复用、namespace 迁移、重启与 teardown；`SIGKILL` 等无正常退出停的情况也要有终态事实，缺口即 BLOCKED。
3. **独立 kill/reap fence**：位于 tracer 失败域之外，使用在绑定解释器/ABI 上验证可用的 pidfd 或经验证的等价机制；对完整 producer 范围给出正向 terminal/reap 回执与独立 deadline/watchdog。namespace、`EXITKILL` 选项或干净的 `/proc` 快照本身都不够。
4. **OFD 级 socket 归因**：把 attempt/ingress 归到发起任务、实际目的/peer、OFD 与连接代次；FD 编号、inode、端口或 `/proc` holder 不能作为 issuer 依据。
5. **io_uring / SQPOLL / SCM_RIGHTS / CLONE_FILES 的排除或观察**：证明这些路径不存在或已被拒绝且无可执行 ring/描述符，或对其做可信观察；共享文件表、继承/导入/复制描述符、异步提交路径必须显式处理。
6. **native intake → provider handoff 见证**：可重放地把原生接收/解析/作业上下文连到出站请求形成与 I/O 交接，再连到接收端；adapter marker、时间、role、prompt 或单条 fixture 行都不构成归因。
7. **receiver-before-log 对账**：以接收端实际请求发生为准，即使 recorder 行缺失、格式错误或提前断开；缺行不是零测量。
8. **固定边界下的独立复跑**：资格矩阵为 34 leg，即 **14 条 traced + 14 条 paired + 6 条 live-control**；跑完该矩阵后，须在完全相同的资源与时限边界下再做一次独立 repeat（每 leg 一次尝试；例如每 leg 60 s 工作 + 至多 5 s 清理，总计 40 min，96 MiB/leg、4 GiB 总量），由独立 Verify 重新计算；超限、丢失、结果未知都停止，不重试、不放宽。paired 投影只是成对投影，**不能证明未受 trace 的零流量**。

## 7. 结论

- 本次可行性门只证明了**合成控制**（D1）可用；没有 case PASS，没有 provider 接受、模型消费/推理、B7、C1–C10、Phase 1 完成或任何能力升级。
- 两端历史判定保持各 **8 PASS / 5 BLOCKED**；`00`、`03`、`04`、`05`、`RECORDER-CALIBRATION` 仍为 BLOCKED。
- R1 文本是**提议，未采纳**。在观察器前置条件满足并有新的、独立复跑的绑定证据之前，不得应用。
- 禁止从本文件推出「零 provider 流量」或「观察器可用」的结论。

## 附：能力矩阵复核留档（E4 测量于 2026-12-07，2026-12-08 汇编）

本附是 **2026-12-08 的汇编**，不是新的测量：全部实测事实来自 E4 只读探查（ticket `d245f21a74544542be4bf1bba3190513d37ce747f611402cb3e2f8ba5048bf40`，`as_of` 2026-12-07）在 **2026-12-07 基线工作树** `night-2026-12-07`（HEAD `52884cc1`，等于 `origin/main`，无工作树修改）上的采集。**2026-12-08 没有重测任何一项。** E4 绑定该工作树的 `l3-observer-requirements.md` 单文件 SHA-256 前缀为 `60f7961ceae9b02e`。本附不产生新证据、不改变第 3–7 节结论。

### E4 实测事实（2026-12-07）

| 观测 | 结果 | 含义 |
| --- | --- | --- |
| 身份 / 有效能力 | euid 1000，`CapEff=0000000000000000`（CapBnd 全量） | 无任何有效 capability |
| 非特权 BPF | `kernel.unprivileged_bpf_disabled=2`；`bpf(BPF_MAP_CREATE)` → `EPERM`，uid1000 与 `unshare -Ur` 的 userns-root 均然 | 非特权侧彻底关闭，userns 也绕不过 |
| tracefs | `/sys/kernel/tracing` 为 `drwx------ root`，`kprobe_events` 读取 `Permission denied`；`unshare -Urm mount -t tracefs none /mnt` 失败，`mount` 报 `permission denied`（退出码 `32`，不是 syscall `EPERM(1)`；`tmpfs` 对照成功） | 非特权不可读、userns 内不可挂载 |
| perf | 已装 `/usr/bin/perf`，但 `perf_event_paranoid=2`，`perf list \| grep -c Tracepoint` 为 **0** | 非特权看不到任何 tracepoint |
| 工具集 | `bpftrace`、`bpftool`、`strace` 均缺失；`perf`、`gdb` 存在 | 无现成 eBPF/ftrace 前端可用 |
| pidfd（两个解释器须分开） | 系统 `/usr/bin/python3` 3.14.10 具备 `os.pidfd_open`（API 检查）；受 pin 的 3.12.13 无该 API，第 3 节 D1 的 S1 合成控制用 syscall 434 直接建立 pidfd | 两者都只是本机能力观察，不互相替代；`pidfd_getfd` 仍需 init-ns `CAP_SYS_PTRACE` |
| kcmp | 对自有后代可用；活线程 `KCMP_FILES` 为 0，但普通 `fork` 子进程同样为 0 | `KCMP_FILES==0` **不蕴含** `CLONE_FILES`，不能据此判定共享文件表 |
| seccomp 约束 | `PR_SET_NO_NEW_PRIVS` + `seccomp(SET_MODE_FILTER)` 非特权成功；`clone3` → `ENOSYS`、`clone(CLONE_UNTRACED)` → `EPERM` | 机制可落地，但改变被观察的启动路径；其作为要求 1 等价证明是否成立**未决** |
| 内核 / ptrace 范围 | `7.3.6-zen1-2-zen`；`kernel.yama.ptrace_scope=1` | 只能观察后代 |

**E4 未测量**：root 侧 kprobe/ftrace 能否挂载，以及 ring buffer 的事件丢失如何记账（E4 无 root）。因此不得把 root 插桩当作已验证能力。

### 结论

- **无特权下无法做无竞态的 clone3 观察。** `unprivileged_bpf_disabled=2` 关死 bpf()，tracefs 仅 root 且 userns 不可挂载，`perf_event_paranoid=2` 让非特权 tracepoint 归零，所以既拿不到内核实际生效的创建 flags，也补不齐要求 1 的创建覆盖。
- 特权路径只是**候选前置条件**，不是已批准方案：真 root（`pkexec`，本机 `sudo` 已禁用）在 init_user_ns 持 `CAP_BPF` + `CAP_PERFMON`（必要时 `CAP_SYS_PTRACE`），观察器位于 `unshare -Ur` 沙箱**之外**、harness 仍在沙箱内，用 eBPF/ftrace 挂 `kernel_clone` / `copy_process`。是否可挂载、事件丢失如何记账均未测（见上）。
- seccomp 归约只关乎**要求 1** 的等价性，该问题**未决**，不构成采纳或批准；它改变被观察路径，且对要求 4 的 OFD 级 issuer 归因没有帮助。
- 既有判定不变：`00`、`03`、`04`、`05`、`RECORDER-CALIBRATION` 全部保持 **BLOCKED**；两端历史计数仍各 8 PASS / 5 BLOCKED。理由与状态见第 4、7 节；本附**不**重评用例，**不**声称零 provider 流量，**不**构成观察器可用或任何能力升级。
- `adapters/l3_support/observer.py` 仍是 fail-closed 桩：`require_zero()` 无条件抛 `Blocked("descendant_observer_unavailable")`，本轮未改其语义。

### 解除阻塞的要求与门禁

1. 满足第 6 节全部 8 项能力，并跑满要求 8 的 **34 leg**（14 traced + 14 paired + 6 live-control）矩阵与同资源/时限边界的独立 repeat，由独立 Verify 复算；超限、丢失、结果未知即停止，不重试、不放宽。
2. 要求 4 的 OFD issuer 归因必须**单独解决**。不存在「声明接受其缺失」即可解除阻塞的路径；未解决则 `04`/`05` 等需要 OFD 归因的断言保持 BLOCKED。
3. 上述特权路径若要采用，须先补齐其未测项（root 侧插桩可用性、事件丢失记账），且只作为候选前置条件提交评审；seccomp 归约能否作为要求 1 的等价证明仍属未决问题，不能替代第 1、2 项。
