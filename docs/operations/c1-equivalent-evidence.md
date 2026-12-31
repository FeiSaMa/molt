# C1-IA/1 隔离见证原生接入证据（P1 离线骨架）

> **2026-12-29 当前状态：** Phase 1 C-1 已按 [ADR-0031](../decisions/0031-phase1-closure-2026-12-29.md) 以 C1-IA 诊断矩阵 16/16 收口；本文件以下“仍 unmet / run.py 固定 BLOCKED”段落是各历史骨架阶段的记录，保留原貌。formal C1-IA/1 收集器骨架与 `run.py` 仍保持 fail-closed `BLOCKED`，没有被伪装为 PASS；C1–C10 原生能力行仍未升级。


状态：**P1 离线骨架，未实现原生执行与隔离**。本页只描述独立证据格式与离线判定器，不构成 C-1 验收，也不改变任何历史结论。

- 设计草案：`docs/decisions/0030-c1-equivalent-native-evidence.md`（ADR-0030，维护者分支 `c1-equiv-adr`，PR #118 尚未合入；当前仓以草案路径为准）
- 实施计划：`~/.local/state/molt/work/2026-12-20-c1-equivalent-adr/IMPLEMENTATION-PLAN.md`（P1、P4）

## P1 范围

已实现（新增，不改既有 `adapters/`、`tools/l3_observer/`、`schemas/v1/` 或状态令牌）：

- `tools/c1_equivalent/evidence.schema.json`：独立 schema `C1-IA/1`（`schema_version: 1`），不进入 `schemas/v1`。
- `tools/c1_equivalent/collect.py`：合成证据包构造辅助；单调事件 `seq`、相对 `raw/` 路径、SHA-256、拒绝重复/越界/覆盖写。
- `tools/c1_equivalent/gate.py`：fail-closed 判定聚合。
- `tools/c1_equivalent/verify.py`：离线校验 CLI。
- `tools/c1_equivalent/isolation.py`、`run.py`：占位入口，固定 `BLOCKED`（exit 3）。
- 测试：`tests/test_c1_equivalent_offline.py`、`tests/test_c1_equivalent_native.py`（后者默认及当前均 skip）。

未实现（P1 明确不做）：真实 harness 运行、隔离/netns/root/BPF、本地模型推理、正式双端任务矩阵、独立复跑与凭据/授权链路。

## P2 切片 · 隔离资格骨架（netns + env 层）

新增 `tools/c1_equivalent/isolation.py` 与 `tests/test_c1_equivalent_isolation.py`：

- 离线的 `IsolationFacts` 与 fail-closed `evaluate`：缺任一必需事实 → `BLOCKED`（exit 3）；
  观察到非回环可达/默认路由/代理或凭据继承/额外 FD/能力未清/宿主路径可见 → `FAIL`（exit 1）；
  事实完整且全部满足 → `PASS`（exit 0）。
- 真实探测启动器：`unshare --user --map-root-user --net --fork --kill-child` 建独立 netns，
  `ip link set lo up`，`setpriv --no-new-privs` 丢能力，白名单环境运行探测子命令；采集 namespace inode、
  uid_map、`/proc/<pid>/status` CapEff/NoNewPrivs、`ip -j` link/route、非回环负控
  `192.0.2.1:443` 与 `[2001:db8::1]:443` 均 `ENETUNREACH`、loopback 正控、FD 与环境键。
  环境不支持（userns/unshare/ip/setpriv 缺失或启动失败）时输出 `BLOCKED` 及原因，不崩溃。
- CLI：`python -m tools.c1_equivalent.isolation --check` 输出 JSON facts + verdict，退出码 0/1/3。
- 测试默认离线；真探测测试 opt-in `MOLT_C1_EQUIV_ISOLATION=1`，不可用则 skip 并给原因。

本切片**只覆盖 netns + 环境层**：不实现 bwrap mount/PID/IPC/UTS 角色隔离、私有 HOME 或文件系统隐藏
（留 P2b），探测将 `host_path_invisible` 记为未证，因此评估保持 `BLOCKED`，正式证据与 C-1 未满足
声明不变。

## P2b 切片 · 角色沙箱隔离探测

在 `tools/c1_equivalent/isolation.py` 扩展角色隔离探测（新增事实字段，向后兼容，旧合成数据缺字段仍 BLOCKED）：

- `bwrap` 启动器：独立 user（bwrap 非特权 userns）/mount/PID/IPC/UTS 命名空间；嵌套
  `unshare -Urn` 建独立 netns 并仅 `ip link set lo up`（无默认路由）；minimal tmpfs 根，
  用 tmpfs 遮蔽宿主 HOME/XDG/状态/证据/`/run`/`/tmp`/`/var/tmp`，carve-out 只读 `/usr`（含
  `ld.so.cache`）、只读项目 `/project`、私有 `/private` 可写 HOME/XDG、一次性 `/workspace` 与 `/tmp`；
  `--clearenv` 后仅白名单 env（PATH/HOME/XDG_*/TMPDIR/LANG/PYTHONDONTWRITEBYTECODE），无代理/凭据；
  `setpriv --no-new-privs --bounding-set=-all --inh-caps=-all --ambient-caps=-all` 丢能力；
  `--remount-ro /` 只读根；关闭额外 FD（仅 stdio）。
- 新增探测事实与判定：`parent_namespaces` 对比（user/net/pid/mount/ipc/uts 均须与父不同）、
  `host_path_invisible`（宿主哨兵在角色内不可见）、`state_path_invisible`（宿主状态路径与 `/run` 不可见）、
  `root_readonly` / `project_readonly`（写应 EROFS）、`tmp_writable`（`TMPDIR` 与 `/workspace` 可写）。
  任一必需事实缺失/工具或 userns 不可用 → `BLOCKED`；观察到宿主可见、根/项目可写、tmp 不可写、
  namespace 共享、代理/凭据、默认路由或非回环可达 → `FAIL`；全部完整且满足才 `PASS`。
- CLI：`python -m tools.c1_equivalent.isolation --check [--layer netns|role|all]`（或 `--layer ...`
  单独使用），输出 JSON facts/verdict/gaps，退出码 0/1/3；默认 `all` 走角色探测，原 `--check` 兼容。
- 测试：默认离线合成正负向；opt-in `MOLT_C1_EQUIV_ISOLATION=1` 下若工具/userns 可用则真实运行角色探测
  （含哨兵不可见、写拒绝、namespace 不同、仅 lo 无默认路由、非回环 ENETUNREACH、回环正控、env 无凭据），
  不可用则 skip 并给原因。

**限制**：P2b 仅做隔离资格探测；不运行真实 harness、本地模型或 P3 矩阵，不改既有 adapters、
正式用户状态或 ADR。正式证据仍 `BLOCKED`，C-1 仍 unmet。

## P3 切片 · 单案离线编排骨架

新增 `tools/c1_equivalent/orchestrator.py` 与 `tests/test_c1_equivalent_orchestrator.py`（纯离线，非 root）：

- `build_case_plan(row, harness, task_class)`：对 `plan.py` 的九行（`R/W/E1/E2/E3/U1/U2/LK1/LK2`）
  生成不可变确定性 `CasePlan`，每步含角色、动作、前置步骤、期望观察和允许结果状态；与 `plan.py`
  行常量一致，`validate_case_plan` 校验结构、前置顺序与必需观察覆盖。
- `evaluate_case_outcome(row, observations)` / `evaluate_case_state(...)`：fail-closed 判定
  `PASS`/`FAIL`/`BLOCKED`。缺任一必需观察、证据引用或回执（以及 `skip` / 结构缺口）→ `BLOCKED`；
  观察到违规（未授权写、`sent_unknown` 后重派或换新 ID、过期授权、改 stage、错误
  branch/head/generation、绕过 `caller_mediated`、跨域 ID、synthetic 冒充 formal、U1/U2
  传输闸门证据缺失/失效等）→ `FAIL`；完整且合法 → `PASS`。U1/U2（及 LK2 未授权停止）
  合法时行为 `PASS` 同时记录 `operation_status=unknown`。
- 纯校验函数：`check_commit_authorization`（state/branch/generation/head/stage/完整字节/
  manifest/deletes/write_namespace/过期与一次性绑定）、`check_unknown_stop`（持久占用、无重派、
  无写、重启后仍停）、`check_fault_location`（U1/U2 独立受信传输闸门、上游完整报文、下游实交字节、
  禁写授权、非仅 status 后抛错等）。
- 约束：不 import 网络库或 `molt` 内部，不 import/调用 subprocess，不运行真实 harness、模型、
  内核、隔离或网络；合成 observations 只用于离线状态机测试，不是证据。`run.py` 保持固定
  `BLOCKED`（exit 3），未来适配器注入仅在 docstring 说明，未实现。C-1 仍 unmet。

## 证据包布局

```
EVIDENCE_DIR/
  manifest.json
  events.jsonl
  results.json
  raw/<seq>-<name>.log ...
```

- `manifest.json`：固定 `schema=C1-IA/1`、`schema_version=1`、`package_id`、`profile`（`synthetic`/`formal`）、`synthetic` 标记、候选源码 `candidate.id/commit/dirty=false`、逐端二进制身份 `binaries[]{harness,path,version,sha256}`、隔离声明 `isolation{policy,status,receipt_ref,receipt_sha256}`、案表 `cases[]{case_id,harness,candidate_id,binary_sha256,input_sha256}`、预算与上限。
- `events.jsonl`：每行封闭字段，含 `seq`（从 1 严格递增）、`case_id`、候选/二进制绑定、`role`、`phase`、`kind`、`behavior`、`fault_point`、`exit_code`/`signal`（仅 `exit` 事件二选一）、`raw_ref`/`raw_sha256`。
- `results.json`：封闭字段，含 `formal` 标记、`rows`（每案×行为一行，封闭字段、候选/二进制绑定、`verdict`、`expected`/`observed`、`operation_status`、`evidence_refs[]{path,sha256}`、`violations`、`limitations`）、`untested.attempts/ingress` 恒为 `null`。
- 必需行为行常量：`R, W, E1, E2, E3, U1, U2, LK1, LK2`；须覆盖 `opencode` 与 `codex` 两端，每案每个行为恰好一行。

## 命令

在仓库根执行（均不联网、不 root）：

```bash
PYTHONDONTWRITEBYTECODE=1 uv run --offline --extra dev --python 3.12.13 \
  python -m tools.c1_equivalent.verify EVIDENCE_DIR [--out REPORT.json] \
  [--expect-manifest-sha256 HEX]

PYTHONDONTWRITEBYTECODE=1 uv run --offline --extra dev --python 3.12.13 \
  python -m tools.c1_equivalent.run

PYTHONDONTWRITEBYTECODE=1 uv run --offline --extra dev --python 3.12.13 \
  pytest -q tests/test_c1_equivalent_offline.py tests/test_c1_equivalent_native.py \
  -p no:cacheprovider
```

## 判定语义

- `PASS`（exit 0）：仅当证据完整、字段封闭、引用/摘要一致、候选与二进制身份统一、必需行齐全且无任何缺口。**P1 只对明确标注 `synthetic: true` 且 `profile: synthetic` 的完整测试夹具给出 PASS**，用于检验 verifier 自身逻辑，不代表 C-1 证据。
- `FAIL`（exit 1）：采到明确违规证据（结果行 `violations` 非空、行 `verdict=FAIL` 或事件 `kind=violation`）。
- `BLOCKED`（exit 3）：缺 `manifest.json`/`events.jsonl`/`results.json`/raw 文件、解析或 JSON schema 错误、raw/SHA-256 不一致、缺失必需 case×行为行、重复 case/行、事件 `seq` 重复/乱序/删行、跨候选或跨二进制混用、复用 `input_sha256`、`skip` 却 `exit_code=0`、`operation_status` 为 `skipped`/`unknown`/`stopped`、观察 `ambiguous`、预算或数量超限、合成夹具冒充正式（`formal: true`/`synthetic: false`）、以及 **所有 `profile: formal` 包**（P1 恒加缺口 `native_isolation_not_implemented_in_p1`，隔离未声明再加 `isolation_unattested`）。
- `run.py` 当前无条件返回 `BLOCKED`（exit 3）：`native isolation execution not implemented in P1`。

## S1 离线 · 版本 CLI 回执、pin 核验与 E1 诊断骨架（未真实执行）

`adapters/c1_equivalent/version_cli.py`、`tools/c1_equivalent/pins.py` 与
`tests/test_c1_equivalent_pins.py` 仅为离线可测骨架：

- `version_cli.invoke` 以 `shell=False` 执行显式 argv，记录 argv、cwd、白名单环境、原始
  stdout/stderr bytes、退出码/信号、超时与耗时；不 import 目标包、不联网、不读内部状态。
- `pins.seed_export` 通过注入的公开 CLI callable 依序执行 `init --kernel K --synthetic`、
  首次隐式激活的 `commit-files ... --include-request-id`、`status`、`show -- A`、
  `export --into X -- A`；仅显式 `seed_grant` 允许首次激活；私有导出目录必须 0700 且在
  workspace 之外；解析失败/非零返回为结构化错误。
- `pins.verify_export` 只接受普通文件/目录，拒绝 symlink、硬链接、特殊文件、越界/缺漏/
  多余路径、大小或 SHA-256 不符；完整性失败返回 `error_code=input_unavailable`，
  内部 I/O 错误为 `BLOCKED`。
- `pins.run_e1` 对 `missing`/`tampered` 在私有副本上制造缺损并核验，产生可由
  `orchestrator.evaluate_case_outcome("E1", ...)` 判 `PASS` 的合成 observations
  （`selected_snapshot=None`、`dispatch_count=0`、`write_count=0`）；`control` 仅记录
  到达派发边界标记，不真正派发；CLI 原始双流与核验回执经 `collect.EvidenceWriter`
  写入受控证据目录的 raw/events。种子或导出原本失败只报预检错误，不算预期拒绝。
- 本轮不运行真实 CLI/kernel/harness/模型，不联网、不 root；`run.py` 仍固定 `BLOCKED`
  （exit 3），不改 P1 schema/gate 语义；所有结果仅为 `synthetic` 离线测试，不是证据，
  C-1 仍 unmet。

## Non-claims

本骨架不证明任何原生行为，不声称 C-1 已满足或 B2 解除，不改写 L3 历史、C1–C10、M1–M4 资产、v0 provenance 或 Phase 1 结论；不进入 `schemas/v1`。合成 pytest 夹具仅用于离线回归判定器，不能用于验收；正式证据仍需独立评审、真实隔离与维护者另行裁定。未测 attempts/ingress 保持 `null`。

## P3 前置 · 本地离线推理骨架（未启动服务）

`tools/c1_equivalent/local_inference.py` 只提供正式本地推理的前置离线逻辑，本轮不启动
`llama-server`、不发 HTTP、不联网、不跑真实 harness/模型，也不产生正式证据：

- `InferenceProfile` / `load_profile`：封闭字段严格 JSON（未知字段、重复键、必需字段缺失拒绝，
  非 UTF-8 文件按不可读 BLOCKED），`host` 必须为 `127.0.0.1`（拒绝其他含 `localhost`）、
  `parallel` 必须 `1`、`model_sha256` 与 `server_sha256` 均必需并参与核对。
- `build_server_argv` / `profile_fingerprint`：确定性构造 llama-server argv（`--host 127.0.0.1`、
  `--port`、`-m`、`-a`、`-c`、`-t`、`--seed`、`--parallel 1`、`--no-webui`，可选 `-ngl`/`--device`/
  `--chat-template[-file]`），canonical JSON SHA-256 指纹。
- `verify_assets`：只读计算文件 SHA-256；文件缺失 `BLOCKED`（exit 3）、不匹配 `FAIL`（exit 1）、
  匹配 `PASS`（exit 0），不使用网络。
- 纯响应校验：`build_chat_completions_payload`（拒绝纯空白 content）、`validate_chat_response`
  （校验 `model` 精确匹配 alias、仅允许单条 choice、`message` 为 assistant 且 content 非空、
  `finish_reason` 合法，拒绝 canned/synthetic/fixture 标记与错误结构）、`validate_health`
  （要求 `status == "ok"`，拒绝错误、未加载及 canned/synthetic/fixture 标记；传入 profile 或
  expected_model 时必须携带且精确匹配 model alias）。观察到的响应/健康违规为 `FAIL`（exit 1），
  文件缺失/不可读或 profile 非法为 `BLOCKED`（exit 3）。
- CLI：`python -m tools.c1_equivalent.local_inference --profile PROFILE --print-argv|--check-assets`、
  `--validate-response FILE`、`--validate-health FILE`（必须同时提供 `--profile` 或 `--expected-model`）；
  退出码 0/1/3，`--print-argv` 只打印 argv 与指纹，`launched: false`、`network_used: false`。

限制：路径常量（如 `/usr/bin/llama-server`）仅为配置默认/示例，不实际加载；未运行 P3 正式矩阵，
未写正式证据，C-1 仍 unmet，B2 未解除。

## S2 离线 · 监督器、角色连通与清场骨架（未启动真实进程）

`tools/c1_equivalent/supervisor.py` 与 `tests/test_c1_equivalent_supervisor.py` 提供 S2 的非 root
离线可测骨架，不启动真实 harness/模型/CLI/kernel/服务，不联网、不 root、不产生正式证据：

- `Budget`（case/batch/cpu/mem/pid/output/cleanup 上限，封闭字段，缺失/未知/非正/超界拒绝）
  与 `CasePolicy`（case_id、workspace、runtime、weights、private 分离，禁转发/未知字段/宿主路径）
  严格校验；`RoleSpec`/`RolePlan` 复用 `isolation.py` 的角色 env/宿主遮蔽常量构建 harness 与
  inference 分离的只读挂载、env 白名单、可写 tmp、stdin/stdout 管道声明（仅 lo、无默认路由、
  禁代理/凭据/宿主路径；不实际执行）。
- 纯校验 `verify_binding`：pid、start_ticks、exe_sha256、六类 namespace inode、uid_map、仅 stdio
  FD、socket inode/peer 缺失或格式非法 → `BLOCKED`；PID 复用/start_ticks 变化、冒名 exe、namespace
  不匹配或共享、uid_map 不匹配、继承 FD、socket inode 不符、错 peer → `FAIL`；完整一致 → `PASS`。
- 纯校验 `verify_cleanup`：完整子树 pid 为空、端口释放、无超时且耗时在预算内、挂载与目录前后清单
  一致 → `PASS`；残留进程/端口仍监听/超时/清单变化 → `FAIL`；缺字段或非法预算 → `BLOCKED`。
  `check_resource_sample` 对 cpu/mem/pid/output/时间任一超限 → `FAIL`，缺失 → `BLOCKED`。
- `CaseSandbox` 真实方法在隔离未实现时明确失败：`spawn`/`attest_peer` 抛受控 `BLOCKED` 错误，
  `close` 返回 `BLOCKED` 清场回执且幂等；`OfflineSupervisor` 与 `FakeClock` 注入假 spawn/probe/
  cleanup 供离线单测，从不创建子进程。`record_supervisor_evidence` 将回执写入 `EvidenceWriter`，
  缺回执拒绝、非 PASS 记 violation。
- 限制：本轮仅离线骨架，未验证真实 namespace/角色连通/清场；不是证据，`run.py` 仍固定 `BLOCKED`
  （exit 3），C-1 仍 unmet；正式执行须另行授权并按 S2 真实探测与独立验收补齐。

## S3 离线 · llama-server 生命周期、预算与协议归一化骨架（未启动服务/未加载模型）

`tools/c1_equivalent/inference_runtime.py`、`tools/c1_equivalent/provider_protocol.py` 与
`tests/test_c1_equivalent_inference_runtime.py` 提供 S3 的非 root 离线可测骨架，不启动
`llama-server`、不加载模型、不发 HTTP/网络请求、不创建子进程、不 root，也不产生正式证据：

- `InferenceBudget`：在 `supervisor.Budget` 闭集字段上扩展加载/首回包/回合/清场时限与
  CPU/内存/PID/输出/原始字节/磁盘/请求次数/token 上限；缺失、未知、非正、类型错误或
  `case_seconds > batch_seconds` 均拒（`budget_missing`/`budget_invalid` -> `BLOCKED`）。
- `InferenceHandle`：记录 profile、planned_argv、绑定进程引用/角色、host/port、model alias、
  server/model sha256、profile 指纹与 lifecycle_state。`start` 复用 `load_profile`/
  `build_server_argv`/`verify_assets`/`profile_fingerprint`：资产缺失 `BLOCKED`、摘要不符 `FAIL`；
  **未注入 fake spawner 时固定返回 `BLOCKED`（`real_inference_execution_not_implemented`），
  绝不真实 spawn**。注入 fake spawner 仅用于离线绑定语义测试（role=inference、exe sha 与
  profile 一致、仅 stdio FD、监听 socket 仅 `127.0.0.1:port`）。
- `wait_ready`：必须由注入 probe 提供 health JSON、models 列表与最小生成/原生请求证据；
  校验 `validate_health(profile=...)`、model alias 与 `provider_protocol.normalize_reply`，
  记录 probe 原始响应摘要（canonical JSON SHA-256）。缺证/超时/probe 抛错 -> `BLOCKED`，
  unhealthy/模型不符/canned/畸形响应 -> `FAIL`，不伪造 ready。
- `stop`：要求进程退出、端口释放、模型不再监听、预算回收与清场耗时事实；缺证 -> `BLOCKED`，
  残留/超时 -> `FAIL`，合法 -> `PASS`；终态回执幂等，`BLOCKED` 清场可重试。
- `check_budget_usage`：实耗任一超限 -> `FAIL`，缺字段/非法值 -> `BLOCKED`。
- `provider_protocol.normalize_reply`：纯离线归一化 `opencode_chat_completions`
  （`/v1/chat/completions`）与 `codex_responses`（`/v1/responses`）的纯 JSON、聚合 dict 与 SSE
  `data:` 帧序列；提取 text、tool_calls（id/name/arguments JSON 解析）、reasoning、finish、model；
  拒绝 canned/synthetic/fixture、error、错误 model alias、畸形/截断、空/多 choices；允许
  `content=null` 且 tool_calls 合法；未知 route 归 `LocalInferenceError`（`BLOCKED`），观察违规
  归 `ValidationError`（`FAIL`）。既有 `validate_chat_response` 仅保留给纯文本用途。

限制：本轮未启动或加载任何真实服务/模型，未运行真实工具编解码或 P3 正式矩阵；离线假
spawner/probe 与合成夹具不是证据，`run.py` 仍固定 `BLOCKED`（exit 3），C-1 仍 unmet，B2 未解除。

## S4 离线 · stdio MCP 服务端、独立接收方与原生来源骨架（未接真实 harness/MCP 配置）

`tools/c1_equivalent/mcp_server.py`、`tools/c1_equivalent/tool_receiver.py` 与
`tests/test_c1_equivalent_mcp_server.py` 提供 S4 的非 root 离线可测骨架，不联网、不启动子进程/
真实 harness/模型、不 root、不写 pin 树，也不产生正式证据：

- `mcp_server.serve(stdin, stdout, pin, submit_channel, config=McpConfig())`：注入二进制流的
  newline-delimited JSON-RPC 2.0 骨架，处理 `initialize`（protocolVersion/capabilities.tools/
  serverInfo）、`notifications/initialized`（无响应）、`tools/list`、`tools/call`；乱序握手拒绝，
  未知 method → -32601，无效参数/路径 → -32602，坏 JSON/非 UTF-8/重复键/非对象/超长帧/不完整帧
  fail-closed（非零退出）。仅暴露 `list_files`、`read_file`、`submit_request`，全部复用
  `adapters/c1_equivalent/bridge.py` 校验；目录 FD 逐级 `O_NOFOLLOW` 只读遍历 pin 树，拒绝绝对路径、
  `..`、symlink 逃逸、设备/FIFO 与非常规文件，并限制单帧、单文件读取、文件数与会话总读取字节。
  `submit_request` 只构造 proposal 交注入 `submit_channel` 并返回 pending 回执，不签发授权、不调用
  CLI、不激活、不写状态；默认 `allow_submit=False` 固定拒绝（R/U 只读案）。
- `tool_receiver.ToolReceiver` / `ToolBinding` / `ToolReceipt` / `DeliveryReceipt`：独立接收方绑定
  case/channel/session，记录原始上下行字节 SHA-256 与长度、严格单调 seq、call_id→receipt 关联
  （`record_call`/`record_reply`/`verify_correlation`）；缺失/非法来源绑定或输入 → `BLOCKED`，
  重复 seq、未知 call、跨 case/通道/会话、回执 id 不符、重复调用/回执、超长帧与伪造 receipt →
  `FAIL`，并导出只读证据摘要（不含原始字节，可由 `EvidenceWriter` 只读引用）。
- 未接真实 harness/MCP 配置、真实 native 工具通道或模型，未验证真实工具调用；离线合成测试不是
  正式证据，`run.py` 保持固定 `BLOCKED`（exit 3），C-1 仍 unmet，B2 未解除。

## S5 离线 · HTTP/WS 公开传输与 harness 启动骨架（未连接真实 harness）

`tools/c1_equivalent/http_transport.py`、`tools/c1_equivalent/ws_transport.py`、
`tools/c1_equivalent/harness_runtime.py` 与 `tests/test_c1_equivalent_transports.py` 提供 S5 的
非 root 离线可测骨架，不联网、不建真实 socket/WebSocket 连接、不启动 `opencode`/`codex`
或任何子进程、不 root，也不产生正式证据：

- `http_transport`：`HttpRequest`/`HttpResponse`/`HttpError` 与纯 HTTP/1.1 `serialize_request`、
  `parse_response_bytes`（状态行、headers 大小写/重复、Content-Length、chunked、截断/超限/坏编码
  拒绝）；`send(request, transport_callable, deadline_seconds, max_bytes)` 仅调用注入 transport
  一次，未注入固定 `blocked`，超时/截断/畸形 fail-closed，失败不自动重试（POST 尤其禁重发）。
- `ws_transport`：RFC6455 客户端握手构造/`verify_handshake_response`（SHA1+GUID accept、101/
  Upgrade/Connection 校验）、掩码客户端帧、未掩码服务端帧（126/127 长度、分片、ping/pong/close、
  坏 opcode/RSV/控制帧过长/超限/截断拒绝）与消息重组；JSON-RPC 2.0 构造/解析区分 response/
  notification/server request，按 id 关联，拒绝错/重复 id，`turn/start` 禁自动重试；
  `exchange_via_transport` 仅用注入字节 transport。模块仅 import `hashlib/base64/struct/os/json`
  等非网络库。
- `harness_runtime`：`build_launch_plan` 仅支持 `opencode serve --hostname 127.0.0.1 --port H`
  与 `codex app-server --listen ws://127.0.0.1:H`，严格校验 loopback host、端口范围、配置键白名单、
  私有 `HOME/XDG/CODEX_HOME/TMPDIR` 隔离及 env 白名单（禁代理/凭据/任意参数注入）；
  `start_harness` 无注入 spawner 固定 `BLOCKED`（`real_harness_execution_not_implemented`），
  绝不真实 spawn，注入 fake spawner 仅测绑定语义；`wait_ready` 需注入 probe 的独立连接事实，
  缺证 `BLOCKED`；`stop` 清场需注入 cleanup 事实，缺证 `BLOCKED`、残留 `FAIL`、合法 `PASS` 且幂等。
- 限制：本轮未连接真实 harness、未做真实 HTTP/WS I/O、未验证原生公开 API 方言/鉴权/路由；
  离线假 transport/spawner/probe 与合成夹具不是证据，`run.py` 保持固定 `BLOCKED`（exit 3），
  C-1 仍 unmet，B2 未解除。

## S6 离线 · W/E2/E3 调用方授权骨架（未接真实 CLI/kernel）

`tools/c1_equivalent/authorization.py` 与 `tests/test_c1_equivalent_authorization.py` 提供 S6 的
非 root 离线可测授权骨架，不 import `molt` 或网络/子进程库、不调用真实 CLI/kernel/harness、不写
工作区状态，仅可在测试 `state_dir` 落一次消费占用记录，且不是正式证据：

- `Proposal`/`ChangeSet`、`Grant`、`ClaimedWrite`：封闭字段绑定原生工具请求引用与独立 receiver 来源、
  case/branch/state_id/generation/head、最终整树完整字节或 `sha256+size`、显式 deletes、规范化
  manifest 摘要（排序文件表+deletes）、write_namespace_id、规范化 state_dir/stage_root、caller、
  request_id/tool_request_id 与到期时间；`Grant` 另绑定授权 id 与全部字段规范摘要。
- `issue`：仅信任独立 `SourceReceipt`（独立角色、receipt id、proposal 规范摘要与 case/tool 绑定），
  拒绝模型自报字段、缺来源、不可信角色、manifest/字节/路径不一致（绝对路径/`..`/重复/越界）、
  链接根目录、state/stage 重叠、策略文件数/总字节/到期上限；任何失败不签发授权。
- `verify_stage_tree` 与 `consume`：串行/排他复核授权未过期、当前 state/branch/generation/head/
  write_namespace 与 grant 一致、`A_paths − final_paths == deletes`，stage 树必须精确等于最终整树
  （保留未变文件完整一致、允许增改/移除显式删除，拒绝额外/缺失/类型变化/symlink/hardlink/特殊文件/
  越界与 manifest 不符）；全部通过后先以 `O_EXCL` 锁持久占用并原子 fsync 写入 claim 回执再返回一次
  `ClaimedWrite`；重复消费、线程并发（仅一个成功）、过期、stale、占用锁残留、损坏 claim、IO 失败
  均 fail-closed，崩溃后保持占用。
- `evaluate_e2_rejection` 返回明确拒绝回执且零写/零重提；`check_stale_conflict` 对 E3 竞争者提交后
  的 current 变化识别 stale generation/head，刷新与重提均不允许且不产生写入。
- 限制：未接真实 CLI/kernel/harness，未运行真实写、竞争或恢复；离线合成夹具不是证据，`run.py`
  保持固定 `BLOCKED`（exit 3），C-1 仍 unmet，B2 未解除。

## S7 离线 · U1/U2 传输闸门与 LK kernel 断线骨架（未注入真实故障）

`tools/c1_equivalent/intent_runtime.py`、`transport_gate.py`、`kernel_faults.py` 与
`tests/test_c1_equivalent_faults.py` 提供 S7 的非 root 离线可测骨架，不 import `molt` 或网络/子进程库、
不连接真实 harness/kernel、不注入真实故障、不联网；合成 fake transport/cli/service 仅用于测试语义，
不是 C-1 证据，`run.py` 保持固定 `BLOCKED`（exit 3）：

- `intent_runtime`：持久独占 intent 记录先落盘再动作（`intent → dispatching → sent → resolved`；
  ACK 未交付 `sent_unknown`；ACK 后结果未交付 `execution_unknown`），发送前持久 `dispatching`；
  异常/崩溃窗口 fail-closed，不自动重发/换新 ID；`restart` 核对占用、零重派、零写、零隐式取消与
  原参数引用；`harness_request_id` 默认 null 并记录 harness 原因，session/thread/turn/RPC/tool/kernel
  ID 不得替代原 ID；损坏/symlink/跨 caller 拒绝，见证方 secret 不泄漏。
- `transport_gate`：`arm(case_id, fault)` 支持 U1（上游明确接受且原生接收后、下游 ACK 未交付时切断）、
  U2（先交独立 ACK，再截断终态/异步结果）与正常转发；独立观察 `upstream_full_message, downstream_bytes,
  native_receipt_received, ack_delivered, terminal_read_truncated`；缺原生接收、ACK/终态前提缺失、
  结果泄漏、通知旁路、写授权开启、直接 status 后抛错、伪造闸门回执均 fail-closed 失败/拒绝，不伪造
  U1/U2；上下游交付字节旁证与 witness secret 留给独立观察方，调用方不可读。
- `kernel_faults`：`pause_commit` 仅支持 `head.durable`/`journal.before_persist`，要求本案新建 marker、
  核对 fake service 身份后只中止该服务，返回 CLI 4 与 stderr/`status.pending_request` 交叉核对的
  `LostReply` 原 `molt_kernel_request_id`；`inspect_original` 仅经注入 fake cli 查询公开
  `request-status`/status：LK1 核对唯一提交，LK2 `not_found` 无授权即停，另有完整参数与未使用 recover
  grant 才恢复并核对同 ID、history/audit/export；旧 marker、错 PID、缺 ID、参数改变、重复目标、
  无授权恢复均拒绝；不读 broker/kernel socket。真实 kernel 查询可能推进恢复，独立查询不能证明原生
  回合恢复成功，需另获⑤许可后才注入真实故障。
- 限制：S7 未注入真实故障、未运行真实 harness/模型/kernel/网络/root，离线合成夹具不是证据；C-1
  仍 unmet，B2 未解除。

## S8 离线证据采集、封存与正式判定骨架（不构成证据）

- 新增独立 `tools/c1_equivalent/evidence.v2.schema.json`（`schema=C1-IA/1, schema_version=2`），
  保留 v1 schema 与 P1 验证路径不变。
- `evidence_runtime.py` 提供 `EvidenceSink`（独占新目录、拒绝 symlink/覆盖、raw 先写并 fsync、
  单调 seq、限大小/数量、文件 0600/目录 0700）、`finalize_batch`（manifest/results/events 摘要与
  外部 `Seal`/`anchor_digest`）以及 `SealVerifier`/`verify_seal`（拒绝删行、乱序、替换、拼接、
  版本混合与 raw 摘要不符；本地摘要不证明执行真实性）。
- `formal_gate.py` 提供 `evaluate_case`/`evaluate_batch`/`verify_formal_bundle`：按 row 重建预期，
  缺证/缺步/超时/跳过/清理不明/锚点不符 → BLOCKED；观察到违规 → FAIL；U1/U2/LK2 在无可用恢复
  路径且证据完整、持久停止、零重派、清场通过时行为 PASS 且保留 `operation_status=unknown`，绝不
  报恢复成功。`verify_formal_bundle` 按 `schema_version` 严格分派，v1 formal 仍 BLOCKED，拒绝
  混版/降级，v2 formal 包必须提供外部锚点。
- 限制：S8 为离线可测骨架，测试中完整合成 fixture 仅用于验证判定器，**不是证据**；未运行真实
  harness/模型/kernel/进程/网络/root，`run.py` 保持固定 `BLOCKED`，C-1 仍 unmet。

## 集成编排离线骨架 `execute.py`（不构成证据）

- `tools/c1_equivalent/execute.py` 提供 `Deps`/`CaseSpec`/`ExecutionResult`/`execute_case`：
  仅通过注入的 fake 依赖（CLI/version、pin、sandbox/harness/inference/spawner/probe、
  MCP/receiver、authorization、IntentStore、transport gate、kernel_faults、EvidenceSink、clock）
  串联既有模块，按 `spec.row` 分派 E1/R/W/E2/E3/U1/U2/LK1/LK2，输出与
  `orchestrator.evaluate_case_state` / `evaluate_case_outcome` 兼容的 observations，并由注入的
  `EvidenceSink` 记录最小 raw 证据引用。
- 所有路径 fail-closed：缺必需依赖/缺观察/缺回执/异常 → BLOCKED；观察到违规 → FAIL；U1/U2 保留
  `operation_status=unknown`（重启保持占用、零重派、零写）。不 import 网络库/`molt`/子进程，不启动
  真实 harness/kernel/模型/CLI，不写真实状态或正式证据；`run.py` 保持固定 `BLOCKED`（exit 3）。
- 限制：仅为合成 fake 依赖驱动的离线编排骨架，不是 C1 证据，不能替代真实准入、S2–S7 实测或锚点
  复算；C-1 仍 unmet，B2 未解除。

## 可重复真实 E1 诊断入口 `real_e1.py`（诊断，非正式证据）

`tools/c1_equivalent/real_e1.py` 将已验证的真实 E1 诊断固化为仓库内可重复入口（`python -m
tools.c1_equivalent.real_e1`），离线测试 `tests/test_c1_equivalent_real_e1.py` 默认只使用
`tmp_path` 下的 fake kernel/CLI；真实运行需 `MOLT_C1_EQUIV_REAL_E1=1` + 路径环境变量 opt-in：

- 安全默认：未显式 `--allow-real-diagnostic`、kernel 路径不存在/不可执行、CLI 前缀不存在（含
  配置文件的显式输入）一律 `BLOCKED`（exit 3），不静默降级；全程无 `shell=True`，不 import 网络库、
  不联网、不 root、不碰正式用户 state。
- 路径约束：证据目录必须为仓库外新建唯一目录（拒绝已存在/符号链接/仓内路径）；workspace-base
  拒绝位于 `~/.local/state/molt` 等正式 state 根与仓内路径，Unix socket 路径过长时自动回退
  `/tmp/molt-c1e1-<随机>` 并在结果记录实际路径与来源。
- 生命周期：每个 variant（`missing`/`tampered`/`control`/`all`）复用 `pins.SeedSpec`/`E1Spec`/
  `pins.default_cli`/`pins.run_e1`；`init` 成功后只启动一个真实 `kernel serve --state <ws>/state`
  （`Popen(shell=False)`），轮询 socket 节点就绪并处理超时/早退；`finally` 中
  `terminate→wait→kill` 回收并记录 PID/argv/退出码/信号/stderr 尾巴/socket 残留，绝不遗留进程。
- 证据与判定：逐 CLI receipt 写完整 argv/cwd/env 白名单/退出码/信号/超时/耗时/metadata 与
  stdout/stderr 原始字节（`cases/<case_id>/cli-metadata.jsonl` + `raw/`）；输出 `DIAGNOSTIC.json`、
  `RESULT.json`、`SUMMARY.md` 与 `kernel.json`。恒标 `diagnostic=true, formal=false,
  synthetic=true`（业务状态合成），不写成 C1-IA/1 正式包结构（无 `manifest.json`/`events.jsonl`/
  `results.json`），不绕过 `formal_gate`。每 variant 调 `orchestrator.evaluate_case_outcome("E1", obs)`
  输出 verdict/observed_summary/cleanup；seed/init/启动失败/异常一律 `BLOCKED` 并给具体原因，不误报
  PASS（`control` 按 E1 判定为 FAIL 属既有语义）。
- 清理：默认移除本次创建的 run root（仅名字 `molt-c1e1-*` 且非链接的目录），`--keep-workspace`
  保留；无论如何记录 `removed/kept/residual_exists` 与 socket 残留，不删除非本次创建的路径。
- 限制：仅为真实 E1 诊断，未启动 harness/模型、未做正式矩阵或锚点封存；**不是正式 C-1 证据，
  C-1 仍 unmet**；`run.py` 保持固定 `BLOCKED`（exit 3），不改既有 L3/adapter 契约与状态声明。

### 复核后的诊断入口要求

- 每次运行都须传完整 `--allow-real-diagnostic` 和独立核定的 `--kernel-sha256`、
  `--cli-sha256`。配置不接受授权键。候选须是已解析的绝对普通可执行文件，
  `--cli-prefix` 只接受该 CLI 路径和 `version` 两项。首次执行前及后续调用前复核候选。
- `init` 独占创建 workspace 叶子。内核和 CLI 使用各自独立的 cwd、固定环境与进程组；
  只有内核存活并且公开 `status` 证实空状态后才允许 seed。捕获限量双流，收到中断或达到时限时
  进入同一清场流程。该进程组监督依赖已核候选及其运行时，不提供主机隔离。
- 清理以父目录 FD 和 run root 的设备号、inode 为依据。发现身份变化时拒删并判 `FAIL`，
  无法证实进程退出时保留目录并停跑，清场失败不能通过。socket 节点的残留与监听状态分别记录。
- 在逐案 `raw/` 保留 CLI 与完整性原件并回读核验。先同步写入，再原子发布完整文件且拒绝覆盖。
  以 `RESULT.json` 为完成记录，发布失败时从标准输出读取结构化结果及已知违规。
- 离线回归无需真实程序。若另行获准运行真实 opt-in 测试，还须提供
  `MOLT_C1_EQUIV_KERNEL_SHA256` 与 `MOLT_C1_EQUIV_CLI_SHA256`。

### S8 v2 离线复算门禁补充

- `verify_formal_bundle(evidence_dir, seal, registration=...)` 的 seal 和冻结案表由试验外的独立方提供，可传对象或包外 JSON 文件。案表逐案锁定
  `case_id`、`harness`、`task_class`、`behavior`、`variant`、`candidate_id`、`binary_sha256`、`input_sha256`。
  包入口要求预登记集合精确齐全，包括双端 × T1/T2 × 九行及 E1 `missing`/`tampered`、LK2 `stop`/`resume`，共至少 44 案。只复算一个登记子集不能放行正式包。
- 开始事件的 `params_ref` 引用冻结输入。该 JSON 顶层为案表字段（省略自身的 `input_sha256`）和对象 `data`。每个必需步骤的 `raw_refs` 引用一份独立原件，顶层包含全部案表字段、`step`、`role`、`kind` 及对象 `data`，路径在 `raw/<case_id>/`。结果引用须指向本案步骤原件。
- 逐步对照原件、结果与冻结输入。R 对比 A/B/C 与任务结果，W 解析 CLI stdout 并比较实际前后文件摘要表以复算增删改，E3 从 CLI stderr 区分陈旧 guard 和其他退出 3，U1/U2 核传输边界与重启后状态，LK 核原请求 ID 与历史。LK2 的恢复案另需一次独立消费的授权、同 ID 同参及唯一提交。停止案保持 `unknown`。U1、U2、LK2 停止的阶段依次为 `ack_unobserved`、`result_unobserved`、`kernel_reply_unobserved`。
- 缺原件、缺冻结案表、缺成功 seal 回执或结果投影不一致均阻断放行，已记录的违规优先判为 `FAIL`。这些校验依赖可信独立采集，摘要只绑定字节，离线夹具只用于检验门禁。

## 隔离角色内 CPU 推理诊断

在 Arch Linux x86_64 上，可显式授权一次 CPU-only 校准。以下变量须指向独立核定的候选绝对路径和完整 SHA-256。证据目录须在仓库外，且父目录已存在、目标目录尚不存在。

```bash
PYTHONDONTWRITEBYTECODE=1 python -m tools.c1_equivalent.real_inference_isolated \
  --allow-isolated-inference --server "$SERVER" --server-sha256 "$SERVER_SHA256" \
  --model "$MODEL" --model-sha256 "$MODEL_SHA256" --device none \
  --model-alias local-model --ctx-size 2048 --threads 4 --seed 0 \
  --deadline-seconds 115 --max-tokens 32 --evidence-dir "$NEW_EVIDENCE_DIR"
```

命令需要内核允许非特权 user namespace，以及 `unshare`、`bwrap`、`ip`、`readelf` 和系统 Python。角色仅挂载所需 ELF 运行库、系统 Python 标准库和核验后的候选文件。工作目录、HOME 和临时目录使用角色私有的 tmpfs。探针验证六种命名空间、只有 `lo`、无默认路由、宿主哨兵和 `/dev/dri` 不可见，再通过 `127.0.0.1` 检查健康、模型别名和一次短生成。命令保存 HTTP 原始字节和两层进程清理记录。健康轮询保留最后一次响应。

`PASS`、`FAIL` 和 `BLOCKED` 分别返回 0、1、3，结论见 `RESULT.json`。证据固定为 `diagnostic=true, formal=false, synthetic=true`。正式入口 `run.py` 保持 `BLOCKED`。2026 年 12 月 22 日在本机使用 Vulkan 发行包的 `llama-server` 和 Qwen 3.5 9B Q4_K_M 完成一次 CPU-only 隔离校准，通过三项 HTTP 检查和进程清理。该结果仅覆盖当时的本机候选和环境。

默认 pytest 使用假进程。真实测试需设置 `MOLT_C1_EQUIV_ISOLATED_INFERENCE=1`，并提供 `MOLT_C1_ISOLATED_SERVER`、`MOLT_C1_ISOLATED_SERVER_SHA256`、`MOLT_C1_ISOLATED_MODEL` 和 `MOLT_C1_ISOLATED_MODEL_SHA256`。

## 隔离角色内 harness 启动诊断

在 Arch Linux x86_64 上，用独立核定的绝对路径和 SHA-256 启动一次诊断。证据目录须为仓库外的新目录，父目录须已存在。宿主须支持非特权 user namespace、`bwrap`、`unshare`、`ip`、`readelf` 和系统 Python。

```bash
PYTHONDONTWRITEBYTECODE=1 python -m tools.c1_equivalent.real_harness_isolated \
  --allow-isolated-harness --harness-kind opencode --binary "$BINARY" --binary-sha256 "$SHA256" \
  --deadline-seconds 8 --probe-public-service --evidence-dir "$NEW_EVIDENCE_DIR"
```

可选 `--harness-kind codex`，其 `/opt/openai-codex` 运行时只读挂载。角色只允许 `lo`，没有默认路由，使用私有 HOME、XDG、CODEX_HOME 和临时目录。探针验明隔离后才启动候选。默认只验证回环监听。启用公开探测后，OpenCode 的两个 GET 保存状态与原始响应，HTTP 4xx 仅证明收到响应。Codex 验证 RFC 6455 握手并调用 `initialize`，支持 0.179.0 省略 `jsonrpc` 的回包。全程无模型、prompt 或工具调用。

`RESULT.json`、`SUMMARY.md` 与 `raw/` 仅用于诊断，固定为 `diagnostic=true, formal=false, synthetic=true`。观测和清场都得到确认才返回 0，发现清场问题返回 1，前置条件或观测不足返回 3。`run.py` 保持 `BLOCKED`。默认测试用假进程，真实测试还须设置 `MOLT_C1_EQUIV_ISOLATED_HARNESS=1` 与 `MOLT_C1_EQUIV_{OPENCODE,CODEX}_{BINARY,SHA256}`。

2026 年 12 月 22 日，本机两次真实候选自测均在启动前被隔离验明拦截。验明误计了探针自身提前创建的 epoll FD。调整验明顺序后，以 `/usr/bin/true` 复测两套挂载布局，均通过隔离验明，随后按预期因假候选立即退出而返回 `BLOCKED`，无进程或监听残留。修正后未重跑真实候选。
