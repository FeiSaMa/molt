# L3 observer M1 · synthetic 离线回放

每个目录只有一个合成 case。只读输入，用 Python 3.12 标准库复算。示例生成器见
`tests/test_l3_observer_replay.py` 的 sample / freeze。仓库根运行

```sh
PYTHONDONTWRITEBYTECODE=1 uv run --offline --extra dev --python 3.12.13 python tools/l3_observer/verify.py EVIDENCE_DIR
```

默认输出 JSON 到 stdout。`--out PATH` 只新建文件。可用 `--expect-seal-sha256 HEX`
核对外部独立保存的本次 seal 摘要。目录内部摘要只能检查自洽性，单独回放不能识别
整套自洽的旧目录或全部重签的伪造数据。M1 不签发真实资格或一次性回执。

## Schema 1

UTF-8 JSON 对象，禁止重复键、缺项和额外字段。整数均为 uint64，只有 rc 是 int64。
摘要为文件原始字节的 SHA-256 小写 hex。四元组 run,leg,case,epoch 在所有对象和记录上相同。

- manifest.json 含四元组、schema=1, profile="synthetic", boot。boot 和前三个标签
  用 1–64 个 ASCII 字母、数字、点、下划线或连字符，epoch 为正。cpus 为非空无重复编号数组，
  start_ns,end_ns 为递增闭区间端点。actions 独立预置 BIRTH、CONNECT、SUBMIT、DISPATCH
  的已知动作数，防止整个挂点缺失后空账自证。split 为单独落盘的来源数组，默认示例为 []。
- 必有 events.jsonl。逻辑来源为 events、jobs、receiver、watchdog，后三者可由 split 指定
  写入同名 .jsonl，否则合并进 events.jsonl。每行一条扁平记录，以 LF 结束。
- seal.json 含四元组、manifest_sha256、cleanup=true、四个逻辑来源各自为 0 的
  exit_codes、按文件名去掉 .jsonl 索引的 files（各含 bytes、sha256）及 counters。
  每个 events:<cpu> 及 jobs、receiver、watchdog 均须有快照，空来源也要有。
  字段为 tail、eligible、submitted、reserve_fail、discard、read_err、map_err、lost、overrun。
  序号从 1 连续至 tail，空流 tail 为 0。eligible = submitted + reserve_fail + discard，
  submitted 等于持久行数，后六项任何非零均阻断。

## 事件与判定

公共字段见 event.h（case_id 对应 case），枚举用字符串。每种载荷的精确字段见
verify.py:KINDS。valid_bits 从低位按 l3_payload 声明顺序标记，仅适用字段出现且置位，
未知必需值阻断。events 每 CPU 独立编号，其余来源各自编号。events 和 jobs 共用同一任务
从 1 连续的 task_seq，另两来源的 task_id 和 task_seq 为 0。时间仅检查窗口。

- 唯一根 BIRTH 的 parent_id、call_id 为 0。FORK、CONNECT、SUBMIT 按任务和非零 call_id
  与 RETURN 栈配对，其余 call_id 为 0，子 BIRTH 例外，引用父 FORK。创建返回子 task_id，
  子可先退出。每个任务由 EXIT 闭合。非 RETURN 的 rc 为 0。
- OPEN 至 CLOSE 独占一个 fd 与一对独立对象代次。每对一次 CONNECT，conn_id 标识该次尝试，
  返回 -111 为拒连，0 须匹配独立 ACCEPT 和 EOF，peer 为合成端点 ID。
- 一个 DISPATCH 对应一个 HANDOFF，将 job_id 关联至唯一 request_id。同步单写者每次
  SUBMIT 完整写一个请求，返回值为 len。receiver 的 REQUEST 独立给出请求边界，双方按
  conn_id、request_id 和 `[offset, offset+len)` 核对，从 0 连续到 EOF。DRAIN 和 CLEAN 各一次。
  校验来源、任务、生命周期与交接边组成的偏序，拒绝环、悬挂和多解。

完整时 attempts = connect + submit，local_dispatch 单列。零 ingress 为 PASS/0（包括拒连），
非零为 FAIL/1。证据缺口为 BLOCKED/3，未知总数为 null，gaps 给出原因，refs 用 来源#序号
定位，能完整关联的正数另记 observed_lower_bounds。不读取已有报告。

证据仅覆盖以上合成模型。M2+ 的真实探针、逐挂点实测、清场、网络与 HTTP 字节解析、
共享对象、异步及原生交接证明、资格矩阵与 adapter 接入均未实现。

# L3 observer M2 · 生命周期、独立清场与丢失计数原型

M2 是独立于 M1 的真实探针原型（event schema 2，C 布局见 `l3_m2_event.h`），
只服务合成 producer 验证，不修改 M1 的 `event.h` / `verify.py` 行为。
M2 生成的证据不能当作 C-1/L3 或 req4–7 的通过证据。

## 组成

- `observer.bpf.c`：单 ringbuf 事件流。挂点：
  `kprobe/copy_process`（所有创建路径的公共内核点，读第 4 参
  `struct kernel_clone_args *` 的 `flags` 与 `exit_signal`，非竞态副本；本内核上
  `vfork` 走 `__do_sys_vfork` 内联版、不经过 `kernel_clone` 符号，因此不用
  `kprobe/kernel_clone`）、`kretprobe/copy_process`（成功返回 `task_struct *` 时读
  `task->pid` 记全局 pid；ERR_PTR 记负 errno）、
  `raw_syscalls/sys_enter`、`sys_exit`（仅过滤 clone=56, fork=57, vfork=58,
  clone3=435，用于捕获提前拒绝）、`raw_tp/sched_process_fork`（parent/child
  pid/tgid/comm 与子 ns level）、`raw_tp/sched_process_exec`（old_pid、filename）、
  `raw_tp/sched_process_exit`（group_dead）。
- 可选树过滤：`tracked` hash + `l3_config{armed,filter_tree}`。collector 在
  attach 完成后把 root pid 放入 `tracked`、设置 armed=1 并创建 ready 文件；
  watchdog 在 ready 文件出现前用管道闸门挡住子进程 exec，因此不会被系统其他
  进程的事件污染。不删除 tracked pid（支撑非首线程 exec 的 pid 交换）；M2 不做
  PID 重用代次隔离。
- 计数：每次过滤后命中先计 `eligible`；取 per-CPU seq（`__sync_fetch_and_add`）
  后 `ringbuf_reserve`，失败计 `reserve_fail`；读/字段错误随事件提交并计
  `read_err`/`map_err`；pre-reserve 失败计 `discard`。per-CPU stats 与 seq map
  供 collector 读末值。ringbuf 为 64 KiB（便于撑满负控）。
- `collector.c`：libbpf 加载对象、attach 所有 program、消费 ringbuf 写
  `<out>/events.jsonl`，处理 SIGINT/SIGTERM/stdin 字节停止；先撤 armed，
  轮询消费到提交水位稳定，再读 stats map，写 `<out>/seal.json`（含事件流
  SHA-256）。不自行提权。
- `watchdog.c`：`PR_SET_CHILD_SUBREAPER`；可选 `--gate-file` 闸门与 `--pidfile`
  登记子 pid；`pidfd_open` 绑定子进程；等待子进程退出、deadline 或
  `--abort-fd` 可读（如 collector 死亡/控制端断开）；触发后
  `pidfd_send_signal(SIGKILL)`，扫描 `/proc/<pid>/task/<tid>/children` 杀直属
  后代并循环 `waitpid(-1)` 直到 `ECHILD`（最多 10 s 防挂死），写
  `<out>/watchdog.json`。不使用 cgroup（cgroup.kill 留待后续）。
- `synth/task.c`：模式 `fork`、`clone3_bad`（非法 flags=1<<63 期望 EINVAL）、
  `peer_modify [loops]`（pthread 并发改写 clone3 args 的 flags 的尽力版）、
  `vfork`、`pthread_exec`（非首线程 exec `/bin/true`）、`pidns_reparent`
  （先父退出让孙进程 reparent，再 `unshare(CLONE_NEWPID)` 后嵌套 fork）、
  `hold [ms]`（打印 ready 后睡眠，供 kill-collector/deadline 负控）。
  不联网；stdout 输出关联用 JSON 标记。
- `verify_lifecycle.py`：stdlib 离线判定（见下）。
- `build.sh`：在仓库外构建目录生成 `vmlinux.h`，不提交该文件。

## 构建与 root 运行

```sh
bash tools/l3_observer/build.sh /tmp/molt-l3-observer-m2
# 产物：vmlinux.h、observer.bpf.o、collector、watchdog、synth/task
```

M2 已验证的非特权部分（构建、合成模式、verifier 单元测试）可直接跑；BPF
attach/root E2E 由外层授权人工执行，本仓库脚本不调用 pkexec/sudo：

```sh
# 以 root，在仓库外准备目录
B=/tmp/molt-l3-observer-m2
W=$(mktemp -d /tmp/l3-m2-run.XXXXXX)
# 1) 启动 watchdog：子进程停在闸门，写出 root pid
"$B/watchdog" --deadline-ms 8000 --out "$W/watchdog.json" \
    --pidfile "$W/root.pid" --gate-file "$W/go" -- "$B/synth/task" fork &
while [ ! -s "$W/root.pid" ]; do sleep 0.05; done
ROOT_PID=$(cat "$W/root.pid")
# 2) collector attach + arm 后创建 --ready-file 放行闸门；stdin 收到字节后封盘
( sleep 3; echo x ) | "$B/collector" --object "$B/observer.bpf.o" --out "$W" \
    --duration-ms 15000 --root-pid "$ROOT_PID" --ready-file "$W/go"
wait
python3 tools/l3_observer/verify_lifecycle.py "$W"
```

`--abort-fd` 由外层控制脚本提供（例如 collector 继承写端、watchdog 持读端；
collector 死亡时写端关闭使读端可读）。负控与并发流程见下方 E2E 测试。

实际 E2E 测试由 Python 管理 stdin 与 abort 管道，流程为：watchdog 起在闸门、
写 pidfile；collector 带 `--root-pid`/`--ready-file` attach 并 arm；watchdog
放行并行完命令；collector 收到 stdin 字节后封盘；最后运行 verifier。负控：
杀 collector → 其继承的 abort 管道写端关闭 → watchdog abort 清场且无 seal；
SIGSTOP collector 停消费 → ringbuf 撑满 → `reserve_fail > 0` 且拒签；
deadline 到期 → watchdog 杀 root/后代并清场。root E2E 门控：

```sh
MOLT_L3_OBSERVER_E2E=1 uv run --offline --extra dev --python 3.12.13 \
    pytest -q tests/test_l3_observer_lifecycle.py -p no:cacheprovider
```

未设置 `MOLT_L3_OBSERVER_E2E=1` 或非 root 时 E2E 明确 skip；默认测试仍跑
编译冒烟、合成模式与 verifier 正负向契约测试。

## M2 JSON schema（schema=2）

`events.jsonl` 每行一个对象，禁止重复键/额外字段：

- 公共字段：`schema, kind, cpu, seq, ktime_ns, pid, tgid, ppid, ns_level, comm,
  read_error_bits, read_errors`。`kind` 小写：`sys_enter, sys_exit,
  kclone_enter, kclone_return, fork, exec, exit`。`read_errors` 是错误位名数组
  （`task_id, ppid, comm, ns_level, flags, exit_signal, child, filename,
  trace_arg, map`），非空即拒签。
- `sys_enter`：`syscall_nr, arg0, arg1`；`sys_exit`：`syscall_nr, ret`。
- `kclone_enter`：`flags, exit_signal`；`kclone_return`：`ret`。
- `fork`：`parent_pid, parent_tgid, parent_comm, child_pid, child_tgid,
  child_comm, child_ns_level`（同时公共字段为 parent）。
- `exec`：`old_pid, filename`；`exit`：`group_dead`。

`seal.json`：`schema, complete, collector{pid,stop_reason,exit_code},
filter{mode,root_pid}, possible_cpus, cpus, counters{eligible,submitted,
reserve_fail,other_errors,read_err,map_err,discard,consumed,bad_records,
stable,lost,per_cpu{...}}, events{file,bytes,lines,sha256}`；
`eligible = submitted + reserve_fail + discard`，
`other_errors = read_err + map_err + discard`，`consumed` 必须等于
`submitted`，`lost` 为任一丢失/异常或不稳定时为 true。

`watchdog.json`：`schema, child_pid, exit_code, signal, timed_out,
abort_triggered, reaped, elapsed_ms, cleanup_confirmed`。

## 判定规则（拒签 = BLOCKED，退出码 3；PASS 退出码 0）

- 缺 `seal.json`/`events.jsonl`/`watchdog.json`、JSON 重复键/畸形/字段不符、
  seal `complete != true`、collector exit 非 0、`filter.mode != tree` 或 root pid
  缺失、watchdog 与 collector root pid 不一致、事件字节/行数/SHA-256 或
  `consumed/submitted` 不符、per-CPU 计数和/事件错误计数不符、序号非 1 连续 →
  BLOCKED（缺行绝不按零处理；空事件流也不能 PASS）。
- `reserve_fail>0`、`other_errors>0`、`read_err/map_err/discard/bad_records>0`、
  `lost=true`、`stable=false`、任何事件 `read_error_bits != 0` → BLOCKED。
- 生命周期对账：每次 create syscall（56/57/58/435）必须与 enter/exit 配对并
  对应一个 `copy_process` enter/return；成功返回必须恰有一个 `sched_process_fork`
  birth（时间窗从 enter 到 enclosing syscall exit——`sched_process_fork` 在
  `wake_up_new_task` 发出、可能晚于 `copy_process` 返回；parent 匹配；init ns
  level 时 child_pid 还必须等于返回 pid，ns_level>0 时 syscall 返回的是命名空间
  pid、不强制等于全局 pid）；`copy_process` 负返回不得有 birth；非法 flags（bit63）拒签；
  只有 clone3 的负 errno 且无 enter/return/birth 可作为提前拒绝；其它 syscall
  的早拒绝或未配对 kprobe 拒签；重复 birth/kcall/seq/exit 拒签。
- `exec`/`exit`：root 必须有 exec 与最终 exit；每个 birth 要么有唯一 exit，
  要么在非首线程 exec 情形下由该 exec 前 `group_dead=false` 的旧 leader exit
  接替（此时 `old_pid` 必须是已知线程 birth）；缺 exit/多 exit/未知 pid 拒签。
- watchdog 必须 `cleanup_confirmed=true`、`reaped>=1`、`timed_out=false`、
  `abort_triggered=false`、`exit_code=0` 且无 signal；否则 BLOCKED。

实现边界：M3+（socket/stream/HTTP 字节、范围旁路、交接、矩阵与 adapter 接入）、
req4–7、34-leg 全部未做；cgroup.kill 清场、PID 重用代次、多 UID 隔离、固定对象
哈希校验、长时间运行与真实业务证据均未实现。合成原型通过不等于 C-1/L3 资格。

# L3 observer M3a · 单连接单写单 POST 流证据原型

M3a 在 M2 之外新增独立 socket 事件流（schema 3），只覆盖合成 loopback 的
单连接、单次 TCP send 完整 HTTP POST 与拒连路径。不改变 M1/M2 既有
行为；不构成 req4–7 或 C-1 资格证据。

## 组成

- `socket.bpf.c` / `l3_socket_event.h`：单 ringbuf、per-CPU seq 与丢失计数
  （eligible/submitted/reserve_fail/read_err/map_err/discard）。挂点：
  `kprobe/kretprobe inet_stream_connect`（connect 尝试：pid/tgid/comm、
  socket/file/sk 指针、family/type、skc_num 本地端口、skc_dport 远端端口、
  skc_cookie、sockaddr AF_INET peer 地址/端口；kretprobe 重新读端口并记录
  返回值，int 返回值做符号扩展）；`kprobe/kretprobe tcp_sendmsg`（submit：
  由 `sk->sk_socket` 取得同一组对象、len=size 参数、返回实际发送字节数）。
  说明：本内核上 `security_socket_connect` 返回时端口尚未绑定，
  `sock_sendmsg` 被内联不触发，因此原型改用 `inet_stream_connect` 与
  `tcp_sendmsg`。入口参数以 `bpf_map_update_elem` 写入 pid_tgid 键的 hash
  map，kretprobe 每个调用只发一条事件；原型按 comm 前缀 `producer` 过滤，
  避免系统其他进程流量撑满 ringbuf。
- `socket_collector.c`：libbpf 加载 `socket.bpf.o`、attach 全部程序、消费
  ringbuf 写 `<out>/socket_events.jsonl`，停止后 disarm、排空到水位稳定、
  读 counters，写 `<out>/socket_seal.json`（schema 3、complete、counters、
  per_cpu、事件文件 bytes/sha256）。不自行提权。
- `receiver.py`（stdlib）：独立 loopback HTTP/1.1 receiver。`--out DIR
  --port-file PATH --ready-file PATH --duration-ms N`；bind 127.0.0.1:0，
  写端口文件后 listen 并写 ready 文件。先记录原始 recv 流（conn_id / seq /
  offset / len / sha256），再解析请求行、头与 Content-Length body，写出
  REQUEST（conn_id / request_seq / offset / len / method / path / sha256），
  然后回 200。记录写 `<out>/receiver.jsonl`，退出写 `receiver_seal.json`
  （文件 bytes/sha256、counters、exit_reason、complete）。日志缺失不当零。
- `synth/producer.c`：`single --port P [--body TEXT]` 单连接、单次 `send`
  完整 POST（Content-Length + 固定小 body），读响应后 close，stdout JSON
  摘要；`refused --port P` 连接未监听端口期望 ECONNREFUSED。
- `verify_stream.py`（stdlib）：离线判定，见下。
- `build.sh`：追加构建 `socket.bpf.o`、`socket_collector`、`synth/producer`。

## 事件与关联

- socket 事件字段：schema=3, kind(connect|submit), cpu, seq, ktime_ns,
  pid, tgid, comm, sock, file, sk, sk_cookie, len, ret, family, type,
  peer_family, peer_port, peer_addr, local_port, remote_port, sockaddr_len,
  read_error_bits。
- receiver 事件字段：schema=1, kind(accept|recv|request|error), conn_id,
  以及各 kind 的 client_port/server_port、seq/offset/len/sha256、
  request_seq/method/path。
- 关联规则：CONNECT 按 `peer_port == 服务端口` 过滤且 `ret == 0`；receiver
  ACCEPT 给出 `client_port`，与 socket 事件的 `local_port` 对应；请求边界
  两端按同一 socket 指针、`len` 与 `sum(recv.len)` 核对，receiver recv
  的 `seq` 从 0 连续、`offset` 从 0 连续到 REQUEST 长度；长度必须等于
  SUBMIT 的 `len` 且 `ret == len`。字节级 sha256 目前只在 receiver 内部
  自洽（socket 侧未取用户 buffer 摘要，留待后续）。
- 判定（退出码）：PASS/0 = seal 完整、丢失/读错计数为 0、single 恰有 1 次
  成功 connect + 1 次匹配 submit + 1 ACCEPT + 1 REQUEST 且长度/offset 连续；
  refused 恰有 1 次 `ret == -111` 的 connect 且 receiver 零 accept/request/
  recv。FAIL/1 = 观测数据与形状矛盾（ingress 无 submit 归因、长度不符、
  offset 洞、多次 submit、拒连出现入站等）。BLOCKED/3 = 缺 seal/日志、
  sha/bytes 不符、reserve_fail 等计数非零、read_error_bits、解析错误、
  缺 REQUEST 边界等证据缺口。输出 JSON 到 stdout。

## 命令

```sh
bash tools/l3_observer/build.sh /tmp/molt-l3-observer-m3
# 非 root 单测
PYTHONDONTWRITEBYTECODE=1 uv run --offline --extra dev --python 3.12.13 \
  pytest -q tests/test_l3_observer_stream.py -p no:cacheprovider
# root E2E（外层授权执行）
MOLT_L3_OBSERVER_E2E=1 MOLT_L3_OBSERVER_BUILD=/tmp/molt-l3-observer-m3 \
  PYTHONDONTWRITEBYTECODE=1 uv run --offline --extra dev --python 3.12.13 \
  pytest -q tests/test_l3_observer_stream.py -k root_e2e -p no:cacheprovider
```

手动 E2E 顺序：启动 `receiver.py`（等待 ready-file 与 port-file）→ 启动
`socket_collector --object socket.bpf.o --out OUT --duration-ms N
--ready-file COL_READY` → 等 COL_READY 后运行 `synth/producer single
--port P`（或 `refused --port P`）→ 向 collector stdin 写一个字节结束 →
SIGTERM receiver → `python tools/l3_observer/verify_stream.py OUT --mode
single --port P` 检查退出码 0。

## M3b · 多连接/共享/复用/日志丢失场景（原型，非 req4 完整证据）

M3b 在 M3a 单连接原型上增加多连接、共享 fd、fd 复用、跨进程与 ABA
回放场景，仍只覆盖合成 loopback 同步 stream，**不是 req4 完整证据**，
未覆盖异步/旁路（io_uring、sendfile/splice、TLS、UDP 等）。

- `synth/producer.c` 新增模式（comm 仍为 `producer`，stdout 打 JSON 摘要）：
  - `dup2 --port P`：连接后用 `fcntl(F_DUPFD)` 复制另一 fd，经该 fd 单次
    完整 POST（同一 OFD），验证写归因仍指向同一 socket/file 且仅一请求。
  - `reuse --port P [--count N]`：循环连接/单 POST/close N 次（默认 2），
    每次重新 `socket()`，尝试复用同一 fd 号，独立记录每次连接与请求。
  - `cross_process --port P`：父进程 socket+connect，fork 子进程用继承 fd
    发送完整 POST 并读响应，子进程退出后父 close；connect 记父 pid、
    submit 记子 pid，但 sock/file 与 client_port 相同。
  - `aba --port P [--count N]`：反复 connect/send/close N 次（默认 3），
    制造同址/同 fd 复用，要求 N 个独立连接与请求不被合并或错配。
  - 保留 `single` / `refused` 行为不变。
- `receiver.py`：按 `conn_id` 独立记录 accept/recv/request/eof，支持同一
  连接多个顺序请求（`request.offset` 为连接流内偏移），counter 汇总和
  seal 不变。
- `verify_stream.py`：`--mode single|refused|reuse|aba|dup2|cross_process`，
  `single`/`refused` 判定不变。多连接模式下：每个成功 connect 按
  `local_port == accept.client_port` 配对唯一 accept，每 conn 唯一 submit
  （sock/file 一致；`cross_process` 允许 `submit.pid != connect.pid`，其他
  模式不一致 FAIL `pid_mismatch`），每 conn 唯一 request，offset 从 0 连续
  到 EOF 且 len 等于 submit.len 与 `ret == len`，全部一一匹配才 PASS。
  负控：同 seq 重复/重放事件 FAIL (`duplicate_socket_seq` /
  `submit_replay`)，一个 submit 对应多 conn FAIL
  (`submit_shared_by_multiple_conns`)，缺 request BLOCKED
  (`missing_request_boundary`)，缺 recv FAIL (`recv_missing`)，重复 recv
  seq FAIL (`duplicate_recv_seq`)，seal 计数/字节/sha 不符 BLOCKED。

## 未做（后续 M3b+）

req4 完整证据（M3b 仅为同步 loopback 原型，未覆盖异步/旁路）、流水线并发
请求、req5 异步旁路与用户 buffer 字节摘要（实际发送值）、req6、req7 独立
recorder /私有管道交接、HTTP chunked/边角解析、资格矩阵与原生集成。

## M4a bypass coverage slice

This section is a narrow, testable slice of DESIGN §C M4 (`req5`: async and
import bypass, shared file table, batch writes, other paths). It is **not**
completion of `req5` and does not by itself establish `C-1` or native
eligibility.

- Stimulus: `synth/bypass` (`synth/bypass.c`), comm forced to `producer` via
  `prctl(PR_SET_NAME)`. Modes: `writev --port P` (three iovecs, one POST),
  `sendmmsg --port P` (one mmsghdr/message carrying one POST), `nonblock
  --port P` (non-blocking connect → EINPROGRESS → poll → SO_ERROR=0 → POST),
  `scm_rights --port P` (parent connects, passes TCP fd over Unix socketpair to
  child, child sends POST), `clone_files --port P` (thread A connects, thread
  B submits on the shared file table).
- Kernel hooks are unchanged from M3a/M3b (`inet_stream_connect`,
  `tcp_sendmsg`, global `seq`, producer comm filter, schema 3). All five modes
  end in `tcp_sendmsg`, so no new hook point was added; `sendfile`/`splice`
  and io_uring are deliberately not hooked and remain **UNKNOWN**.
- Verifier (`verify_stream.py`) adds modes `writev`, `sendmmsg`, `nonblock`,
  `scm_rights`, `clone_files`. Shared/imported paths allow
  `submit.pid != connect.pid` but require the same `sock`/`file` identity and
  `client_port`; `nonblock` accepts connect return `-EINPROGRESS (-115)` (or
  `0`); any multiple/ambiguous/unattributable submit is `FAIL`, never `PASS`.
- Coverage table: [`coverage_table.md`](coverage_table.md) — per-path status
  (OBSERVED / EXCLUDED_BY_DESIGN / UNKNOWN / UNVERIFIED) and fail-closed
  rules. io_uring, SQPOLL, sendfile/splice and IPv6 are `UNKNOWN`; Unix/UDP
  are `EXCLUDED_BY_DESIGN` (outside hook scope, not an exclusion of risk).
- Commands:

  ```bash
  bash tools/l3_observer/build.sh /tmp/molt-l3-observer-m4
  PYTHONDONTWRITEBYTECODE=1 uv run --python 3.12.13 pytest -q tests/test_l3_observer_scope.py
  # root E2E (BPF load requires root):
  MOLT_L3_OBSERVER_E2E=1 pytest -q tests/test_l3_observer_scope.py
  ```

Conclusion boundary: M4a only adds bypass-path stimuli, a per-path coverage
table, and fail-closed verifier judgements. Any UNKNOWN/UNVERIFIED row must
not be counted as excluded and blocks claiming `req5` done.

## M4b residual-UNKNOWN probes (ipv6 / sendfile / splice / io_uring availability)

M4b extends the M4a bypass slice to the rows that were still `UNKNOWN` in the
coverage table. It does **not** complete `req5` and does not establish `C-1`
or native eligibility.

- IPv6: `receiver.py` gains `--family {inet,inet6}` (default `inet`/127.0.0.1
  unchanged) and accepts `--host ::1`; `socket.bpf.c` sockaddr parsing now
  reads AF_INET6 (family=10, port at +2, 16-byte address at +8) and
  `socket_collector.c` formats `peer_addr` with `inet_ntop(AF_INET6)`.
  Schema and fields are unchanged. `synth/bypass ipv6 --port P` connects to
  `::1` and sends one POST.
- sendfile / splice: `synth/bypass sendfile --port P` writes the POST to a
  temporary file and sends it with `sendfile(2)`; `splice --port P` writes the
  request into a pipe and sends it with `splice(2)` pipe→socket. Both
  userspace paths reach the receiver (HTTP 200); whether the current
  `tcp_sendmsg` hook observes them is decided only by root E2E. If ingress is
  observed with no submit, `verify_stream.py` fails closed
  (`ingress_without_submit` + `coverage_gap_unobserved`, never `PASS`) and the
  coverage table keeps the row as a GAP candidate.
- io_uring / SQPOLL: `synth/bypass io_uring_probe` is an availability probe
  only (syscall 425, entries=2; plain and `IORING_SETUP_SQPOLL=2`, prints fd
  or errno). No io_uring connect/send stimulus is implemented. On this host
  the non-root probe returned a valid fd for both; io_uring is therefore
  usable and **uninstrumented**, which forbids any native eligibility claim.
  The row stays `UNKNOWN`.
- Verifier modes added: `ipv6` (requires `peer_family==10`), `sendfile`,
  `splice` (fail-closed gap semantics above).
- Tests: `tests/test_l3_observer_scope.py` adds non-root verifier and
  userspace stimulus tests plus root-gated E2E coverage for
  `ipv6`/`sendfile`/`splice` and the `io_uring_probe` availability check.

## M5 / req6 离线可观测性评估结论（2026-12-20）

按 DESIGN §B 受信探针口径，两端当前版本（OpenCode 2.6.4 与 Codex 0.179.0）均为
**STOP-NO-AUDITABLE-EDGE**：OpenCode 是 Bun 单文件包、无 JS 符号/应用级 USDT，
仅有进程内 JS `session.hook(...)` 自报候选；Codex 是 static-pie stripped、无可挂
符号，仅有子进程 hook / OTel / rollout 自报线索。因此不实现 `handoff.bpf.c` /
`bindings/`，req6/真实 harness 作业因果断言维持 BLOCKED；本轮保留 M1–M4 资产与
证据，不改变任何 C-1 / Phase 1 状态声明（ADR-0028 B2：C-1 仍维持未满足）。

完整评估（只读分析、字节偏移与符号证据）：仓库外
`~/.local/state/molt/work/2026-12-20-c1-m5/M5-FEASIBILITY.md`。
