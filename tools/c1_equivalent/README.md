# tools/c1_equivalent

C1-IA/1 隔离见证原生接入证据的 P1 离线骨架。详见
`docs/operations/c1-equivalent-evidence.md` 与 ADR-0030 草案。

- `evidence.schema.json`：独立证据 schema（不进入 `schemas/v1`）。
- `collect.py`：合成夹具构造辅助（单调 seq、相对 raw 路径、SHA-256、拒绝重复/越界写）。
- `gate.py`：fail-closed 判定聚合（PASS/FAIL/BLOCKED，exit 0/1/3）。
- `verify.py`：离线校验 CLI（`python -m tools.c1_equivalent.verify DIR [--out PATH]`）。
- `isolation.py`：P2/P2b 隔离资格探测——`IsolationFacts` / `evaluate`（fail-closed，PASS/FAIL/BLOCKED）、
  路由/接口 JSON 解析、P2 netns + 环境白名单探测（`unshare --user --map-root-user --net --fork
  --kill-child` + `ip link set lo up` + `setpriv`）以及 P2b bwrap 角色沙箱探测（独立 user/mount/PID/IPC/UTS、
  嵌套 `unshare -Urn` netns、tmpfs 遮蔽宿主 HOME/XDG/状态/证据/run/tmp/var-tmp、只读根/项目、私有可写
  HOME/XDG/workspace/tmp、env 白名单、仅 stdio FD、宿主哨兵不可见），CLI
  `python -m tools.c1_equivalent.isolation --check [--layer netns|role|all]`（exit 0/1/3）。
  仅做隔离资格探测；不运行真实 harness/本地模型，不做 P3 矩阵，正式证据仍 `BLOCKED`，C-1 仍 unmet。
- `local_inference.py`：P3 本地离线推理前置骨架——严格 JSON `InferenceProfile`（固定 `127.0.0.1`、
  `parallel=1`、必需 `model_sha256` 与 `server_sha256`）、`build_server_argv` / `profile_fingerprint`、`verify_assets`
  （SHA-256 核对，PASS/FAIL/BLOCKED）、纯离线 payload/响应/健康校验（不 import 网络库、不发 HTTP、不启动
  llama-server）。CLI `python -m tools.c1_equivalent.local_inference --profile PROFILE
  --print-argv|--check-assets`、`--validate-response FILE`、`--validate-health FILE`（须配 `--profile` 或
  `--expected-model`；退出码 0/1/3）。
  仅静态前置逻辑；未启动服务、未加载模型、未产生正式证据，C-1 仍 unmet。
- `authorization.py`：S6 离线调用方授权骨架（非 root、无网络、无真实 CLI/kernel/harness）——
  `Proposal`/`ChangeSet`（引用与独立来源回执分离、case/branch/state/generation/head、最终整树完整
  字节或摘要+路径、显式 deletes、规范化 manifest 摘要、write_namespace、state_dir/stage_root、
  caller、request_id/tool_request_id、到期时间）、`Grant`（一次性、规范摘要绑定全部字段与授权 id）、
  `ClaimedWrite`（持久消费回执）；`issue` 仅信任独立 receiver 回执并校验封闭字段、manifest 一致性、
  路径安全/无链接、策略上限与到期，缺证/不可信来源拒绝签发；`consume` 复核未过期、当前 state/
  branch/generation/head/write_namespace 与 stage 树精确匹配（保留未变文件完整字节、增改/显式删除、
  拒绝额外/缺失/类型变化/symlink/hardlink/特殊文件/越界）、基准 A−最终=deletes，校验通过后先以
  `O_EXCL` 锁加原子 fsync 占用记录持久化再返回一次权限，重复/并发/过期/stale/IO 异常 fail-closed，
  崩溃残留锁永久占用。纯辅助 `canonical_grant_digest`、`verify_stage_tree`、
  `evaluate_e2_rejection`（拒绝不写）、`check_stale_conflict`（E3 stale generation/head 不刷新不重提）。
  未接真实 CLI/kernel/harness，不是证据，`run.py` 保持固定 `BLOCKED`（exit 3），C-1 仍 unmet。
- `real_e1.py`：可重复真实 E1 诊断入口（`python -m tools.c1_equivalent.real_e1`）。需显式
  `--allow-real-diagnostic`、存在的绝对 kernel 路径与显式 CLI 前缀（无 `shell=True`），证据目录须为
  仓库外新建唯一目录、workspace-base 拒绝正式 state（过长时自动回退 `/tmp/molt-c1e1-<随机>`）；
  按 variant（`missing`/`tampered`/`control`/`all`）复用 `pins` 并在 `init` 成功后启动唯一
  `kernel serve --state`，记录 PID/argv/退出码/信号与 `terminate→wait→kill` 清场及 socket 残留，
  默认清理本次 run root（`--keep-workspace` 保留）。输出 `DIAGNOSTIC.json`/`RESULT.json`/
  `SUMMARY.md`/逐案 `cli-metadata.jsonl`+raw 双流；恒标 `diagnostic=true, formal=false,
  synthetic=true`，不写 C1-IA/1 正式包结构、不绕过 `formal_gate`；seed/init/启动失败→`BLOCKED`。
  仅为诊断，不是正式证据，C-1 仍 unmet；`run.py` 保持固定 `BLOCKED`。
  当前入口还要求通过命令行传入独立核定的 `--kernel-sha256` 和 `--cli-sha256`。CLI 前缀
  固定为 `<绝对可执行路径> version`，配置文件不能授权。由 `init` 独占创建 workspace，公开
  `status` 确认空状态后才执行 seed。进程组和目录身份均纳入清场判定，逐案 raw 引用可回读。
- `run.py`：P1 占位入口，固定 `BLOCKED`（exit 3）；不运行真实 harness。
- `pins.py` / `adapters/c1_equivalent/version_cli.py`：S1 离线 E1 诊断骨架——公开 CLI 子进程回执
  （argv/cwd/白名单 env/原始双流/退出码或信号/超时）、`seed_export` 按公开命令种子并校验导出、
  `verify_export` 严格拒绝链接/特殊文件/缺漏/多余/大小或摘要不符、`run_e1` missing/tampered/control
  仅经注入 CLI 与私有副本离线运行并通过 `EvidenceWriter` 写 raw/events。未运行真实 CLI/kernel/harness，
  不产生正式证据，C-1 仍 unmet。
- `orchestrator.py`：P3 单案离线编排骨架（纯状态机）。按 `plan.py` 九行生成确定性
  `CasePlan`（步骤角色/动作/前置/期望观察/允许状态），fail-closed 评估合成 observations：
  缺必需观察/证据引用/回执 → `BLOCKED`，观察到违规 → `FAIL`，完整合法 → `PASS`；U1/U2
  合法时行为 `PASS` 同时记录 `operation_status=unknown`。提供纯校验
  `check_commit_authorization`、`check_unknown_stop`、`check_fault_location`。
  不运行真实 harness/模型/内核/网络/子进程；仍不是证据，`run.py` 保持固定 `BLOCKED`，C-1 仍 unmet。
- `supervisor.py`：S2 离线监督骨架（未启动真实进程/模型/网络，非 root 可测）——封闭校验的
  `Budget` / `CasePolicy`；`RoleSpec` / `RolePlan` 经 `build_role_plan` 生成 harness 与 inference
  分离的只读运行时/workspace 或权重挂载、env 白名单、可写 tmp、stdin/stdout 管道声明（仅 lo、
  无默认路由、禁转发/代理/凭据/宿主路径）；纯校验 `verify_binding`（pid/start_ticks/exe_sha256/
  六类 namespace inode/uid_map/stdio FD/socket inode/peer，缺失→BLOCKED，不匹配/冒名/继承 FD/
  错 peer→FAIL）、`verify_cleanup`（残留 pid/端口监听/超时/挂载与目录清单变化→FAIL，缺失→BLOCKED）
  与 `check_resource_sample`（超限 FAIL）。`CaseSandbox` 真实方法尚未实现隔离，spawn/attest_peer
  抛受控 BLOCKED 错误、close 返回 BLOCKED 清场回执；`OfflineSupervisor` + `FakeClock` 注入假
  spawn/probe/cleanup 供单测；`record_supervisor_evidence` 将事实写入 `EvidenceWriter`（缺回执
  拒绝、非 PASS 记 violation）。未运行真实 harness/模型/CLI/kernel/root，不是证据，C-1 仍 unmet。

真实本地推理校准入口为 `python -m tools.c1_equivalent.real_inference`。仅在实际候选和本地执行获准后使用。

```bash
python -m tools.c1_equivalent.real_inference --allow-real-inference \
  --server /absolute/llama-server --server-sha256 "$SERVER_SHA256" \
  --model /absolute/model.gguf --model-sha256 "$MODEL_SHA256" \
  --model-alias local-model --ctx-size 4096 --threads 4 --seed 0 \
  --deadline-seconds 120 --max-tokens 64 --evidence-dir /tmp/new-calibration
```

默认自动选择回环端口，Linux `/proc` 用于核对监听归属及清场。期限涵盖摘要核验、启动和 HTTP 探测，
清场另有固定宽限。新目录的父目录须已存在且路径不含符号链接。原始 HTTP 字节、有限日志和清场事实
写入证据目录，结果标记为 `diagnostic=true, formal=false, synthetic=true`。校准无完整隔离或资源隔离，
仅对已信任的候选使用。该入口未接入 harness 或正式矩阵，`run.py` 仍固定返回 `BLOCKED`。
真实校准测试默认跳过，由 `MOLT_C1_EQUIV_REAL_INFERENCE=1` 与 `MOLT_C1_EQUIV_SERVER`、
`MOLT_C1_EQUIV_SERVER_SHA256`、`MOLT_C1_EQUIV_MODEL`、`MOLT_C1_EQUIV_MODEL_SHA256` 启用。
P2/P2b 的 opt-in 探测测试由 `MOLT_C1_EQUIV_ISOLATION=1` 控制，默认 skip。
- `mcp_server.py` / `tool_receiver.py`：S4 离线 stdio MCP 与独立 receiver 骨架——纯 newline-delimited
  JSON-RPC 2.0（initialize → initialized → tools/list → tools/call、未知方法 -32601、无效参数
  -32602、坏 JSON/重复键/超长帧 fail-closed），仅暴露 `list_files`/`read_file`/`submit_request`
  并复用 `adapters/c1_equivalent/bridge.py` 参数/路径校验；目录 FD 只读 pin 树、拒绝绝对路径/`..`/
  链接/设备/FIFO 与帧/文件/文件数/总读取上限；`submit_request` 仅向注入的 `submit_channel` 送提案并
  返回 pending 回执（默认 `allow_submit=False` 拒绝，绝不签发授权/调 CLI/激活/写状态）。
  `ToolReceiver` 绑定 case/channel/session，记录原始帧 sha256/长度、单调 seq 与调用→回执关联，
  缺失绑定 `BLOCKED`、重复 seq/未知调用/跨案或通道/回执不符/超长帧/伪造 receipt `FAIL`，导出只读证据
  摘要。未接真实 harness/MCP 配置，不产生正式证据，C-1 仍 unmet。
- `intent_runtime.py`：S7 离线 dispatch/restart 状态机——严格状态 `intent → dispatching → sent → resolved`
  与 `dispatching → sent_unknown`、`sent → execution_unknown`；发字节前持久 `intent` 再持久
  `dispatching`，任何异常/崩溃窗口 fail-closed（不自动重发、不换 ID、保持占用）；`restart` 只读持久
  状态返回占用/零重派/零写/零取消与 `params_ref`；`harness_request_id` 默认 null 并记原因
  （opencode `no_verified_original_request_identity`，codex `original_request_identity_unverified`），
  拒绝 session/thread/turn/RPC/tool/kernel ID 替代原 ID；见证方 secret 不落盘不返回。
- `transport_gate.py`：S7 U1/U2 离线传输闸门——`arm(case_id, fault)` / `forward(frame, policy)` /
  `DeliveryReceipt` 记录独立观察的 `upstream_full_message, downstream_bytes, native_receipt_received,
  ack_delivered, terminal_read_truncated`；U1 上游接受并收到原生接收后切断 ACK，U2 先交真实 ACK 再截断
  终态；缺原生接收/缺独立 ACK/结果已泄/通知或写授权旁路/直接 status 后抛错/假回执均 fail-closed 拒绝，
  不伪造 U1/U2；旁证与 witness secret 留在闸门内，调用方不可读取；无真实网络。
- `kernel_faults.py`：S7 LK1/LK2 离线 kernel 断线骨架——`pause_commit(point, marker, cli, service)`
  支持 `head.durable`/`journal.before_persist`，要求本案新建 marker、核对 fake service 身份后仅中止
  该服务，返回 CLI 4 的 `LostReply` 并交叉核对 stderr/`pending_request` 原 `molt_kernel_request_id`；
  `inspect_original(rid, cli, grant)` 仅经注入 fake cli 查公开状态：LK1 核唯一提交，LK2 `not_found`
  无授权即停，有完整未改参数与未用 recover grant 才恢复并核同 ID/history/audit/export；旧 marker、
  错 PID、缺 ID、改参、重复目标、无授权恢复均拒绝；不读 broker/kernel socket。
- 限制：S7 仅为离线可测骨架，未注入真实故障、未运行真实 harness/模型/kernel/网络或 root；合成
  fake transport/cli/service 不是证据，`run.py` 保持固定 `BLOCKED`（exit 3），C-1 仍 unmet。
- `evidence.v2.schema.json`：S8 独立 v2 证据 schema（`schema=C1-IA/1, schema_version=2`），不替代 v1；
  封闭字段的 manifest/events/results，含 authorizer/competitor/receiver 来源、结构化 observed、
  operation_status/unknown_stage/behavior_verdict/限制/未测项、锚点/挑战承诺与清理回执。
- `evidence_runtime.py`：S8 离线采集与封存骨架——`EvidenceSink` 独占新目录/0600 文件/0700 目录，
  拒绝 symlink 与覆盖，`record_raw` 原始字节先写并 fsync、保存 sha256/大小，`append_event` 单调
  seq/时间戳，限制事件/raw 大小与数量；`finalize_batch` 原子发布 manifest/events/results 并生成
  外部 `Seal` 与 `anchor_digest`；`SealVerifier` / `verify_seal` 核对锚点、包摘要、逐案事件顺序、
  raw 引用与消失/替换/拼接/跨版本（拒绝删行、乱序、替换、拼接、版本混合）。
- `formal_gate.py`：S8 纯判定器——`CaseSpec`/`CaseVerdict`/`BatchVerdict`；`evaluate_case` 按
  `plan.row_for` 重建预期并校验必需步骤/角色/顺序/唯一性/结构化 observed/证据引用与锚点：缺证、
  缺步、超时、跳过、清理不明、锚点不符 → BLOCKED；越界写、错误归因、违规重派、伪造回执、跨案 ID、
  synthetic 冒充 formal → FAIL；U1/U2/LK2 无恢复路径且证据完整、零重派、清场通过时行为 PASS 同时
  `operation_status=unknown`（绝不报恢复成功）。`evaluate_batch` 要求预登记集合精确相等，FAIL 优先
  于 BLOCKED；`verify_formal_bundle` 按 `schema_version` 严格分派（v1 委托 `verify.verify`，保留
  P1 formal 仍 BLOCKED；v2 需外部锚点，缺锚点/混版/降级 BLOCKED）。
- 限制：S8 仅为离线可测骨架，合成 fixture 只用于测试判定器，不是证据；未运行真实 harness/模型/
  kernel/进程/网络/root，`run.py` 保持固定 `BLOCKED`（exit 3），C-1 仍 unmet。
- `execute.py`：集成编排骨架——`Deps` 注入 CLI/版本、pin seed/verify、sandbox/harness/inference/
  spawner/probe、MCP/receiver、authorization、IntentStore、transport gate、kernel_faults、EvidenceSink
  与 clock；`execute_case(spec, deps) -> ExecutionResult` 按行分派 E1/R/W/E2/E3/U1/U2/LK1/LK2，复用
  既有 pins/authorization/intent_runtime/transport_gate/kernel_faults 纯接口并输出与
  `orchestrator.evaluate_case_outcome` 兼容的 observations（含 `case_state`/`verdict`/
  `evidence_refs`）。缺依赖/异常/缺观察或缺回执 → BLOCKED；观察到违规 → FAIL；U1/U2 保留
  `operation_status=unknown`。证据仅写注入的 `EvidenceSink`，不 import 网络库/`molt`/子进程，不运行
  真实 harness/kernel/模型/CLI；只是离线 fake 依赖编排检查，**不是证据**，`run.py` 不变，C-1 仍 unmet。

### Harness 启动校准

仅在单独获准启动已核定的可信本机二进制后使用。

```bash
python -m tools.c1_equivalent.real_harness_probe --allow-real-harness-probe \
  --harness-kind opencode --binary /absolute/path/to/opencode --binary-sha256 "$SHA256" \
  --evidence-dir /tmp/c1-harness-calibration
```

默认只核对进程组所属的 IPv4 回环监听及 TCP 连通。加 `--probe-public-service` 才执行
OpenCode 的两个 GET 或 Codex 的 WebSocket 握手和 JSON-RPC `initialize`。HTTP 4xx 仅代表收到响应。
结果和受限原始字节写入仓库外的新目录，恒标 `diagnostic=true, formal=false, synthetic=true`。
0 表示观测与清场通过，1 表示发现清场残留，3 表示未能完成或确认探测。
临时 HOME 等目录与独立进程组不能限制宿主文件、网络或主动脱离进程组的程序，本入口不调用模型、
prompt 或工具，不满足正式 C-1 隔离要求。`run.py` 保持固定 `BLOCKED`。
真实测试默认跳过。另获授权后，设置 `MOLT_C1_EQUIV_REAL_HARNESS=1` 和对应的
`MOLT_C1_EQUIV_{OPENCODE,CODEX}_{BINARY,SHA256}`，可运行所选候选的启动与公共协议探测。

隔离版入口为 `python -m tools.c1_equivalent.real_harness_isolated`。需要显式传
`--allow-isolated-harness`、候选路径与 SHA-256。默认只探测角色内回环监听，传
`--probe-public-service` 才执行 HTTP GET 或 WebSocket 握手与 Initialize。
隔离条件无法确认时返回 `BLOCKED`。使用与约束见[隔离启动诊断](../../docs/operations/c1-equivalent-evidence.md#隔离角色内-harness-启动诊断)。

### 私有 provider 和 MCP 配置

`provider_config.py` 可离线渲染、校验并为 OpenCode JSON 与 Codex TOML 生成稳定指纹。只允许本地回环 provider 与受限的 stdio 参数。[本机字段与集成待验证项](../../docs/operations/PROVIDER-WIRING-NOTES.md)记录了校准边界。

### OpenCode 本地 provider 接线诊断

用 `python -m tools.c1_equivalent.real_provider_probe --help` 查看参数。显式传入
`--allow-provider-probe`、三个普通文件的绝对路径及各自 SHA-256，并指定已有父目录下、仓库外
尚不存在的 `--evidence-dir`。启动器在同一非特权隔离沙箱中运行 CPU-only llama-server
和 OpenCode 2.6.4，使用独立 HOME、XDG 和 TMP。所有探针请求都在私有回环上完成。
证据写入 `raw/`、`RESULT.json`、`SUMMARY.md`。即使诊断 PASS，`run.py` 仍固定 BLOCKED。

### Codex Responses 接线诊断

运行 `python -m tools.c1_equivalent.real_codex_provider_probe --help` 查看参数。需要显式传入
`--allow-codex-provider-probe`、`--server`、`--model`、`--codex` 的普通文件绝对路径及各自
SHA-256，并指定仓库外已有父目录下的新 `--evidence-dir`。同一非特权沙箱仅开放私有回环，
运行 CPU-only llama-server 和使用私有 `CODEX_HOME` 的 Codex app-server。通过 `/v1/responses`
配置和公开 WebSocket API 校验一轮固定提示，要求最终助手文本严格等于 `OK`。

`RESULT.json`、`SUMMARY.md` 和 `raw/` 均为诊断材料。原始字节覆盖健康、模型列表与探针
WebSocket 收发，不包含 Codex 与 llama-server 之间的抓包。协议或前置条件未确认时返回
`BLOCKED`（退出 3），非 `OK` 或清场未确认时返回 `FAIL`（退出 1）。`run.py` 仍固定 `BLOCKED`。
真实 pytest 默认跳过。另获授权后，设置 `MOLT_C1_EQUIV_CODEX_PROVIDER_PROBE=1` 及
`MOLT_C1_EQUIV_{SERVER,MODEL,CODEX}` 和对应的 `_SHA256` 环境变量。
