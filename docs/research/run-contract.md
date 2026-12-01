# M4 最小 Run Contract

**状态：研究草案，不构成实现授权。** 字段、编码、存储与 API 均未裁决。

## 背景与问题

molt 已能固定 Snapshot。当前尚无正式契约说明某次 Agent Run 使用了哪个 Snapshot、配置引用与执行端引用。M4 要回答 Run 与确定 Snapshot 的关系，以及该关系如何复核，不负责构建 Agent Runtime。

本提案限定在应用层语义。Snapshot、配置与执行端在本层均作为引用处理，不改变 kernel、schema 或 protocol 的职责与接口。

## 核心不变量

- **R1** 一个 Run 在启动时绑定恰好一个已提交 Snapshot。
- **R2** 绑定在 Run 生命周期内不可变。活动指针、分支切换或 rollback 不得改变该 Run 的输入。
- **R3** Run 身份稳定。绑定一经成立，同一 Run 标识的重复查询必须返回同一绑定，不得静默改绑。
- **R4** “最新版本”不能作为 Run 输入。凡以最新版本发起请求，必须在启动前解析为确定 Snapshot，再进行绑定。
- **R5** 结果未知或启动失败不得静默创建第二次绑定。必须按原 Run 标识查询或恢复，不能盲目另建一次运行。
- **R6** 执行端与配置只以不透明引用记录，本层不解释、不推断其业务语义。
- **R7** Evidence 与 Artifact 可选且须显式关联。查询时区分未关联、材料可用与材料缺失。材料缺失必须报告，声明所需材料缺失时，证据验收记为不完整。
- **R8** 本地绑定只证明本地记录了绑定关系，不证明外部执行真实发生或按记录执行。外部副作用不由本契约撤销。
- **R9** 同一作用域内，一个 Run 标识只能原子地建立一次 Run Binding。并发或重复请求只能观察到同一份成功绑定，内容冲突必须报告。
- **R10** Snapshot 身份必须对应不可变、可验证的内容。同一身份下的内容变化或摘要不匹配应视为完整性失败。
- **R11** 须先确认 Run Binding 及其 Snapshot 引用均有效，并对两者完成持久确认。随后持久确认 Execution Descriptor，之后才可记录 Dispatch Intent。向执行端发出可能产生副作用的请求前，须持久确认 Dispatch Intent。恢复须沿用原执行请求身份。
- **R12** 输入绑定声明与执行端实际消费证明必须分别复核。绑定及内容校验只能证明声明的输入，实际消费需要独立的可信执行证据。
- **R13 Snapshot Reference Requirement** 生命周期与引用管理层必须能识别每个有效 Run Binding 对目标 Snapshot 的有效引用。绑定创建与引用登记必须具备一致性及可恢复语义。已提交 Snapshot 及其 CAS 对象的回收边界沿用 [ADR-0015](../decisions/0015-v2-kernel.md) 的 kernel 契约。[Tree Lifecycle](tree-lifecycle.md) 提案仅负责编辑树和导出树 slot 的保留与回收。
- **R14** Event History 的顺序与一致性必须可独立验证。若采用 Hash Chain，链本身只能检查所提供记录的内部链接，无法识别整链重写或尾部截断，也无法证明事件所述事实真实发生。待检查区间的覆盖须由可信检查点或独立覆盖证据确认。无法确认覆盖时，依赖该覆盖的判定为 `INDETERMINATE`。
- **R15 Recovery Capability Enforcement** Run 恢复不得超出所用 Adapter 已声明且经过验证的能力。能力不足时须 fail closed，禁止换新身份绕过。
- **R16 Immutable Execution Descriptor** Run 绑定除固定 Snapshot 外，还须固定本契约声明的执行输入描述（Execution Descriptor），包括 `config_ref` 身份、执行端（executor）身份与版本、Adapter 修订标识。执行输入描述在 Run 生命周期内不可变。声明输入缺失、可变或无法核验时，须显式报告，在 `input_status` 中标为 `unavailable`，并注明原因及类别（`snapshot`、`config`、`executor`、`adapter`、`model`、`provider`）。首次派发须 fail closed。描述只覆盖本契约声明的输入，环境变量、宿主机状态和未声明依赖均在范围之外。记录只保留不透明引用与摘要，不解释业务语义。身份要求见「声明输入的身份」。

本提案将 R9 的「同一作用域」定义为单个 molt project workspace 所绑定 state 实例的 Run 绑定记录边界。同一 workspace 所绑定的同一 state 实例内，跨分支仍属同一作用域。独立 state 实例中的同名 Run 分别判定。若需跨 project 或跨 state 共享 Run 身份，须另行裁决。

## 身份模型

| 身份 | 语义 | 生效边界 | 恢复规则 |
| --- | --- | --- | --- |
| `run_id` | M4 应用层 Run 标识，在 Run 生命周期内稳定。 | 唯一性限于单个 molt project workspace 所绑定 state 实例的 Run 绑定记录边界。 | 一律按原 `run_id` 查询绑定及事件记录并恢复。 |
| `dispatch_request_id` | Run 的稳定执行请求标识，供执行端去重、查询和定位取消目标。 | 一个 Run 最多有一个稳定的执行请求身份，Run 终结后不得分配新身份。一经分配，所有查询、获准重放与取消均沿用该身份。在执行端实际用于去重、查询和取消的命名空间内，派发、查询、重放及取消前均须凭持久记录确认该身份唯一归属当前 Run。发现碰撞时须报告冲突，禁止使用该身份派发、查询、重放或取消。 | 从权威记录中的持久映射取得原 `dispatch_request_id`。确认唯一归属且对应能力适用并已验证后，才可使用原身份查询、重放或取消。后续按终态观察、发出事实和适用能力判定。 |
| `kernel_request_id` | molt 生成提交（generation commit）及经同一 `commit_locked` 路径的 rollback 的幂等键。 | 按 ADR-0026，每次有意新建 generation 都须使用新的 `ts` 和新的 request ID。应用层绑定与引用登记不属于该机制。 | 按原 ID 查询；原参数用于核对结果，以及按本地写入契约恢复或重放。不得用 `run_id` 或 `dispatch_request_id` 代替。应用层绑定与引用登记按自身契约恢复。 |
| `operation_id` | 由集成层分配的外部业务操作身份，kernel 不解释其语义。 | 取消等独立授权的操作各用独立的 `operation_id`。 | 由集成层按原 `operation_id` 核对相应业务结果。 |
| 传输层 request id / JSON-RPC id | 关联请求与响应的临时标识。 | 只关联一次连接中的响应。 | 不得作为持久身份用于恢复或去重。 |

`run_id`、`config_ref` 等名称仅用于语义讨论，不表示已存在的字段或编码，也不等同于历史 v1 schema 中的同名字段。

不同身份的字符串可以相同，各自的语义与作用域独立。不得因字符串相同推断身份等价。关联映射缺失且无其他可核验事实时，保持 `unknown`。

本节对本地写入、传输响应和外部业务操作的划分，与外部集成契约对 request ID、JSON-RPC id 和 `operation_id` 的区分一致。[外部集成契约](../operations/external-integration.md)

## Run 记录持久化边界

- **责任方** 应用层的 Run controller 或其所属应用层持久化组件负责持久化 Run Binding、Execution Descriptor、Dispatch Intent、已确认终态及身份映射。kernel 不提供 Run 表或 API，本契约不要求 kernel 变更。
- **权威记录** 上述 Run 记录以该应用层存储为唯一权威来源。Adapter 按 M2 [契约要求 A3](adapter-contract.md#契约要求)在该权威记录中持久化 `run_id` 与执行端 request ID（`dispatch_request_id`）的映射，恢复方从同一权威记录读取该映射。运行时的查询、恢复与审计只从该来源读取 Run 记录。独立验证方凭受控材料进行的复核不受此读取限制。缓存、界面状态与导出件不得作为绑定或派发依据。
- **持久确认** 写入须完成并达到可抗崩溃的提交点，再从同一权威来源读回并核对一致，才可报告「已持久化」。先确认 Run Binding 及其 Snapshot 引用均有效。持久化至派发的顺序为 Run Binding（含 Snapshot 引用）持久确认 → Execution Descriptor 持久确认 → Dispatch Intent 持久确认 → 向执行端发出请求。每个后续步骤须等到前项持久确认后才能开始。提交结果不明时保持 `unknown`，不得推进派发或对外报告终态。终态须持久确认后才可对外报告。
- **恢复与对账** 对账规则优先于状态推导。记录丢失、损坏、迁移或从备份恢复时，须以 state identity、Snapshot 身份与身份映射对账。仅凭三者一致不足以排除备份点之后发生的派发或终态。恢复后派发前，须有覆盖备份点之后 Run 变化的可核验证据，或按原身份使用适用且已验证的能力查明相关事实。无法对账或排除遗漏时，即使已有执行开始的持久事实，仍须报告 `run_status=unknown`，保留该事实，并按可核验的发出事实报告 `dispatch_status`。禁止重建绑定、重新分配 `dispatch_request_id`、推断执行未发生、派发或重放。恢复记录与已有派发证据冲突时，须报告冲突并停止派发。
- **非目标** 本节不定义存储格式、备份策略或保留期限。

## Run 生命周期

建议以以下状态表达 Run 的可观察生命周期。状态名称用于讨论语义。

- `requested`：已接收稳定的 Run 身份，尚未开始绑定。
- `starting`：正在解析确定 Snapshot 并尝试建立唯一绑定，结果可能尚未确认。
- `bound`：唯一绑定和有效引用已成立，Execution Descriptor 已持久确认且与 Run Binding 一致，尚未观察到终态，且凭持久证据确认执行请求尚未发出，并排除尚未持久化的终态判定。无法确认 Descriptor 已满足此条件时，不得报告 `bound`，按可核验事实报告 `unknown` 等未决状态。
- `running`：已有可核验的执行开始事实，尚未观察到终态，且凭可恢复的持久证据排除尚未持久化的终态判定。
- `completed`、`failed`：已确认执行完成，或已确认启动或执行失败。
- `unknown`：本地无法确认绑定结果、执行请求是否已发出、执行进度或终态是否已持久化，须通过原 Run 身份查询或恢复。
- `cancelled`：执行已被明确取消或在执行开始前被明确终止。若无法确认外部执行状态，应保持 `unknown`。

正常路径为 `requested → starting → bound → running → completed/failed`。`starting` 或 `bound` 可在确认启动失败时进入 `failed`。`requested`、`starting` 或 `bound` 可在确认请求已终止且执行未发出时进入 `cancelled`。`running` 只有在确认执行已取消时才可进入 `cancelled`。终态不得重启，同一 Run 的既有绑定继续保留。

`starting`、`bound` 或 `running` 在无法确认绑定或执行进度时可进入 `unknown`。恢复时根据可核验事实回到 `starting`、`bound` 或 `running`，或进入已确认的终态。响应超时、进程退出或缺少回执均不足以推定成功、失败或取消。

Run 身份、Snapshot 绑定、Execution Descriptor、Dispatch Intent 和终态按「Run 记录持久化边界」确认。恢复者必须能从权威记录识别原执行请求身份。Intent 一经持久化，若尚无可核验事实判定请求是否已发出，恢复时即按“可能已发出”处理。确认执行开始的事实也须持久化。`starting` 的临时进度、`unknown` 的展示状态及查询缓存可由持久记录重建。必要记录缺失且无法对账时，保持 `unknown`。

### 状态维度

`run_status`、`input_status`、`dispatch_status` 是三个分别报告的观察维度，名称仅用于描述语义。

- `run_status` 表示 Run 的生命周期进度与已确认终态。
- `input_status` 表示绑定的输入当前是否可读、能否核验，及核验结果。
- `dispatch_status` 表示原执行请求的发出事实能确认到何种程度，例如确认未发出、可能已发出或已确认发出。

输入缺失、不可读或校验失败时，`input_status` 应单独报告输入不可用及原因，原绑定和已确认的执行事实继续保留。绑定成立后、首次发出前若发现输入不可用，须 fail closed，禁止首次 dispatch。输入修复或持续不可用均不得自动改写 Run 终态。执行请求可能已发出且尚未观察到终态时，有可核验的执行开始事实且凭可恢复的持久证据排除尚未持久化的终态判定，才保持 `run_status=running`。任一条件无法核验时，报告 `run_status=unknown`，保留可核验的执行开始事实，请求发出已确认时仍报告 `dispatch_status` 为已确认发出。已观察到终态但持久化未确认时，按持久化边界报告 `unknown`。不得以输入故障为由换绑或重启。

| 观察到的事实 | `run_status` | `input_status` | `dispatch_status` |
| --- | --- | --- | --- |
| 已观察到终态，但终态写入未持久确认 | `unknown`，保留已观察事实，只允许核对并持久化原终态 | 独立报告输入校验结果 | 按可核验的发出事实报告，禁止派发 |
| 尚未观察到终态，原绑定及其引用已确认有效，Execution Descriptor 已持久确认且与 Run Binding 一致，请求确认未发出，输入不可用，且凭持久证据排除尚未持久化的终态判定 | `bound`，保留原绑定 | `unavailable`，报告原因 | `not_sent` |
| 尚未观察到终态，原绑定及其引用已确认有效，Execution Descriptor 已持久确认且与 Run Binding 一致，请求确认未发出，输入不可用，但无法凭持久证据排除尚未持久化的终态判定 | `unknown`，保留原绑定 | `unavailable`，报告原因 | `not_sent` |
| 尚未观察到终态，Run Binding 已持久确认，请求确认未发出，但 Execution Descriptor 未持久确认或无法确认其与 Run Binding 一致 | 按可核验事实报告 `unknown` 等未决状态，不得报告 `bound` | 独立报告输入校验结果 | `not_sent`，禁止首次派发 |
| 已确认 `completed`、`failed` 或 `cancelled` 等终态，输入不可用 | 保留已确认终态和原绑定 | `unavailable`，报告原因 | 按可核验的发出事实报告，确认未发出时为 `not_sent` |
| 已确认请求发出，执行进度未知 | `unknown` | 独立报告输入校验结果 | 已确认发出 |
| Snapshot 引用已登记，绑定创建未确认 | `unknown`，不得报告 `bound` | 尚无已确认的绑定输入可供核验 | 按持久事实报告，禁止 dispatch |

## Snapshot 绑定规则

1. 接受 Run 请求时先固定并校验其稳定身份。任何“最新版本”请求都须在绑定前解析为一个确定、已提交的 Snapshot。
2. 唯一绑定发生在执行启动前，且只指向解析出的那个已提交 Snapshot。仅当绑定及其引用均确认为有效、输入校验通过、执行请求身份归属已持久确认，且 Run Binding、Execution Descriptor 与 Dispatch Intent 已依次持久确认时，才可首次向执行端交付可能触发执行的输入。重放可能成为首次交付时，须重新核验并满足全部首次派发前置条件。
3. 若 Snapshot 在绑定前缺失、未提交或损坏，拒绝启动并报告原因，不生成成功绑定。绑定后发现输入不可用时，保留原绑定，单独报告输入不可用及原因，并禁止首次派发。原绑定及其引用已确认有效且执行请求确认未发出时，按「状态维度」分别报告 `run_status`、`input_status=unavailable` 和 `dispatch_status=not_sent`。终态已确认时，保留该终态，发出状态仍按可核验事实报告。
4. 分支切换、活动指针推进或 rollback 只影响后续解析。运行中 Run 继续引用其原 Snapshot；本地 rollback 不影响已发生的外部副作用。
5. 并发提交时，Run 只能绑定解析时已确定且已提交的 Snapshot。若解析与提交或分支操作竞争，无法确认对象身份或提交状态，则停止并按原 Run 身份查询。不得用竞争结束后的“最新版本”补位。
6. 若绑定创建与引用登记部分成功，恢复须按原 Run 标识及原 Snapshot 核对并恢复一致状态，保留可确定的原绑定。两者的一致性未确认时，不得报告有效绑定或发出执行请求。未决引用不得被当作 Snapshot 可回收的依据。
7. Snapshot 绑定与 Execution Descriptor 须为同一 Run 固定。持久确认 Run Binding 时，须同时持久保存足以核对原 Execution Descriptor 的不可变摘要或受控引用。Run Binding 持久确认后，才可写入 Execution Descriptor 并进行持久确认。若 Run Binding 已持久确认而 Execution Descriptor 尚未持久确认，恢复须沿用原 Run 身份，仅在核对待补写的 Descriptor 与原 Descriptor 一致后才可补写。核对发现不一致时须报告冲突，无法核对时须保持未决。两者均已持久确认且一致前，不得报告有效绑定或派发。

### 声明输入的身份

| `config_ref` 来源 | 最低身份要求 |
| --- | --- |
| 本地文件 | 内容摘要与来源标识。 |
| Git | 仓库身份、commit 与路径，必要时附内容摘要。 |
| 外部配置服务 | 服务身份、配置资源身份、版本作用域（含命名空间）与不可变版本 ID。仅当版本与内容的不可变对应关系可独立核验时，才可省略内容摘要。 |
| 可变 URL 或 `latest` | 不满足固定输入要求，标为 `unavailable`。 |

只核验声明身份与内容的对应关系，不解析配置语义或保存秘密原文。摘要的证明范围仅限于内容对应关系。

执行端身份分三层记录。Harness/Executor 身份标识所用执行端，Executor 版本标识该执行端的版本，Adapter 修订标识所用 Adapter 的具体修订。版本号无法唯一识别实际构建时，须记录可定位该构建的制品摘要。

模型与 provider 可按需纳入声明输入。一经纳入，须按 R16 在 Execution Descriptor 中固定对应项的不可变引用。无法核验时，须按 R16 报告 `input_status=unavailable` 并注明原因。某项验收声称覆盖模型或 provider 时，须将其声称覆盖的每一项纳入声明输入。以上身份要求均属于 R16 的 Execution Descriptor 范围。

## 未知结果与恢复

恢复须按身份域分别核对。使用原 `run_id` 查询应用层绑定与事件记录。确认原 `dispatch_request_id` 的唯一归属且查询能力适用并已验证后，才可使用该身份查询执行端。使用原 `kernel_request_id` 查询受 ADR-0026 约束的本地提交。缺少适用能力的身份域不得发起查询或重放。

创建或启动调用的响应未知时，先查询原 Run 的记录。若 Run 的终态已确认为 `completed`、`failed` 或 `cancelled`，须保留该终态和原绑定（如有），禁止重放或发出执行请求。输入状态与发出状态仍按可核验事实分别报告。只有尚未观察到终态的 Run 才进入以下恢复评估。若仍不能判定绑定是否成立，保持 `unknown` 并等待可用证据。确认绑定后，按下述发出状态与能力门槛恢复。若涉及生成提交或经同一 `commit_locked` 路径的 rollback，按原 ID 查询；原参数用于核对结果，以及按本地写入契约恢复或重放。应用层绑定与引用登记按自身契约恢复。不得换新 Run 身份盲目重试，否则可能形成第二次执行或第二个绑定。[本地提交契约（ADR-0026）](../decisions/0026-cross-request-id-dedup.md)

已观察到终态但未持久确认时，只允许核对并持久化原终态，禁止派发与重放。此条件优先于以下恢复分支。派发或重放前，须凭可恢复的持久证据排除尚未持久化的终态判定。存在已作出但未持久确认的取消或失败决定，或无法排除此类未决决定时，保持 `unknown`，禁止派发与重放。

- **未启动**：可凭权威 Run 记录及可核验事实确认请求从未形成绑定且执行未发出。若请求仍可继续，可在原 Run 标识下建立首次绑定。已有确定的解析结果时沿用该 Snapshot。
- **已绑定、未执行**：尚未观察到终态，唯一 Snapshot 绑定及其引用均有效，Execution Descriptor 已持久确认且与 Run Binding 一致。须有持久证据确认执行请求从未发出，且排除尚未持久化的终态判定。此时可在重新核验全部派发前置条件后复用原绑定继续启动，不得重新解析 Snapshot。同一 Run 的并发重复请求不得分别发出执行请求。
- **发出状态未知**：旧的 `bound` 记录不足以授权启动。先按原 Run 身份找回 Dispatch Intent，再按原执行请求身份和下列能力门槛恢复。
- **已确认发出**：按原执行请求身份和下列能力门槛恢复执行进度或结果。尚未观察到终态时，有可核验的执行开始事实且凭可恢复的持久证据排除尚未持久化的终态判定，才报告 `run_status=running`。无法核验执行开始事实或无法排除尚未持久化的终态判定时，报告 `run_status=unknown`，保留可核验的执行开始事实，`dispatch_status` 仍为已确认发出。

恢复中的派发与重放均须满足「恢复与对账」的要求。恢复操作不得扩大原请求的副作用范围，不得追加新的目标、配置或执行端，也不得将失败恢复解释为外部事务补偿。若无法证明继续操作安全，应停止，保留已确认事实和未决事项供人工处理。

### 能力声明分层

Run controller 在派发、执行端恢复、重放或取消前，须核对适用的用户授权。未获授权或授权范围不明时须 fail closed，停止该操作。见 M2 的[角色与边界](adapter-contract.md#角色与边界)和[契约要求 A3](adapter-contract.md#契约要求)。

M2 Adapter 负责声明所支持的能力、适用的 Adapter 版本及验证状态。以下名称用于讨论能力语义。M4 规定 Run 恢复如何使用与本次执行匹配、已经验证的能力。

- `query_by_request_id`：按原执行请求身份查询。根据可核验结果更新状态，查无记录或查询失败本身不足以确认请求从未发出。
- `idempotent_replay`：仅在验证范围覆盖当前恢复情形时，允许沿用原执行请求身份及原请求内容重放。重放可能成为首次派发时，仍须满足首次派发的全部前置条件。
- `confirm_not_dispatched`：只有可核验结果证明原请求从未发出时，才可更新发出状态。没有回执或查无记录不足以作此判断。
- `cancel`：执行端取消须经用户授权，才可按已验证能力沿用原 `dispatch_request_id` 请求取消。确认取消生效且终态已持久确认后，才可对外报告 `cancelled`。外部业务取消须另行授权并使用独立的 `operation_id`，由外部集成层按其契约执行。[外部集成契约](../operations/external-integration.md#关联恢复与人工接管)

执行请求的发出状态或进度未知时，优先使用适用的、已验证的 `query_by_request_id` 按原请求身份查询。未声明、未验证或验证范围不适用的能力均不可用于恢复。以下分支只适用于尚未观察到终态的 Run。恢复过程中一旦观察到终态，立即按本节的终态优先规则处理。

任何重放分支均须先按 [M2 A3](adapter-contract.md#契约要求) 核对原参数完整且与原请求一致。

- **发出状态仍未知**：仅当 Adapter 声明并验证了覆盖当前情形的 `idempotent_replay`，且重新核对原绑定及其引用、输入完整性和全部首次派发前置条件均通过时，才可按原执行请求身份及原请求内容重放。核验须确认 Dispatch Intent 已持久化且对应原执行请求身份。任一条件不满足或无法核验时，保持 `unknown`，禁止发送。
- **已确认发出**：可仅凭原执行请求身份，使用适用且已验证的 `query_by_request_id` 查询执行端并取得可核验证据。重放须使用 Adapter 已声明且验证范围覆盖当前情形的 `idempotent_replay`，并沿用原执行请求身份及原请求内容。只有可核验事实表明执行端已收到原请求或已有对应执行记录，且经验证重放只恢复该次执行、不会重新交付输入或使执行端重新读取输入时，才可跳过首次派发门槛。其余情形均须重新核验全部首次派发前置条件，包括原绑定及其引用、输入完整性和已持久化的 Dispatch Intent 与原执行请求身份的一致性。若重放可能向执行端交付输入或使其重新读取输入，输入须完整且可核验。当前输入不可用时，禁止此类重放，保留已确认的发出及执行事实。`run_status` 按「状态维度」推导。有可核验的执行开始事实且凭可恢复的持久证据排除尚未持久化的终态判定时，仍报告 `run_status=running`。任一条件无法核验时，报告 `run_status=unknown`。单独报告 `input_status=unavailable`，并将 `dispatch_status` 报为已确认发出。任一适用的重放条件不满足或无法核验时禁止重放。
- **已确认未发出**：持久事实或适用且已验证的 `confirm_not_dispatched` 证明原请求从未发出时，报告 `dispatch_status=not_sent`，按“已绑定、未执行”评估并沿用原绑定。已有 Dispatch Intent 时沿用原执行请求身份及原请求内容。首次派发前须重新核验全部前置条件，包括凭可恢复的持久证据排除尚未持久化的终态判定。任一条件不满足或无法核验时禁止发送。输入不可用时，按「状态维度」报告，只有满足“已绑定、未执行”的条件才可报告 `run_status=bound`。

## 独立复核

公开验收仅要求可公开或合成样本。独立第三方应能从这些样本的公开材料中找到 Run 的稳定身份、唯一 Snapshot 绑定记录、配置引用与执行端引用，并取得以下复核材料。私有或敏感 Snapshot 由获授权的独立验证方使用受控材料复核，无须公开原始内容。

- 对应 Snapshot 的已提交记录，用于核对绑定对象的提交状态。
- 内容清单或摘要及对应的输入，用于核对输入内容与绑定 Snapshot 是否一致。
- 绑定的 Execution Descriptor 及其配置引用、执行端身份与版本、Adapter 修订标识的核验材料，用于核对描述不可变。若声明输入包含模型或 provider，须一并提供对应的身份核验材料。

若声明有关联的 Evidence 或 Artifact，应可从记录追到对应材料并核对其摘要。材料缺失应明确显示。

这能复核本地声明的输入绑定及材料关联，不等于证明某执行端实际运行、使用了这些输入或产生了所述结果。执行真实性需要独立的可信执行证据与信任边界，不由本提案提供。

### 证据域与检查点

kernel audit 检查 kernel 管理的对象、generation、非 generation 日志条目及其载荷、state 身份与待恢复事务。checkpoint 锚定 kernel 日志前缀与当前 generation。二者都只覆盖 kernel 管理的本地状态，可作为 Snapshot 提交状态及对象与日志一致性的本地证据。Run 对 Snapshot 的有效引用与 Run 事件覆盖仍须凭应用层证据单独核验，不由 kernel audit 或 checkpoint 证明。[ADR-0015](../decisions/0015-v2-kernel.md)

应用层 Run Event History 属于独立证据域。kernel 链校验通过不能代替 Run 事件记录或其覆盖证据。`molt audit` 与 `trees.jsonl` 各自单独均不构成 Run Event History。

可信检查点须由可识别主体提供，且验证方须能独立确认其覆盖待检查区间。若使用完整导出的边界锚，该锚本身须有独立可信依据，且验证方须能独立确认其覆盖待检查区间。导出方自行生成、无法独立确认覆盖范围的锚不足为凭。Hash Chain 只能检查所提供记录的内部链接，无法证明事件真实性。有可信边界锚时，可据此检查截断。缺少独立可信依据或无法确认覆盖时，依赖该覆盖的判定为 `INDETERMINATE`。

### 独立验证器

Phase A 先定义契约测试向量、各向量提供的材料及预期判定。`PASS` 表示材料足以支持所检查的契约条件，`FAIL` 表示材料可证实违反契约，`INDETERMINATE` 表示材料不足以作出判定。

| 测试向量 | 预期判定 |
| --- | --- |
| 合法绑定，Snapshot 内容、有效引用、不可变的 Execution Descriptor 和所需 Event History 均可核验，且用于核验唯一性的证据覆盖同一作用域内该 Run 的完整绑定历史 | `PASS` |
| 输入内容与绑定 Snapshot 的 digest 不匹配 | `FAIL` |
| 同一作用域、同一 Run 标识出现相互冲突的成功绑定 | `FAIL` |
| 同一作用域、同一 Run 存在两次独立成功绑定，即使目标 Snapshot 相同 | `FAIL` |
| Event History 证实记录 Dispatch Intent 时，Run Binding 或其 Snapshot 引用尚未完成有效性确认或持久确认 | `FAIL` |
| Event History 证实 Run Binding 已持久确认，但 Execution Descriptor 尚未持久确认时即记录 Dispatch Intent | `FAIL` |
| Binding 或 Descriptor 已确认，Dispatch Intent 未持久确认即向执行端发出可能产生副作用的请求 | `FAIL` |
| 权威 Run 记录丢失，恢复时用相同 `run_id` 重建绑定或分配新的 `dispatch_request_id` | `FAIL` |
| 证据证实共享执行端的两个 Run 在同一执行端命名空间内使用相同的 `dispatch_request_id`，包括使用碰撞身份派发、查询、重放或取消的情形 | `FAIL` |
| Run 终结后尝试为其分配新的 `dispatch_request_id` | `FAIL` |
| 同一 Run 的事件序号存在可证实的顺序矛盾 | `FAIL` |
| 可确认 Event History 已完整覆盖待检查区间，但缺少必要事件 | `FAIL` |
| 缺少必要事件，且无法确认 Event History 覆盖待检查区间 | `INDETERMINATE` |
| Hash Chain 内部链接校验通过，但可信检查点或独立覆盖证据不足以确认待检查区间的覆盖 | `INDETERMINATE` |
| kernel audit 通过，但无应用层 Run Event History 的覆盖证据 | `INDETERMINATE` |
| 证据证实已发布的有效绑定缺少 Execution Descriptor，或其 Execution Descriptor 指向可变引用 | `FAIL` |
| `config_ref` 指向可变 URL 或 `latest`，却被声明为已固定输入 | `FAIL` |
| 声明执行端已固定，核验材料可证实仅有版本字符串且无法区分实际制品 | `FAIL` |
| 声明执行端已固定，核验材料不足以判断执行端身份能否区分实际制品 | `INDETERMINATE` |
| Execution Descriptor 复核材料不足，无法核验 | `INDETERMINATE` |

独立复核的材料不足不改变 Run controller 的职责，首次派发前若无法在受控材料下核验 Execution Descriptor 的不可变性，仍须拒绝首次派发。

Phase B 待契约稳定后再考虑独立 CLI 或验证器，从契约和提供的材料独立推导结果，不复用被验证对象的内部判断。这是验证方向，当前提案不承诺实现 `molt run verify`。Phase A 与 Phase B 是验证工作顺序，与路线图阶段的进入条件无关。

## 反例与失败测试

- 将 `latest` 作为绑定输入应拒绝。若发起请求时使用它，必须先解析为确定 Snapshot 才可启动。
- Run 绑定后切换分支或 rollback，查询该 Run 仍返回原 Snapshot。
- 对同一 Run 身份提交不同 Snapshot 或配置，应报告冲突，不能静默改绑。
- 同一身份重复启动，应返回原绑定及状态，不能产生第二次绑定或第二次执行。
- 绑定响应丢失后分支出现新提交，按原标识恢复应找回原绑定。若不能确认是否绑定，应保留 `unknown`。
- 执行请求发出后、开始回执前崩溃，旧的 `bound` 记录不得触发再次启动。恢复须按原执行请求身份及已验证的 Adapter 能力进行。无法确认进度时保持 `unknown`。
- 启动响应未知后改用新 ID 重试，应被验收为违反幂等恢复要求。
- 声明需要 Evidence 而 Evidence 缺失，应报告证据验收不完整。
- 仅有本地绑定记录时，不得宣称已证明外部真实执行。
- 同一作用域内并发争用同一 Run 标识，若有两份成功绑定，即使目标相同也违反 R9。
- 同一 Snapshot 身份解析出不同内容，或内容与预期 digest 不符，应报告完整性失败（R10）。
- Run Binding 或其 Snapshot 引用尚未确认有效或尚未持久确认便记录 Dispatch Intent，或 Dispatch Intent 尚未持久确认便向执行端发出可能产生副作用的请求，均违反 R11。Intent 已持久化但发出或回执未确认时，恢复只能沿用原执行请求身份。
- Dispatch Intent 尚未持久确认便派发，或在终态未持久确认时对外报告终态，应判为违反持久化边界。
- Run 记录丢失后按相同 `run_id` 重建绑定或换新 `dispatch_request_id`，应判为违反恢复与对账规则。
- 在 Dispatch Intent 持久化后中断，对尚未观察到终态的 Run 分别验证以下情形：
  - 发出状态未知。即使 Adapter 的 `idempotent_replay` 覆盖当前情形，只要原绑定、引用、输入完整性或任一首次派发前置条件无法核验或核验失败，就应保持 `unknown`，并验证恢复期间未新增执行请求。全部核验通过且 Adapter 已验证的 `idempotent_replay` 覆盖当前情形时，才可沿用原执行请求身份及原请求内容重放。
  - 确认原请求未发出，原绑定及其引用有效，Execution Descriptor 已持久确认且与 Run Binding 一致，但输入校验失败。凭持久证据排除尚未持久化的终态判定时，报告 `run_status=bound`。无法排除时，报告 `run_status=unknown`。两种情形均保留原绑定，报告 `input_status=unavailable`、`dispatch_status=not_sent`，并验证执行端未收到请求。另使原绑定、引用或其他首次派发前置条件无法核验或核验失败，验证均无请求发出。全部前置条件重新核验通过后，才可沿用原执行请求身份及原请求内容继续首次派发。
  - 已确认原请求发出，且有可核验证据证明执行端已收到原请求或已有对应执行记录。损坏当前输入后，验证仍可使用适用且已验证的查询能力。原参数通过 M2 A3 核对后，仅允许经验证只恢复同一次执行且无需交付或读取输入的重放。验证即使有适用且已验证的 `idempotent_replay`，也禁止重新交付损坏输入或使执行端重新读取损坏输入。因输入不可用而禁止重放时，验证保留已确认的发出及执行事实，并按「状态维度」分别核验两种情形。有可核验的执行开始事实且凭可恢复的持久证据排除尚未持久化的终态判定时，仍报告 `run_status=running`。任一条件无法核验时，报告 `run_status=unknown`。两种情形均单独报告 `input_status=unavailable`，并将 `dispatch_status` 报为已确认发出。
  - 已确认原请求发出，但原请求可能从未到达执行端，重放可能首次交付输入。即使有适用且已验证的 `idempotent_replay`，仍须验证原绑定、引用、输入完整性和其他首次派发前置条件全部通过后才可沿用原执行请求身份及原请求内容重放。任一条件不满足或无法核验时，验证恢复期间未新增执行请求。
- 仅凭绑定记录、内容摘要或匹配的输入副本推断执行端实际消费，超出可验证范围（R12）。
- 分别在绑定创建成功而引用登记未确认、引用登记成功而绑定创建未确认时中断。恢复须核对实际结果，确保原 Run 只有一份有效绑定与对应引用。若仍无法确认一致性，保持未决并阻止 dispatch（R13）。
- Event History 的事件顺序矛盾或必要事件缺失时，按独立验证器测试向量给出判定。Hash Chain 校验通过也不能为所记事件提供真实性证明（R14）。
- Adapter 只有未经验证、版本不匹配或适用范围不足的能力声明时，禁止据此查询、重放、确认未发出或取消。Run 已有已确认的 `completed`、`failed` 或 `cancelled` 终态时，即使发出状态仍未知、`idempotent_replay` 适用且已验证、首次派发前置条件均已核验通过，也须保留终态并验证没有重放或新增执行请求。尚未观察到终态且发出状态仍未知时，若无适用的已验证 `idempotent_replay`，即使首次派发前置条件均已核验通过，也须保持 `unknown`，禁止发送或更换请求身份（R15）。
- 在 Dispatch Intent 持久化前和后分别使已绑定的 Snapshot 校验失败。尚未观察到终态、原绑定及其引用有效、Execution Descriptor 已持久确认且与 Run Binding 一致、请求确认未发出时，分别验证凭持久证据排除尚未持久化的终态判定时报 `run_status=bound`，无法排除时报 `run_status=unknown`。两种情形均保留原绑定，报告 `input_status=unavailable`、`dispatch_status=not_sent`，且无请求发出。
- 已确认 `completed`、`failed` 或 `cancelled` 等终态后损坏 Snapshot，验证终态保持原值，单独报告 `input_status=unavailable` 及原因。覆盖请求确认未发出的 `failed` 或 `cancelled`，此时 `dispatch_status` 仍为 `not_sent`。输入修复后仍保留原终态。执行请求可能已发出且尚未观察到终态时，验证有可核验的执行开始事实且凭可恢复的持久证据排除尚未持久化的终态判定，才报告 `run_status=running`。无法排除时验证报告 `run_status=unknown`，保留可核验的执行开始事实，请求发出已确认时仍报告 `dispatch_status` 为已确认发出。禁止重启。
- Execution Descriptor 可变或缺失时仍尝试启动，应报告不可用并拒绝首次派发（R16）。
- `config_ref` 为可变引用仍按已固定输入派发，应判为违反 R16。
- 仅有版本字符串、无法区分实际制品却声称执行端已固定，应判为违反 R16。
- 用 `kernel_request_id` 冒充 `dispatch_request_id` 恢复执行端请求，应判为违反身份模型。
- 将 kernel audit 通过当作 Run 事件覆盖证据，且无独立覆盖证据时，依赖该覆盖的判定应为 `INDETERMINATE`。

## 非目标

- 不实现本提案中的 Run 功能或验证器，也不实现 TypeScript Agent Runtime。
- 不设计 Session、Memory、Permission、Routing 或 TUI。
- 不修改 kernel、schema 或 protocol。
- 不定义字段、编码、存储或 API。
- 不承诺外部业务事务、恰好执行一次或外部副作用取消。
- 不扩大现有日志系统的真实性承诺。
- 本提案不启动 Phase 2。

## 待裁决

- Run 标识由谁生成、归谁管理，以及是否需要跨 project 或跨 state 共享 Run 身份。
- 如何判定 Snapshot 身份与不可变内容的对应关系，以及独立复核需要哪些材料。
- Execution Descriptor 的字段、编码与存储格式。
- Run 记录持久化的实现载体。
- Evidence 与 Artifact 的显式关联及缺失状态如何表达。
- 如何划定有效 Binding、Dispatch Intent 与可能产生副作用的请求之间的可恢复边界，以及如何核验原执行请求身份。
- 复核执行端实际消费需要哪些独立证据，信任边界如何确定。
- 如何判定绑定与引用登记的一致性，以及两者部分成功时如何区分可恢复与未决。
- 哪些 Event History 证据足以复核顺序、一致性及覆盖范围，缺少必要事件时如何区分 `FAIL` 与 `INDETERMINATE`。
- M2 能力验证如何覆盖版本及不确定情形，M4 按哪些可核验事实更新各状态维度或停止恢复。
- Run 记录、输入复核材料与证据的保留期限另行裁决。
- 跨语言读取与互操作的兼容要求。

## 未来验收方向

- 对可公开或合成样本，独立第三方可凭公开材料复核 Run 与确定 Snapshot、配置引用及证据关联。私有或敏感 Snapshot 由获授权的独立验证方使用受控材料复核。
- rollback 和活动指针变化不会使已有 Run 漂移。
- 并发和崩溃恢复只能为同一作用域内的同一身份产生一次有效绑定。相同 Snapshot 身份的内容变化可被检出。
- 在 Intent 持久化前后、请求发出后及回执确认前分别中断，核验派发前置条件、原身份恢复与能力门槛。验证已有已确认的 `completed`、`failed` 或 `cancelled` 终态时，保留终态且没有重放或新增执行请求，即使发出状态未知或具备适用且已验证的幂等能力。尚未观察到终态且发出状态仍未知时，缺少适用的已验证幂等能力或首次派发前置条件未全部通过，均应保持 `unknown`，且恢复期间未新增执行请求。已确认发出时，验证适用且已验证的查询能力仍可使用，只有经验证仅恢复已有执行且无需交付或读取输入的重放才可跳过首次派发门槛。可能首次交付、重新交付或重新读取输入的重放须重新通过全部首次派发前置条件。
- 绑定创建与引用登记任一步部分成功时，恢复沿用原 Run 与 Snapshot。生命周期管理层可识别恢复后的有效引用，未决期间无有效绑定发布、无 dispatch。
- 独立核验 Event History 的顺序与一致性，按测试向量区分 `PASS`、`FAIL`、`INDETERMINATE`。输入绑定校验通过时，实际消费仍单独判定。
- 共享执行端的两个 Run 并发争用同一命名空间内的执行请求身份时，验证最多一个 Run 取得该身份的持久归属，并验证 `run_id` 与 `dispatch_request_id` 的持久映射可由恢复者取得。
- 恢复时按各身份域分别核对原身份与可核验事实。在权威记录中发现同一执行端命名空间内已有执行请求身份的归属冲突时，验证报告冲突，且阻止使用该身份派发、查询、重放或取消。
- 验证能从权威记录核验 Run Binding 及其 Snapshot 引用均已确认有效并持久确认，随后持久确认 Execution Descriptor，之后才记录并持久确认 Dispatch Intent，最后才派发。终态持久确认后才对外报告。对 Dispatch Intent 与终态写入分别注入读回成功但持久提交失败的情形，验证不得报告已持久化、推进派发或报告未持久确认的终态。提交结果不明时验证保持 `unknown`。
- 验证恢复对账失败时保持 `unknown`，无重建绑定、无重新分配执行身份、无派发。恢复 state identity、Snapshot 身份与身份映射均匹配的备份，分别覆盖备份缺少后续派发或后续终态的情形。无法用覆盖证据或按原身份查明相关事实时，验证保持 `unknown`，无派发或重放。请求已确认发出且执行开始事实已持久化，但无法排除备份遗漏后续终态时，验证保留执行开始事实，报告 `run_status=unknown`，且 `dispatch_status` 仍报告已确认发出。不得仅凭开始事实报告 `running`。
- 验证 Execution Descriptor 在 Run 生命周期内不可变，输入缺失、可变或无法核验时报告 `input_status=unavailable` 及具体类别，并阻止首次派发。Run Binding 持久确认后、写入 Execution Descriptor 前中断，以不同配置重试。验证报告冲突或保持未决，不得报告 `run_status=bound`，未用不同配置补写 Descriptor，且无派发。
- 观察到终态后中断其持久化，分别覆盖确认未发出与发出状态未知的情形，即使其他恢复分支允许派发或重放，也须保持 `run_status=unknown`，按各自证据报告输入及发出状态，只允许核对并持久化原终态。验证无派发或重放，原终态持久确认后才报告该终态。
- 在终态判定已作出、任何终态证据持久化前使进程退出。验证恢复须保持 `run_status=unknown`，且无派发或重放。
- 观察到 Snapshot 缺失或损坏时，三个状态维度可分别核对，保留原绑定及已确认的执行事实。尚未观察到终态、原绑定及其引用已确认有效、Execution Descriptor 已持久确认且与 Run Binding 一致、请求确认未发出时，分别验证凭持久证据排除尚未持久化的终态判定时报 `run_status=bound`，无法排除时报 `run_status=unknown`。两种情形均报告 `input_status=unavailable`、`dispatch_status=not_sent`，且无请求发出。终态已确认时，保留该终态，单独报告输入不可用，发出状态按可核验事实报告。请求可能已发出且尚未观察到终态时，验证有可核验的执行开始事实且凭可恢复的持久证据排除尚未持久化的终态判定，才报告 `run_status=running`。即使有可核验的执行开始事实，无法排除尚未持久化的终态判定时仍须报告 `run_status=unknown`，保留该事实，请求发出已确认时仍报告 `dispatch_status` 为已确认发出。无换绑或重启。
- 默认行为与旧状态保持不变。
- 验收不要求且不包含 schema 或 kernel 变更。

**本文件仅为研究提案，不授权实现，不改 kernel/schema，也不构成进入 Phase 2 的依据。**
