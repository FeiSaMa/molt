# ADR-0033：M4 Run–Snapshot 绑定的最小记录切片（Accepted）

| 项 | 值 |
|---|---|
| 状态 | Accepted（维护者 FeiSaMa，2026-12-30；最小 Binding v1 语义冻结） |
| 日期 | 2026-12-30 |
| 基线 | `4fb9ad2`（分支 `work/m4-run-binding`，基于 `189f9bb`） |
| 关联 | [Run 绑定语义](0029-run-snapshot-binding.md)、[M4 优先路线](0032-m4-first-m6m7-preresearch.md)、[M4 最小 Run Contract](../research/run-contract.md)、[契约测试向量](../research/run-contract-vectors.md)、[Run binding 运维说明](../operations/run-binding.md) |

## 背景

ADR-0029 已接受 Run 与 Snapshot 绑定语义（D1–D4），但明确不预设字段、编码、存储与 API。ADR-0032 将 M4 Run Binding 列为 Phase 2 主线首个工程板块，要求先固定 Run 身份、启动时 Snapshot 绑定、首条绑定事实、持久化和可复核查询契约。本 ADR 仅提议一个可评审的最小应用层记录切片，作为后续 M4 正式裁决的候选，不表示 M4 或 Phase 2 完成。

## 拟议决定

### D1：单文件应用层 sidecar

在 `<workspace>/run-state/bindings.jsonl` 保存本地 Run Binding 事实，目录权限 `0700`，文件权限 `0600`，仅当前用户所有。每行是 canonical JSON（UTF-8、键排序、无多余空格）加 LF。实现为 `molt/run_binding.py`，只使用标准库及仓库内部哈希工具，不修改 kernel、schema 或 protocol。

### D2：最小记录字段

每条记录包含：`format`（`molt.run-binding/1`）、`kind`（`binding`）、`scope`（`sha256:<64hex>`）、`run_id`、`snapshot`（`sha256:<64hex>`，必须是确定 Snapshot 摘要，拒绝 `latest`、分支、空值和非 tagged 摘要）、`generation`（正整数）、`content_digest`（`sha256:<64hex>`）、`created_at`（UTC）、`provenance`、`seq`（从 1 连续）和 `prev`（首条 `null`，后续为前一行含 LF 的 SHA-256 十六进制摘要）。上限：10,000 条、64 MiB 总大小、单行 64 KiB。

### D3：不可变绑定、幂等与冲突

同一 `run_id` 同载荷（`scope`、`snapshot`、`generation`、`content_digest`）重复绑定幂等返回原记录，不追加、不改写。不同载荷报告冲突，不覆盖原记录。同一 `snapshot` 已被记录为不同 `content_digest` 时，即使 `run_id` 不同也报告冲突，不追加、不覆盖；存储中若已存在同 `snapshot` 不同 `content_digest` 的记录链，读取判定为损坏。并发同 `run_id` 最多写入一条有效记录；同载荷请求返回原记录或报告忙碌，不同载荷报告冲突或忙碌。读取校验完整链、顺序、scope、`run_id` 唯一、同 `snapshot` 的 `content_digest` 一致与权限；截断、坏 JSON、链断裂、冲突重复或不安全文件系统条目均显式报告损坏，不返回部分结果。

### D4：存储安全与失败回滚

以相对目录描述符和非跟随 symlink 打开路径；拒绝 symlink、硬链接、错误 owner/perms/类型。写持有排他 `flock`，读持有共享 `flock`，争用即报告忙碌。取得排他锁后始终读取文件实际内容并校验现有链，不以“本次新建文件”为由跳过读取。追加后 `fsync` 文件和目录；失败时截断回滚到追加前实际长度，保留并发写入者已有的记录，不得截掉。首次创建文件失败时，若新建时尚无既有记录则保留空 `0600` 文件（避免并发打开方看到名字消失），若已有并发写入则保留既有记录。

### D5：可复核查询与三值判定

`RunBindingStore` 提供 `bind`、`get`、`list_bindings` 与 `verify`。本切片只是**本地绑定记录一致性/查询层**：`bind` 只校验摘要格式并信任调用方声明 Snapshot 已提交，不查询 kernel 提交状态；`verify` 是“与调用方提供材料匹配”的三值判定器，`snapshot_committed`、`snapshot`、`content_digest` 都是调用方提供的断言/材料，本模块不独立取得或验证提交证明与内容。

`verify` 返回 `PASS`/`FAIL`/`INDETERMINATE` 及原因码：损坏或冲突记录、`content_digest`/`snapshot` 不匹配、材料声明 Snapshot 未提交为 `FAIL`；记录不存在、缺少材料（含缺少 `snapshot` 身份材料）、提交状态未确认或存储忙碌为 `INDETERMINATE`；缺少 `snapshot` 身份材料不得判 `PASS`；`content_digest`、`snapshot` 与 `snapshot_committed=True` 三项材料齐全且匹配才为 `PASS`。`PASS` 仅表示本地绑定记录与调用方所供材料匹配，不是执行授权，也不是执行发生或执行端消费 Snapshot 的证明；结果始终标记 `execution_authorized=false` 与 `execution_proof=false`。`PASS` 不等于完成 ADR-0029 D3 的独立复核、R1 提交核验或 R10 完整内容验证，也不能声明 M4/Phase 2 完成；完整独立复核仍需外部可信材料与独立验证器，本切片不提供。

## 非声明与边界

- 不声明 M4 或 Phase 2 完成，不替代后续 M4 正式裁决、验收或路线图门槛。
- 不提供独立复核或独立验证器：`bind` 不查询 kernel 提交状态，`verify` 仅匹配调用方提供的断言/材料，无法独立确认 Snapshot 提交证明或内容摘要的真实性；完整独立复核仍需外部可信材料与独立验证器。本切片不执行 ADR-0029 D3 独立复核、R1 提交核验或 R10 完整内容验证。
- 不实现或定义 Execution Descriptor、Dispatch Intent、Event History、Run 生命周期状态、未知结果恢复、Session/Runtime、引用登记或回收。
- 不修改 kernel、schema、protocol 或既有 ADR；不向 kernel 注入业务字段。
- 本地哈希链只能检查所提供记录的内部链接，不能识别整链重写或完整后缀截断；不声称 tamper-proof。
- 本地绑定不证明执行真实发生、外部副作用或执行端实际消费了该 Snapshot。
- 不实现跨 workspace 共享 scope、多 scope 混合文件、清理或保留期限；错误 owner 检查已实现但常规非 root 测试不可构造。
- 完整独立复核的评审材料获取方式不在本切片范围，需由后续 M4 契约或独立验证器另行定义。

## 维护者裁决（2026-12-30）

维护者 FeiSaMa 于 2026-12-30 裁决，接受本最小切片并冻结为最小 Binding v1 语义：

1. 接受 D2 的字段集合；`scope` 由调用方提供，`run-state/bindings.jsonl` 为单 workspace、单 scope 文件。
2. 接受 `run-state/bindings.jsonl` 的布局、记录数/字节/行大小上限与失败回滚策略（无既有记录时保留空文件，有并发既有记录时保留既有记录）。
3. 接受 `verify` 的材料参数、原因码、`PASS`/`FAIL`/`INDETERMINATE` 三值判定，以及始终为 `false` 的 `execution_authorized`/`execution_proof` 字段。
4. 将 ADR-0033 升格为 Accepted，并冻结最小 Binding v1 语义。

冻结约束：后续 Execution Descriptor、Dispatch Intent、Event History 等必须使用独立 sidecar 文件或新的 format 版本，不得向现有 `molt.run-binding/1` 记录追加字段，不得破坏 v1 读取兼容。

维护者指令约束：在 Snapshot 有效引用与生命周期管理、Execution Descriptor、Dispatch Intent 与恢复状态机（实施顺序第 3–5 项）具备必要保证之前，不允许 Binding 驱动真实派发。

非声明保持不变：本 ADR 不声明 M4 或 Phase 2 完成；`verify` 仍只是调用方材料匹配，不是独立复核。

## 被否决的备选方案

| 方案 | 未采用原因 |
| --- | --- |
| 在 kernel 中新增 Run Binding 表或业务字段 | 违反 ADR-0029 与路线图边界，kernel 只管理不透明对象和事务。 |
| 直接接受 `latest`、分支或路径作为 `snapshot` | 违反 ADR-0029 D1，可变引用无法固定运行输入。 |
| 同 `run_id` 不同载荷静默覆盖 | 违反 ADR-0029 D2，会改绑已有 Run 输入。 |
| 把哈希链通过当作执行证明或 tamper-proof 证据 | 超出本地记录证明范围，违反非声明与独立复核要求。 |
| 用本切片同时引入 Descriptor、Dispatch Intent 与恢复状态机 | 超出当前最小切片授权与可验收范围，应另行裁决。 |
