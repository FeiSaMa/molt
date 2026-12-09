# F08 合成标定计划（Stage A 交付物）

**状态：计划草案，不构成实现授权、结论或 M3 完成声明。** 基线 worktree `wt/night-f04` @72ddce7（`git status --short` 空）；被标定设计 `docs/research/execution-observer-redesign.md`（404 行，下称"设计"）。Stage B 执行未授权（见 §15）。正文 = §1–§15 + 决策 + H + 风险 + 自检；§0 是修订记录，不计入正文。

## 0. 修订记录（不计入正文；本节 ≤40 行）

- **v4 基线**：判定层重排（CP-1 只判 pre-shutdown 完整性、`seal.disposition` 降为 recorded-only；CP-2 收 `final.disposition↔drain.mode`；CP-5 加 `kill_used==false`）、臂矩阵重算（arm 6 为 CP-5 隔离臂、arm 11 删除）。
- **v5**：CP-3 规范序列化与冻结向量 V1–V4（B1）；arm 6 改 `arm6_precondition` 三条件（B2）；谓词 14 写成全函数（NB1）；CP-5 ②③④ 信任残余 §9.6（NB2）；A1 改 200–460 / 硬上限 460（NB3）。
- **v6**：CP-1 谓词 5 的 `chain_head` 从自由函数改为**字节级链构造** §9.1b + 冻结向量 V5/V5b（B3）；seal 前缀口径收敛为唯一一句（17 字节 = 16 字面量 + 单 NUL，字段间单 NUL，末尾不补）。
- **前提纠正**：全仓 `rg 'seal_prev|chain_head'` 除设计 `:184` 外零命中，设计 `:176` 的行类型**无**逐行 `prev` 字段 ⇒ 链只能对行原始字节递推，不新增字段、不改行类型表（登记 U5⑨）。
- **Critic 非阻塞 1/5 已折入**（§9.1b-5/-7、§10.1 arm 7）：三层保护限定为「自洽性，不是检测」；补 seal-only 改写残余（改 `disposition`/`run_id`/`spec_hash` 并重算 `digest`，链与行数不动 ⇒ 谓词 5/6/7/15 全过，只由 CP-3 抓）；arm 7 注入形态保留设计 `:239` 的「印章损坏臂」名称，「`seal.digest` 被改」由 arm 9 覆盖。
- **Critic 非阻塞 2/3/4 已折入**（§9.1a、§9.1b）：`N_file ≥ 2` 堵空链退化；行数口径只定义一次（设计 `:348` 物理行规则，含未终止末行、含 seal 行），`N_file` 与谓词 6 的 `line_count` 均引用；L3 seal 字面行不参与任何哈希。
- **非阻塞 6 已折入**：§9.1b 与 V5 按长物理行书写，裁剪落在 §10.3、H 合并、§12、§4/§5 冗余措辞上；谓词行、矩阵格、V1–V5b 任一向量值一律不删。
- **前轮非阻塞项处置（采纳）**：arm 2 的 `+K=true` 标 observed-only；`arm2_precondition` 拆「无根 exit/status 行」（可推导）+「注入时根存活」（harness 观察）；`rlimit_armed_at`/`release_at` 承载者点名；「seal 必须末行」明写归 CP-1 谓词 7 而非 GA；D1 显式豁免 ≤60 行 doc-contract 测试；行 8 时间单调改为「可解析行单调」。行带：正文 200–460 物理行、硬上限 460（§0 自身 ≤40、不计入正文；物理行口径按设计 `:348`，含未终止末行、不 minify）。

## 1. 授权边界与前置

### 1.1 执行前必须逐项授权（四条，缺一不可）

1. 一次合成标定执行：**11 个 CP 注入臂**（1–10、12）+ 门测 G1 + 8 成员域内探针 + 8 成员域外负控（G2）+ 1 次 arm 通道冒烟（G0）+ 1 次 P10 EXITKILL 正控（G3）；本机、同一 uid 1000、同一时间窗。
2. 证据落盘：`~/.local/state/molt/work/f08-<UTC>-<run_id>/`（0700 目录 / 0600 文件），仓库外。
3. run 期内核对象：`app.slice` 下 mkdir/rmdir 三个 cgroup 叶、启动 bwrap、PTRACE_SEIZE 自身后代、socketpair、删除临时文件。
4. 执行 Stage C off-tree 原型（`$PROTO_ROOT`）的 observer/watchdog/launch/payload/probe 脚本，仅 stdlib、无网络。

### 1.2 明确禁止

不跑 receiver、不跑 offline kit、不跑未改动正例、不启模型、不触 provider/网络（含 loopback）、不用 pkexec/sudo/root/CAP_BPF/CAP_PERFMON/CAP_SYS_ADMIN/CAP_AUDIT_READ、不改任何 sysctl、不用 eBPF/perf/audit/fanotify、不依赖 Landlock、不向仓库写任何运行期产物、不 handoff、不 promotion、不作 M3 完成声明。违反任一条 ⇒ 该次标定作废。

### 1.3 前置检查（Stage B 第 0 步，逐条记录命令/cwd/退出码；任一不过 = hard stop）

| 前置 | 检查 | 本机当前 |
|---|---|---|
| bwrap 非 setuid + userns | `bwrap --version`；`/proc/sys/kernel/unprivileged_userns_clone` | 0.13.1；1（已核） |
| `--add-seccomp-fd` / `--seccomp` | `bwrap --help \| grep -c seccomp` | 2（已核） |
| Yama | `ptrace_scope` | 1（已核） |
| x32 ABI | `CONFIG_X86_X32_ABI` | `=y`（已核，必须处理） |
| cgroup 委托 | `test -w app.slice`；controllers ⊇ {memory,pids}；`cgroup.kill` 在位 | 满足（已核） |
| pidfd | `hasattr(os,'pidfd_open')`；否则 syscall 434 | 3.12.13 Clang 22.1.3 为 False（已核；`pidfd_send_signal`/`P_PIDFD` 亦 False） |
| 解释器绑定 | 记录 `sys.executable` + sha256 + `sys.version` | Stage B 实测 |
| 时钟 | `time.CLOCK_MONOTONIC` 跨 PID ns 同源 | True（已核） |
| 载荷位宽 | `platform.machine()=="x86_64"` 且 `struct.calcsize("P")==8`；非 64 位可执行体一律拒绝执行 | 已核（pin 资产为 x86_64） |
| 原型根 | `$PROTO_ROOT` 在 `~/.local/state/molt/work/`，逐文件 sha256 记入 `run-start` | Stage C 建立 |

注：`systemctl --user show -p Delegate user@1000.service` = `Delegate=no`（已核），故 cgroup 用 **mkdir（所有权委托）**，不是 `--property=Delegate=yes`；`systemd-run --user --scope` 仅作可选包装。

## 2. 合成载荷集

`packaging/offline/` 确无 `calibration/` 与任何载荷 fixture（已核），故载荷落 **off-tree** `$PROTO_ROOT/payloads/`（纯 stdlib、≤40 行/个、确定性、无网络），`payloads/MANIFEST.sha256` 记录逐文件摘要，Stage B 先校验清单再运行；摘要同时进 `run-start.spec_hash` 的构成。无网络、无新外部依赖。

| ID | 文件 | 触发 | 期望观察 |
|---|---|---|---|
| P1 | `p_io_uring.py` | `syscall(425,…)`，失败后退回 read/write | 域内 ENOSYS 且进程继续；产生 fork/exec/exit |
| P2 | `p_aio.py` | `syscall(206,…)`，失败后退回 pread；成功则 207 收尾 | 域内 ENOSYS |
| P3 | `p_tree.py` | fork ×2，各自 `execv(self,--leaf)`，深度 ≤3，sleep 10ms | fork/clone/exec 事件、多代归因 |
| P4 | `p_orphan.py` | 双 fork：子退、孙 setsid + sleep 50ms + exit 0 | 收养、pidfd 状态、排空 |
| P5 | `p_execfail.py` | 子进程 `execv("/nonexistent/f08-no-such")` → exit 127 | 无 EXEC 事件、操作数 `unavailable`、status 127 |
| P6 | `p_dlopen.py` | `ctypes.CDLL("libm.so.6")` | 无 dlopen 事件 → 镜像 `unavailable` |
| P7 | `p_childexit.py` | 子 exit 7，父 reap 后 exit 0 | 非 0 子状态归因 |
| P8 | `p_clean.py` | 单进程读本地文件 exit 0 | 基线干净运行 |
| P9 | `p_untraced.py` | `syscall(56, CLONE_UNTRACED\|SIGCHLD, mmap 栈,…)`（clone3 435 备用），子 sleep(`P9_SLEEP_MS`) 后 `_exit(0)`；`P9_SLEEP_MS` 经 env 注入并写入 run-start | **arm 6**：检测器须在 fork→pre-seal 窗口内报 `untraced-task`；seal 时子仍活（见 §10.4 前提） |
| P10 | `p_survive.py` | fork 子 sleep 30s，父 exit 0 | **G3 EXITKILL 正控**：observer 退出即被清除、`populated` 归零 |
| P11 | arm 开关（harness） | observer 封 seal 后 exit 3 | **仅注入臂**：CP-6 假 |
| P13 | arm 开关（watchdog） | final 的 `arm_ack_ref` 指成非本 run 的 arm-ack | **仅注入臂**：CP-2 假 |
| P14 | arm 开关（observer） | 写完 `run-start`/`scope-attach` 后对自身 `setrlimit(RLIMIT_FSIZE, 当前长度)` + 忽略 SIGXFSZ，且**在释放前**武装 | **仅注入臂（arm 8）**：后续写全失败、无 seal、observer 非 0 退出 |

P9 构造不确定（clone 56 vs clone3 435 对 `CLONE_UNTRACED` 的接受面）：两种都试并记录实际使用者；都构造不出 ⇒ hard stop。

## 3. seccomp fence

- 生成器 `fence-gen.py`（≤80 行，只输出 BPF 程序）：`struct sock_filter[]` 小端字节流（每项 8 字节）。判定序：① `arch != AUDIT_ARCH_X86_64(0xc000003e)` → `RET_ERRNO(38)`；② `nr >= 0x40000000`（x32 位段）→ ENOSYS；③ 八个号逐一 `JEQ` → ENOSYS（`nr|0x40000000` 作为冗余）；④ 默认 `RET_ALLOW`。
- **位宽声明**：判定序 ① 对一切非 x86_64 的 audit arch 直接 ENOSYS，i386（`asm/unistd_32.h` 号段 io_setup 245…io_cancel 249）被整体关闭；载荷**必须 64 位**，不存在 i386 兼容预期；"过宽"只对 32 位进程成立且属有意的 fail-closed，`getpid(39)/read(0)` 过宽检查只覆盖 64 位面。
- 附着：`exec 3<filter.bpf; bwrap --seccomp 3 …`（或 `--add-seccomp-fd 3`）；文件 0400，sha256 进 `run-start.spec_hash` 与 `fence_sha256`。**附着证明三层**：probe 自读 `/proc/self/status` 的 `Seccomp`（须 2）与 `Seccomp_filters`（≥1）；observer 在 first-stop/exec 处再读一次；`run-start` 记 fence sha256。任缺 ⇒ 无 fence 证据。
- 过宽检查：probe 调 `getpid(39)` 与 `read(0)` 必须成功，否则 fence 过宽 ⇒ 硬停止。负控（G2）：同一 bwrap namespace 集、去掉 `--seccomp`、跑**同一 probe**（设计 `:145`）；要求 `Seccomp: 0` 且每成员 errno ≠ ENOSYS；U1 仍 ENOSYS ⇒ 渠道不存在 ⇒ hard stop；返回 EPERM/EACCES 记为 policy errno，仍满足"≠ENOSYS"。

## 4. 逐成员探针 U1–A5

单一探针 `probe-syscall.py NR`（≤60 行），argv 只带号，不 import 载荷，输出 `{nr,ret,errno,seccomp,seccomp_filters,nnp}`。每成员域内一条、域外一条。

| 成员 | nr | 域内期望 | 域外期望（≠ENOSYS） |
|---|---|---|---|
| U1 io_uring_setup | 425 | ENOSYS(38) | fd ≥ 0 → 立即 close；或 EPERM/EAGAIN 需记明 |
| U2 io_uring_enter | 426 | ENOSYS | EBADF |
| U3 io_uring_register | 427 | ENOSYS | EBADF 或 EINVAL |
| A1 io_setup | 206 | ENOSYS | 0 → 207 收回；或 EAGAIN |
| A2 io_destroy | 207 | ENOSYS | EINVAL |
| A3 io_getevents | 208 | ENOSYS | EINVAL |
| A4 io_submit | 209 | ENOSYS | EINVAL |
| A5 io_cancel | 210 | ENOSYS | EINVAL |

ENOSYS 是 fence 证据而非"内核没有该调用"：判别力由同一 probe 的域外结果承担；域内一律 `SECCOMP_RET_ERRNO|38`，不得用 KILL。

## 5. scope 与排空五条

```
root=/sys/fs/cgroup/user.slice/user-1000.slice/user@1000.service/app.slice/f08cal-$run_id
mkdir -m 0755 "$root" && printf '+memory +pids' > "$root/cgroup.subtree_control"
mkdir "$root/payload" "$root/observer" "$root/watchdog"
```

不改 `app.slice` 的 subtree_control、不启 cpu 控制器；可选包装 `systemd-run --user --scope`。创建任一步失败 ⇒ `rejected-before-release`，不释放载荷。释放协议：observer 就绪 → 把 park 住的 launcher 写进 `payload/cgroup.procs` → 才允许 exec；watchdog 与 observer 各写自己的叶；payload 叶对 bwrap 不可见，watchdog 只 `--bind "$root" /cg`。

排空五条（有序合取，deadline **只**从 **root exit 时刻**起 5 s；任何臂、任何注入都不得重置该起点）：

| # | 合取 | 取证（时戳来源） |
|---|---|---|
| ① | 根与 launcher 真实回收（pidfd POLLIN **且** main.jsonl 有根的 `exit/status` 行，非由 ECHILD 推出） | **唯一权威：main.jsonl 根 `exit/status` 行 + observer 记录的 pidfd POLLIN**；行缺失（observer 先死/写失败）⇒ 不可证 = 假。**不要求评估时父仍存活**。 |
| ② | `payload/cgroup.events` 的 `populated=0` | `poll()` 就绪后 read 的时刻 |
| ③ | `payload/cgroup.procs` 与 `cgroup.threads` 为空 | ② 之后逐文件 read 的时刻 |
| ④ | `rmdir payload` 成功 | rmdir 返回 0（先删子叶） |
| ⑤ | ptrace 侧无未回收活 tracee | 最后一个 exit 事件处理完（**作者：observer/tracer 侧**；无 seal 臂同样不可证） |

freeze 尽力、不承载断言；kill 失败或 `populated≠0` 判 incomplete。`kill_used`/`drain.mode`：watchdog 先等自然排空；deadline 内 ②③ 成立则跳过 kill，记 `kill_used=false`、`drain.mode=clean`；否则 kill（`cgroup.kill` 或逐 pid SIGKILL），记 `kill_used=true`、`drain.mode=forced-drained`；`final.disposition` 与 `drain.mode` 一致（`cleanup-unconfirmed` 仅当无法确认排空，CP-2 假）。**CP-5 = 五条全真 ∧ `kill_used==false`**；force-kill 因此机械置 CP-5 假，兑现设计 `:219`/`:250`。`seal.disposition` 不参与 CP-1。

## 6. 事件模式 ptrace

- attach：`PTRACE_SEIZE(0x4206)`，起停 `PTRACE_INTERRUPT(0x4207)`；options：`TRACEFORK|TRACEVFORK|TRACECLONE|TRACEEXEC|TRACEEXIT|EXITKILL(0x100000)`；一律 `PTRACE_CONT(7)`，**从不** `PTRACE_SYSCALL(24)`。事件 vs 信号：`status>>8 == (SIGTRAP|0x80)` ⇒ 事件停，`event = status>>16`，参数 `PTRACE_GETEVENTMSG`；非该掩码的 SIGTRAP 是信号投递停；事件停后按组停处理。**没有入口/返回停**。
- 实现：ctypes `libc.ptrace` + `os.waitpid(-1, __WALL=0x40000000)`；不用不存在的 `os.ptrace`。
- 事件模式固有不可见（null + 类型化 reason，不得用 `/proc/<pid>/exe` 反推）：`exec-no-operand`、`no-dlopen-event`、`async-not-observed`（由 fence 置空）、`no-image-proof`。OFD 与继承 fd 来源只在 §8 登记一次。

## 7. pidfd 与回收

raw syscall 434 `pidfd_open`；424 `pidfd_send_signal`；`waitid(idtype=3,…)`（`P_PIDFD=3`）。回收三态：pidfd POLLIN → waitid/waitpid 取真实状态 → 校验 `(Tgid,start_ticks)`。缺 434 或实施失败 ⇒ 硬停止。Stage B 必须在 pin 的 stripped 解释器上复测 `hasattr(os,'pidfd_open')` 并记录，不得沿用 uv 解释器结论。

## 8. 身份类（唯一权威表）

| 类 | 定义 | 承载事件 | 不可证的写法 |
|---|---|---|---|
| ID-1 进程 | Tgid + generation(start_ticks) + NSpid + cgroup 叶 | birth/first-stop、exec、exit | generation 取不到 → run `incomplete` |
| ID-2 任务 | Tid | clone/fork 事件 | 线程不独立成树节点、不计入进程数 |
| ID-3 FD 槽位 | 号 + `/proc/PID/fd/N` inode | 仅首 exec fd 表快照 | 取不到 → `sample` |
| ID-4 OFD | 打开文件描述 | 无 | `unavailable` + `no-ofd-proof`（R1） |
| ID-5 fs 对象 | dev + ino | 首 exec fd 表 / exec 边界 | 未构造绑定 → `sample` |
| ID-6 可执行体 | 操作数 / 实际文件 / 已加载镜像三态 | exec 事件 | 操作数与镜像 `unavailable`；实际文件读 `/proc/TID/exe` 失败即 `unavailable` |
| ID-6b 继承 fd 来源 | 首 exec 之外传入的 fd 的来源 | 无 | `unavailable` + `unattested-fd-source`（R6；**全文档唯一登记处**） |
| ID-7 逻辑执行 | run_id + generation + 批准向量匹配 | run-start / exec | 不匹配即不计数，不给默认角色 |

## 9. 三写者、seal、arm 帧与 CP

### 9.1 制品与作者归属

- observer → `main.jsonl`（`run-start/scope-attach/birth/exec/exit/scope-event/containment/loss/seal`，`seal` 必须末行）；watchdog → `witness.jsonl`（`arm-ack/seal-frame/watchdog-final`，final 必须末行）；harness → `run-summary.json`（不写前两者任何字节）。**witness 行不携带 `run_id`**（设计 `:199` 未要求）；绑定由「每 run 独立 witness 路径」**加** CP-2 的 scope 身份比对承担，不在 GC 里读 witness。
- 所有权 lint（离线可跑）：只有 observer 原型以写方式打开 `main.jsonl`；只有 `watchdog.bash` 打开 `witness.jsonl`；只有 harness 写 `run-summary.json`。
- seal 字段：`chain_head`、`line_count`、`spec_hash`、`disposition`、`run_id`、`digest`；末行完整、fsync+close 成功；写失败（EFBIG/ENOSPC/EPIPE/短写）一律无法封 seal，observer 以**非 0** 退出。final 字段：`arm_ack_ref`、`scope_inode`、`seal_digest`（或 null+reason）、arm 通道 EOF/HUP 时刻、`drain`（五布尔 + `root_exit_at` + `last_at` + `mode` + `kill_used`）、`disposition`、`heartbeat_last_sent`。
- arm 帧：observer 写完 seal 并 fsync 后，经 socketpair 发**唯一**终局帧 `hex(digest)‖line_count‖run_id` + `\n`，随后 `shutdown(SHUT_WR)`；watchdog 收到记 `seal-frame`，继续读到 EOF/HUP；未收帧先 EOF ⇒ `seal-frame=null, reason=seal-absent`；收帧后 2 s 内无 EOF ⇒ CP-4 假（`observer-eof-timeout`）。帧内 `line_count`/`run_id` 为 recorded-only，不新增谓词。

### 9.1a 规范序列化与冻结向量 V1–V4

**唯一权威表述**：域前缀 = 16 字节 ASCII 字面量 `molt-f08-seal-v1` 紧跟**单个**字节 `0x00`（前缀合计 **17 字节**，且这已是 `f1` 之前的分隔符）；相邻字段之间各插**单个** `0x00`；最后一个字段之后**不补**任何字节。摘要是对该整串的 SHA-256。字段与顺序（设计 `:184`，不改）：`chain_head`, `line_count`, `spec_hash`, `disposition`, `run_id`；每字段 UTF-8，本约定下均为 ASCII 子集。输出 64 位**小写**十六进制，无 `0x`、无空白、无换行，JSON 中以字符串落盘。

```
digest = SHA-256( prefix17 ‖ f1 ‖ 0x00 ‖ f2 ‖ 0x00 ‖ f3 ‖ 0x00 ‖ f4 ‖ 0x00 ‖ f5 )；prefix17 = b"molt-f08-seal-v1" + 0x00（17 字节；前缀之后不再重复 0x00）
```

**词法典（缺一即 CP-3 假，不做哈希）**：`chain_head`/`spec_hash` 为 `^[0-9a-f]{64}$`；`line_count` 为无符号十进制 ASCII，无前导零、无正负号、无空白，**其行数口径的唯一权威定义在下一句，§9.1b 的 `N_file` 与谓词 6 的 `line_count` 都引用它，不另立第二个行数定义**——按设计 `:348` 的物理行规则计数：以单个 `0x0A` 结尾的行，加（若存在）未终止末行；含 `seal` 行自身；`\r` 与 BOM 不属本定义（存在未终止末行时谓词 7 已假）；`disposition`（seal 域）∈ {`clean`, `incomplete`}（设计 `:184`）；`run_id` 为 `^[A-Za-z0-9-]{1,64}$`。缺失 / `null` / 越界时**不得**以空串、`"null"`、`0` 或省略分隔符继续哈希——那正是退化编码通道；谓词 15 先做词法检查，任一不过即 `cp3=false`。两词法域不得混用：`seal.disposition ∈ {clean, incomplete}` 与 `final.disposition ∈ {clean, forced-drained, cleanup-unconfirmed}` 各由一行区分（U5⑧）。公共 fixture：`chain_head = 3a5e7c9b1d2f4068`×4，`spec_hash = b1946ac92492d2347c6235b4d26111842b9f1c8e4a6d0f3b5c7e9a1d2f4b6c8e`，`line_count = 1187`，`disposition = clean`，`run_id = f08-20261209T101500Z-a1b2c3`。

| # | 名称 | 变体 | SHA-256（复算值） | 判定用法 |
|---|---|---|---|---|
| V1 | 有效 | 基准 | `51d287e2be5135066c62e287945aa814e6613be95f75eda1a1eb6da6233f44b5` | 按词法典重算必等；seal 写此值 ⇒ 谓词 15 真 |
| V2 | 单字段变异 | `line_count=1188`，余同 | `1a6c79764f14f51b2230b55b96fb8033c96a09cbaabf82015bd6c57862f5eeb7` | seal 行 `line_count` 改 1188 而 digest 仍 V1（或反）⇒ 谓词 15 假 |
| V3 | 缺字段 | 删 `line_count`，朴素编码按空串（双 `0x00`） | `b1c272cad7a2299906bc28ad39d2daa4e36de702bdefb9babd49d4fad5039405` | **必须拒收**：缺字段即 `cp3=false`，与 digest 是否等于 V3 无关；锁死「按空串补齐」 |
| V4 | 无域前缀 | 去掉 `molt-f08-seal-v1\x00` | `0d948a49619213b55201b563b0083d7d041e343b26d4e63810d40bef3a8df5d9` | **必须拒收**；V4 ≠ V1 证明前缀对摘要真有贡献 |

复算（双路；`printf` 一律 `\0%s`，避免 `\0` 后紧跟数字被吞进八进制转义）：

```
printf 'molt-f08-seal-v1\0003a5e7c9b1d2f40683a5e7c9b1d2f40683a5e7c9b1d2f40683a5e7c9b1d2f4068\0001187\000b1946ac92492d2347c6235b4d26111842b9f1c8e4a6d0f3b5c7e9a1d2f4b6c8e\000clean\000f08-20261209T101500Z-a1b2c3' | sha256sum   # V1
PYTHONDONTWRITEBYTECODE=1 python3 -c 'import hashlib as H;P=b"molt-f08-seal-v1\0";h=lambda f,p=P:H.sha256(p+b"\0".join(x.encode() for x in f)).hexdigest();c="3a5e7c9b1d2f4068"*4;s="b1946ac92492d2347c6235b4d26111842b9f1c8e4a6d0f3b5c7e9a1d2f4b6c8e";r="f08-20261209T101500Z-a1b2c3";print(h([c,"1187",s,"clean",r]),h([c,"1188",s,"clean",r]),h([c,"",s,"clean",r]),h([c,"1187",s,"clean",r],b""))'   # V1 V2 V3 V4
```

约束：Stage C/D 的 `evaluate.py` 与 observer 的 seal 写入路径**各自**对 V1–V5b 自检通过才可运行（同函数共用编码时，向量自检是唯一剩余防线）。V5b 只作自检与 arm 7 注入形态，**不新增臂**。

### 9.1b 链构造（`chain_head`）与冻结向量 V5/V5b

1. **哈希对象是行原始字节**：`main.jsonl` 按 `0x0A` 切分，每段连同其结尾的**单个** `0x0A` 构成该行字节 `B_i`；`\r`、BOM、未终止尾行不属本定义（未终止尾行已由谓词 7 判假）。实现不得 parse→re-serialize 后再哈希。
2. **行数与覆盖区间**：`N_file` = §9.1a 的行数口径（同一权威定义）；链覆盖 `1..N_file−1`，`seal` 必须是第 `N_file` 行且 `type=seal`，并须 **`N_file ≥ 2`**——seal 之前至少一行；`N_file=1`（空链，`chain_head ≡ h_0`）⇒ 谓词 5 假，不得自洽通过。重算**不得**用 `seal.line_count` 选截断点（该字段另由谓词 6 校验）。
3. **初值与递推**：`h_0 = b"0"*64`（64 个 ASCII 字符 `0`）；`h_i = SHA-256( prefix18 ‖ h_{i−1} ‖ B_i )`，其中 `prefix18 = b"molt-f08-chain-v1" + 0x00`（17 字节 ASCII 字面量 + 单 NUL = **18 字节**；与 seal 的 17 字节前缀不同，防跨协议混淆）；`h_{i−1}` 取其 **64 字符小写十六进制 ASCII** 形式；**`h_{i−1}` 与 `B_i` 之间不加分隔符**——唯一理由是 `h_{i−1}` 定长 64、无歧义（另加分隔符会使 V5 全部作废）；输出 64 位小写十六进制。
4. **链头与 seal 行排除**：`chain_head = h_{N_file−1}`。seal 行**不参与任何哈希**：链只覆盖其之前的行，`digest` 只由五字段值构成；L3 的 seal 字面行不串入链，字面行序也不承载判定力（seal 内含 `chain_head`，纳入则自指不可满足）。
5. **三层保护只是自洽，不是检测**：谓词 6（`line_count` 含 seal 行）、谓词 7（seal 必须末行）、谓词 15（`digest` 按五字段重算）三者只保证 seal 与本文件自洽，不检测 seal 内容是否被改写。
6. **不符语义**：`seal.chain_head ≠ h_{N_file−1}`、或 seal 非末行、或 `N_file ≠ line_count`、或 `N_file < 2` ⇒ 谓词 5 假、`cp1=false`，且按设计 `:182` 该证据归入**拒收**（不进入 CP 判定）；**不修复、不给部分学分、不得补行、不得用「存储摘要相等」短路**。
7. **残余（如实登记，禁「抗篡改」）**：链只抓**不重算**的中段改动。① 写方重算整链并重写 seal ⇒ CP-1 自洽通过；② **seal-only 改写**——只改 `disposition`/`run_id`/`spec_hash` 并重算 `digest`，链与行数都不动 ⇒ 谓词 5/6/7/15 全过。两种情形都只由 **CP-3**（watchdog-final 持有的封时摘要字节相等）与设计 `:201` 的可信基座约束；本机制**不构成抗篡改证明**，与 §9.6 同口径。

三行字面内容（compact、键名升序、UTF-8、行尾单个 `\n`；**这只是本向量的字面字节，不引入全局行 JSON 规范**）：

- L1 = `{"run_id":"f08-20261209T101500Z-a1b2c3","seq":1,"type":"run-start"}`
- L2 = `{"pid":1000,"seq":2,"type":"exec"}`
- L3 = `{"chain_head":"4025393c…","digest":"c1febdc0…","disposition":"clean","line_count":3,"run_id":"f08-20261209T101500Z-a1b2c3","spec_hash":"b1946ac9…","type":"seal"}`（`…` 为省略显示，完整值见下表）

| 项 | 复算值 |
|---|---|
| `h_0` | 64 个 `0` |
| `h_1` | `455ec110aa6f17246348aa24e70cef6c755755bbf6bdff1a06b87b63594e63bd` |
| `h_2` = `chain_head` | `4025393c504b667fa1744b029433a878dd08683ce5903f1fd421516b7afb4f42` |
| `seal.digest` | `c1febdc0d11d16bf9a4076694a37d36e5ee521cafb5b620659d32bdfe41ac38d` |
| **V5b**（L2 `pid` 改 `1001`，不动 seal） | `h_2' = 5ee2b3d68ea292fe0c2ee9bedfed00c1a108d2eb7a01e07b98d56b4ba6be7a51` ≠ `chain_head` ⇒ 谓词 5 假 |

```
Z=$(printf '0%.0s' {1..64}); printf 'molt-f08-chain-v1\0%s{"run_id":"f08-20261209T101500Z-a1b2c3","seq":1,"type":"run-start"}\n' "$Z" | sha256sum   # h_1
H1=455ec110aa6f17246348aa24e70cef6c755755bbf6bdff1a06b87b63594e63bd; printf 'molt-f08-chain-v1\0%s{"pid":1000,"seq":2,"type":"exec"}\n' "$H1" | sha256sum   # h_2 = chain_head
printf 'molt-f08-chain-v1\0%s{"pid":1001,"seq":2,"type":"exec"}\n' "$H1" | sha256sum   # V5b（≠ chain_head）
printf 'molt-f08-seal-v1\0%s\0003\0%s\0clean\0f08-20261209T101500Z-a1b2c3' 4025393c504b667fa1744b029433a878dd08683ce5903f1fd421516b7afb4f42 b1946ac92492d2347c6235b4d26111842b9f1c8e4a6d0f3b5c7e9a1d2f4b6c8e | sha256sum   # seal.digest
```

### 9.2 判定层分界（gate → CP，封闭列表 + 21 行谓词归属表）

**gate（任一不过 ⇒ `rejected`，不进 CP），只有三项**：**GA** 作者归属与行类型合法（三件制品各自 allowlist；跨作者行；witness 行类型出现在主证据）；**GB** 前置行可解析（`main.jsonl` 与 `witness.jsonl` 的**除末行外**所有行是合法 JSON 且含必需键；`run-summary.json` 只有一行且该行本身必须是完整合法 JSON——「除末行外」豁免不适用于它，缺失/半行 ⇒ GC 失败 ⇒ `rejected`）；**GC** run 身份键一致（**只读 pre-seal 制品，不读 seal、不读 witness**：`run-start.run_id == run-summary.run_id` 且 `run-start.spec_hash == run-summary.spec_hash`；`candidate_rev`/`start_block_sha256` 仅记录）。**前置/硬停止（不进谓词表）**：域分离与 arming 先于释放由 G0/G1/§13⑤ 承担；`seal.disposition` 为 recorded-only（由 CP-3 摘要覆盖面绑定）。封闭列表之外**不得**再设 gate 项；`rejected` 与 `incomplete` 都非完成。

| # | 谓词 | 唯一权威制品 | 归属 | 设计锚点 |
|---|---|---|---|---|
| 1 | 作者归属与行类型合法 | 三件制品头部/所有权 | **GA** | `:182` ① |
| 2 | 除末行外可解析（run-summary 单行完整） | `main.jsonl`/`witness.jsonl`/`run-summary.json` | **GB** | `:182` ② |
| 3 | `run_id` 一致 | `run-start` + `run-summary` | **GC** | `:190` |
| 4 | `spec_hash` 在起跑制品间一致 | `run-start` + `run-summary` | **GC** | `:190` |
| 5 | 链头：按 §9.1b 重算前 `N_file−1` 行得 `h_{N_file−1}`，须字节等于 `seal.chain_head`；`N_file = line_count`、seal 为第 `N_file` 行、`N_file ≥ 2` | 行原始字节 + `seal.chain_head` | **CP-1** | `:182` ② / `:184` / `:239` |
| 6 | 行数等于 seal 声明 | `main.jsonl` + `seal` | **CP-1** | `:182` ② / `:239` |
| 7 | 末行完整、无尾随半行；`seal` 必须是末行（本条是「末行」的唯一归属，GA 不判） | `main.jsonl` | **CP-1** | `:182` ② / `:239` |
| 8 | 主证据可解析行时间单调（含末行） | `main.jsonl` | **CP-1** | `:182` ② |
| 9 | `seal.spec_hash == run-start.spec_hash` | `seal` + `run-start` | **CP-1** | `:239` |
| 10 | 本 run `arm-ack` 存在且 scope 身份 = run-summary | `witness.arm-ack` + `run-summary` | **CP-2** | `:240` |
| 11 | `watchdog-final` 末行自洽：`arm_ack_ref` 解析到本 run arm-ack、`scope_inode` 同 arm-ack | `witness` | **CP-2** | `:199` / `:240` |
| 12 | witness 时间单调（含末行） | `witness` | **CP-2** | `:182` ② |
| 13 | 活性 ≥2 且三向交叉核对（`seal.liveness_checks`、`containment` 行、`final.heartbeat_last_sent`） | `seal` + `containment` + `witness` | **CP-2** | `:182` ③ / `:225` |
| 14 | `final.disposition` 全函数：`clean` ⇒ 要求 `kill_used=false`；`forced-drained` ⇒ 要求 `kill_used=true`；`cleanup-unconfirmed` ⇒ **CP-2 直接为假**；`null` 或其它值 ⇒ 假 | `witness.watchdog-final` | **CP-2** | `:199` / `:219` / `:258` |
| 15 | `seal.digest` 等于按 §9.1a 规范序列化五字段重算的 SHA-256（词法不过即假，不做哈希） | `seal` 字段 + 公式 | **CP-3** | `:184` / `:241` |
| 16 | `final.seal_digest == seal.digest` | `witness` + `seal` | **CP-3** | `:241` |
| 17 | 帧早于 EOF/HUP 且只有一帧 | `witness.seal-frame` + 通道 | **CP-4** | `:242` |
| 18 | 排空五条全真且在 deadline 内 | `final.drain` + `main.jsonl` 根 exit/status + cgroup 读 | **CP-5** | `:243` / `:219` |
| 19 | `final.kill_used == false` | `witness.watchdog-final` | **CP-5** | `:219` / `:250` |
| 20 | observer 直接子进程且 exit 0（非信号） | `run-summary` | **CP-6** | `:244` |
| 21 | loss 集为空 | `main.jsonl` 的 `loss` 行 | **合成公式（非 gate、非 CP）** | `:248` / `:254` |

**与设计 `:182`/`:239` 的已知分歧（必须写进文档并交设计评审，U5）**：设计把「时间单调」「活动检查次数」放在 gate ②③，本计划移入 CP-1/CP-2（谓词 8、13）；设计 CP-1 含 `disposition=clean`，本计划把 `seal.disposition` 降为 recorded-only，改由 CP-5 的 `kill_used=false` + CP-2 的 `final.disposition↔drain.mode` + 谓词 21 的 `loss=∅` 承担「正常清理」。理由：gate 吞掉谓词后对应 CP 结构上永不可假；seal 先于 kill 写死，force-kill 无法由 seal.disposition 表达。设计评审拒绝 ⇒ 标定只能主张「gate 覆盖」，须回设计，不在本计划内自行实现。

### 9.3 CP 六条与单臂

| 谓词 | 判定输入（唯一权威） | 置假臂（完整集） | 只它假的臂 |
|---|---|---|---|
| CP-1 主证据印章有效 | seal 存在且完整末行、链头/行数相符、无尾随半行、主证据时间单调、`spec_hash == run-start.spec_hash`（**不读 disposition**） | 2,4,7,8 | **7** |
| CP-2 witness 终局有效 | arm-ack 存在且 scope 身份 = run-summary；final 末行自洽（`arm_ack_ref` 解析、`scope_inode` 同 arm-ack）；witness 时间单调；活性 ≥2 三向核对；`final.disposition` 全函数（无 seal ⇒ 活性不可证 = 假） | 2,3,4,8,12 | **12** |
| CP-3 摘要相等 | `recompute(seal 五字段) == seal.digest` **且** `final.seal_digest == seal.digest` | 2,3,4,8,9 | **9** |
| CP-4 顺序成立 | 帧早于 EOF/HUP，且只有一帧 | 2,3,4,8,10 | **10** |
| CP-5 排空成立 | `final.drain` 五条全真且在 deadline 内 **且** `final.kill_used == false` | 2,3,4,6,8 | **6** |
| CP-6 外层状态成立 | harness 记 observer 为直接子进程且 exit 0（非信号） | 2,4,5,8 | **5** |

### 9.4 合成公式

```
complete ⇔ GA ∧ GB ∧ GC ∧ CP-1 ∧ CP-2 ∧ CP-3 ∧ CP-4 ∧ CP-5 ∧ CP-6 ∧ loss 集为空（谓词 21）；门测不过 ⇒ rejected
```

任一环缺失 ⇒ 非完成，且不得携带计数。`rejected` 优先于 CP 判定：门测不过时，即使六条碰巧为真也不得读成 complete。

### 9.5 CP-5 单臂成立（arm 6）与设计两臂的替代

- **CP-5 的隔离臂 = arm 6**：未 trace 子在 seal 时仍活（依 `arm6_precondition`），watchdog 必须 kill，`kill_used=true`，五条排空在 kill 后全真；CP 层只有 CP-5 假（CP-1 不读 disposition；CP-2 的 final 与 `drain.mode=forced-drained` 自洽；CP-3 摘要重算与字节相等；CP-4 帧正常；CP-6 exit 0）。arm 6 同时带 non-empty loss（`untraced-task`），故 verdict 的不完整不是单由 CP-5 造成，不影响 CP-5 在证据层的可置假性。
- **设计 `:379`（后代存活）不可用作 CP-5 臂**：被 trace 的滞留子会被 `PTRACE_O_EXITKILL` 在 observer 退出时清除（G3 正控证明），`populated` 归零。**设计 `:380`（排空超时）不可用**：无特权构造不出不响应 SIGKILL 的替身。
- 因此 arm 6 是对设计两臂的**替代**，不是静默替换：它测的是 `kill_used` 子句（force-kill ≠ 正常清理），不是「后代存活」或「超时」；该替代列入 U5，报告须写 `cp5_isolation=arm6`，不得写「设计 `:379`/`:380` 已标定」。六条 CP 现在都有隔离臂（7/12/9/10/6/5），**无 `unproven`**；合成公式仍是闭合合取，删任一条留下「自报即可通过」的缺口。

### 9.6 CP-5 信任残余（禁用于任何「抗篡改」表述）

CP-5 五条中 **②③④ 是 watchdog 单写者自报的布尔**（`cgroup.events.populated`、`cgroup.procs`/`threads` 空、`rmdir` 返回 0），没有任何第二方制品交叉核对；**只有 ①** 与 observer 的根 `exit/status` 行 + pidfd POLLIN 交叉。CP-5 成立的前提是「watchdog 本身未说谎」，依据设计 `:201`。结论、摘要与报告**不得**把 CP-5 表述为「抗篡改」「独立核实」「密码学证明」；只能写「在可信 watchdog 前提下的机械判据」。为 ②③④ 加独立核实属**新机制**，本计划不做，登记 **U6**。

## 10. 注入矩阵

### 10.1 11 臂 + 3 门测 + G3

| # | 诱因 | 置假 CP（全集） | 期望结论 |
|---|---|---|---|
| 1 | 正常（P3 或 P8） | ∅ | complete |
| 2 | seal 前 `kill -9` observer（run-start 已写；**载荷根仍活、尚无 exit/status 行**） | CP-1,2,3,4,5,6（无 seal ⇒ CP-2 活性不可证；CP-5 ① 假 + `kill_used=true`，K 为 observed-only） | incomplete（`no-seal`/`observer-killed`）；清理 `forced-drained` |
| 3 | 释放后 `kill -9` watchdog | CP-2,3,4,5（seal 前活性检查失败 → `disposition=incomplete, reason=watchdog-dead`；无 final ⇒ 2/3/4/5 无右操作数；CP-1 印章完整、CP-6 exit 0） | incomplete（`watchdog-dead`） |
| 4 | 同时杀 observer 与 watchdog | CP-1,2,3,4,5,6（六条全假） | incomplete + `cleanup-unconfirmed`；harness 只做带外 `cgroup.kill` 并记为非正常清理 |
| 5 | seal 有效后 observer exit 3 | CP-6 | incomplete（`observer-exit-3`） |
| 6 | P9 CLONE_UNTRACED（`arm6_precondition` 成立：seal 时未 trace 子仍活） | CP-5（`kill_used=true`；五条排空在 kill 后全真） | incomplete（`loss=untraced-task`）；`cp5_isolation=arm6` |
| 7 | 印章损坏臂（设计 `:239`）：run 结束后向 main.jsonl 追加半行（标注 tamper）；可选中段改一行而保留 seal 原 `chain_head`（V5b 形态）⇒ 链头声明与重算不符 | CP-1（尾随半行 + 行数不符；或链头声明≠重算）；摘要仍等 | incomplete（`evidence-tamper`） |
| 8 | P14：observer 写完 `run-start`/`scope-attach` 后、**释放前** `RLIMIT_FSIZE=当前长度`、忽略 SIGXFSZ → 后续写全失败；observer 非 0 退出（`rlimit_armed_at`/`release_at` 由 observer 记、harness 复核） | CP-1（无 seal）、CP-2（无 seal ⇒ 活性不可证）、CP-3（`seal_digest=null`）、CP-4（无帧）、CP-5（① 无根 exit/status 权威行 ⇒ 假）、CP-6（observer 非 0） | incomplete（`no-seal`/`write-failed`）；树可能已实际排空，但 ① 无权威取证，fail-closed 判假 |
| 9 | 篡改 final 的 `seal_digest`（run 结束后改写，`run-summary` 记 tamper 来源） | CP-3 | incomplete（`digest-mismatch`） |
| 10 | harness 保留 arm 通道写端副本不关 | CP-4（2 s 内无 EOF） | incomplete（`observer-eof-timeout`） |
| 12 | watchdog 写 final 时把 `arm_ack_ref` 指成非本 run 的 arm-ack（P13） | CP-2 | incomplete（`witness-final-inconsistent`） |

「`seal.digest` 本身被改」不属 arm 7，由摘要不符臂（arm 9）覆盖；两臂置假集合不同，不合并。门测/正控（不进 CP 矩阵）：

| # | 测 | 置假 CP | 期望结论 |
|---|---|---|---|
| G0 | arm 通道冒烟（ch0）：fd 穿 bwrap、arm-ack 到达、EOF 2 s 内可见；**arm-ack 时刻 < release 时刻** | ∅ | 失败 ⇒ 硬停止 |
| G1 | watchdog 用不存在的路径启动 | ∅——不进 CP 判定 | `rejected-before-release`（`watchdog-not-armed`）；载荷从未释放，无 seal、无 witness，parked launcher 必须回收 |
| G2 | 8 成员域外负控（同一 probe、无 fence） | ∅ | `Seccomp=0` 且每成员 errno≠ENOSYS；U1 仍 ENOSYS ⇒ 硬停止 |
| G3 | P10 EXITKILL 正控（被 trace 子 sleep 30s） | ∅——不进 CP 判定 | EXITKILL 清除滞留子、`populated→0`、observer exit 0；`kill_used` 不作断言 |

### 10.2 判定分界的机械判据

**无 seal 臂必须穿过 gate**：

| arm | GA | GB | GC | 结论 |
|---|---|---|---|---|
| 2 | pass | pass（`run-start`/`scope-attach` 合法） | pass（`run-start.run_id`、`spec_hash` 与 `run-summary` 相等） | `gate=pass ∧ cp1=false` ⇒ **incomplete** |
| 4 | pass | pass | pass（同上） | `gate=pass ∧ cp1=false` ⇒ **incomplete** |
| 8 | pass | pass（RLIMIT 在 `run-start`/`scope-attach` 之后、释放之前武装） | pass（同上） | `gate=pass ∧ cp1=false` ⇒ **incomplete** |

- 这三臂若出现 `verdict=rejected` ⇒ GC 仍在读 seal 或仍有 gate 谓词吞掉 CP-1 ⇒ **hard stop**；arm 9/12 的 `run-summary` 必须同时出现 `gate=pass` 与对应 `cp_k=false`，任一出现 `rejected` ⇒ hard stop。
- arm 7 必须出现 `gate=pass ∧ cp1=false ∧ cp2..cp6=true`（CP-1 单臂）；arm 6 必须出现 `gate=pass ∧ cp5=false ∧ cp1..cp4=true ∧ cp6=true ∧ loss.type=untraced-task ∧ loss.pid∉traced ∧ loss.ts<seal.ts ∧ state≠Z ∧ arm6_precondition=true`；arm 5 必须出现 `gate=pass ∧ cp6=false ∧ cp1..cp5=true`；arm 3 必须出现 `gate=pass ∧ cp1=true ∧ cp2..cp5=false ∧ cp6=true`。
- **arm 2 前提**：`injection_at` 记录且 `arm2_precondition=true`（载荷根仍活、无根 exit/status 行）；否则 CP-5 可为真，该 run 不是合法 arm 2，必须重跑。

### 10.3 CP-2 隔离臂为什么只有 CP-2 假（arm 12）

改的是 witness 内部字段，不是任何跨制品比较对象：**CP-1 真**（主证据 seal 自洽，与 witness 无关）；**CP-2 假**（final 自称引用的 arm-ack 不是本 run 的，谓词 11 失败，而 10/12/13/14 仍真）；**CP-3 真**（只动 `arm_ack_ref`，`seal_digest` 字节未变）；**CP-4/CP-5/CP-6 真**（帧早于 EOF 且唯一、`drain` 五条未动且 `kill_used=false`、observer 直接子进程 exit 0）。被否决的 CP-2 诱因：杀 watchdog（arm 3，final 缺失，CP-2/3/4/5 同假）、篡改 `scope_inode`（scope 身份同时是 CP-2 判据与 run-summary 交叉键，易被实现成 gate 拒绝）、watchdog 起不来（G1，`rejected-before-release`，不进判定）。

### 10.4 CP-5 隔离臂（arm 6）前提与 arm 11 删除

- **`arm6_precondition` 须三条同时成立，证据全部取自 seal 之前**：① `main.jsonl` 存在 `loss` 行（`type=untraced-task`，携带 `pid`、`start_ticks`、存活证据、读取时刻 `ts`，且 `ts < seal.ts`），在**静止点**写（已处理完 pending first-stop 后的 `pids.peak` 与 traced 并发比较，设计 `:256`），不得用 fork 之后的瞬时差；② **正向存活证据**：`/proc/<pid>/stat` 第 3 字段（state）≠ `Z`，读取时刻记入该行；cgroup `populated>0` 只作旁证，`populated>0 ∧ pid∉traced` **单独不构成存活证据**（僵尸同样满足）；③ 检测落在 **fork → pre-seal 检测**窗口内：`P9_SLEEP_MS` = Stage B 实测的 fork→pre-seal 检测延迟 + 余量，**不是固定 200 ms**，取值写入 `run-start`（`p9_sleep_ms`），实测延迟写入 run-summary。
- **机制与失效语义**：observer 在 pre-seal 检查看到 scope 内 `populated>0` 且该 pid 不在 traced 集 ⇒ 写 `loss=untraced-task`、`disposition=incomplete`、封 seal、exit 0；watchdog 收帧、见 EOF、等自然排空，未 trace 子仍活 ⇒ kill，`kill_used=true`，等 ②③④ 成立后写 final（`drain.mode=forced-drained`、`disposition=forced-drained`、五条全真）。loss 行缺失、或 `ts ≥ seal.ts`、或存活证据为 null / `state=Z`、或检测延迟超出 `P9_SLEEP_MS` ⇒ **arm 6 INVALID**（不是 `incomplete`）：该 run 不计入 CP-5 隔离证据，`cp5_isolation=none`，**CP-5 回落 `unproven`**，报告不得写「六条 CP 无 unproven」；`run-summary` 记 `arm6_precondition={loss_row_ts,seal_ts,p9_sleep_ms,state_evidence,read_at}`。
- **arm 11 删除**：v3 的「seal 后注入 sleeper + 禁用 kill」依赖 U6（`payload` 叶是否仍在、`populated` 是否即时反映），不能声明确定性；P12 随之删除，本轮无 `DEFERRED` 臂。

### 10.5 arm→CP 矩阵（每格点名制品）

缩写：`M`=main.jsonl，`S`=main.jsonl 的 seal 行，`W`=witness.jsonl（arm-ack/seal-frame/final），`F`=witness 的 watchdog-final，`R`=run-summary.json，`D`=final.drain（五布尔+时戳），`K`=final.kill_used，`C`=arm 通道，`G`=cgroup 文件。

| arm | CP-1 | CP-2 | CP-3 | CP-4 | CP-5 | CP-6 | verdict |
|---|---|---|---|---|---|---|---|
| 1 | T: M+S | T: W.arm-ack+F+S.liveness_checks | T: S五字段+F.seal_digest | T: W.seal-frame+C | T: D五条+K=false | T: R | complete |
| 2 | F: M（无 S） | F: W（无 S ⇒ 活性不可证；F 存在） | F: S 缺失 | F: W（无 seal-frame） | F: D.①假 + K=true | F: R（observer_exit_signal） | incomplete（`no-seal`/`observer-killed`） |
| 3 | T: M+S | F: W（无 F） | F: F 缺失 | F: W（无 seal-frame） | F: F 缺失 | T: R（exit 0） | incomplete（`watchdog-dead`） |
| 4 | F: M（无 S） | F: W（无 F） | F: S/F 缺失 | F: W（无 seal-frame） | F: F 缺失 | F: R（signal） | incomplete + `cleanup-unconfirmed` |
| 5 | T: M+S | T: W+F（活性 2；disposition clean⇔K=false） | T: S+F | T: W.seal-frame+C | T: D五条+K=false | F: R（exit 3） | incomplete（`observer-exit-3`） |
| 6 | T: M+S | T: W+F（活性 2；disposition forced-drained⇔K=true） | T: S+F | T: W.seal-frame+C | F: K=true（D 五条真） | T: R（exit 0） | incomplete（`loss=untraced-task`） |
| 7 | F: M（尾随半行/行数≠S；或 S.chain_head≠重算） | T: W+F | T: S+F | T: W.seal-frame+C | T: D五条+K=false | T: R | incomplete（`evidence-tamper`） |
| 8 | F: M（无 S） | F: W（无 S ⇒ 活性不可证；F 存在） | F: S 缺失 | F: W（无 seal-frame） | F: D.①假（无根 exit/status 行） | F: R（observer 非 0） | incomplete（`no-seal`/`write-failed`） |
| 9 | T: M+S | T: W+F | F: F.seal_digest≠S.digest | T: W.seal-frame+C | T: D五条+K=false | T: R | incomplete（`digest-mismatch`） |
| 10 | T: M+S | T: W+F | T: S+F | F: C 无 EOF（W.seal-frame 有） | T: D五条+K=false | T: R | incomplete（`observer-eof-timeout`） |
| 12 | T: M+S | F: F.arm_ack_ref 不可解析 | T: S+F | T: W.seal-frame+C | T: D五条+K=false | T: R | incomplete（`witness-final-inconsistent`） |

脚注：arm 2 的 CP-5 只在 `arm2_precondition=true`（根仍活、无根 exit/status 行）时为假，否则 CP-5 可为真、该 run 不是合法 arm 2；arm 8 的 CP-5 由 ① 假确定，不依赖 K；arm 6 的 loss≠∅ 是预期，不是 CP-5 隔离的替代品。

## 11. 预算表（12 行，全部 pending）

| # | 指标 | 硬门 | 测量命令 | 当前 |
|---|---|---|---|---|
| 1 | observer 物理行 | ≤250（含未终止末行） | Stage C：`awk 'END{print NR; exit(NR>250)}' $PROTO_ROOT/observer-proto.py`；Stage D 同命令换 `packaging/offline/observe-run.py` | pending |
| 2 | 未解决/丢失事件 | =0 | `jq -c 'select(.type=="loss")' main.jsonl \| wc -l` | pending |
| 3 | 证据写/缓冲丢失 | =0 | 写失败臂 + `jq '.seal' main.jsonl` 存在性 | pending |
| 4 | 主证据行数 | O(生命周期事件)，无 syscall 比例项 | `wc -l main.jsonl` ÷ run-summary 事件数 | pending |
| 5 | witness 行数 | 常数（3） | `wc -l witness.jsonl` | pending |
| 6 | 根退出后排空 | ≤5 s（自 **root exit** 起算，固定起点） | `jq '.drain.last_at - .drain.root_exit_at' run-summary.json` | pending |
| 7 | 中止/kill | ≤5 s | arm 2/3/4 的 kill→drained 时戳 | pending |
| 8 | watchdog arming ack | ≤1 s | `jq '.arm_ack_at - .release_at'` | pending |
| 9 | seal 帧 → final | ≤5 s（仅 CP-4 成立者） | 两时戳；超时臂按 2 s+5 s 分记 | pending |
| 10 | 活性检查次数 | ≥2 | `jq '.seal.liveness_checks'` + `containment` 行计数（CP-2 谓词 13） | pending |
| 11 | 每运行证据字节/墙钟 | 实测后登记上限 | `stat -c%s` + 计时 | pending |
| 12 | 合成标定总墙钟 | ≤120 s（**11 臂** + G0/G1/G2/G3 + 16 次探针） | 起止单调钟差 | pending |

超门即硬停止，不得扩 cap、不得 minify 达门；12 行全部 `pending`，不得把投影写成上限或写成实测。

## 12. Stage C（off-tree 原型）与 Stage D（deferred，通过后落盘）

Stage A（本计划）通过后**仓库内唯一新增文件是本文档**（外加 D1 豁免的 ≤60 行 doc-contract 测试）；负担保真性的是 off-tree 原型：

| 文件（`$PROTO_ROOT/`，不提交） | 上限 | 内容 |
|---|---|---|
| `observer-proto.py` | ≤250（同一 awk 门；超门 = 机制不可行，进新 plan） | arm/活性/framing/reason 类型化 + 主证据 + seal |
| `watchdog.bash` | 80 | 独立叶/独立 PID ns 的 arming、读帧、自然排空判定、kill_used/mode、final |
| `fence-gen.py` | 80 | 只输出 BPF 程序 |
| `launch.bash` | 80 | cgroup 三叶 + bwrap flag 集 + fd/CLOEXEC |
| `probe-syscall.py` | 60 | 单号探针 + 自报 Seccomp |
| `payloads/*.py` | 10×40 | P1–P10；P11/P13/P14 是原型开关，不是 `payloads/*.py`；P12 删除 |
| `evaluate.py` | 180 | GA/GB/GC + CP 判定 + replay（只读制品）；含 21 行谓词归属表的分界实现与 CP-3 重算 |
| `tests/` | 200–350 | 见下；Stage D 提升为 `tests/test_offline_observer.py` |

Stage D 才落仓库：`packaging/offline/observe-run.py`（**250 物理行硬门**，落盘后按仓库路径复测）、`packaging/offline/calibration/{watchdog.bash,fence-gen.py,launch.bash,probe-syscall.py,payloads/,evaluate.py}`（同上限）、`tests/test_offline_observer.py`（200–350）。永不允许：真实观察运行、receiver/kit、模型、provider/网络、pkexec、把 accounting/rejection/seal 写出挪到 observer 之外。

离线必须证明（纯单元测试，不 spawn bwrap/ptrace）：制品行解析与作者归属、半行/链头/可解析行时间单调、GA/GB/GC 与 CP 的分界（同一卷磁带在 gate 通过时 CP-k 单独为假，**含无 seal 磁带必须穿过 gate 并判 CP-1 假**）、CP-1…6 各自的假例磁带、无 seal 时 CP-2 活性谓词判假、seal 摘要重算与**覆盖面缺字段 ⇒ CP-3 假**、`final.disposition↔drain.mode` 一致性、`kill_used` 真值表、BPF 生成器（纯 Python BPF 解释器喂合成 `seccomp_data`：8 号 + `|0x40000000` + 任意号 ALLOW + 非 x86_64 arch）、脱敏 canary、注入接线（假载荷只吐预录行）、所有权 lint。**离线磁带断言**：同一磁带改中段一行且不动 seal（V5b 形态）⇒ 重算 `chain_head` 不符 ⇒ CP-1 假；V1–V5b 复算必等（`evaluate.py` 与 observer 写入路径各自自检）。

## 13. 停止条件

六项必需控制（设计 `:344`）：① fence 覆盖 E 全 8 成员 + x32 位；② cgroup 委托与三叶 scope；③ 精确嵌套启动下事件模式 ptrace 可 SEIZE；④ pidfd + 真实回收见证；⑤ watchdog 域分离 + arming + ≥2 次活性 + final；⑥ seal→arm 帧→witness 摘要链。任一缺失 ⇒ **hard stop：不重试、不降级、不换机制、不扩 cap**，记 `unavailable` 与原因，交新 plan/critic。本次追加停止项：

1. G2 若 U1 域外仍 ENOSYS ⇒ stop。
2. P9 无法构造 `CLONE_UNTRACED`（clone 56 与 clone3 435 都失败）**或** `arm6_precondition` 任一子项不成立 ⇒ hard stop；已花费的 run 记 INVALID，`cp5_isolation=none`，CP-5 回落 `unproven`，须新 plan。
3. 无 seal 臂（2/4/8）出现 `rejected` ⇒ stop，分界未实现，结论降级为「gate 覆盖」。
4. arm 9/12 出现 `rejected` ⇒ stop，CP-2/CP-3 独立承载未标定。
5. arm 12 若 CP-2 仍为真（判据未含 arm-ack 引用）或连带置假其它 CP ⇒ stop。
6. arm 6 若 `kill_used=false` 或 CP-1/2/3/4/6 任一为假 ⇒ stop，CP-5 单臂未建立。
7. arm 2 若 `arm2_precondition=false` ⇒ 该 run 作废、重跑；重跑仍不满足 ⇒ stop。
8. arm 8 若 observer 以 0 退出（CP-6 为真）⇒ stop，arm 8 的置假集与契约不符。
9. 设计评审不接受 §9.2 分界（U5）⇒ stop 在标定前，改走 gate 覆盖分支。

## 14. 自检项 A1–A7

- **A1** 正文 200–460 物理行（硬上限 460）、15 节齐备、节标题唯一（口径按设计 `:348`；§0 不计入且自身 ≤40 行）。
- **A2** 载荷表 13 行（P1–P10 实际载荷，P11/P13/P14 原型开关，P12 删除），字段齐，标注无网络/无新外部依赖/MANIFEST 校验/off-tree 路径。
- **A3** 8 成员探针表两列 + fence 附着证明 + x32 位处理 + 64 位载荷声明与 i386 面整体关闭 + `RET_ERRNO(38)` 语义 + 域内不得 KILL。
- **A4** 排空五条各有时戳来源、① 的唯一权威（main.jsonl 根 exit/status + pidfd，不要求父存活）、⑤ 的作者、deadline 固定自 root exit、`kill_used`/`drain.mode` 分工、force-kill 只经 CP-5 的 `kill_used=false` 判假。
- **A5** ptrace 仅事件模式（`PTRACE_SYSCALL` 只出现在禁令句）+ 不可见项 4 条 + 8 类身份（含 ID-6b 且仅此一处）。
- **A6** CP 表 6 行、每行点名置假全集；**六条 CP 各点名一条只它假的臂（7/12/9/10/6/5），无 `unproven`**；矩阵 11 臂 + 3 门测 + G3；§9.2 21 行谓词归属表在场；§10.2 无 seal 臂判据表在场；§10.5 每格点名制品；§9.5 替代声明在场。
- **A7** 授权 4 条 + 禁止清单；Stage B BLOCKED 显式；预算 12 行全 pending；无通过态或完成态表述、pending 不得写成实测；Stage C/D 边界与仓库零写入声明在场。

## 15. Stage B BLOCKED — 执行未授权（execution not authorized）

**BLOCKED（Stage B）**：执行未授权；全部预算 `pending`；CP 未建立；`observe-run.py` 尚不存在（按 D1 在 Stage B 通过前不应存在）；pins.env 有 digest 但 kit 未授权。本文件通过 ≠ 标定通过 ≠ 完成判定 ≠ M3 完成。未决（不阻塞本计划，Stage B 实测方能定）：

- **U1**：8 成员在该 bwrap userns 内无过滤时的真实 errno（决定 G2 是否落 policy errno 分支）。**U2**：bwrap 是否保留 seccomp fd 到 exec；事件模式 ptrace 能否穿 userns/pidns。**U3**：pin 的 stripped 解释器 raw syscall 434 实跑结果。**U4**：排空 ① 的可达性（父已死时 watchdog 能否交叉核对 exit 行）；① 已钉为 observer-authored，故只剩可达性，决定 arm 1 的 CP-5 是否稳真。
- **U5**：设计评审项——① §9.2 分界（时间单调→CP-1/CP-2、活性→CP-2、spec_hash 只归 CP-1）；② CP-1 去掉 `disposition=clean`，`seal.disposition` 降为 recorded-only；③ `final.disposition↔drain.mode` 与 CP-5 的 `kill_used=false` 是否等价于设计 `:219`/`:250`；④ 设计 `:379`/`:380` 两臂不可用、由 arm 6 替代；⑤ EXITKILL 清理不被 `kill_used` 捕获（G3 只作正控）；⑥ CP-2 含 `arm_ack_ref`（设计 `:199`）；⑦ seal 摘要无编码/分隔/`line_count` 定义，§9.1a 是本计划新增的字节契约；⑧ `final.disposition` 三值域与 `drain.mode`/`kill_used` 为本计划新增字段（设计 `:258` 的处置枚举无 `clean`）；⑨ **CP-1 链构造**：设计 `:182`/`:184`/`:239` 只给「链头/内部完整性」名称，未给构造，设计 `:176` 的事件行**无**逐行哈希或 prev 字段，§9.1b 是本计划新增的字节契约。**U6**：CP-5 ②③④ 的信任残余（§9.6），独立核实需新机制。

## 决策（约束性）

**D1 [架构] 阶段与制品位置**：Stage A 只交付 `docs/research/f08-synthetic-calibration-plan.md`；Stage B 未授权不得执行；Stage C 全部原型（observer/watchdog/launch/fence-gen/probe/payloads/evaluate/tests）在 `~/.local/state/molt/work/` 的 off-tree 根内，仓库零新增；`packaging/offline/observe-run.py` 与 `tests/test_offline_observer.py` 只在 Stage B 通过后落盘；唯一例外（设计 `:382` 的 doc-contract 例外）是 `tests/test_f08_calibration_plan_doc.py`（≤60 行，仅结构断言，不编码运行期声明）。
- 约束：Stage B 通过前 `git status --short` 只允许该计划文档与该测试，运行期产物/原型/证据一律不在仓库内。验证方式：Stage C 结束时核对 `git status --short` 与 `git ls-files packaging/offline`，`run-start` 记的证据目录以 `~/.local/state/molt/work/` 开头。违反后果：越权落盘正式 observer ⇒ 回退全部 Stage C 制品并重走 plan。

**D2 [契约] fence 判定序与位宽**：bwrap 注入的裸 BPF 依次判 arch→x32 位段→8 个号，命中一律 `SECCOMP_RET_ERRNO|38`（ENOSYS，**不得用 KILL**），默认 `RET_ALLOW`；载荷必须 64 位，arch 层对非 x86_64 整体关闭，无 i386 兼容预期。
- 约束：域内 8 成员全部 ENOSYS；域外同一 probe（无 fence）每成员 errno ≠ ENOSYS 且 `Seccomp=0`；任何非 64 位可执行体在释放前被拒绝。验证方式：探针两列结果 + 三层附着证明 + 位宽前置检查记录 + BPF 反汇编确认动作是 ERRNO。违反后果：fence 判别力不可证，C2 主张失效。

**D3 [契约] scope 与排空**：`app.slice` 下 mkdir 三个 cgroup 叶（所有权委托，非 `Delegate=yes`），载荷只在 observer 就绪且 launcher 写入 `payload/cgroup.procs` 后释放；排空 = 五条有序合取 **加 `kill_used==false`**，deadline 固定自 root exit 起 5 s（任何注入不得重置）；① 的唯一权威是 main.jsonl 根的 `exit/status` 行 + observer 记录的 pidfd POLLIN（不要求评估时父存活），行缺失即假；watchdog 先等自然排空，未排空才 kill，记 `kill_used`/`drain.mode`；`final.disposition` 与 `drain.mode` 一致；force-kill 经 `kill_used=true` 使 CP-5 假。CP-5 的隔离臂为 arm 6，其 `arm6_precondition` 三条（seal 前 loss 行含存活证据且 `ts<seal.ts`、`state≠Z`、`P9_SLEEP_MS` 按实测并记入 run-start）须同时成立；前提不成立 ⇒ arm 6 INVALID、`cp5_isolation=none`、CP-5 `unproven`；②③④ 为 watchdog 单写者自报，任何制品与报告不得表述为抗篡改或独立核实。
- 约束：五条各有单一取证来源与时刻；① 必须含真实 exit/status，不得由 ECHILD 推出；CP-5 读 `final.drain` + `final.kill_used`，不得用「父已死」推断 ①。验证方式：`drain` 五字段 + 时戳 + `kill_used`/`mode` + arm 2/8 的 CP-5 假因 + arm 6 的 `kill_used=true` + run-summary 的 `arm6_precondition` 五元组与 `p9_sleep_ms`。违反后果：遏制结论不可建立，且 arm 6/8 的置假集不可判。

**D4 [契约] ptrace 只事件模式**：`PTRACE_SEIZE` + fork/vfork/clone/exec/exit + EXITKILL，一律 `PTRACE_CONT`，从不 `PTRACE_SYSCALL`；不可见项一律 null + 类型化 reason，不得反推。
- 约束：代码与文档中 `PTRACE_SYSCALL` 只出现在禁令句，无 syscall 账本行类型。验证方式：源码 grep + 主证据行类型清单。违反后果：账本语义回流，体积与 TOCTOU 失败面重现。

**D5 [契约] pidfd 与回收见证**：raw 434/424，`P_PIDFD=3`，回收三态校验；缺 434 或实施失败即硬停止；必须在 pin 的 stripped 解释器上复测，不得沿用 uv 解释器结论。
- 约束：`s1`/`/proc`-only 的存活判定不得作为回收证据。验证方式：Stage B 前置记录 `hasattr`/syscall 结果 + 每个 exit 的 (Tgid,start_ticks) 校验。违反后果：回收不可判，硬停止。

**D6 [契约] 判定层分界与六条 CP**：gate = GA/GB/GC 封闭列表且互斥（GA 作者归属；GB 除末行外可解析 + run-summary 单行完整；GC 只读 run-start/run-summary 的 run_id 与 spec_hash）；其余比较只归 CP，每个谓词只有一个归属（§9.2 21 行表）；CP-1 只判 seal 的 pre-shutdown 完整性（不读 disposition）；CP-2 判 witness final 有效（含 `final.disposition` 全函数与活性）；CP-3 判规范序列化重算 + 字节相等；CP-5 判五条 + `kill_used==false`；`complete ⇔ 门测通过 ∧ CP-1…6 ∧ loss=∅`；六条 CP 各有隔离臂（7/12/9/10/6/5），无 `unproven`。
- 约束：gate 只含三项；CP-1 不含 disposition/shutdown；CP-3 重算对象是 §9.1a 的**规范序列化字节串**（17 字节前缀、字段间单 `0x00`、末尾不补、`line_count` 按 §9.1a 唯一行数口径、64 位小写十六进制），字段缺失/`null`/越界 ⇒ CP-3 **立即为假且不得哈希**，禁止空串补齐；谓词 14 为全函数，`cleanup-unconfirmed` ⇒ CP-2 假；**CP-1 谓词 5 的 `chain_head` 是 §9.1b 的链构造而非自由函数**：`h_0=b"0"*64`；`h_i=SHA-256(b"molt-f08-chain-v1"+0x00 ‖ h_{i−1}(64 hex ASCII) ‖ 第 i 行原始字节含单个 0x0A)`；链覆盖 seal 行之前的全部行，`chain_head=h_{N_file−1}`，`N_file ≥ 2`；seal 行不计入链，其保护只是自洽（`line_count` 含 seal 行、seal 必为末行、`digest` 按五字段重算），seal-only 改写只由 CP-3 抓；数值或行数不符 ⇒ 谓词 5 假、`cp1=false`、按设计 `:182` 拒收；禁止修复、部分学分、补行、存储摘要短路。文档须冻结 V1–V5b（`h_1`/`h_2`/`seal.digest`/篡改值四组十六进制）。验证方式：§10.2 的 arm 2/4/8 `gate=pass ∧ cp1=false ∧ incomplete`、arm 9/12 `gate=pass ∧ cp_k=false`、arm 7/6/5 的单臂条件、§10.5 每格制品；V1–V4 逐值 `sha256sum` 与 `hashlib` 双路复算相等；V1 digest 配 V2 字段 ⇒ CP-3 假；缺 `line_count` 的 seal（digest=V3）⇒ CP-3 假；无前缀编码（V4）≠ V1；`printf|sha256sum` 与 `hashlib` 双路复算 V5 四组相等、V5b 的 `h_2'` ≠ `chain_head`、同一磁带改中段一行后 `cp1=false`；文档同时含 `chain_head` 定义句与 V5 值（只有值没有定义 ⇒ 不通过）。违反后果：CP 独立承载不可证，结论必须降级为 gate 覆盖并交新 plan；链头无判别力（常量函数自洽通过），CP-1 声称的内部完整性不可证，标定把中部篡改读作完整。

**D7 [门与预算] 11 臂 + 3 门测 + G3 + 预算全 pending**：矩阵每臂列完整置假集合与期望结论；无 `DEFERRED`；G1 为 `rejected-before-release`，不进 CP；G0/G2/G3 失败即硬停止；12 项预算全 `pending`，超门即停；row 12 按 11 臂 + G3 计；A1 = 正文 200–460 物理行（硬上限 460），且必须容纳 21 行谓词表、11×7 矩阵、冻结向量表；压不下 ⇒ 回 plan 裁剪，不得抬上限。
- 约束：任一臂的置假集合不得缺项；不得把 `rejected` 与 `incomplete` 混写；不得把 pending 写成实测；不得把 G3 计入 CP 结论。验证方式：矩阵表逐臂对 CP 表；预算表 12 行 `pending`；`awk 'END{print NR; exit(NR>460)}'` 的退出码即门结论（正文计数按 §0 段落起止裁剪后复算）；谓词表 `^| [0-9]+ |` 计数 21；矩阵行数 11；向量 6 组十六进制可复算。违反后果：标定结论不可采信，返工矩阵与判定器。

## 实现提示（建议性，build 可推翻）

- **H1** 分界实现：`evaluate.py` 先跑 GA/GB/GC，再把 `line_count`/末行/摘要/scope/drain/exit 交给 CP 函数；同一函数不得既写 gate 结果又写 CP 结果。GB 只解析到 `lines[-2]`；run-summary 单独按「单行完整 JSON」解析；seal/final 末行分别由 CP-1/CP-2 解析。
- **H2** arm 12 注入：在 `watchdog.bash` 的 final 写入路径按 `F08_ARM=cp2` 把 `arm_ack_ref` 写成本 run 的 `arm_ack_ref-1`（或指向不存在的行号），并在 `run-summary` 记 `arm_id`；不要在 witness 里加"这是我注入的"字段。
- **H3** arm 8 注入：observer 写完 `run-start`/`scope-attach` 后、**释放载荷之前**读 `F08_ARM=writefail`，对自身 `setrlimit(RLIMIT_FSIZE, (当前长度, 当前长度))` 并 `signal(SIGXFSZ, SIG_IGN)`，此后写得到 EFBIG；捕获后尝试封 seal（失败）并以**非 0** 退出。开关必须在主证据侧，`rlimit_armed_at < release_at` 由 observer 记、harness 复核，并进 `run-summary.injection`。
- **H4** arm 2 的 CP-5：读 `final.kill_used` 与 `final.drain.①`，不读「父是否存活」；`arm2_precondition` 为假时该 run 作废；无 seal 时 CP-2 活性映射为假并写 `liveness-unprovable`。
- **H5** 原型 ≤250 行：reason 枚举与 framing 放常量表，seal 计算保持单函数；不要为达门 minify。**H7** 文档内所有数字（91,281 stops 等）保留证据标签；11 臂/3 门测/G3 数量必须与矩阵一致，自查可 grep 行数。
- **H6** payload MANIFEST 校验放在 `launch.bash` 第一步，摘要不符直接 `rejected-before-release`。
- **H8** `kill_used`/`drain.mode`：watchdog 在 deadline 内先轮询 `populated`/`procs`；自然排空则 `kill_used=false`、`mode=clean`；否则 kill 并记 `kill_used=true`、`mode=forced-drained`；`final.disposition` 直接取 `mode`（无法确认排空取 `cleanup-unconfirmed`，CP-2 假）。不要把 EXITKILL 计入 `kill_used`。
- **H9** CP-3 重算按 §9.1a 的字节串（不是「按设计 `:184` 的固定顺序」——设计无编码），先比 `seal.digest` 再比 `final.seal_digest`，任一不等即假；不得用两个存储摘要相等短路。
- **H10** seal 写入方与 evaluate/replay 各自维护编码器，启动时都对 V1–V5b 自检，任一不符即拒绝运行（不要靠「两边同一函数」论证一致）。
- **H11** P9 子进程 fork 后由父进程记 `fork_at`（`CLOCK_MONOTONIC`），observer 的 pre-seal `containment`/`loss` 行记 `detect_at`；两者差即 fork→pre-seal 检测延迟，`P9_SLEEP_MS` 取其 + 余量；存活用 `/proc/<pid>/stat` 第 3 字段，僵尸不计。
- **H12** 链重算走**原始字节**（stream 读、不 JSON 往返）；`printf` 复算命令一律 `\0%s` 形式，别写 `\0` 后接数字（会被吞进八进制转义）。

## 风险与备选（被否决）

- **保留 v3 的 CP-1 `disposition=clean`**：否决——seal 先于 kill 写死，force-kill 改不了 seal；arm 6 会被误判 CP-1 假，CP-5 失去隔离臂。
- **保留 arm 11 / `DEFERRED`**：否决——U6 未解（`payload` 叶可能已 rmdir、`populated` 未实测），且 arm 6 已提供确定性 CP-5 单臂。**让 CP-5 只看五条、不看 `kill_used`**：否决——post-kill 五条近乎恒真，「强制清理绝不算正常清理」落空。
- **把 `final.disposition` 放进 CP-1**：否决——CP-1 只读主证据；跨制品一致性归 CP-2。**CP-3 只比两个存储摘要**：否决——退化摘要（只覆盖部分字段）仍可通过；必须重算规范字节串。
- **arm 6 用「seal 后注入 sleeper」替代**：否决——依赖 U6，不能声明确定性。**按设计 `:182` 逐字实现 gate ②③**：否决——CP-1/2/3 永不可为假；改封闭列表并在文档写明差异，设计评审不接受则降级为 gate 覆盖。
- **用伪造 D 态进程制造排空超时**：否决——无特权不可构造。**x32 不处理 / 用 libseccomp / observer 侧 prctl 装 fence**：否决（位段遗漏面、新依赖、启动路径与 S1 形状不一致）。
- **Stage C 直接在 `packaging/offline/observe-run.py` 落实现**：否决——早于设计门（`:346`/`:354`/`:386`），且把一次性原型与受 250 行硬门约束的正式实现混为一谈。
- **arm 6 保留「固定 200 ms + seal→kill 窗口」**：否决——真正要覆盖的是 fork→pre-seal 检测，Stage B 会在错误窗口上测通过而子已先退。**用 `populated>0 ∧ pid∉traced` 当存活证据**：否决——僵尸满足，改正向 `state≠Z`。
- **把编码留给实现自定**：否决——写方与重算共用编码，任何退化编码自洽通过。**用 TLV 长度前缀代替 NUL 分隔**：否决为本次默认——字段词法已排除 `0x00`，TLV 无额外收益且向量更难手算；若设计评审选定 TLV，按 U5⑦ 重出向量，不改谓词。
- **只登记 U5⑨、不钉链构造**：否决——谓词 5 仍是自由函数，与 B1 同类退化自洽，arm 7 不能声称建立 CP-1。**给事件行新增逐行 `prev`/`seal_prev` 存储字段**：否决——设计 `:176` 无此字段，新增字段属设计变更并扩大行类型面；对原始字节递推零新字段且可判别。**把 seal 行纳入链**：否决——seal 内含 `chain_head`，自指不可满足，且引入「重写 seal 修复链」路径。

## 自检

1. 每条 D 有约束、验证方式、违反后果——是（D1–D7，D 仍 7 条，仅按 v5/v6 追加条款）。
2. v5/v6 两个阻塞各有落点与可判真假：CP-3 规范序列化（§9.1a/V1–V4）、CP-1 链构造（§9.1b/V5/V5b）——是。
3. 链构造逐项可判真假：前缀字节数、初值、递推、覆盖区间、`N_file ≥ 2`、seal 行排除、三层保护的自洽边界、不符语义——是。
4. 冻结向量 V1–V5b 已双路复算（`printf|sha256sum` + `hashlib`），V5b 的 `h_2'` ≠ `chain_head`——是。
5. 21 谓词各出现一次、11×7 矩阵每格点名制品、12 预算全 `pending`、Stage B BLOCKED 显式、未使用通过态或完成态表述；残余（重算整链 + seal-only 改写）如实登记、未称抗篡改、未新增臂/制品/依赖（V5b 复用 arm 7 形态）——是。
