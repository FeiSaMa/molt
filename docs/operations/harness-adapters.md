# M2-01 OpenCode side-effect-free adapter validation

**Status** — Scoped to reading a pinned snapshot with synthetic inputs. M1 and M2 acceptance remain open.

## OpenCode profile

- Observed `opencode v2.4.2` from `opencode --version`. Record the actual version for each run.
- Commands `molt project opencode -- debug agents` and `molt project opencode -- debug config`. Supply `--config <project.json>` before `opencode` when invoking the project CLI directly.
- The wrapper exports the active snapshot as a fresh read-only tree and launches the `opencode` on `PATH` with `--standalone` and that tree as its working directory. It creates a temporary `HOME` beside the tree under the configured exports directory and sets `XDG_CONFIG_HOME`, `XDG_DATA_HOME`, `XDG_CACHE_HOME`, and `XDG_STATE_HOME` to `config`, `data`, `cache`, and `state` beneath that home. It forwards non-`OPENCODE_*` host variables with those path overrides, drops inherited `OPENCODE_*` variables, and sets `OPENCODE_DISABLE_AUTOUPDATE` and `OPENCODE_DISABLE_MODELS_FETCH` to `true`.
- With the synthetic configuration, `debug agents` inspects local configuration without a model call. Stdout is the OpenCode agent list as a JSON array, including the agent from `.opencode/agents/demo.md`. `debug config` inspects the effective configuration. The wrapper emits `{"snapshot": "…", "tree": "…"}` on stderr before launching OpenCode. OpenCode diagnostics can follow the pin.
- Both tests save the agent with description `Synthetic pinned agent`, then change the edit directory to `Unsaved edit agent`. They verify that a fresh export contains the saved content and compare contents and modes exactly for the edit directory, reference export, and workspace paths outside `project-state/trees.jsonl`. They verify that `project-state/trees.jsonl` preserves its original bytes as a prefix and retains mode `0600`. Exactly one nonempty JSONL record is appended with `role` set to `opencode`, `snapshot` matching the stderr pin with a `sha256:` prefix, and `branch` set to `null`. OpenCode can create logs or local data under its temporary HOME and XDG paths.
- Invalid wrapper arguments or an unavailable snapshot can fail before a pin is emitted. A missing executable can fail after the pin is emitted. After a successful launch, the exit status comes from OpenCode. Check the exit status, pin and expected stdout together.
- CI runs a fake executable to check the wrapper arguments, working directory, temporary paths, and both `OPENCODE_DISABLE_*` settings. The real `debug agents` probe checks the saved description in the agent list and passes only `PATH` to the wrapper, leaving host provider credentials and proxy variables out of the probe. It runs when `opencode --version` succeeds and reports a skip reason when the executable or version probe is unavailable.

## Codex profile

- Observed version `codex-cli 0.171.0-alpha.13.2`.
- The prior local trial ran `codex exec -C <pinned-tree> -s read-only --skip-git-repo-check -` with a read-only prompt on stdin. Codex read `opencode.json` and `.opencode/agents/demo.md` and reported `---` as the first line of `demo.md`. The SHA-256 `ec5918f4685cfc5510b7aaf479e0fee4cda0a6c5e511c92dbb00ab79aa3b4d78` identifies the older input with description `Pinned demo agent`. The current test fixture `DEMO_TEXT` uses `Synthetic pinned agent`.
- The historical input is at `/tmp/opencode/opencode-adapter-probe.tfidchmx/export/molt-tree-r4_nk2en/project/.opencode/agents/demo.md`. This temporary local evidence may disappear when `/tmp` is cleaned. The trial observed no writes to the pinned tree and no external account or business actions.
- The command calls the configured model. Keep this trial out of CI. Rerunning or expanding it requires explicit authorization.

## Record format

| Field | Record |
| --- | --- |
| Version | Harness version from its version command, or `fake` for the test executable |
| Snapshot | Saved snapshot ID and the read-only tree path reported for that run |
| Input | Synthetic filenames and relevant content or checksums, plus the read-only prompt if used |
| Commands | Exact command, arguments and working directory |
| Observed output | Exit code, stdout result, stderr pin and any diagnostics |
| Side effects | Before and after file contents and modes for checked directories, writes under temporary paths, and any observed model call or external action |

## Boundaries

The sdist includes this document through `docs/operations`, CI runs the new test only from a source checkout, and the wheel and Linux bundle manifests remain unchanged.

The adapter evidence covers the pinned read path. Validation of adapter commit, error handling, and unknown-result recovery is pending. M1-02b real external harness validation and the M3 independent trial are also pending.

Observations about third-party access apply only to the recorded runs. Stronger isolation requires a clean environment and filesystem or network namespaces where those boundaries are needed.

See the related contracts for [Version CLI and isolated OpenCode setup](version-cli.md), [Workspace Reader](workspace-reader-contract.md), and [external integration](external-integration.md).

## M2 实测结果（2026-12-01）

本节记录 2026-12-01 在仓库外隔离环境（`HOME`、`XDG_*`、`TMPDIR` 均指向 `/tmp/opencode/m2-adapter-Q2EFk6`，0700）中对 M2-01/02 执行端适配的实测结果。全程未调用模型，未访问真实账号与外部服务；本次未观察到对真实用户 state 的写入，但未做前后文件树快照验证。主要命令与原始输出保存在证据目录，部分探索性尝试只有摘要（见 `report.md`）。

### 环境

- OpenCode：`opencode v2.4.3`，`/usr/bin/opencode`，sha256 `3438a54faee80495bb4f16cdf38dcf4d0a32ae76009bab2c500e9ca790811040`（前缀 `3438a54f`），`--version` exit 0。
- Codex：`codex-cli 0.171.0-alpha.13.2`（**alpha 预发布版本**，非稳定版），`/usr/local/bin/codex` → `/usr/lib/chatgpt/resources/codex`，sha256 `13f4960291147ba63dca2508920962f97dccf8710e11cb931125048b5436e9b2`（前缀 `13f49602`），exit 0。
- 本地状态后端（实测二进制）：`/home/feisama/dev/molt/target/debug/molt-kernel`，mtime 2026-11-29 15:33，sha256 `9ed22b176dee439ebfd40b22b13fb880c27137a9f0e093302499ec4df0884164`。源码基准记录：`git log -1 --format='%h %ci' -- crates/ src/ Cargo.toml` 为 `adf1462`（2026-11-29 14:37）；`git diff --stat adf1462..origin/main -- kernel/ crates/ src/ Cargo.toml Cargo.lock` 输出为空，即从该提交到当前 `origin/main` 没有 Rust 源码变更。**构建来源未独立绑定**：没有构建日志或可复现构建记录，mtime 只能说明文件在该时刻被写入。

### OpenCode 深化（无模型路径）

- **固定快照读取**：stderr pin 与 `save` 回执中的 snapshot 一致（`sha256:74a983809c341d2a74684232ae29767b32cae87f66618af17f1c6192c908614d`）；参照树与两次新导出树逐文件一致（`IDENTICAL`）；固定树目录权限 0500、文件 0400，本次以当前用户对固定树的两次写入尝试（创建文件、追加写入）均被拒（`Permission denied`，`B2-commit-blocked.log`）。
- **错误处理**：
  - 无效参数：缺少 `-- run …` / `-- debug …`、`run --server`、`debug agents` 多余参数，三类均 exit 2，stderr 指明具体原因。
  - 快照不可用：`read-tree` 与 `project opencode -- debug agents` 均 exit 1（fail closed），stderr 为 `error: io_error: No such file or directory (os error 2)`，未指明缺失对象，诊断信息偏弱。对象归还后同一操作 exit 0，agent 数（8）与 demo 描述不变（`B3-restore-check.log`）。
  - 缺可执行文件：exit 1，且先向 stderr 发出 pin，随后报 `[Errno 2] No such file or directory: …/emptybin/opencode`。

### Codex 单独实测（沙箱层，无模型路径）

在 `$CODEX_HOME/config.toml` 定义 `default_permissions = "ro"` 与 `[permissions.ro] filesystem = {}` 后：

- `codex sandbox -P ro` 读取 `demo.md` exit 0，sha256 `f75faaf6843366016bd62a0801acd89ea98d0e8ea7b17ed48c00f241abb8cc35`，与该次固定树一致（13 个导出树同值）。这是沙箱层文件读取，不是模型驱动读取。
- 写固定树内路径与越界写 `/tmp/oob-test.txt` 均 exit 1，stderr 为 `Read-only file system`，目标文件未生成。
- `codex exec -s bogus` exit 2，`possible values: read-only, workspace-write, danger-full-access`。

实测约束：三次用未定义 profile 名（`read-only`、`readonly`、`default`）调用 `-P` 时，均打印同一诊断 `default_permissions requires a [permissions] table`，该日志记录的退出码为 0；仅此三次探针的结果，未覆盖其他 profile 配置（`C1b-profile-discovery.log`）。报告记载（原始日志未留存）：`--sandbox-state-readable-root` 指向非 `/` 根时沙箱内 exec 失败（exit 101 panic），因此读边界只测到 root=`/` 的只读根。

### 未验证项

1. 需要模型调用的 OpenCode 提交状态与未知结果恢复：受管文件修改保存（B2），以及按原 request 查询/恢复（B4）。
2. `codex exec` 模型驱动读取（`codex exec -s read-only`），本次只测到沙箱运行时。
3. 两端 `cancel`：需先有模型驱动的运行中 turn。
4. 两端 `execution_input_attestation`：未见 CLI 证据，未验证（contract 亦记为未验证）。
5. Codex 未知结果查询/重放：无 request-id 语义；`exec resume` 按 thread UUID、thread name 或 `--last` 选择既有线程并开新 turn，不是原请求查询/重放。

### 能力矩阵

对照 [adapter contract](../research/adapter-contract.md) 能力矩阵的十行（`docs/research/adapter-contract.md:53-64`）。状态取值遵循该节约定；「不支持」仅以已检查的 CLI 操作面为据。

| 语义能力 | OpenCode v2.4.3 | Codex 0.171.0-alpha.13.2 |
| --- | --- | --- |
| 读取固定 Snapshot | 通过 — pin 与 save 回执一致（`sha256:74a98…`），参照树与两次导出树逐文件一致，固定树目录 0500/文件 0400 — `B-save-readtree.log`、`B1-tree-verify.log` | 未验证：仅沙箱层文件读取，非模型读取 — `C1-codex-sandbox-read.log`、`C2-codex-errors.log`（C2d） |
| 固定后移动活动指针仍读取原输入 | 未验证：未移动活动指针；`B1-tree-verify.log` 里的 edit 树是未保存编辑，不等于指针移动 | 未验证：未移动活动指针，未测 — `report.md` |
| 固定输入缺失或损坏时显式失败 | 未验证：仅测缺失对象（read-tree 与 debug agents 均 exit 1，fail closed；归还后 exit 0），损坏样本未测 — `B3-unavailable-snapshot.log`、`B3-restore-check.log` | 未验证：未构造缺失或损坏输入 — `C2-codex-errors.log` |
| 证明实际消费声明输入 | 未验证：未见 CLI 证据 — `D-capability-surface.log` | 未验证：沙箱读取哈希只证明文件可读，不证明模型消费 — `C2-codex-errors.log` |
| 提交本地变化或结果 | 未验证：需模型调用；固定树不可写只说明导出树只读，edit 树未提交 — `B2-commit-blocked.log` | 未验证：需模型调用；只读沙箱没有提交路径 — `C2-codex-errors.log` |
| 显式报告提交冲突 | 未验证：未产生提交，未触发冲突路径 — `report.md` | 未验证：未产生提交，未触发冲突路径 — `report.md` |
| 按原请求查询结果 | 不支持 — 操作面只有 session（`session list/export/import`、`run --session`），无 request-id — `D-capability-surface.log` | 不支持 — 只有 thread（`exec resume` 按 UUID、thread name 或 `--last` 选择），无 request-id — `D-capability-surface.log`、`C3-codex-identity.log` |
| 同请求幂等重放 | 不支持 — 操作面无重放命令 — `D-capability-surface.log` | 不支持 — `resume` 按既有 thread 开新 turn，不是原请求重放 — `C3-codex-identity.log` |
| 确认原请求从未发出 | 不支持 — 已检查的 CLI 操作面未见此操作 — `D-capability-surface.log` | 不支持 — 已检查的 CLI 操作面未见此操作 — `D-capability-surface.log` |
| 请求取消并确认生效 | 未验证：需模型驱动的运行中 turn；SIGINT 只是进程级旁证，不等于语义取消结果 — `B4-interrupt.log`、`B4-interrupt2.log` | 未验证：需模型驱动的运行中 turn，未测 — `report.md` |

### 证据与边界

证据根：`~/.local/state/molt/work/2026-12-01-m2-adapter/`，目录 0700、文件 0600，24 个被索引文件，另有 `INDEX.log`（记录逐个 sha256）。

以上结论只覆盖无模型、无副作用的路径（固定快照读取、参数与失败处理、只读沙箱）。**不表示 M2 验收完成**，也不改变 Phase 1 的完成条件；契约层能力矩阵若需变更，另由维护者裁决。
