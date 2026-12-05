# #42 Tree Lifecycle 一致性与 GC 安全提案

状态：草案。候选 A 的只读观察子集已作为 `molt project --config PATH
tree-inventory` 交付，其显式配对门禁为 `molt project --config PATH trees
--check-metadata`；prune、GC 与删除仍未实现。本文其余部分仍是提案，不构成
删除授权。

## 当前状态

截至 2026-12-01，旧 `main` 基线 `60391d6` 中，`begin` 在编辑根下的 `<edits>/molt-tree-<random>/` 发布可写编辑树，`read-tree` 与 `opencode` 在导出根下的 `<exports>/molt-tree-<random>/` 发布只读树。三者都在各自的 slot 中尽力写入 `meta.json`，并向 `<workspace>/project-state/trees.jsonl` 追加索引记录；旧基线没有查询期的 C1 归属/身份校验。

2026-12-02 集成候选新增只读 C1 归属/身份校验：每条索引记录按 `role` 绑定当前配置的编辑根或导出根；`tree` 必须精确等于 `<规范根>/molt-tree-<非空后缀>/project`，`meta` 必须精确等于同一 slot 下的 `meta.json`。根与 slot 必须是当前用户拥有的 `0700` 真目录，`meta.json` 必须是当前用户拥有的 `0600` 单链接普通文件。`project/` 只要求存在时是真目录且不是 symlink，不施加属主或模式约束。该校验不等于删除授权，不认证 `meta.json` 或 `project/` 的对象内容，也不保证返回后的生命周期。

换根兼容边界：同一 workspace 改用不同规范根后，旧行不匹配当前根，`trees` 以 `ProjectStateCorrupt`/exit 2 拒绝且 stdout 为空，不按 missing 处理，也不受过滤或新根是否创建影响；writer 仍会在新根发布并追加；混合索引即使恢复原配置也不保证可查询。本轮不迁移、不清理、不忽略旧行。

观察边界：仅当在已验证且绑定稳定的父级下首次确认根路径必需分量、slot 或 `project/` 确实不存在时，才报告 `missing: true`；slot 存在但 `meta.json` 缺失，或权限/类型/身份异常，则 exit 2。每轮观测结束前复核根、slot、meta 及 project 的路径绑定、类型和身份，并复核支撑 missing 的缺失结论；slot 名称绑定在 meta/project 检查之后再次确认。已观察对象消失、换名、变 symlink 或被同名替换则 exit 2，旧 fd 可读不算通过。只承诺拒绝可观测漂移，不承诺原子快照或返回后稳定。

索引行除 `format` 外，含 `role`、`snapshot`、`generation`、`branch`、`label`、`task_sha256`、`session`、`created_at`、`writer`、`pinned`、`retention_until`、`tree`、`meta`。`pinned` 恒为 `false`，`retention_until` 恒为 `null`。目前没有 GC、去重或删除能力。

## 已交付的候选 A 观察子集

截至 2026-12-03，`tree-inventory` 只读盘点当前 `edits`/`exports` 根和本 workspace
的 `trees.jsonl`，报告每个 slot 的 `verified` / `missing` / `unsafe` /
`unverifiable` / `changed`、布局、直属临时/未知项计数及精确索引引用。它不加载
session、不连 broker/kernel、不写 sidecar、树或索引，也不持有会使发布者非阻塞
追加跳过的索引锁（见 [Project state](../operations/project-state.md)）。

该观察子集不实现 prune、GC、删除、tombstone 或自动清理，也不判断活动使用、
reservation/lease、pin、retention 或真实外部持有者。`missing` 仅是观察时的路径
结果，不等于已删除、GC 完成或可删除；无索引匹配不能证明非活动、无预留或无外部
引用；盘点也不认证树内容或发布者身份。并发发布期间的观察可能被索引版本漂移打断
并返回 exit 3，重新观察不构成删除或修复授权。

同一观察范围内，`trees --check-metadata` 已交付索引与 `meta.json` 的显式配对
门禁：全索引通过 canonical/schema/C1 文本归属后，按索引行读取并严格比较引用的
11 个共享字段；`missing` 仅表示 `project/` 稳定缺失。它同样不锁索引、不读树
内容、不连 broker/kernel；配置在独立读窗内固定，之后替换不再重读。稳定缺 meta
或坏 meta 为 exit 2；可信缺失后出现，或已建立证据在收尾时变化，为 exit 3。
字段规则、角色优先级和退出码见
[Project state](../operations/project-state.md#tree-metadata-check)。该结果仍不
证明索引完整性、持久提交、活动状态或删除授权。

## 对象与引用

- slot 是按 `role` 归属到对应根目录的 `molt-tree-<random>/`。`role=begin` 归属编辑根 `<edits>`，`role=read-tree` 和 `role=opencode` 归属导出根 `<exports>`。已发布的 `project/` 是命令交付的树，`meta.json` 是同一 slot 中的元数据文件。
- `trees.jsonl` 正常写入的索引行通过绝对路径引用 slot 内的 `project/` 和 `meta.json`；`trees` 现按 C1 只读校验 `tree` 与 `meta` 同属一个 slot、slot 归属对应根，以及根、slot、`meta.json` 和 `project/` 的类型、属主与权限，但不认证对象内容。索引只追加，独立于 audit 哈希链。元数据或索引写入失败后，调用方仍可能收到已发布的树路径。
- 发布与保护是两件事。写入 slot、`meta.json` 或索引行只表示命令已交付或观察到一个树，不构成 reservation、lease、pin、保留期或删除保护；当前 `pinned` 恒为 `false`、`retention_until` 恒为 `null`。发布成功也不等于索引持久、对象内容可信或未来 prune/GC 可以安全执行。
- 项目编辑会话可以继续持有 `project/` 的路径。外部读者也可以持有该路径或将其用作工作目录，索引无法枚举这些持有者。

## 一致性要求

- **C1** 每条索引记录只指向一个 slot，`tree` 与 `meta` 必须同属该 slot。校验须按 `role` 确认 slot 直属于对应命令配置的编辑根或导出根，并核实实际目录归属及对象身份。
- **C2** 删除仍被有效索引记录引用的树前，必须持久追加显式决策，覆盖该 slot 的全部有效索引引用并使其失效。决策无法持久化时，保留原文件。
- **C3** 删除或失效以追加 tombstone 或决策记录表达，保留历史行原样。记录格式待裁决。
- **C4** `missing` 只表示观察时 `tree` 路径不存在。移动、人工移除等也可能产生 `missing`，GC 完成须有可追溯决策和经核实的删除结果。
- **C5** 发布失败遗留的 `preparing` 或临时目录属于 orphan，不得视为有效树。正在发布的 slot，以及发布完成但索引写入失败的树，均须保留，直到有独立证据证明符合删除条件。CLI 的索引降级警告只诊断本次发布的索引结果，不盘点历史未索引树或 orphan，也不构成删除依据。
- **C6** 沿用 `project-state` 的权限、属主、符号链接和硬链接检查，保留对适用目录和文件的模式及链接数约束。执行前按对应命令配置的编辑根或导出根复核 slot 归属，并核对路径与已打开对象的身份。发现越界、身份变化、锁冲突或无法验证的对象时，停止删除。

## 生命周期与删除条件

| 状态 | 转换及删除限制 |
| --- | --- |
| `indexed` / `active` / `reserved` | `project/` 发布且索引持久追加后为 `indexed`。CLI 已向调用方返回树路径或为即将启动的 OpenCode 作业预留 slot 时，须视为 `active` 或 `reserved`。当前编辑会话及运行中的作业为 `active`。活动或预留期间即使索引缺失，prune 也不得删除。解除保护后，有效索引仍按 C2 处理。 |
| `orphan` | 确认发布已失败或中断后，残留的 `preparing` 或临时目录进入此状态。只有确认发布者已退出、没有有效引用或保留保护，并满足下述通用门槛后，才可删除。已发布但未索引的 `project/` 单独报告。 |
| `pinned`（未来） | 显式 pin 生效期间禁止删除。解除 pin 后重新评估其他保护条件。 |
| `retained-until`（未来） | 保留期限内禁止删除。到期后可以重新评估候选资格，仍须经过显式决策和确认。 |
| `missing` | 路径探测结果，可与有效索引并存。路径恢复后重新核验 slot 身份，身份有疑问时保留记录并报告。 |
| `tombstoned` / `deleted` | 决策持久化且相关索引引用失效后进入 `tombstoned`。仅在对原确认对象完成并核实物理删除后，才可报告 `deleted`。中断后恢复须区分尚未删除、删除未完成与已完成。 |

未来删除的通用门槛是操作方确认具体候选及影响范围，决策持久化，所有有效索引引用按 C2 处理，且无活动使用、预留、pin 或未到期保留。执行须防止检查与删除之间出现发布、重新引用或路径替换。任何适用的必要条件无法验证时保留文件。

`begin --keep-old` 切换当前会话时保留旧编辑目录及其中的未保存改动。prune 不得仅凭目录年龄、旧索引记录或索引缺失删除 `role=begin` 的编辑树。若需处理，必须单列候选，核验目录内容（包括未保存或未跟踪的文件改动），并取得针对该目录及核验结果的显式删除授权。索引仅用于定位和追溯。执行前复核内容，发现变化或无法核验时保留目录。

实现 prune 前须定义 `reservation` / `lease` 或安全最小年龄，并明确保护的生效、移交和解除条件。保护最迟在发布完成、slot 可被 prune 发现时生效，覆盖 CLI 返回路径以及 OpenCode 作业从预留到启动的窗口，直到调用方或作业的活动保护接续，或能确认预留已解除。若采用最小年龄，须说明其如何覆盖该窗口，并在启动仍待定时继续保护。

对无法核验的 v1 外部读者，须采用明确的保留期或自发布起算的安全最小年龄，或由操作方就具体 slot 的潜在外部引用作显式确认。索引缺少引用或未发现本地进程均不能证明没有外部读者。候选报告须注明该限制及适用保护。保留期届满、达到安全最小年龄或操作方确认，只表示可以重新评估候选资格，删除仍须满足通用删除门槛，且这些条件不能替代活动使用核验。

## 候选方案

| 方案 | 安全前提 | 风险 |
| --- | --- | --- |
| A. 只读 inventory / dry-run | 全程只读，报告候选、受保护项及无法安全检查的项。 | 盘点可能随并发发布或移动失效，也无法发现未登记的外部持有者。 |
| B. 显式 prune | 按 `role`、`label`、`older-than` 筛选，逐项展示并确认候选。编辑树另行核验内容并取得授权。执行前复核保护条件，先持久追加 tombstone，再删除。 | 误选旧树可能影响外部读者，索引容量不足会阻止记账，崩溃可能留下待恢复的删除。 |
| C. reader pin / refcount（未来） | 受支持的读者须在使用路径前取得保护，释放、异常退出和删除之间须有明确并发语义。 | 漏登记或过早释放可能删掉在用树，遗留引用会积累空间占用，仍有未登记读者。 |

## 待裁决

- 默认 retention，以及既有 `retention_until: null` 如何解释。
- pin API 的调用方、作用域和释放语义。
- tombstone 的格式、存放位置、目标关联及恢复所需信息。现有 `molt.tree-index/1` 逐行校验固定字段，直接在 `trees.jsonl` 混入新格式或新增字段会被拒绝。`project-state` 也会拒绝未知目录条目。若采用独立决策文件或归档目录，须定义与现有读者、目录条目校验和容量核算的兼容方式。
- 是否允许将历史索引记录原样归档，以及归档后如何从 slot 和删除决策追溯到原始索引行。
- slot 跨目录移动后的身份验证与索引修复方式。
- sidecar 容量限制与导出树容量的关系，以及怎样为决策记录保留空间。
- 发布后的保护采用 `reservation` / `lease` 还是安全最小年龄，如何移交给 OpenCode 作业及识别作业结束，以及 v1 外部读者适用何种保护。在该决定作出、实现并验收之前，发布、索引记录和 `tree-inventory` / `trees --check-metadata` 的观察都不产生保护，也不构成删除授权。

## 未来验收方向

- 对比执行前后的文件系统快照，验证 dry-run 零删除、零写入。
- 验证决策能关联原索引和目标 slot。覆盖决策持久化前后、删除中途的崩溃恢复，重复恢复不得扩大删除范围或把 `missing` 当作完成。
- 验证保留 pinned、保留期内、正在使用及仍有有效索引引用的树。覆盖并发发布、索引忙或满、路径替换和符号链接、硬链接拒绝。
- 按 `role` 验证编辑根和导出根的 slot 归属，拒绝索引指向错误根或 `tree` 与 `meta` 跨 slot 的候选。对 `begin --keep-old` 生成的旧树，验证有未保存改动时，即使超过筛选年龄、索引过旧或缺失，未经单列内容核验与显式授权也会保留目录及改动。
- 用同步屏障停在“发布完成、作业尚未启动”，并发执行 prune，验证已为 OpenCode 预留的 slot 保持完整，随后作业能启动并读取该树。另覆盖 CLI 已返回树路径但调用方尚未打开、索引缺失，以及 v1 外部引用无法核验且保留期未到或缺少所需显式确认的情况。
- 验证索引与树的逻辑状态一致，历史索引行原样保留。决策写入或删除前检查失败时保留原文件，删除开始后的中断须保持可恢复并如实报告。

## 非目标

本提案不实现 GC、去重或删除，不引入自动后台清理，不承诺外部读者注册，不改 kernel、schema、protocol 或 audit。
