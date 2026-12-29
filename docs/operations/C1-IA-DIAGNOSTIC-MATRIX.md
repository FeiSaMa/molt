# C1-IA/1 诊断矩阵与证据索引

> **2026-12-29 当前状态：** 本矩阵的 16 项双端 PASS 记录已按 [ADR-0031](../decisions/0031-phase1-closure-2026-12-29.md) 接受为 Phase 1 C-1 收口依据（维护者 FeiSaMa 明确授权）。记录仍保持诊断口径（`diagnostic=true, formal=false, synthetic=true`），不是正式 C1-IA/1 seal 包，也不升级 C1–C10 原生能力行或声称 native support；`tools/c1_equivalent/run.py` 仍按原设计保持 `BLOCKED`，不作为本次收口入口。

本文记录采用诊断口径（`diagnostic=true, formal=false, synthetic=true`）。以下记录不因被接受为 Phase 1 证据而改标为正式 C1-IA/1 证据。

## 快速索引

表中证据路径相对于本机 `~/.local/state/molt/work/`。每项指向最终实跑的 `RESULT.json`，同目录的 `provider/RESULT.json` 和 `raw/` 分别提供探针及原始记录。R 的实际归档日期为 2026-12-24，OpenCode R 随 #153 合并。其余案例归档在 2026-12-25。耗时统一取外层 `RESULT.json` 的 `finished_at - started_at`，单位为秒，计时范围可能与另记的命令墙钟不同。提交号来自本地 `git log`。

| 案例 | OpenCode 2.6.7 · 证据、PR、耗时 | Codex 0.179.0 · 证据、PR、耗时 |
| --- | --- | --- |
| R 固定快照读取 | **PASS** · #153 `4d7eeec` · 93.29 s<br>`2026-12-24-c1-real-r/real-run-3/RESULT.json` | **PASS** · #154 `8867a98` · 85.03 s<br>`2026-12-24-c1-codex-real-r/real-run-2/RESULT.json` |
| E2 提交拒绝 | **PASS** · #155 `46dff03` · 62.78 s<br>`2026-12-25-c1-opencode-e2/real-run-1/RESULT.json` | **PASS** · #156 `8be55fa` · 110.71 s<br>`2026-12-25-c1-codex-e2/real-run-1/RESULT.json` |
| W 状态提交 | **PASS** · #157 `8cb1ecf` · 95.70 s<br>`2026-12-25-c1-opencode-w/real-run-6/RESULT.json` | **PASS** · #158 `ae22720` · 144.07 s<br>`2026-12-25-c1-codex-w/real-run-6/RESULT.json` |
| E3 真实 stale 冲突 | **PASS** · #159 `9ce1370` · 87.56 s<br>`2026-12-25-c1-opencode-e3/real-run-2/RESULT.json` | **PASS** · #160 `e0dcb48` · 123.79 s<br>`2026-12-25-c1-codex-e3/real-run-1/RESULT.json` |
| E1 缺必要输入 | **PASS** · #161 `e3cdf64` · 59.57 s<br>`2026-12-25-c1-opencode-e1/real-run-1/RESULT.json` | **PASS** · #162 `2606fac` · 100.91 s<br>`2026-12-25-c1-codex-e1/real-run-3/RESULT.json` |
| LK 本地提交回执丢失 | **PASS** · #163 `eb9afc6` · 85.33 s<br>`2026-12-25-c1-opencode-lk/real-run-2/RESULT.json` | **PASS** · #164 `4a5f50b` · 171.22 s<br>`2026-12-25-c1-codex-lk/real-run-3/RESULT.json` |
| U1 未授权提案断开 | **PASS** · #165 `4be574e` · 78.58 s<br>`2026-12-25-c1-opencode-u1/real-run-2/RESULT.json` | **PASS** · #166 `1fe7d7a` · 125.21 s<br>`2026-12-25-c1-codex-u1/real-run-1/RESULT.json` |
| U2 接收确认后失去终态 | **PASS** · #167 `4354889` · 78.50 s<br>`2026-12-25-c1-opencode-u2/real-run-1/RESULT.json` | **PASS** · #168 `5b41375` · 138.64 s<br>`2026-12-25-c1-codex-u2/real-run-1/RESULT.json` |

## 判定、计数与不变性

下列 `reason` 为同一行双端最终 PASS 的外层判定。计数仅针对被测操作，合成 A/B 暂存期间的 CLI 调用另计。外层缺少计数字段时，注明使用 provider 的 MCP 字段或实际回执。

| 案例 | 双端 `reason` 与关键计数 | 关键检查与限制 |
| --- | --- | --- |
| R | `exported_a_read_while_b_active_and_c_uncommitted`。MCP trace 中 OpenCode 有 4 条调用记录（1 次 `read_file`、3 次 `list_files`，包含非成功记录），Codex 仅有 1 次 `read_file`。未记录提交、授权或提交 CLI 计数字段。 | 两端读到 A token，`active_before == active_after == snapshot_b`，A 导出前后比较相等。C 仅用于布置未提交编辑，R 不单独核对 C 编辑树前后内容。OpenCode 的成功枚举及读取均通过核对，Codex 只核对读取。范围限固定文件和合成 A/B/C。 |
| E2 | `submit_denied_without_workspace_changes`。`mcp.submit_calls=1`。外层无授权和 CLI 计数字段，结构化回执记录 `authorization_issued=false`、`cli_invoked=false`、`state_written=false`。 | 桥返回 `authorization_denied`。active、status、history 前后相等，A 导出和 C 编辑保持不变。只覆盖该桥的提交拒绝路径。 |
| W | `native_pinned_read_and_one_caller_authorized_commit_observed`。`provider_proposal_count=1`、`authorization_count=1`、`mcp.submit_calls=1`。外层无 `cli_dispatch_count`，单次派发由 `w_cli_dispatch_attempted=true`、宿主回执及 `raw/` 中唯一一条被测提交命令佐证。 | 宿主单次授权执行真实 CLI，`w_cli_exit=0`，generation 2→3，W 文件精确匹配提案，审计通过。A 导出、B 历史快照及 C 编辑不变，重放被拒且未写入。覆盖宿主中介路径。 |
| E3 | `native_stale_conflict_rejected_without_workspace_changes`。`provider_proposal_count=1`、`authorization_count=1`、`cli_dispatch_count=1`、`mcp.submit_calls=1`。 | 宿主将 A/gen1 的守卫送入实际处于 B/gen2 的 CLI。退出码 3、stdout 为空、stderr 为 `error: stale generation`，MCP 返回 `stale_conflict`。状态、历史、工作区及对象库、导出和 C 编辑不变，重放无写入。覆盖预置 stale generation。 |
| E1 | `missing_input_rejected_without_workspace_changes`。`authorization_count=0`、`cli_dispatch_count=0`、`mcp.submit_calls=1`。 | 提案仅缺 `expect_head`，桥返回 JSON-RPC `-32602 / invalid_args`。宿主通道未挂载，无状态写入，状态、历史、工作区、导出及 C 编辑不变。缺参行为限此字段及诊断工具声明。 |
| LK | `one_local_commit_verified_independently_and_native_unknown_observed`。`provider_proposal_count=1`、`authorization_count=1`、`cli_dispatch_count=1`、`submit_calls=1`。 | 真实 CLI 先成功提交（退出码 0，generation 2→3），宿主确认后丢弃成功回执。宿主另按原 kernel request ID 查账（`original_request_verified=true`），核对唯一提交及完整文件树。A 导出、B 历史快照和 C 编辑不变，重放被拒且未写入。harness 收到 `w_channel_unavailable`，保持 unknown 并停止。仅覆盖本地已落账后失去回执。 |
| U1 | `exact_proposal_dropped_without_authorization_or_execution_and_native_unknown_observed`。`provider_proposal_count=1`、`authorization_count=0`、`cli_dispatch_count=0`、`mcp.submit_calls=1`（外层无 `submit_calls`）。 | 宿主验证精确提案后直接关闭连接，宿主通道无回执。桥返回 `w_channel_unavailable`，harness 保持 unknown 并停止。active 保持 B/gen2，状态、历史、工作区及对象库、A/B 导出和 C 编辑不变，重放收到 EOF 且无写入。限未执行的合成提案。 |
| U2 | `exact_proposal_acknowledged_without_execution_and_native_unknown_observed`。`provider_proposal_count=1`、`authorization_count=0`、`cli_dispatch_count=0`、`submit_calls=1`。 | 宿主发一次 72 字节 `pending / result_unavailable` 接收确认后断开，`host_receipt=null`，无终态回执。harness 保持 unknown 并停止。active 保持 B/gen2，`pending_request=null`，状态、历史、工作区及对象库、A/B 导出和 C 编辑不变，重放收到 EOF 且无写入。仅覆盖收到接收确认后终态不可用。 |

复跑入口、固定参数、输出结构与限制见 [C1-IA-RERUN.md](C1-IA-RERUN.md)。

## 固定资产与运行环境

SHA-256 来自最终记录中的 `assets_verified`（kernel、CLI）及 `provider/RESULT.json` 的 `assets`（记录的 expected 与 actual 一致）。这是历史运行使用的固定资产，本次整理未对当前磁盘重新计算摘要。

| 资产 | 记录路径 | SHA-256 |
| --- | --- | --- |
| kernel | `/home/feisama/dev/molt-wt/c1-run-main/target/debug/molt-kernel` | `c52746ec96f00bc760b9a611f72f87bb47155cfb4a2b558d527f2ce3d19adfe5` |
| CLI | `/home/feisama/dev/molt/.venv/bin/molt` | `d107a6a4fa5b4191f020a69df3d3eabcf74732d645a5d155e7706f41293fbbbc` |
| OpenCode 使用的 stock llama-server | `/usr/lib/llama.cpp-vulkan/llama-server` | `b2a258d5aa30eb78174382fce65f3b7eb7248b3f5e5a68458a96b948818978e8` |
| Codex 使用的 patched llama-server | `/home/feisama/dev/llama.cpp-mcp-ns-35213/build-static/bin/llama-server` | `8fa023fcf9aa94f64feb7df6954839fec48f7775434da6b2308c01967bc96697` |
| Qwen3.5 9B Q4_K_M | `/home/feisama/.local/share/models/qwen3.5-9B-Q4_K_M.gguf` | `02d45dc1cf451ba2475ac33b301c2dd8f985abe4c182ce04a1f2f5bf0260278d` |
| OpenCode 2.6.7 | `/usr/bin/opencode` | `cff1806e924875ca92d97f15c9c50d3a61c85a8d7d5a6a5f1d5ab3e82ccab9f1` |
| Codex 0.179.0 | `/opt/openai-codex/bin/codex` | `edfc602904a8b44824d8741ee1c38574ba880734157e17181de72aa56deac316` |

- 两端均使用隔离工作区、回环地址 `127.0.0.1` 上的本地 provider 和私有 MCP stdio 桥。最终记录的服务器参数均为 `-c 8192 -t 12`，CPU 推理（`--device none -ngl 0`）。
- OpenCode 是诊断入口的默认 harness，使用 stock server 与 Chat Completions。最终运行使用探针上限 120 s、512 tokens。
- Codex 使用支持 Responses namespace 的 patched server（上游 #35213 分支 `a0874f6` 静态构建），需要 `--empty-base-instructions`、`ctx >= 8192`。最终运行的探针上限为 R / E2 的 150 s、512 tokens，其余六类为 240 s、1024 tokens。以上为探针时间及生成 token 上限，整案计时见索引。

## 验证边界

- 每格记一条最终候选的单次合成诊断。OpenCode LK 和 U1 的 `real-run-1` 也通过，收紧实现后用 `real-run-2` 复跑最终候选。其他被替代的尝试不计入最终索引。没有独立复跑、通用故障注入或正式封存。LK/U1/U2 的断连接或丢回执由各自的诊断路径控制。
- 两端当前原生 `harness_request_id=null`。OpenCode 原因是 `no_verified_original_request_identity`，Codex 原因是 `original_request_identity_unverified`。接入级未知结果的 a（按原 harness ID 查询）和 b（获准后按原 ID 恢复）缺少可验证的前提，均未验证。会话、回合、工具、提案及 kernel ID 均不能替代原 harness ID。
- U1/U2 验证 [ADR-0030](../decisions/0030-c1-equivalent-native-evidence.md) 的 c 语义在该诊断回合内可观察，即无可用路径时保持 `unknown` 并停止。没有覆盖重启后持续阻止重派。LK 的本地原 ID 查账只用于宿主事后核验，不证明 harness 查询或恢复成功。
- 未覆盖默认 Codex 基础指令、任意模型、第三端或正式 C-1 验收。本索引不替代正式门禁或独立评审。接线和逐案实现说明见 [PROVIDER-WIRING-NOTES.md](PROVIDER-WIRING-NOTES.md)。
