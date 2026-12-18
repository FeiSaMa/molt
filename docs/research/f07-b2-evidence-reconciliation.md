# F07 B2 probe：证据对账

**范围**：只重建既有原始证据，不改变原始文件、判定或 admission/incumbent disposition。下述结论仅描述这份 B2 记录，不是 F03 readiness 或有效隔离结论。

## 来源完整性

**Host-local evidence 声明**：原始目录路径为 `~/.local/state/molt/work/f07-b2-probe.1ygxnX/`（`~` 为产生证据的主机 home；仅存在于该主机，不在仓库或 CI 内）。下表的 digest 是 host-local 副本的 reported digest，只能在同一主机读取副本复核，**不能从仓库内容复验**，本仓库不包含这些原始文件。`scripts/probe.py` 与 `scripts/total.py` 是产生证据的外部/历史脚本，**不在本仓库中**；其 SHA-256 只能绑定 host-local 副本（由 INDEX 校验），不能从仓库读取或复跑。

在该目录执行 `sha256sum -c INDEX.sha256`，结果 **12/12 OK**。INDEX 没有自哈希；其中包含 `scripts/probe.py` 的 SHA-256（`01dcfc7aedd805f56c6c397cb2b62b3a2c53ef28bd3e998d01a6068f72684af7`），但 probe 报告本身没有打印源码 digest。INDEX 只对所列文件作校验，不构成执行真实性证明。本文档不记录绝对 home 路径；`f07-stage-b-plan.md` 的“禁止绝对 home paths”规则作用域是 Stage B typed JSONL 证据输出，不改变本研究文档以仓库中立占位引用 host-local 目录的方式。

| 路径 | SHA-256 |
|---|---|
| `out/00-preflight.json` | `276968bf7530f79d22336e8c8062c14a3d0a575a5dccf58457346a01e92830dc` |
| `out/p1-netns.json` | `256d836693876aa24156d34d7580936f9a0e5bc4f643f8a76fca3f2e68bb23bb` |
| `out/p2-loopback.json` | `e60ccf6a1b49a9fd8e8c1c564a602ebe926112641b9efc38805f560478ecade6` |
| `out/p4c-afunix.json` | `7647c8b0163ad8e394401d669ed6fc56e0dae16833d1e8d70c23eb13bbc82740` |
| `out/p5-peercred.json` | `f320f24de2ecb673e3316ff33112c9bce4e358ff8d389d3bccf760ab7972cb18` |
| `out/p7-unauthorized.json` | `8795858503a396bc59796730ba4ef4c350cc2a4e200219b31115e273419dedc5` |
| `out/p9-teardown.json` | `382905249a71f497bd0ad2506bb2e1399d99e9bc3743db776405c2837facdf3e` |
| `out/probe.log` | `023a8ea991d77b739a68b097054efa004a8b8d681335f0b87b845269009ffba1` |
| `out/total-972.json` | `c283446478ad0c8185a3346b9904c90f92ebbb7b5a4e9fe84cc7c6d6a487c637` |
| `out/total-972.log` | `e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855` |
| `scripts/probe.py` | `01dcfc7aedd805f56c6c397cb2b62b3a2c53ef28bd3e998d01a6068f72684af7` |
| `scripts/total.py` | `7f8f95770aeeb81be2a64c11af769f11db1d9a50f6a0729f0c2dd75962aff312` |

## 探针观测值（JSON 原值）

- **P0 / `00-preflight.json` — `PASS`**：`kernel="7.3.7-zen1-1-zen"`，`python_version="3.12.13"`，`data.python="3.12.13"`，`data.py3="Python 3.14.10"`，`bwrap="bubblewrap 0.13.1"`，`data.bwrap_sha256="33516b9cd1fa6432307ad71f23765fa30604b0a8d769dac0d2ba054e85aeec83"`，`data.getcap=""`，`data.pidfd=false`，`data.nspid=true`，`data.setns=true`，`data.unshare=true`，`data.uid_map="0          0 4294967295"`，`data.gid_map="0          0 4294967295"`，sysctl `kernel/unprivileged_userns_clone="1"`、`kernel/yama/ptrace_scope="1"`、`user/max_user_namespaces="126135"`，`exit=0`，`reasons=[]`。
- **P1 / `p1-netns.json` — `PASS`**：`data.nets.A="net:[4026532292]"`、`B="net:[4026532509]"`、`S="net:[4026531833]"`；`net_owner.A="user:[4026532283]"`、`B="user:[4026532284]"`、`S="user:[4026531837]"`；user namespace A/B 分别为 `user:[4026532283]` / `user:[4026532284]`。`absA_self.peer={"gid":0,"pid":1,"uid":0}`；`absB_cross.connect_errno=111`、`absS_cross.connect_errno=111`。不同 netns inode 和 A 自连/跨域连接结果支持该探针的判定，不外推为完整域边界证明。
- **P2 / `p2-loopback.json` — `PASS-relay`**：M-C relay `lo={"errno":0,"op":"sif","rc":0}`、`tcp_self.ok=true`；mc role 的 `CapAmb/CapBnd/CapEff/CapInh/CapPrm` 均为 `["0000000000000000"]`，`NoNewPrivs=["1"]`，`lo={"errno":1,"op":"sif","rc":-1}`。`variants="not-run (H10 line budget)"`。这是 relay 对照通过，不能当作 D3 variant 测试通过。
- **P4c / `p4c-afunix.json` — `PASS`**：relay peer `{uid:0,gid:0,pid:0}` 收到 `F07B2-PONG`；监听 inode `454979`。witness 记录四个接受连接，均收 `F07B2-PING`、`n=10`，peer uid/gid 均 1000：PID 52018（`declared=false,t=0.026`）、52030（`true,0.027`）、52031（`false,0.028`）、52034（`false,0.03`）。host control peer `{uid:1000,gid:1000,pid:52023}`，`rx=""`。仅能据此描述该 witness-owned AF_UNIX relay construction；不泛化到任意 TCP。
- **P5 / `p5-peercred.json` — `PASS`**：`v_h=52030`、`r_host=52030`、`v_n=0`；`pidns.relay` 与 `pidns.v_h` 都是 `pid:[4026533150]`；relay/witness uid 为 `0/1000`。control 的 accepted peer PID 和 child getpid 都为 2，child peer PID 1；pair 的 relay accepted peer PID 0、role client peer PID 0。caps 中 role 的 `CapEff=["0000000000000000"]`、`NoNewPrivs=["1"]`；relay `CapEff=["000001ffffffffff"]`、`NoNewPrivs=["0"]`。`role_proc.ns/net.errno=13`。JSON 中保留了 namespace/map/status 细节；这些观测并不解决一般 OFD/issuer 归因。
- **P7 / `p7-unauthorized.json` — `INC`**：正向 `role_tcp.ok=true`、`host_kill.ok=true`、`role_kill1.ok=true`；负向 `kill_rhost.errno=3`，`open_nsnet.errno=13`，`setns_netA={"errno":13,"stage":"open"}`，`setns_netS={"errno":13,"stage":"open"}`，`setns_pid={"errno":13,"stage":"open"}`，`lo={"errno":1,"op":"sif","rc":-1}`。AF_UNIX：role peer `{uid:0,gid:0,pid:0}`、`rx=""`；host control peer `{uid:1000,gid:1000,pid:52023}`。PID collision 数据 `A_K=[1,2]`、`A_K_posthoc_scan=[1]`、`r_host=52030`、`hit=false`。
- **P9 / `p9-teardown.json` — `PASS`**：`procs=[]`、`ss_hits=0`、`ns_fd_hits=0`、`sockdir_removed=true`、`waitpid="ECHILD"`。这是此探针 teardown 的结果，不是 C4。

## 报告与原始数据一致性 / 明确缺口

`out/probe.log` 原文汇总为 `00-preflight PASS`、`p1-netns PASS`、`p2-loopback PASS-relay`、`p4c-afunix PASS`、`p5-peercred PASS`、`p7-unauthorized INC`、`p9-teardown PASS`；与各 JSON verdict 一致，D4 之外未见摘要把这些 verdict 改写。报告没有打印 `probe.py` 源码 digest；源码哈希只能由 INDEX 校验得到。

1. **D4 的 PASS 不是系统测量。** `total-972.json` 来自静态 `scripts/total.py` 枚举：`combinations=972`，断言 `sum=972`、`T1-T14 match`、`R8/R11=W2-UNDECIDED`、`w2 empty iff R6`；规则 counts 为 R1=324、R2=324、R3=81、R4=81、R5=81、R6=9、R7=18、R8=15、R9=9、R10=3、R11=15、R12=9、R13=3。**标签：STATIC FUNCTION ENUMERATION**（证据种类标签，不是仓库固定状态词汇；对应固定证据等级 `EXECUTED` 的静态函数枚举输出，系统隔离含义仍为 `UNVERIFIED`/非实测）。不把该结果称为系统测量，也不据此声称未测条件 PASS。
2. 外部/历史脚本 `scripts/probe.py`（不在本仓库；其 host-local 副本 SHA-256 见上表，仅由 INDEX 绑定，不能从仓库读取复跑）的 `probe.py:170` 对 `setns_*` 预期 `errno==1`（EPERM）。原始记录显示实际失败发生在打开 namespace 文件：`errno=13`（EACCES，`stage="open"`），还没有执行 setns syscall。因此此处 predicate 不可满足；probe 最终记 `INC` 是忠实的，但报告未指出 expectation mismatch。不得把 EACCES 改写成预期 EPERM，也不能称为 setns 测试。
3. **P3、P4a、P4b、P5b、P5c、P6、P8 均 NOT RUN，无 verdict。** 不把缺失视为 PASS/FAIL。
4. **D3 与 D6 INCONCLUSIVE**（固定状态词汇 `UNVERIFIED`，证据等级 `NOT-RUN`；gate 分类见 `f07-stage-b-plan.md` 的「blocker 分类」：D3 `RESIDUAL_RISK`、D6 `REQUIRED_FOR_STAGE_B`）；**B1、B3、B4 均 open**（`UNVERIFIED`；定义、gate 分类与来源引用见 `f07-stage-b-plan.md` 的「blocker 分类」）；C4 unverified（`BLOCKED-by-design`，直到另行授权的 runtime 验证）。P2 的 variant 字段也明确 `not-run`。
5. `probe.py` / `total.py` 及其 raw outputs 保持只读；没有由此文档派生新的测量结论。

## 未封存的额外运行（非独立 Verify）

以下两组没有 INDEX/seal，属 **UNSEALED provenance**（对应证据等级 `DIGEST-REPORTED`/`SELF-REPORTED`，不是独立 Verify 证据），记录哈希仅便于识别文件，**不作为独立 Verify 证据**。与上文相同，这些目录为 host-local evidence（`~` 为该主机 home），不在仓库内、不能由仓库复验：

`~/.local/state/molt/work/f07-b2-verify.ImGHfn/out/`

| 文件 | SHA-256 |
|---|---|
| `00-preflight.json` | `f8ec69a5599857cbf2df32391964c7f1aa913641c5240aa39399752e6fea354c` |
| `p1-netns.json` | `2de149cc05bd1e313f67168d7e65cb6935d59867040636914c3f941a72c4555d` |
| `p2-loopback.json` | `ab6aa1ce1d1d6d027959f332289e362570300b1dc34735fce1843349a9ba860c` |
| `p4c-afunix.json` | `b89f74597193ec4b1441e20273c00cbec09923edf3aeeba08a3f88353b96bce3` |
| `p5-peercred.json` | `ae89b0b32545eceeacb2b6c3709135fd5fba7933118001c98f981464697a49c8` |
| `p7-unauthorized.json` | `6139e7b33f32f78ac2062a321cd319d0aa73fc9c44dc4672c61b4af2910b983a` |
| `p9-teardown.json` | `14af508d4db8f28e9e30efb5bb4d59a88eb8273e1368e86d10a135efb21210fa` |

`~/.local/state/molt/work/f07-b2-verify.ImGHfn/out-run1/`

| 文件 | SHA-256 |
|---|---|
| `00-preflight.json` | `9cdf2923d804c018b07d3d68cad2d9f381ff58709217c50121251b94bc61e883` |
| `p1-netns.json` | `d445b4149f643c6bcd783080ad358629be7237d0d7d8ed0c7c8f03a6057b1eb2` |
| `p2-loopback.json` | `d95f01d4378d7027b696aaa7db42c6453891c7878a6ac3befacf5b4b14dc626e` |
| `p4c-afunix.json` | `f420bc2a2b4593f1d378940352d4ef8d913e0ba2f5f018e409d402d78292d3f1` |
| `p5-peercred.json` | `cc8364393082478e2c6b29d81f888e063eae1e1d5bc27513293fb0d755e714e0` |
| `p7-unauthorized.json` | `105245493c8476bc2ff85b9f7a40337c329f25c45dafc99cf61678d1f535a50e` |
| `p9-teardown.json` | `ffc48d8193c17a1c98ca9a34e7c3e38b6073d2c2323e5e49d816fc221e935b61` |
