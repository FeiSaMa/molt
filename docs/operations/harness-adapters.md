# M2-01 OpenCode pinned-read adapter validation

**Status** — Scoped to reading a pinned snapshot with synthetic inputs. M1 and M2 acceptance remain open. The 2026-12-05 candidate rerun adds no-model pinned-input observations only; no capability row becomes `supported`, and native OpenCode submit/recovery and Codex model behavior remain unverified.

## OpenCode profile

- Observed `opencode v2.4.2` from `opencode --version`. Record the actual version for each run.
- Commands `molt project opencode -- debug agents` and `molt project opencode -- debug config`. Supply `--config <project.json>` before `opencode` when invoking the project CLI directly.
- The wrapper exports the active snapshot as a fresh read-only tree and launches the `opencode` on `PATH` with `--standalone` and that tree as its working directory. It creates a temporary `HOME` beside the tree under the configured exports directory and sets `XDG_CONFIG_HOME`, `XDG_DATA_HOME`, `XDG_CACHE_HOME`, and `XDG_STATE_HOME` to `config`, `data`, `cache`, and `state` beneath that home. It forwards non-`OPENCODE_*` host variables with those path overrides, drops inherited `OPENCODE_*` variables, and sets `OPENCODE_DISABLE_AUTOUPDATE` and `OPENCODE_DISABLE_MODELS_FETCH` to `true`.
- With the synthetic configuration, `debug agents` inspects local configuration without a model call. Stdout is the OpenCode agent list as a JSON array, including the agent from `.opencode/agents/demo.md`. `debug config` inspects the effective configuration. The wrapper emits `{"snapshot": "<bare digest>", "tree": "…"}` on stderr before launching OpenCode. The pin `snapshot` is a bare digest; only the project tree index records it with a `sha256:` prefix. OpenCode diagnostics can follow the pin.
- Both tests save the agent with description `Synthetic pinned agent`, then change the edit directory to `Unsaved edit agent`. They verify that a fresh export contains the saved content and compare contents and modes exactly for the edit directory, reference export, and workspace paths outside `project-state/trees.jsonl`. They verify that `project-state/trees.jsonl` preserves its original bytes as a prefix and retains mode `0600`. Exactly one nonempty JSONL record is appended with `role` set to `opencode`, `snapshot` matching the stderr pin with a `sha256:` prefix, and `branch` set to `null`. OpenCode can create logs or local data under its temporary HOME and XDG paths.
- Invalid wrapper arguments or an unavailable snapshot can fail before a pin is emitted. A missing executable can fail after the pin is emitted. After a successful launch, the exit status comes from OpenCode. Check the exit status, pin and expected stdout together.
- CI runs a fake executable to check the wrapper arguments, working directory, temporary paths, and both `OPENCODE_DISABLE_*` settings. The real `debug agents` probe checks the saved description in the agent list and passes only `PATH` to the wrapper, leaving host provider credentials and proxy variables out of the probe. It runs when `opencode --version` succeeds and reports a skip reason when the executable or version probe is unavailable.

## Codex profile

- Observed version `codex-cli 0.171.0-alpha.13.2`.
- The prior local trial ran `codex exec -C <pinned-tree> -s read-only --skip-git-repo-check -` with a read-only prompt on stdin. Codex read `opencode.json` and `.opencode/agents/demo.md` and reported `---` as the first line of `demo.md`. The SHA-256 `ec5918f4685cfc5510b7aaf479e0fee4cda0a6c5e511c92dbb00ab79aa3b4d78` identifies the older input with description `Pinned demo agent`. The current test fixture `DEMO_TEXT` uses `Synthetic pinned agent`.
- The historical input is at `/tmp/opencode/opencode-adapter-probe.tfidchmx/export/molt-tree-r4_nk2en/project/.opencode/agents/demo.md`. This temporary local evidence may disappear when `/tmp` is cleaned. The trial did not observe writes to the pinned tree or external account or business actions; it did not take a before/after filesystem snapshot, so this is an observation, not proof of zero writes.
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

Debug/sandbox/fake/caller-mediated/local-CLI observations are scoped observations only. They never promote a Harness capability to `supported`; a capability row needs an Adapter revision, the exact command, executable identity, and evidence for that exact scenario. Absence from a partial help list or document is not evidence of `unsupported`.

Observations about third-party access apply only to the recorded runs. Stronger isolation requires a clean environment and filesystem or network namespaces where those boundaries are needed.

See the related contracts for [Version CLI and isolated OpenCode setup](version-cli.md), [Workspace Reader](workspace-reader-contract.md), and [external integration](external-integration.md).

## M2 实测结果（历史记录，2026-12-01 早前）

本节记录 2026-12-01 在仓库外隔离环境（`HOME`、`XDG_*`、`TMPDIR` 均指向 `/tmp/opencode/m2-adapter-Q2EFk6`，0700）中对 M2-01/02 执行端适配的实测结果。全程未调用模型，未访问真实账号与外部服务；本次未观察到对真实用户 state 的写入，但未做前后文件树快照验证。主要命令与原始输出保存在证据目录，部分探索性尝试只有摘要（见 `report.md`）。

### 环境

- OpenCode：`opencode v2.4.3`，`/usr/bin/opencode`，sha256 `3438a54faee80495bb4f16cdf38dcf4d0a32ae76009bab2c500e9ca790811040`（前缀 `3438a54f`），`--version` exit 0。
- Codex：`codex-cli 0.171.0-alpha.13.2`（**alpha 预发布版本**，非稳定版），`/usr/local/bin/codex` → `/usr/lib/chatgpt/resources/codex`，sha256 `13f4960291147ba63dca2508920962f97dccf8710e11cb931125048b5436e9b2`（前缀 `13f49602`），exit 0。
- 本地状态后端（实测二进制）：`/home/feisama/dev/molt/target/debug/molt-kernel`，mtime 2026-11-29 15:33，sha256 `9ed22b176dee439ebfd40b22b13fb880c27137a9f0e093302499ec4df0884164`。源码基准记录：`git log -1 --format='%h %ci' -- crates/ src/ Cargo.toml` 为 `adf1462`（2026-11-29 14:37）；`git diff --stat adf1462..origin/main -- kernel/ crates/ src/ Cargo.toml Cargo.lock` 输出为空，即从该提交到当前 `origin/main` 没有 Rust 源码变更。**构建来源未独立绑定**：没有构建日志或可复现构建记录，mtime 只能说明文件在该时刻被写入。

### OpenCode 深化（无模型路径）

- **固定快照读取**：stderr pin 与 `save` 回执中的 snapshot 一致（pin 与回执均为裸 digest `74a983809c341d2a74684232ae29767b32cae87f66618af17f1c6192c908614d`；`sha256:` 前缀只出现在 `project-state/trees.jsonl` 的索引字段）。参照树与两次新导出树逐文件一致（`IDENTICAL`）；固定树目录权限 0500、文件 0400，本次以当前用户对固定树的两次写入尝试（创建文件、追加写入）均被拒（`Permission denied`，`B2-commit-blocked.log`）。
- **错误处理**：
  - 无效参数：缺少 `-- run …` / `-- debug …`、`run --server`、`debug agents` 多余参数，三类均 exit 2，stderr 指明具体原因。
  - 快照不可用：`read-tree` 与 `project opencode -- debug agents` 均 exit 1（fail closed），stderr 为 `error: io_error: No such file or directory (os error 2)`，未指明缺失对象，诊断信息偏弱。对象归还后同一操作 exit 0，agent 数（8）与 demo 描述不变（`B3-restore-check.log`）。
  - 缺可执行文件：exit 1，且先向 stderr 发出 pin，随后报 `[Errno 2] No such file or directory: …/emptybin/opencode`。

### Codex 单独实测（沙箱层，无模型路径）

历史配置为 `$CODEX_HOME/config.toml` 定义 `default_permissions = "ro"` 与 `[permissions.ro] filesystem = {}`。**该配置不能作为只读基线**：`filesystem = {}` 是零授权，重测时 `codex sandbox -P ro -- cat <tree>/a.txt` 以 exit 1 失败，stderr 为 `bwrap: execvp /usr/lib/chatgpt/resources/codex: No such file or directory`；只读根应使用 `-P :read-only` 或 `filesystem = {"/" = "read"}`（后者重测 exit 0 且读到文件内容，`13-codex-filesystem-probe.log`）。

- 历史记录称 `codex sandbox -P ro` 读取 `demo.md` exit 0，sha256 `f75faaf6843366016bd62a0801acd89ea98d0e8ea7b17ed48c00f241abb8cc35`，与该次固定树一致（13 个导出树同值）。该结果无法用上述零授权配置复现，保留为历史记录，不作为只读基线证据。这是沙箱层文件读取，不是模型驱动读取。
- 写固定树内路径与越界写 `/tmp/oob-test.txt` 均 exit 1，stderr 为 `Read-only file system`，目标文件未生成。
- `codex exec -s bogus` exit 2，`possible values: read-only, workspace-write, danger-full-access`。

实测约束：三次用未定义 profile 名（`read-only`、`readonly`、`default`）调用 `-P` 时，均打印同一诊断 `default_permissions requires a [permissions] table`，该日志记录的退出码为 0。**该 exit 0 是管道码误读**：日志来自 `… | head`，记录的是 `head` 的退出码；2026-12-01 晚些时候无管道重测 `codex sandbox -P read-only -- true` 为 exit 1，`set -o pipefail` 下同一命令为 exit 3；缺少参数 `codex sandbox -P` 为 clap exit 2；命令退出码 7 透传为 exit 7（`12-codex-exit-code-probe.log`）。仅此几个探针，未覆盖其他 profile 配置。报告记载（原始日志未留存）：`--sandbox-state-readable-root` 指向非 `/` 根时沙箱内 exec 失败（exit 101 panic），因此读边界只测到 root=`/` 的只读根。

### 未验证项

1. 需要模型调用的 OpenCode 提交状态与未知结果恢复：受管文件修改保存（B2），以及按原 request 查询/恢复（B4）。
2. `codex exec` 模型驱动读取（`codex exec -s read-only`），本次只测到沙箱运行时。
3. 两端 `cancel`：需先有模型驱动的运行中 turn。
4. 两端 `execution_input_attestation`：未见 CLI 证据，未验证（contract 亦记为未验证）。
5. Codex 未知结果查询/重放：无 request-id 语义；`exec resume` 按 thread UUID、thread name 或 `--last` 选择既有线程并开新 turn，不是原请求查询/重放。

### 能力矩阵

对照 [adapter contract](../research/adapter-contract.md) 能力矩阵的十行（`docs/research/adapter-contract.md:53-64`）。状态取值遵循该节约定：「不支持」表示已确认缺失，「未验证」表示证据不足。只在已检查的 CLI 操作面里没看到某项操作，不足以判定「不支持」，此类行记为「未验证」并注明观察范围。

| 语义能力 | OpenCode v2.4.3 | Codex 0.171.0-alpha.13.2 |
| --- | --- | --- |
| 读取固定 Snapshot | 未验证（历史观察）：pin 与 save 回执一致（两者均为裸 digest `74a98…`；索引字段才带 `sha256:`），参照树与两次导出树逐文件一致，固定树目录 0500/文件 0400 — `B-save-readtree.log`、`B1-tree-verify.log` | 未验证：仅沙箱层文件读取，非模型读取 — `C1-codex-sandbox-read.log`、`C2-codex-errors.log`（C2d） |
| 固定后移动活动指针仍读取原输入 | 未验证：未移动活动指针；`B1-tree-verify.log` 里的 edit 树是未保存编辑，不等于指针移动 | 未验证：未移动活动指针，未测 — `report.md` |
| 固定输入缺失或损坏时显式失败 | 未验证：仅测缺失对象（read-tree 与 debug agents 均 exit 1，fail closed；归还后 exit 0），损坏样本未测 — `B3-unavailable-snapshot.log`、`B3-restore-check.log` | 未验证：未构造缺失或损坏输入 — `C2-codex-errors.log` |
| 证明实际消费声明输入 | 未验证：未见 CLI 证据 — `D-capability-surface.log` | 未验证：沙箱读取哈希只证明文件可读，不证明模型消费 — `C2-codex-errors.log` |
| 提交本地变化或结果 | 未验证：需模型调用；固定树不可写只说明导出树只读，edit 树未提交 — `B2-commit-blocked.log` | 未验证：需模型调用；只读沙箱没有提交路径 — `C2-codex-errors.log` |
| 显式报告提交冲突 | 未验证：未产生提交，未触发冲突路径 — `report.md` | 未验证：未产生提交，未触发冲突路径 — `report.md` |
| 按原请求查询结果 | 未验证 — 观察范围：已检查的操作面只有 session（`session list/export/import`、`run --session`），未见 request-id；未穷尽 CLI 能力，不足以判定缺失 — `D-capability-surface.log` | 未验证 — 观察范围：已检查的操作面只有 thread（`exec resume` 按 UUID、thread name 或 `--last` 选择），未见 request-id；未穷尽 CLI 能力，不足以判定缺失 — `D-capability-surface.log`、`C3-codex-identity.log` |
| 同请求幂等重放 | 未验证 — 观察范围：已检查的操作面未见重放命令；未穷尽 CLI 能力，不足以判定缺失 — `D-capability-surface.log` | 未验证 — 观察范围：`resume` 按既有 thread 开新 turn；未穷尽 CLI 能力，不足以判定缺失 — `C3-codex-identity.log` |
| 确认原请求从未发出 | 未验证 — 观察范围：已检查的操作面未见此操作；未穷尽 CLI 能力，不足以判定缺失 — `D-capability-surface.log` | 未验证 — 观察范围：已检查的操作面未见此操作；未穷尽 CLI 能力，不足以判定缺失 — `D-capability-surface.log` |
| 请求取消并确认生效 | 未验证：需模型驱动的运行中 turn；SIGINT 只是进程级旁证，不等于语义取消结果 — `B4-interrupt.log`、`B4-interrupt2.log` | 未验证：需模型驱动的运行中 turn，未测 — `report.md` |

本表保留历史验收判断；下一节记录本轮无模型观察，不据此把任何行升级为「支持」，也不改变契约层状态。

### 证据与边界

证据根：`~/.local/state/molt/work/2026-12-01-m2-adapter/`，目录 0700、文件 0600，24 个被索引文件，另有 `INDEX.log`（记录逐个 sha256）。

以上历史结论只覆盖无模型路径（固定快照读取、参数与失败处理、只读沙箱）；本次历史运行未做前后文件树快照验证，因此只表示「未观察到真实用户 state 写入」，不能作为零写入证明。**不表示 M2 验收完成**，也不改变 Phase 1 的完成条件；契约层能力矩阵若需变更，另由维护者裁决。本轮带快照验证的隔离测试另见下一节。

## 本轮实测：固定输入后移读取（2026-12-01，B-D1/B-D2）

本节记录 2026-12-01 晚些时候在一次性受控边界内对固定输入的复测。**版本号、输出结构与 CLI 行为均为当日观测（volatile）**，跨版本可能变化；结论只覆盖记录的命令与输入。

### 场景观察表

| 场景 | 类别 | 是否调用模型 | 观察 | 证据 |
| --- | --- | --- | --- | --- |
| `molt project opencode -- debug agents`：wrapper 发布 A 并发出 pin、gate 阻塞；保存 B 后 `molt version status` 显示 `active=B`；gate 放行真实 `/usr/bin/opencode` | 真实无模型（真实二进制，合成输入） | 否 | 放行前进程是 gate 包装脚本，放行后 `/proc/<pid>/cmdline` 为 `/usr/bin/opencode --standalone debug agents`，cwd 仍是 A 树；输出含 `Pinned A agent`，不含 `Pinned B agent` | `test-artifacts/opencode-agents-pinned-a/`（`pin.json`、`status-after-b.json`、`cmdline-before.txt`、`cmdline-after.txt`、`released-cwd.txt`、`harness-stdout.txt`） |
| `molt project opencode -- debug config`：同上顺序 | 真实无模型（真实二进制，合成输入） | 否 | 输出只断言 A 独有路径与值：`<A-tree>/opencode.json` + `{"instructions": ["a-only-instructions.json"]}`；不含 B 的指令 | `test-artifacts/opencode-config-pinned-a/` |
| `molt project read-tree` 固定 A，保存 B 后 `active=B`，`codex sandbox -P :read-only` 读 A 树文件 | 真实无模型（真实二进制，合成输入） | 否 | `a-only.txt` 输出字节与 sha256 等于 A；B 树不含该文件 | `test-artifacts/codex-read-pinned-a/`（`codex-read.json`、`save-B.json`、`status-after-b.json`） |
| `codex sandbox -P :read-only` 写拒测试：先证明 A 树外目标在沙箱外可写，再用同一 profile 写 A 树内新文件与 A 树外目标 | 真实无模型（真实二进制，合成输入） | 否 | 沙箱外写入成功；两次沙箱内写入均非零退出、`attempted` 证明子命令执行、两处目标未变；A 树 0500/0400 在丢弃 `cap_dac_override` 后也拒绝无沙箱写入（旁证） | `test-artifacts/codex-deny-writes/`（`write-probe.json`） |
| A 独有 CAS 对象缺失：`molt project opencode -- debug agents` | 真实 molt + 合成 harness（未启动） | 否 | exit 1，`error: io_error: No such file or directory (os error 2)`；无 pin、无新导出树、`trees.jsonl` 不变、harness 标记未生成 | `test-artifacts/missing-object/failure.json` |
| A 独有 CAS 对象损坏：对象字节与 digest 不符 | 真实 molt + 合成 harness（未启动） | 否 | exit 1，`error: integrity_error: hash mismatch`；无 pin、无新导出树、`trees.jsonl` 不变、harness 标记未生成 | `test-artifacts/corrupt-object/failure.json` |
| active=B 时显式导出损坏的 A：`molt version export <A> --into <dir>` | 真实 molt（单列证据） | 否 | exit 1，`integrity_error`，导出目录为空 | `test-artifacts/export-corrupt-a/export.json` |
| 现有 `tests/test_opencode_adapter.py` 的 fake wrapper 与真实 `debug agents` 冒烟 | 合成（fake 部分）/ 真实无模型（冒烟部分） | 否 | 4 passed | `38-pytest-regression.log` |
| 模型驱动读取、提交、取消、`execution_input_attestation` | 未验证 | 是（需模型） | 本轮未覆盖 | — |

### 边界与限定

- **真实 `debug agents` / `debug config` 输出不是 `execution_input_attestation`。** 它们只证明该进程读取了其 cwd 下的配置；不证明模型消费了声明输入，也不证明运行输入身份。
- **Codex `sandbox` 读取不是模型读取。** 它只证明沙箱运行时能读取 A 树文件；不覆盖 `codex exec` 的模型调用。
- `debug config` 的输出是 `{type, path, info}` 数组，含全局/项目多源，结构未文档化且跨版本可变；测试只断言 A 独有路径/值，不做全量等值比较。
- 隔离档位是「lo up + 无默认路由」：bubblewrap 把宿主根只读绑定（`--ro-bind / /`），宿主根上的其他文件仍可见但不可写；运行期宿主 HOME、全部 XDG 基础目录（`XDG_CONFIG_HOME`、`XDG_DATA_HOME`、`XDG_STATE_HOME`、`XDG_CACHE_HOME`、`XDG_RUNTIME_DIR`）与 `/run`、`/tmp`、`/var/tmp`、`/dev/shm` 先按 carve-out 重挂、再由私有 tmpfs 统一遮蔽，最后只重新挂出必要 carve-out：一次性 workspace / 测试临时根（可写）、源码 checkout 与 uv Python 前缀（只读）。该顺序保证即使 checkout 位于 HOME 下、uv 前缀位于 XDG 目录下、per-test 根位于 `/tmp` 下，重挂也不会把保护路径的其余宿主内容带回沙箱。carve-out 的豁免范围与原因：一次性测试根供 molt workspace、私有 `TMPDIR` 与 harness 写入；checkout 与 uv Python 前缀只读，供 Python、stdlib 与测试模块加载。启动真实二进制前若受保护路径落在任一重挂路径内（会被该重挂重新暴露）、是文件、是沙箱根、无法遮蔽，或**自定义 XDG 基础目录**（环境变量显式设置且不等于默认 `$HOME/...`，运行时目录默认 `/run/user/<uid>`）位于任一重挂路径之上或与之相等，直接以 `BLOCKED prerequisite` 失败，不启动沙箱；普通 HOME、默认 XDG 目录与 `/tmp` 等系统目录下的 checkout、uv 前缀和一次性测试根仍保留 carve-out。挂载完成后逐项做非写入核验：`/proc/self/mountinfo` 中 `/` 的所有挂载项与只读 carve-out 的最终挂载项含 `ro`、可写 carve-out 的最终挂载项不含 `ro`；每个受保护路径的目录列举为空或 ENOENT，唯一例外是以 carve-out 路径链出现的组件，且链上每一级只出现下一级组件；宿主探针路径不可达；workspace 与私有 `TMPDIR` 只在一次性夹具内实际写入。自检不写宿主路径、不创建或删除宿主哨兵，也不向 `/`、`/etc`、checkout 写探针。网络在同一 bwrap 内用嵌套 `unshare -Urn` 建立用户+网络命名空间（本机 bwrap 0.13.1 的 `--unshare-net` 下 loopback 无法获得 `CAP_NET_ADMIN`，实测 `ip link set lo up` 报 `Operation not permitted`），启动真实二进制前只验证接口仅 `lo`、`/proc/net/route` 无默认路由、`127.0.0.1` 可连接；自检不发起任何外网连接。该档位不宣称「所有宿主文件不可见」：宿主根其余部分仍是只读可见，受保护的是上述路径的内容，carve-out 子树按设计可见。
- 宿主身份为非特权 uid 1000；嵌套用户命名空间内显示 uid 0。为避免 userns 的 `CAP_DAC_OVERRIDE` 绕过 0500/0400，拒写测试的沙箱命令经 `capsh --drop=cap_dac_override,cap_dac_read_search` 执行；此时导出树权限本身也能拒写，作为沙箱外对照的旁证。
- 真实用户 state 用元数据文件树快照（mode/size/mtime/uid/链接目标）对照，排除活跃服务会自行写入的日志/数据库/会话目录；本轮未观察到其他变化。该检查不是全量内容哈希，也不覆盖 `/proc` 等其他进程可见性。
- 该模块的普通回归入口与严格验收入口分开。普通 `pytest -q`（含 CI 步骤）在缺 `MOLT_KERNEL_BIN`、`opencode`/`codex`、`bwrap`/`unshare`/`ip`/`capsh` 时逐用例 skip，`-rs` 显示具体原因，pytest 退出码为 0；文件路径写错、零收集或收集错误仍为非零退出并会使 CI 步骤失败（不固定具体状态码）。严格入口 `MOLT_KERNEL_BIN=<kernel> MOLT_REQUIRE_REAL_HARNESS=1 pytest -q -rs tests/test_real_harness_pinned_inputs.py` 缺任一前置即失败。隔离自检（受保护路径不可见、根与只读 carve-out 只读、仅 `lo` 且无默认路由、loopback 可用）失败时报告 `BLOCKED prerequisite` 并判失败，不 skip，不降级为未隔离运行；宿主路径规范化失败、自检启动失败与自检超时同样以 `BLOCKED prerequisite` 报告。
- 遮蔽与重挂计划另有合成单元测试 `tests/test_harness_isolation_plan.py`：保护路径为 checkout 祖先（重挂位于保护路径内）、保护路径在 checkout 内、保护路径为文件、自定义 XDG 位于重挂源之上/与之相等、默认 HOME/XDG carve-out、路径规范化失败等情形都只使用 pytest 一次性目录，覆盖最终挂载顺序（tmpfs 遮蔽之后才重挂 carve-out）、危险配置拒绝启动与 carve-out 链投影，不写真实宿主路径。另有合成启动用例：自定义 `XDG_CONFIG_HOME` 指向 checkout 祖先时在启动 `Popen` 前即 `BLOCKED prerequisite`，默认布局则正常建计划且同样不启动进程。CI 在真实 harness 步骤前单独运行该纯单测，不依赖 kernel 或宿主 harness。
- 本轮**不表示 M2 验收完成**，不改变 Phase 1 完成条件，也不修改 `docs/research/adapter-contract.md` 的规范矩阵。

### 本轮记录

- 基线：`origin/main` `60391d6`（2026-12-01），分支 `m2/real-harness-conformance`。
- OpenCode：`opencode v2.4.3`，`/usr/bin/opencode`，sha256 `3438a54faee80495bb4f16cdf38dcf4d0a32ae76009bab2c500e9ca790811040`，`--version` exit 0（隔离内重测）。
- Codex：`codex-cli 0.171.0-alpha.13.2`（alpha 预发布），`/usr/local/bin/codex` → `/usr/lib/chatgpt/resources/codex`，sha256 `13f4960291147ba63dca2508920962f97dccf8710e11cb931125048b5436e9b2`，`--version` exit 0（隔离内重测）。
- 本地状态后端：`/home/feisama/dev/molt/target/debug/molt-kernel`，sha256 `9ed22b176dee439ebfd40b22b13fb880c27137a9f0e093302499ec4df0884164`；测试复制到一次性目录，记录同一 sha256。
- 测试命令（cwd 为仓库根）：
  `MOLT_KERNEL_BIN=/home/feisama/dev/molt/target/debug/molt-kernel MOLT_REQUIRE_REAL_HARNESS=1 MOLT_EVIDENCE_DIR=~/.local/state/molt/work/2026-12-01-real-harness-conformance/test-artifacts PYTHONDONTWRITEBYTECODE=1 uv run --extra dev --python 3.12.13 pytest -q -rs tests/test_real_harness_pinned_inputs.py`
  exit 0，7 passed。
- 回归：`pytest -q -rs tests/test_opencode_adapter.py tests/test_harness_conformance.py` exit 0，4 passed；`ruff check .` exit 0。
- 证据根：`~/.local/state/molt/work/2026-12-01-real-harness-conformance/`（目录 0700，文件 0600）。原始日志包括 `01-harness-versions.log`、`02-isolation-probe.log`、`12-codex-exit-code-probe.log`、`13-codex-filesystem-probe.log`、`27-pytest-real-harness-all.log`、`36-pytest-real-all.log`、`37-ruff-all.log`、`38-pytest-regression.log`；逐测试证据在 `test-artifacts/<scenario>/`。

## 2026-12-05 候选：固定输入无模型复测与能力围栏

本节记录 2026-12-05（UTC）在仓库外一次性受控边界内对同一固定输入测试模块的复测。**版本号、输出结构与 CLI 行为均为当日观测（volatile）**，结论只覆盖记录的命令与输入；不表示 M2 验收完成，也不改变 [adapter contract](../research/adapter-contract.md) 的规范矩阵。

### 环境与命令

- 工作基线：`dc7a6b94aa1142c89218dc156fc8c8cb811dfb55`（2026-12-05）；候选为该节所在提交。复测的系统快照、日志和逐测试证据位于仓库外证据目录。
- OpenCode：`opencode v2.4.4`，`/usr/bin/opencode`，sha256 `1224552c2037c231e7a1647b6b08e6ac9060178e0ee4e2446c3c13116b581058`。
- Codex：`codex-cli 0.173.0-alpha.4.1`（alpha 预发布），`/usr/local/bin/codex` → `/usr/lib/chatgpt/resources/codex`，sha256 `d4ecbfd77bf580de8e10c5c6f1044939e85f239338cb47b865bfae282d664dcc`。
- 本地状态后端：仓库外新鲜 fault-injection 构建，`cargo build --locked -p molt-kernel --features fault-injection --target-dir <repo-external>/target`，sha256 `136390daedcd31a92b0f9a651491ff6bf9b3ff5728aa19253e46deb80afbe5c3`。
- 命令（cwd 为仓库根）：`MOLT_KERNEL_BIN=<built-kernel> MOLT_REQUIRE_REAL_HARNESS=1 MOLT_EVIDENCE_DIR=<evidence>/pinned PYTHONDONTWRITEBYTECODE=1 uv run --locked --extra dev --python 3.12.13 pytest -q -rs --basetemp <repo-external>/pinned tests/test_real_harness_pinned_inputs.py`。
- 结果：`7 passed`，无 skip、无模型调用、无外部账号。逐测试证据包括 `isolation.json`、`harness.json`、`pin.json`、`status-after-b.json`、`save-B.json`、`codex-read.json`、`write-probe.json`、`failure.json` 与 `isolation-commands.jsonl`。

### 本轮观察（均非 Harness 能力证明）

- OpenCode `debug agents` / `debug config`：真实的 `/usr/bin/opencode` 在 gate 放行后以固定树 A 为 cwd 读取；保存 B 并把活动指针移到 B 后，进程仍读到 A 独有的 agent 描述与配置项，不含 B 的内容。固定树 A 的内容和权限在前后快照中未变。这是 local-CLI / debug 观察，不是模型读取。
- OpenCode 固定输入缺失或损坏：缺少 A 独有 CAS 对象时 `project opencode` exit 1 且 pin 之前失败，无新导出树、无索引追加、无 harness 启动；损坏对象以 `integrity_error` 同样失败。这是 molt CLI 导出路径的观察，不是 OpenCode 自身行为。
- Codex 沙箱读取：`codex sandbox -P :read-only` 读取 A 树中 B 已删除的文件，字节与 sha256 等于 A；这是沙箱运行时读取，不是 `codex exec` 模型读取。
- Codex 写拒绝：同一沙箱 profile 下 A 树内新文件与树外目标写入均非零退出，目标未生成；`attempted` 表明子命令已执行。这是沙箱层观察。
- OpenCode / Codex 的提交、冲突、原请求查询、幂等重放、未发出确认与取消：本轮未覆盖。历史记录中“未见 request-id”只是已检查操作面的观察，不是能力缺失结论。

### 能力矩阵：OpenCode v2.4.4

| 语义能力 | 状态 | 本轮观察范围与证据 |
| --- | --- | --- |
| 读取固定 Snapshot | 未验证 | local-CLI / debug 观察：A 固定后保存 B 且 `active=B`，gate 放行进程仍以 A 为 cwd；`opencode-agents-pinned-a`、`opencode-config-pinned-a` 的 `pin.json`、`cmdline-*.txt`、`status-after-b.json`。不是模型读取。 |
| 固定后移动活动指针仍读取原输入 | 未验证 | 同一 gate 观察：活动指针从 A 移到 B 后仍读 A 独有内容；固定树快照前后一致。仍是 local-CLI 观察。 |
| 固定输入缺失或损坏时显式失败 | 未验证 | `missing-object/failure.json`、`corrupt-object/failure.json` 覆盖 molt CLI 导出路径的 fail closed；未构造 Harness 侧输入处理场景。 |
| 证明实际消费声明输入 | 未验证 | 无 `execution_input_attestation` 证据；debug 输出只证明进程读取 cwd 配置。 |
| 提交本地变化或结果 | 未验证 | 无模型调用；debug 路径没有提交。 |
| 显式报告提交冲突 | 未验证 | 未产生提交，未触发冲突路径。 |
| 按原请求查询结果 | 未验证 | 本轮未覆盖；历史“已检查操作面未见 request-id”不构成不支持结论。 |
| 同请求幂等重放 | 未验证 | 本轮未覆盖。 |
| 确认原请求从未发出 | 未验证 | 本轮未覆盖。 |
| 请求取消并确认生效 | 未验证 | 无模型驱动的运行中 turn。 |

### 能力矩阵：Codex 0.173.0-alpha.4.1

| 语义能力 | 状态 | 本轮观察范围与证据 |
| --- | --- | --- |
| 读取固定 Snapshot | 未验证 | 沙箱层读取：A 固定后保存 B，`codex sandbox -P :read-only` 读取 A 独有文件，字节与 sha256 等于 A；`codex-read-pinned-a/codex-read.json`。不是模型读取。 |
| 固定后移动活动指针仍读取原输入 | 未验证 | 同一沙箱观察；活动指针已到 B，A 树文件仍可读。 |
| 固定输入缺失或损坏时显式失败 | 未验证 | 未对 Codex 构造缺失或损坏输入；molt CLI 的缺失/损坏观察不替代 Harness 行为。 |
| 证明实际消费声明输入 | 未验证 | 沙箱读取哈希只证明文件可读，不证明模型消费。 |
| 提交本地变化或结果 | 未验证 | 只读沙箱没有提交路径，未调用模型。 |
| 显式报告提交冲突 | 未验证 | 未产生提交。 |
| 按原请求查询结果 | 未验证 | 本轮未覆盖；`exec resume` 按既有 thread 开新 turn，不是原请求查询。 |
| 同请求幂等重放 | 未验证 | 本轮未覆盖。 |
| 确认原请求从未发出 | 未验证 | 本轮未覆盖。 |
| 请求取消并确认生效 | 未验证 | 无模型驱动的运行中 turn。 |

### 能力围栏

- debug、sandbox、fake 可执行文件、caller-mediated 与 local-CLI 观察都只是限定范围的观察，不能把任何一行升级为「支持」。
- 原生 OpenCode 提交与未知结果恢复、Codex 模型驱动读取均保持「未验证」；本轮证据不能替代 M2 的必验对象。
- 上一节与更早的历史记录保持原文；本节不重写历史结论，也不把「未观察到某项」当作「不支持」。

### 证据与边界

证据根：`~/.local/state/molt/work/2026-12-05-harness-submit-recovery/`（目录 0700，文件 0600），关键文件为 `01-kernel-sha256.txt`、`02-pinned-real-harness.log`、`03-environment.txt` 与 `pinned/<scenario>/`。隔离仍为「宿主根只读 + protected path tmpfs 遮蔽 + carve-out 重挂 + 嵌套 user/network namespace，仅 lo、无默认路由」，自检通过；未发起外网连接。该复测不表示 M2 验收完成，不改变 Phase 1 完成条件或 reader/retention 契约。

### D5 单次本地模型 dispatch（caller-mediated，2026-12-05）

本次经明确授权，在一次性边界内启动一个 trial-owned `llama-server` 并执行一次 OpenCode 模型 dispatch。结论只覆盖下列版本、命令、合成输入与运行环境，不表示原生 OpenCode 提交/恢复能力或 M2/Phase 1 完成。

- 执行端与模型：`opencode v2.4.4`，`/usr/bin/opencode`，sha256 `1224552c2037c231e7a1647b6b08e6ac9060178e0ee4e2446c3c13116b581058`；`llama-server` 为 `/usr/lib/llama.cpp-vulkan/llama-server`，sha256 `3d86ec8664937c55c48007e47acc48b6deb6ee5654eb3029215f193aee330df5`；模型 `qwen3.5-9B-Q4_K_M.gguf`，sha256 `02d45dc1cf451ba2475ac33b301c2dd8f985abe4c182ce04a1f2f5bf0260278d`；mmproj `mmproj-9B-F16.gguf`，sha256 `f836f08f921193f4d6b6a6952dba0a6fb116759d26a757bcb395d570d73976ca`。设备为 `Vulkan0: Intel(R) Graphics (PTL)`。`mmproj-9B-F16.gguf` 经用户明确授权作为本次单一 trial 的辅助 projector，只读挂载；它不是第二个模型，原生 OpenCode 提交/恢复与 `execution_input_attestation` 仍为未验证。授权记录：`~/.local/state/molt/work/2026-12-05-harness-submit-recovery/d5/13-user-authorization.md`。
- 边界：单个 bwrap 实例（`--unshare-net --clearenv --unshare-pid --unshare-ipc --unshare-uts --die-with-parent`）内嵌 `unshare -Urn`；只有 `lo`，无默认或非本地路由，`192.0.2.1` 与 `2001:db8::1` 查询均不可达；`/project` 是只读固定 A 树，`/private` 与 `/scratch` 为一次性可写目录；没有宿主 HOME、molt socket、凭据或继承 fd。服务只监听 `127.0.0.1:38411`。
- 命令：`llama-server --model /model/qwen3.5-9B-Q4_K_M.gguf --mmproj /model/mmproj-9B-F16.gguf --alias qwen3.5-9B-Q4_K_M.gguf --host 127.0.0.1 --port 38411 --device Vulkan0 --n-gpu-layers 999 --ctx-size 8192 --parallel 1 --no-webui`；同一实例内先运行 `opencode --standalone debug agents`，再运行 `opencode --standalone run --agent reader --model local/qwen3.5-9B-Q4_K_M.gguf --format json '<read seed.txt and reply one JSON object>'`（无 `--auto`；prompt 不含 seed 值）。
- 结果：OpenCode exit 0；`read` 工具读取 `/project/seed.txt`；最终文本事件严格为 `{"trial_value":"<32-hex seed>"}`。校验器确认恰好一个 `trial_value` 对象、值等于 seed、prompt 不含 seed。`debug agents` 的实际 reader 规则为 deny-all 之后 allow `read`/`glob`/`grep`，shell/edit 命中 deny。`/project` 前后快照逐字节一致；server 已停止、端口已关闭、无残留进程。
- caller-mediated commit：授权调用方（非模型）把已校验对象写入活动 edit 的 `trial-result.json`，`project preview` 显示 `add`，`project save --reason 'OpenCode synthetic trial' --reason-source 'harness-conformance'` 成功；generation 由 1 增至 2，snapshot `dbd0b4a21c5aeef916f4262e0fa2d4e892f23afadbfd5278dd2a8fa18760db18`，event `sha256:68841eab2ea0a75be2adb70dc18cf7576054015bfa27ead3ed8ad3ca4942739d`；原 request ID `synthetic-versions-744d01fc-5a4e-4436-81a1-219b4b33f199` 的 `request-status` 为 committed，`audit` 理由匹配。新固定树的 `trial-result.json` 与模型最终文本逐字节一致，旧 A 树不变。此前一次 caller-side 路径纠错产生 `changed:false` 且没有 `generation.commit`，随后才是唯一一次预期提交。
- 限定：这是一次 local-CLI/caller-mediated 模型读取与调用方提交，不是 OpenCode native submit/recovery，也不是 `execution_input_attestation`；本节的十行能力矩阵保持「未验证」。未使用 Codex、外部账号、付费 provider、业务写入或 CI，未重试 OpenCode。
- 证据：`~/.local/state/molt/work/2026-12-05-harness-submit-recovery/d5/`（0700）及 `raw/`；原始 NDJSON/stderr、bwrap argv、路由/设备、快照、save/status/audit 与 teardown 记录均为私有 0600 文件。
