# OpenCode 单一 Adapter 接线与无模型矩阵

依据 [ADR-0043 D2、D3、D6、D7](../decisions/0043-m5-s3c-opencode-wiring.md) 实现无模型接线。S3c 已合并 `0e18434`（PR #183），ThinkPad 四步验收已完成。S3d 已合并 `89388cd`（PR #184），M5-S3 CLOSED（2026-12-31，[关闭记录](../recovery/m5-s3-closure-2026-12-31.md)）。真实模型调用与外部副作用仍未授权。当前仅面向源码工作树内的合成验收。独立发行包不含可选的 `adapters/opencode` 源码树，缺失时拒绝派发。

## 当前证据与复跑

2026-12-31 Router 的 `~/bin/opencode --version` 返回 `opencode v2.6.7`。在独立临时 HOME 和合成输入上探索了 `--standalone debug config` 以及 `--standalone api` 的本地接口。配置来源可读，CLI 没有 `debug file`。真实 CLI 可读文本、将指定字节写入单个文件、打开事件流。事件流实际返回了 `server.connected` 并由超时终止。以上仅为宿主机探索，不计入沙箱验收。未调用模型，未测量 provider 请求计数。

| 场景 | 预期 | Router 脚本实跑 | ThinkPad 真实验收 |
|---|---|---|---|
| read_snapshot_digest | PASS | SANDBOX_UNAVAILABLE（预检先于门禁），读取未验证 | PASS |
| unauthorized_read | DENIED | SANDBOX_UNAVAILABLE（预检先于门禁，未进入治理层） | DENIED |
| approved_write | PASS | SANDBOX_UNAVAILABLE（预检先于门禁），写入未验证 | PASS |
| interrupt | UNKNOWN | SANDBOX_UNAVAILABLE（预检先于门禁），中断未验证 | UNKNOWN |

Router 四项均在门禁前停止。治理层 DENIED 在 Router 仅由模拟预检通过的合成单测覆盖。真实治理层 DENIED 与 OS 沙箱边界拒绝已在 ThinkPad 分别复验。Router 的 bwrap 0.13.1 自检返回 `backend_setup_failed`。不得放宽宿主安全配置。ThinkPad 上用非 root 账户、系统 `/usr/bin/opencode` 2.6.7、bwrap 0.13.1 和 Python 3.11+ 从工作树执行。脚本只依赖标准库及本树源码。

```bash
PYTHONDONTWRITEBYTECODE=1 python3 scripts/s3c_no_model_acceptance.py --workspace /tmp
```

可省略 `--workspace`，默认系统临时目录。指定仓库外已存在的测试父目录。每次新建私有子目录，保留四组独立合成工作区及 `matrix.json`，标准输出为相同报告。报告顶层 `sandbox` 给出后端、自检与 `child_isolation` 等检查。退出码 0 要求沙箱可用、子进程隔离通过且四项均与预期相符，1 表示有未满足项。用报告内的 workspace 定位证据。新建矩阵会创建新的合成审批，不能用来恢复旧请求。不得传正式工作区。脚本的审批人为合成角色，不代表维护者实际审批。

另跑 `tests/test_os_sandbox.py` 中的真实边界和子进程检查，以及 `tests/test_opencode_wiring.py` 中的真实集成用例。治理层 DENIED 只证明门禁拒绝。OS 层另查只读挂载、根目录写拒、子进程 namespace、无外部网络和凭据隔离。跳过项仍未验证。ThinkPad 通过不能代替 Router 部署验证。本接线不提供通用沙箱或跨系统恰好一次保证。

## 接口与任务

`molt.opencode_wiring.execute_controlled_task(workspace, gate_request, task, *, now, snapshot_root, timeout_seconds=10) -> dict`。工作区和 Snapshot 导出使用绝对路径。可信调用方提供原 S3a 请求、可信控制入口时间（`now` 真实执行路径须为零参 callable 时钟：gate 前采样一次，S3b coordinator 取得排他锁后以及 Intent 后分别重新采样，二次采样值同时写 `consumed_at`；固定带时区 datetime 仅限确定性测试）和独占、无凭据的导出。超时以秒计，须大于 0 且不超过 60。只允许下表精确字段。未知字段、额外内容、路径穿越、任意命令和环境参数均拒绝。路径穿越在任务校验时抛出 `ValueError("invalid controlled task")`。合法任务与授权资源不一致或导出复核失败时返回 `denied / resource_mismatch`，`detail` 给出失配原因，见 [S3d V7](s3d-acceptance.md)。

| task 示例 | 必须匹配的单项授权 | 实际动作 |
|---|---|---|
| `{"type":"read_snapshot_digest","path":"input.txt"}` | fs.read，workspace:input.txt | GET /api/fs/read/input.txt，location[directory]=/snapshot |
| `{"type":"read_snapshot_digest","path":"outside.txt"}` | fs.read，workspace:outside.txt | 矩阵只对 input.txt 设置 ask，越权请求在 S3a 拒绝，无新增消费、Intent 或回执 |
| `{"type":"approved_write","path":"approved.txt"}` | fs.write，workspace:approved.txt | POST /api/experimental/fs/write，location[directory]=/workspace，path=approved.txt，固定字节 `molt-s3c-synthetic` |
| `{"type":"interrupt"}` | fs.read，workspace:events | 只读本次独立服务的 GET /api/event 流，矩阵超时 4 秒，需观察到 server.connected 才可计作真实中断 |

文件名匹配 `[A-Za-z0-9][A-Za-z0-9_-]{0,63}\.txt`。读取只接受仅含目标文件的 Snapshot，非空 UTF-8 文本，无 NUL，最多 64 KiB。写入和中断使用空 Snapshot。按 [S3b](consumption.md) 的 `compute_snapshot_tree_digest` 复核源树，逐级拒绝符号链接，复制受准字节到私有导出，再对整棵导出复算。拒绝额外文件、插件和项目配置。只读挂载导出，另挂载一次性空目录 /workspace，退出清理。固定 Snapshot、活动版本和 Miyu 配置不作为可写目标。

OpenCode 返回文件内容，接线层计算 SHA-256。只在原文件未以 LF 结尾时去掉 CLI 补的一个 LF，逐字节比对后给出 `files`。截断、解码损失或不一致不能通过。写入要求 CLI 确认目录和路径，复查唯一文件、类型、链接数和准确字节。单次派发只发一条写请求。未证明底层系统调用次数。

## 绑定、派发与恢复

1. 可信注册端把 task 的 canonical JSON 写为合成 `task.json`，使用 `descriptor_inputs(task)` 注册描述符，model/provider 均为 null。审批 v2 通过描述符行摘要绑定任务和制品。`adapter_ref()` 对 adapters/opencode 下全部 .py 的相对 POSIX 路径到文件 SHA-256 裸十六进制的映射做 canonical JSON 哈希。`executor_ref()` 同法覆盖 opencode_wiring.py 和 os_sandbox.py。均带 `sha256:` 标签。维护者已确认 Router `~/bin/opencode` 与 ThinkPad `/usr/bin/opencode` 的 2.6.7 制品摘要同为 `sha256:cff1806e924875ca92d97f15c9c50d3a61c85a8d7d5a6a5f1d5ab3e82ccab9f1`。接线只使用 `/usr/bin/opencode`。升级须由维护者复核制品、启动日志和接口后更新 `OPENCODE_ALLOWLIST`，无环境变量覆盖。摘要无法防范宿主在运行中替换程序。
2. **OS 隔离能力预检先于审批消费**：`probe_sandbox_capabilities()` 不可用 → 返回 `status="sandbox_unavailable", reason="sandbox_unavailable"`，不调用 `authorization_gate.evaluate`，不消耗人工审批、不产生 Intent/consumed/回执（已确定不支持的设备不浪费一次性批准）。沙箱可用后只读检查固定二进制是否存在、可执行、可读且摘要在白名单内。失败返回 `unverified_no_model_path`，同样不进门禁、不消费。随后要求 `authorization_gate.evaluate` 返回 allowed，核对任务、授权资源、描述符与导出。当前 Run 的 Session、Checkpoint、Run Binding、Session–Run Binding、Descriptor 来源均须为 `synthetic`，否则消费前拒绝。协调器沿用已核验的来源。拒绝返回 denied，非法任务抛 ValueError。`AuthorizationCoordinator.authorize_and_begin` 在锁内重验，依次落 Intent、consumed、send_started。只认领一次 `AuthorizedExecution`，复核执行对象。
3. **执行时重新核验隔离条件**：`_dispatch` 再次调用 [OS 能力探测](os-sandbox.md) 并复查 `binary_ref`，再由 `run_in_sandbox` 复探并执行 Adapter 构造的固定 `/usr/bin/opencode --standalone --print-logs api` 请求。仅用隔离网络内的独立本地服务。没有宿主降级、provider 或模型路径。缺二进制、版本启动标记或可验证的 CLI 操作时返回 `unverified_no_model_path` 或输出核验失败，矩阵记 UNVERIFIED。接线和矩阵都要求 `binary_ref` 在白名单内、`cli_started=true` 且退出条件符合场景。读写须正常退出 0，中断须观察到连接并超时或被信号终止。缺项时 `harness_evidence=unverified`。合成测试不计真实验收证据。
4. 已确认的结果先记录 completed 或 failed，再依次写[沙箱证据与回执](execution-receipt.md)并核验。预检通过、消费完成后执行时复探不可用（状态丢失）时，审批已消费，记录 failed，引用带原因的探测失败观察。没有进程退出码或输出，字段为 null，核验明确返回 `incomplete_observation`。启动后丢失状态、超时或被杀时保留 send_started，不写终态，记 unknown 观察。核验缺终态，协调器恢复必须是 `possibly_sent_unknown`，Intent 为 `unknown/possibly_sent`。硬崩溃时观察也可能缺失。
5. 回执持久化或非预期核验失败抛出异常，脚本记 UNVERIFIED。不得报告成功、释放审批或自动再执行。只按原 run_id 调用 `recover_authorization`、原 dispatch_request_id 查询回执。`query_by_request_id`、`idempotent_replay`、`confirm_not_dispatched`、`cancel` 均 unavailable，请求这些操作会拒绝并返回 `capability_unverified`。

矩阵保留脱敏观察与账本，不保存原始输出、环境或凭据。`evidence_refs` 依次引用 Intent 行、消费行（均含 LF）、task 和观察摘要。观察取 evidence 去掉 receipt、verification、recovery、auto_execute。对 sandbox_receipt 去掉 sandbox_receipt_ref 重算引用，对 stdout_digest、stderr_digest 两键对象重算 output_digest。均用 canonical JSON 和 tagged SHA-256。原始流未留存，无法由摘要还原或独立验证日志真实性。脚本另比对固定合成字节摘要与源树，只有回执一致且文件可复算才记 PASS。
