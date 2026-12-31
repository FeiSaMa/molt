# OS 隔离与能力探测（M5-S3c 第 1 步）

[ADR-0043 D1](../decisions/0043-m5-s3c-opencode-wiring.md) 的本地基础模块为
`molt/os_sandbox.py`。S3c 已合并 `0e18434`，ThinkPad 真实 bwrap 验收已完成；S3d 已合并 `89388cd`（PR #184），M5-S3 CLOSED（2026-12-31，[关闭记录](../recovery/m5-s3-closure-2026-12-31.md)）。真实模型调用/外部副作用仍未授权。模块不签发授权、不消费审批、不接入 OpenCode。
[OpenCode 接线](opencode-wiring.md) 在门禁前调用能力预检，通过 S3a Gate 和 S3b Coordinator 后复探并执行。治理层拒绝和 OS 层拒绝分别验收。

## 能力探测

- `probe_sandbox_capabilities()` 返回 `backend`、`available`、`reason_code`、`user_namespace`、`self_test`、`child_isolation`，子进程探针返回时另含 `child_checks`，可附 `version`、`executable`、`detail`。未通过的检查或未执行的检查均不能赋予能力。
- 当前首选后端 `BACKEND = "bwrap"`。要求 Linux 非 root、系统 PATH 可查的 bwrap、`unshare --user /usr/bin/true` 成功，且以相同挂载与隔离参数在两个临时目录上执行 `/usr/bin/true` 成功。须支持 fd 绑定、`--disable-userns` 和 `--json-status-fd`。上述自检通过后，在相同配置下调用 `probe_child_isolation()`。父子解释器均位于沙箱，九项具名检查必须全部为 true。失败、超时、异常或检查缺失均返回 `available=false`、`sandbox_unavailable`。其他后端须单独验证。
- 每次运行重新自检。能力不足或启动无法确认时抛 `SandboxUnavailable`，`reason = sandbox_unavailable`。禁止宿主机裸执行、自动切换后端、放宽宿主限制或重放。未超时时，状态流须由 JSON 对象组成，含正整数 child-pid 和匹配的整数 exit-code。状态缺失、畸形或含非对象条目均按 `backend_setup_failed` 处理，异常带 `possibly_sent=True`，调用方保留未知状态。复探失败时目标命令尚未启动。

## 调用与边界

`run_in_sandbox(argv, *, snapshot_root, workdir, timeout_seconds=30, env_extra=None)`
接收参数数组和两个不重叠的绝对目录，逐级 `O_NOFOLLOW` 打开。调用方提供已核验的只读 Snapshot 导出及本次独占、当前用户所有的 `0700` 空工作目录。禁止将含凭据、套接字或嵌套挂载的树作为输入，禁止在运行时从宿主修改导出。本模块不核验 Snapshot 内容与授权对象的绑定。

- 依 [ADR-0023 D6](../decisions/0023-permissions-sandbox.md) 成对指定源与目标。目录使用 `--ro-bind-fd FD /snapshot` 和 `--bind-fd FD /workspace` 固定打开的对象。工作目录为唯一可写宿主挂载，已有 `.git`、`.molt` 或其他内容一律拒绝。工作目录不自动清空。
- 系统 `/usr`、`/bin`、`/lib`、`/lib64` 存在时只读绑定。`/etc` 只选取动态链接缓存，避免暴露整套主机配置。根只读。独立 `/dev`、`/proc` 和 64 MiB 的 `/tmp` tmpfs，HOME、XDG 各目录、TMPDIR 位于其中，权限 `0700`，退出丢弃。
- 独立 user、PID、IPC、UTS、cgroup、network 和 mount namespace，新会话，随父退出，丢弃 capabilities，禁止再建 user namespace。默认无外部网络。启动器只接收固定 PATH、LANG。沙箱 `--clearenv` 后逐项设置白名单，额外只准 TERM（dumb、xterm、xterm-256color）、TZ（UTC）以及值固定为 1 的 OPENCODE_DISABLE_MODELS_FETCH、OPENCODE_DISABLE_AUTOUPDATE、OPENCODE_DISABLE_DEFAULT_PLUGINS。不得通过 argv 传入凭据。
- 并行读取两条输出流，每流最多保留前 64 KiB，按 UTF-8 替换解码，返回截断标志、原始字节 SHA-256、退出码与 UTC 起止时间。超时杀启动器进程组，结合 bwrap 的 `--die-with-parent` 清理后代，`timed_out=true`，摘要仅覆盖已读取字节。未提供 CPU、进程数、宿主磁盘或总内存配额。
- `output_digest` 对含 `stdout_digest`、`stderr_digest` 的对象计算 canonical JSON SHA-256。`sandbox_receipt` 含后端及版本、参数数组摘要、配置摘要（选项中的两个 fd 归一为 snapshot、workdir，另含绝对目录和超时）、时间、退出码、超时秒数、超时标志、两路流摘要和输出摘要。`sandbox_receipt_ref` 是该对象排除引用自身后的 canonical JSON SHA-256，均为 `sha256:<hex>`。调用方保留脱敏后的复算材料并将引用写入[执行回执](execution-receipt.md)，不可将原始输出直接写账本。

## 独立宿主验证

在非 root 的 ThinkPad 或独立测试宿主运行 `tests/test_os_sandbox.py`，记录探测结构、宿主和跳过项。真实子进程验证要求 `/usr/bin/python3`。真实环境测试在启动器替换宿主环境后向 bwrap 注入合成哨兵与错误 TZ，核对 `--clearenv` 后的完整白名单。也可单独调用 `probe_child_isolation(snapshot_root=..., workdir=...)`。
沙箱内主进程启动第二个解释器，比对父子与宿主 namespace ID，检查仅有回环接口、只读挂载、工作目录写入、私有目录权限和环境白名单。检查 `passed`、逐项 `checks` 与 `sandbox_receipt`。跳过或缺项均未验证。独立宿主结果不能代替 Router 部署能力，也不能作为真实 Harness 的证据。
