# 独立试用记录

这份模板用于记录一位未参与实现的开发者，是否能只看公开手册把自己的本地程序接入 molt。默认使用合成或脱敏文件，不使用真实账号、校园系统、付费模型或正式服务。

先按[工作区快速开始](project-quickstart.md)选择源码或 Linux 安装包路径，运行双文件示例。示例会打印 `Demo directory`，目录中保留每步的 JSON 回执、固定读取结果和审计结果。再按快速开始的 Node.js reader 示例或[项目级 CLI 手册](version-cli.md#项目级-cli)，用自己的程序和可共享的测试文件复现固定读取。记录命令、输出和接入时遇到的问题。

A separately verified S1 offline kit, if supplied, has its own `offline-receiver.md`
procedure and evidence. Do not record an offline candidate without independent
input-isolation and no-egress verification.

## 目标试用者

优先邀请已经遇到实际工作流问题的开发者，关注他们的接入体验，避免以泛用户覆盖或 Star 数量为目标。

- **Agent Workflow Builder** 优先，指使用 OpenCode、Codex CLI、Claude Code 等工具构建工作流的人。
- **Prompt/Config Maintainer** 其次，关注提示词或配置的版本固定与恢复。
- **Agent Framework Developer** 是长期集成对象，初期需要更多沟通来核对框架与接入契约。

## 试用元数据

- 试用编号：
- 日期与时区：
- 操作者与实现关系：未参与实现 / 参与实现（若为后者说明原因）
- 收到的源码提交（如含未提交内容，另记源码清单 SHA-256）或候选包文件名：
- 收到的制品 SHA-256 与本机校验结果（如使用包）：
- 操作系统、架构、libc、Python、`uv`、`jq` 版本（如使用 Node.js，另记其版本）：
- 工作区、状态目录和证据目录：
- 输入标记：`synthetic` / `redacted`

源码试用以单个 tar 交付，目录外校验和绑定到同一个提交。以下模板保持空字段，由试用者本人填写；实现者不得预填结论。

**Integration Profile**

- 材料来源：源码 checkout / 本地构建 bundle / 原生候选包（如选原生候选包，另记是否包含 `/usr/share/molt/examples`）
- 接入方式：OpenCode / Codex CLI / 自写 Node reader / 自写 Bash 或 CLI 调用 / 其他（注明）
- 执行端名称与版本：
- 是否使用 molt 官方 Adapter：否 / 是（记录可定位的 commit 或包版本）
- 能力声明来源：官方声明文件 / 文档 / 自写判断（注明依据） / 不适用
- 是否使用模型或外部服务：本地试用默认否。外部服务、付费模型或正式环境仅在维护者另行授权后使用，并记录授权范围与服务类别。不得接入真实账号。

## 验收步骤

| 步骤 | 命令或操作 | 预期 | 实际结果与证据 |
| --- | --- | --- | --- |
| 初始化 | 按[快速开始](project-quickstart.md)运行源码或安装包示例。保存终端输出中的 `Demo directory` 路径。 | 示例创建独立工作区并完成 kernel socket 握手。 |  |
| 保存 A | 检查 `$demo/a.json`，记录 `.snapshot`。 | 两份受管文件以理由提交，回执包含快照 ID。 |  |
| 保存 B | 检查 `$demo/b.json`，记录 `.snapshot` 与 `.event`。 | 第二个快照包含修改后的完整文件，回执包含事件 ID。 |  |
| 固定读取 | 检查 `$demo/pinned-b.json` 和 `$demo/old-job.txt`。 | B 的 `{snapshot, tree}` 固定，旧读者读到 `full` 与 `Write a full report`。 |  |
| 回退 | 检查 `$demo/rollback.json`、`$demo/pinned-a.json` 和 `$demo/new-job.txt`。 | 活动版本切到 A；新读者读到 `short` 与 `Write a summary`，已固定的旧读者仍读 B。 |  |
| 审计 | 检查 `$demo/audit-b.json` 中 `.evidence.reason.text`。 | B 的事件可查到理由 `Use the full report format`。 |  |
| 接入自己的读者 | 按[快速开始中的 Node.js reader 示例](project-quickstart.md#use-a-nodejs-reader--接入-nodejs-作业)选择与候选匹配的命令，或记录自己的 CLI 调用。 | 作业启动时只读取一次并固定 `{snapshot, tree}`，结果记录快照 ID。 |  |
| 恢复 | 提交结果未知时，在执行命令的终端把 `demo` 设为本次示例打印的目录，把 `molt_demo_cli` 和 `molt_demo_kernel` 分别设为本次示例调用时传入的 CLI 和 kernel 的绝对路径，避免误用 `PATH` 中的其他版本。若 kernel 已停止，先在一个终端运行 `"$molt_demo_cli" version --workspace "$demo/w" serve --kernel "$molt_demo_kernel"`，重启同一 state。kernel 就绪后，在另一个终端运行 `"$molt_demo_cli" project --config "$demo/project.json" recover`，由 CLI 沿用原 request ID。底层 `molt version request-status` 用于查询，`molt version recover` 用于低阶恢复，见[恢复手册](version-cli.md#断线查询与恢复)。普通演示未触发恢复时填 `N/A`。 | 不得换新 request ID 重提；确认原请求最终状态后再继续写入。 |  |

### 源码归档（单 tar）交付与校验

试用材料只交付一个 tar，不在归档内放第二份校验文件或已解包副本。以下命令是制作者/Verify 的归档生成与再生核验，需在仓库根执行，`REV` 为已验收的干净提交，`ARTDIR` 为仓库外绝对目录。接收者不需要 checkout，也不要运行本块，直接按[快速开始的 archive 接收者块](project-quickstart.md#from-a-source-archive--从源码归档)完成校验、解包、构建、Bash 与 Node。

```bash
set -euo pipefail
REV=$(git rev-parse --verify HEAD)
TAG=$(git rev-parse --short=7 "$REV")
ARTDIR=/absolute/repo-external/artifact-dir
ARTNAME="molt-harness-submit-recovery-$TAG.tar"
mkdir -m 700 -p "$ARTDIR"
git archive --format=tar --prefix=molt/ -o "$ARTDIR/$ARTNAME" "$REV"
( cd "$ARTDIR" && sha256sum -- "$ARTNAME" > SHA256SUMS )
( cd "$ARTDIR" && sha256sum --strict -c SHA256SUMS )
test "$(git get-tar-commit-id < "$ARTDIR/$ARTNAME")" = "$REV"
test "$(git archive --format=tar --prefix=molt/ "$REV" | sha256sum | cut -d' ' -f1)" \
  = "$(cut -d' ' -f1 "$ARTDIR/SHA256SUMS")"
```

`SHA256SUMS` 只有一行，文件名为 tar 的 basename；`sha256sum --strict -c` 从 `ARTDIR` 内运行。接收者按快速开始的接收者块在仓库 checkout 之外解包、构建和运行；不要复用原 checkout 的虚拟环境、kernel 或工作区。Bash 示例结束后，再按[快速开始](project-quickstart.md#run-the-reader-end-to-end-on-synthetic-files--用合成文件完整跑通读者)为 Node reader 单独启动并保持一个 live kernel；示例结束时停掉的 kernel 不能用于 reader 步骤。期望读到旧读者 `full` 与 `Write a full report`，新读者 `short` 与 `Write a summary`，审计理由为 `Use the full report format`。

`demo` 是快速开始脚本打印的示例目录路径。将它设为实际输出路径后，可逐项核对快照、文件内容和理由：

```bash
demo=/path/from/the/Demo-directory/output
jq -r '.snapshot, .event // empty' "$demo/a.json" "$demo/b.json"
cat "$demo/old-job.txt" "$demo/new-job.txt"
jq -r '.evidence.reason.text' "$demo/audit-b.json"
```

使用包含本变更并已通过验收的原生候选包时，示例位于 `/usr/share/molt/examples/`。
已发布的 v1.2.0rc10 原生包不含示例。解包后的 bundle 使用相对路径
`share/molt/examples/project-workspace.sh`。恢复演练只在可丢弃的隔离副本中进行。

## 当前候选（2026-12-07）

### 新制品 ac4eba4（干净空缓存复跑 BLOCKED）

- 源提交：`ac4eba44838fc38ac1035dc426128c07445e5b50`（分支 `feat/phase1-acceptance-closure`）。
- 制品：`molt-harness-submit-recovery-ac4eba4.tar`，3,952,640 bytes，355 个成员，内嵌提交 `ac4eba4`；SHA-256 `2462b2f928040cc5d6c4daade8e967425e137c6942ebc5ab703066bd1aafdbda`。
- 制作者校验：302/302 个普通文件与源提交的 Git blob 路径及内容 SHA-256 一致；11/11 个负向样本（篡改、错误摘要、畸形成员等）均被拒绝。制品内的公开 archive 接收者块与 `main` 一致。
- 干净空缓存接收者复跑：**BLOCKED（未完成）**。干净运行在构建与示例之前，就停在从 GitHub-hosted python-build-standalone 下载受管 CPython 3.12.13；镜像辅助的运行则停在锁定 PyPI 索引不一致（locked index mismatch）。两条路径都没有可比较的接收者结果，也没有参与者。
- 结论：ac4eba4 只通过了内嵌身份、blob 内容与负向样本校验，**没有端到端的干净接收者结果**，不升级为完整验证候选。`9f19712` 加公开接收者勘误仍是最后一个完整验证、可用于试用的材料。
- 状态：`ready_for_independent_trial` 指 `9f19712` 加公开接收者勘误，**不是 ac4eba4**；试用者元数据与反馈留空，M3 在取得独立反馈前不标 `DONE`。

### 9f19712（最后完整验证候选）

- 源提交：合并后的 main `9f1971200f79b9a2f42425ec335674deb600eba1`（tree `a77523afa1a25a3b0f77dd2e16fc7aecd9307c7f`）。
- 制品：`molt-harness-submit-recovery-9f19712.tar`，3,850,240 bytes，实测 339 个成员（唯一根目录 `molt/`）；SHA-256 `de9c70dc9c24ed25dea45a55ea131a4965441edf0e8464e5b1d693475c07f1b7`。
- 制作者校验：`sha256sum --strict -c SHA256SUMS`、归档内嵌提交 ID 和重新生成的 `git archive --format=tar --prefix=molt/` 摘要均一致。归档中的 289 个普通文件与该提交的 Git blob 路径及内容 SHA-256 一一对应，差异为 0。归档不含 `execution-todo.md`、`target/` 或本地 `.git`、`.venv`、`__pycache__`。
- 接收者复跑（实现者，`synthetic`）：非 root，从仅有 tar 与 `SHA256SUMS` 的目录，在全新私有 HOME / XDG / uv / Cargo / RUSTUP / TMPDIR 中，原样运行公开[归档接收者块](project-quickstart.md#from-a-source-archive--从源码归档)与同一 Bash 中的[端到端 Node reader 块](project-quickstart.md#run-the-reader-end-to-end-on-synthetic-files--用合成文件完整跑通读者)。以下为该次实测（秒）：

  | 步骤 | 退出码 | 耗时 |
  | --- | ---: | ---: |
  | `uv sync --locked --python 3.12.13` | 0 | 5.976 |
  | `cargo build --locked -p molt-kernel` | 0 | 12.342 |
  | Bash demo | 0 | 2.105 |
  | 接收者块（含上面三项） | 0 | 20.479 |
  | Node reader 块 | 0 | 1.180 |
  | 额外执行 `uv lock --check --python 3.12.13` | 0 | 0.100 |

- 读回：旧读者为 `full` / `Write a full report`，回退后新读者为 `short` / `Write a summary`；B 的审计理由为 `Use the full report format`，两个 Bash 固定读取快照都与各自的保存回执相同。Node 的 `reader.json.snapshot` 等于 `saved.json.snapshot`，读回 `{"mode":"short"}` / `Write a summary`，观察到一次 `read-tree` 调用。
- 负向复跑：tar 翻转一字节、有效格式但错误的 SHA-256、畸形或多行校验和，以及校验和正确但含绝对路径、`..`、重复路径、文件作为父目录、符号链接、歧义名称、缺少根目录或禁止组件的归档，均以 1 退出。每次 `EXIT` 观察到三个交接变量均未设置，且没有调用解包、构建或示例。
- 材料限制：此 tar 原样保留源提交内的旧手册；接收者应使用上方链接的公开勘误，不使用归档内的旧接收者块。校验和只能证明与收到的摘要一致，来源认证依赖交付渠道。首次构建需要联网下载受管 Python 3.12.13 与锁定依赖；此次使用系统 Cargo/Rust（无 rustup），未复跑 rustup 安装分支。kernel 的 Unix socket 需要较短的 `TMPDIR`。
- 状态：`ready_for_independent_trial`。试用就绪材料即**本节的 `9f19712` 加公开接收者勘误**；`ac4eba4` 只通过身份/blob/负向校验，没有端到端干净接收者结果，不作为试用材料。本节记录的是实现者复跑，不是独立参与者反馈；试用者元数据和反馈留空，M3 在取得独立反馈前不标 `DONE`。

## 历史候选（9e15ef1，2026-12-06）

- 源提交：`9e15ef1ae36f77621dcea1fbe0c10b48013fa97a`（tree `2dd972281df9ed704964ac67b45d83f9ef5c11da`）。
- 制品：`molt-harness-submit-recovery-9e15ef1.tar`，3,532,800 bytes，296 个成员（唯一根目录 `molt/`）；SHA-256 `309ab084a2d10863903c368f9d0e8cce338f8b87b211f9b0a835d42e9a71079b`。
- 校验：`sha256sum --strict -c SHA256SUMS`、`git get-tar-commit-id`、重生成 archive 摘要比对均通过。成员路径、重复项、禁止项及成员类型检查均通过。解包后 254 个普通文件与 Git blob 内容 SHA-256 逐一比对，差异为 0。
- 接收者复跑：全新私有 HOME / XDG / uv / Cargo / RUSTUP / TMPDIR，从解包源码执行 `uv lock --check --python 3.12.13`、`uv sync --extra dev --locked`、`cargo build -p molt-kernel`，退出码均为 0。独立合成工作区初始化与 kernel 握手成功。按公开 harness 手册执行 Bash 与 Node 示例，退出码均为 0，各输出一条 JSON 记录（`stale_exit: 3`，`recover_generation: 2`）。从解包开始至首条记录验证成功耗时 69.468 秒，Node 为 71.566 秒。
- 接收者材料限制：本 tar 内快速开始的 archive 接收者块仍绑定历史 `ef730ab` 的提交、包名与摘要，试用此候选时需使用上列刷新值。本轮执行的是公开 harness conformance 示例。
- 状态：`ready_for_independent_trial`。本轮为合成接收者复跑，独立参与者尚未到位，反馈模板保持空白，M3 未 DONE。

## 历史候选（ef730ab，2026-12-05）

- 源提交：`ef730abdff5ec005801f0098f2375fecef7efd94`（PR #81 squash merge；tree `a44275410c33821f2867b6aaf06d81dba1cf69b7`；PR CI run `47518165272`、main run `47518683351` 均 6/6 green）。
- 制品：`molt-harness-submit-recovery-ef730ab.tar`，3,491,840 bytes，296 个成员（顶层 `molt/`），无 execution-todo 条目；SHA-256 `0498311437199e88f3a70ed0ecad19ee3737bec7223f1c9a245dc97f11903e48`。
- 校验：按上文「源码归档（单 tar）交付与校验」执行 `sha256sum --strict -c SHA256SUMS`、`git get-tar-commit-id` 与重生成 archive 摘要比对，结果一致；只有 tar 的接收者按[快速开始的 archive 段](project-quickstart.md#from-a-source-archive--从源码归档)新增的单一接收者块完成校验、解包、构建与 Bash 示例，再用同页 Node 块继续，不依赖 checkout、制作者块或本机证据目录。
- 勘误：首次按 `ef730ab` 的公开 quickstart 操作时，archive 段止于解包，没有构建与示例调用命令，首次记录为 `needs_maintainer_intervention: yes`。勘误即公开 quickstart 的 archive 段，不是私有证据目录：该段现收敛为一个接收者块，按「校验 → 解包 → 构建 → Bash → Node 交接」串起公开路径，并保留独立的制作者/Verify `git archive` 再生块。
- 复跑结果：勘误后的 tar + 公开 archive 段已完成包外功能复跑（Bash demo exit 0，Node reader exit 0，`needs_maintainer_intervention: no`）。**维护者以接收者视角，仅用 tar + 公开接收者块在全新空缓存环境完成 A2（正向 exit 0；篡改 tar / 错误 SHA256SUMS 均 exit 1 且未解包）；状态 `ready_for_independent_trial`。这不等于独立参与者试用，参与者反馈尚未取得；M3 未 DONE。**
- 期望值：旧读者读到 `full` / `Write a full report`，回退后新读者读到 `short` / `Write a summary`，审计理由为 `Use the full report format`；快照 a `7acd2631…cc4b7c`、b `1bb2aaed…7acfa3`；Node reader 的 `saved.json.snapshot == reader.json.snapshot`，`settings.json` 为 `{"mode":"short"}`、`prompt.txt` 为 `Write a summary`，read-tree 增量 1。
- 已知限制：首次公开路径曾缺构建命令，已由上述勘误补齐；空 uv / cargo 缓存首次构建需联网下载受管 Python 3.12.13（32.6 MiB）与锁定 crates；kernel 使用 Unix socket，`TMPDIR` 需短绝对路径；两次构建的 kernel SHA-256 前缀不同（`768df58e…` 与 `58d0ef35…`），差异来自构建路径写入 debug / BuildID，核对的行为项一致。
- 反馈模板：本文件下方的元数据、验收步骤与结论字段保持空白；参与者尚未到位，本轮不填写任何试用结论。

## 无辅助完成记录

完全独立指未参与实现的试用者仅凭公开材料完成全部适用步骤，并由本人留下原始反馈。实现者本人的演练不得填「完全独立」。公开 Issue 的既有内容算公开材料。为本次试用提供的个别指导（含口头解释、书面指导、即时消息、代跑或临时补丁）及依赖该指导的后续步骤，均记为「有辅助」，并在备注中记录辅助内容。

是否完成填「是 / 否 / N/A」，求助方式填「无 / 查 Issue / 问实现者 / 实现者代跑 / 其他个别指导（注明）」，可多选。普通演示未触发恢复时，恢复步骤的「是否完成」填 `N/A`。没有执行命令的步骤，首次尝试退出码填 `N/A`。

| 步骤 | 是否完成 | 依赖的公开材料（链接或文件） | 求助方式 | 首次尝试退出码 | 备注 |
| --- | --- | --- | --- | --- | --- |
| 初始化 |  |  |  |  |  |
| 保存 A |  |  |  |  |  |
| 保存 B |  |  |  |  |  |
| 固定读取 |  |  |  |  |  |
| 回退 |  |  |  |  |  |
| 审计 |  |  |  |  |  |
| 接入自己的读者 |  |  |  |  |  |
| 恢复 |  |  |  |  |  |

## 态势感知检查（不看文档口述）

请试用者在不查文档的前提下逐项口述，记录原话摘要与判定。判定填「能独立解释 / 需提示 / 不能」，仅用于改进文档与入口，不作为试用者能力评价。
记录者判定参考：`save` 在草稿模式下可能只生成本地草稿，判定以公开文档为准，见[项目状态手册](project-state.md)与[项目模式手册](project-mode.md)。

| 问题 | 原话摘要 | 判定 |
| --- | --- | --- |
| 当前作业固定的是哪个 Snapshot？为什么不能直接用「最新版本」？ |  |  |
| 保存（`save`）、暂存（`draft`）、跳过（`skip`）有什么区别？各在什么场景下使用？ |  |  |
| 提交结果未知时如何恢复？为什么不能换新 request ID？ |  |  |
| 本地提交成功能证明外部执行成功吗？为什么？ |  |  |
| 审计里看到的快照 ID 与理由分别来自哪里？ |  |  |

## 体验记录

- 首次独立读回耗时（从开始接入自己的读者到首次独立读回的总耗时，包含失败尝试。无独立成功读回填 `N/A`）：
- 首个阻塞（步骤、实际输出和退出码，如无则填无）：
- 为继续试用收到的帮助及结果：
- 试用者原始反馈：
- 无需口头解释即可完成的步骤：
- 必须口头解释的术语或命令：
- 实际回答了什么问题：
- 哪个步骤最容易误用：
- 建议改进的文档或 CLI 入口：

### 未继续使用的原因（可多选/补充）

- [ ] 不理解产品价值
- [ ] 安装困难
- [ ] 不需要版本固定
- [ ] 已用 Git 解决
- [ ] 功能不完整
- [ ] 性能或工作流不匹配
- [ ] 其他（请补充）

## 结论

- 是否完成首次接入：是 / 否
- 是否满足旧读者读 B、新读者读 A：是 / 否
- 是否能按事件查到 B 的理由：是 / 否
- 独立完成判定：完全独立 / 有辅助（附步骤清单） / 未完成 / N/A（实现者自测）
- 态势感知（五项中能独立解释的数量）：__ / 5
- 未能解释的状态或边界及对应文档缺口：
- 未完成项与解除条件：

记录完整命令、原始退出码和日志路径。不要把试用者的自报结果、模型输出或工具返回自动写成可信事实。正式环境验收另用专项清单。
