# Phase A 契约测试向量材料

**状态：研究材料，不构成实现授权。** 本文档把 [Run Contract](run-contract.md) 的 Phase A 测试向量落成可交付的材料定义：14 条向量、每条的输入材料清单与预期判定。本文档只定义材料，不含实现，也不含任何验收结果。

## 一、边界声明

1. **只定义向量与材料，不实现 CLI、不实现验证器。** Phase B 待契约稳定后再考虑独立 CLI 或验证器，当前提案不承诺实现 `molt run verify`；Phase A 与 Phase B 是验证工作顺序，与路线图阶段的进入条件无关（`run-contract.md:202`）。
2. **不新增 Run Contract 未裁决的字段。** 向量中出现的状态名与字段名只取自 [Run Contract](run-contract.md) 与 [Adapter Contract](adapter-contract.md)：`run_id`、`dispatch_request_id`、`run_status`、`input_status`、`dispatch_status`、`Execution Descriptor`、`config_ref` 等。本文档不引入新的状态值、新字段名，也不引入第四种判定。
3. **五件套是本文档的材料组织约定，不是契约字段。** `manifest` / `input` / `records` / `trust` / `expected` 这五个命名在 Run Contract 原文中并未出现；原文只以「绑定记录」「内容摘要与输入副本」「Event History」「可信检查点与覆盖证据」这类描述性说法指称材料（`run-contract.md:157-159`、`:171`）。命名与这些描述的对应关系属于本文档的组织约定 `[unverified]`。

三条配套口径：

- 本文档不声称任何向量已验证、已实现或已通过。14 条向量都是待执行的材料定义，预期判定是「材料足以支持什么」，不是「实现已经做到什么」。
- 「适用且已验证的能力」一律指 Adapter 已声明、且已有独立验证证据的能力。材料未证明时不得假定能力可用，只能判 `INDETERMINATE` 或让控制器保持 `unknown`（`adapter-contract.md:42`）。
- 当前 `adapter-contract.md:53-64` 的能力矩阵全部为「未验证」，因此依赖 `idempotent_replay` / `query_by_request_id` / `confirm_not_dispatched` / `cancel` / `execution_input_attestation` 的材料件，只能在清单里声明缺口，无法在仓库现有状态下构造真实样本。

## 二、判定口径

预期判定沿用 `run-contract.md:175`：`PASS` 表示材料足以支持所检查的契约条件，`FAIL` 表示材料可证实违反契约，`INDETERMINATE` 表示材料不足以作出判定。

两条使用约定：

- 五件套缺任一件时不得判 `PASS`。
- 一条向量只允许一个判定；不同判定的情形分列，不得合并。

## 三、材料组织约定：五件套

五件套只规定「这件材料承载什么」，不规定字段、编码或文件格式；具体字段以 Run Contract 已裁决的内容为准。

| 材料件 | 承载什么 | 对应的契约对象 |
| --- | --- | --- |
| `manifest` | 一个 Run 的身份与绑定记录：绑定身份、绑定的 Snapshot 引用，以及执行端请求身份与 `run_id` 的持久映射。 | Run Binding（`run-contract.md:21`；`adapter-contract.md:40`） |
| `input` | 被绑定的输入与其声明：绑定输入、内容摘要，以及声明为已固定的 Execution Descriptor（含 `config_ref` 与执行端身份描述）。 | 绑定输入与 Execution Descriptor（`run-contract.md:28`、`:106-111`） |
| `records` | Run 记录与 Event History：事件序号、Dispatch Intent、终态记录，以及各次写入的持久化证据。 | Run 记录与 Event History（`run-contract.md:169-171`） |
| `trust` | 可信检查点与覆盖证据：独立于被验证对象、可覆盖待检查区间的检查点或第三方证据，含 Adapter 能力声明及其验证状态。 | 可信检查点与覆盖证据（`run-contract.md:26`、`:171`；`adapter-contract.md:42`） |
| `expected` | 预期判定与理由：本条应得的三值判定，以及支撑该判定的契约原文位置。 | 预期判定与理由（`run-contract.md:175`、`:179-198`） |

正文中「提供」指该件材料存在且足以支撑检查，「缺少」指该件材料缺席或不足以支撑检查。缺 `trust` 的向量一律不得判 `PASS`。

## 四、条目格式与合并规则

每条向量恰好五个键，不增不减：

- `vector id`：形如 `V-BIND-01`。
- `输入材料`：按五件套逐项写「提供什么 / 缺少什么」。
- `预期判定`：`PASS` / `FAIL` / `INDETERMINATE` 之一。
- `控制器动作`：Run controller 在得到该判定后允许做什么、禁止做什么。
- `覆盖`：对应的 `run-contract.md` 行号，多行用逗号分隔。

合并规则：一条向量可以覆盖多行，前提是被合并的行**预期判定相同**且**材料清单同构**（同一组材料件同备同缺，差别只在材料内部的事实）。一条向量不得含两种预期判定，因此 `:196`（`FAIL`）与 `:197`（`INDETERMINATE`）必须分列。

## 五、分组与条数

共 14 条：Binding 6 条、Concurrency 1 条、Crash 窗口 5 条、Coverage 2 条。20 行向量表全部归属，无剩余。

| 组 | 条数 | 覆盖的向量表行 | 向量 id |
| --- | --- | --- | --- |
| Binding | 6 | `:179`、`:180`、`:183-185`、`:186`、`:188`、`:194-198` | `V-BIND-01` … `V-BIND-06` |
| Concurrency | 1 | `:181`、`:182`、`:187` | `V-CONC-01` |
| Crash 窗口 | 5 | 崩溃五态（`:220-224`、`:230`、`:275-276`） | `V-CRASH-01` … `V-CRASH-05` |
| Coverage | 2 | `:189`、`:190`、`:191-193` | `V-COV-01` … `V-COV-02` |

Crash 组的五个中断点各自独立成条，不合并：Intent 持久化前、Intent 已持久化但确认未发出、可能已发出（发出状态未知）、已确认发出（含可能未到达执行端）、已确认终态。

## 六、组一：Binding

### V-BIND-01 合法绑定的正样本

- **vector id**：`V-BIND-01`
- **输入材料**：
  - `manifest`：提供同一作用域内该 Run 的完整绑定历史——唯一一份有效绑定、其 Snapshot 引用、`run_id` 与 `dispatch_request_id` 的持久映射。
  - `input`：提供绑定输入、内容摘要，以及声明为已固定的 Execution Descriptor（含 `config_ref` 与执行端身份描述）。
  - `records`：提供完整 Event History：事件序号无矛盾，Dispatch Intent 与各次持久化写入均有记录。
  - `trust`：提供覆盖同一作用域内该 Run 完整绑定历史的独立证据，并给出 Adapter 能力声明的验证状态。
  - `expected`：提供本条判定与理由，指向 `run-contract.md:179`。
- **预期判定**：`PASS`
- **控制器动作**：允许首次派发；保留绑定历史与覆盖证据作为其余向量的对照基线；不得把本条材料当作实现或验收的证明。
- **覆盖**：`run-contract.md:179`

### V-BIND-02 输入与 Snapshot 摘要不匹配

- **vector id**：`V-BIND-02`
- **输入材料**：
  - `manifest`：提供绑定身份与 Snapshot 引用（本件齐备，不含冲突绑定）。
  - `input`：提供实际输入内容及其摘要，同时提供绑定侧声明的 Snapshot digest；两者不匹配，这是本条要构造的事实。
  - `records`：提供输入进入时的记录，足以定位不匹配发生在哪一次写入。
  - `trust`：提供独立于输入提供方的 digest 来源，可证实不匹配成立。
  - `expected`：提供判定与理由，指向 `run-contract.md:180`。
- **预期判定**：`FAIL`
- **控制器动作**：拒绝首次派发，按 R16 报告 `input_status=unavailable` 并注明类别（`snapshot`）；不得以摘要不匹配的输入派发，也不得以换身份或重放补救。
- **覆盖**：`run-contract.md:180`

### V-BIND-03 持久化顺序倒置（Intent 先于 Binding / Descriptor）

- **vector id**：`V-BIND-03`
- **输入材料**：
  - `manifest`：提供绑定身份记录，含 Run Binding 与 Snapshot 引用的有效性确认与持久确认时点。
  - `input`：提供 Execution Descriptor 及其持久确认时点。
  - `records`：提供 Event History，使 Dispatch Intent 的写入时点可与上述时点直接比对；`run-contract.md:185` 的情形另需执行端已收到请求的记录，用于比对 Intent 持久确认时点。
  - `trust`：提供覆盖该区间的独立证据，写入顺序不依赖被验证对象自报。
  - `expected`：提供判定与理由，指向 `run-contract.md:183`、`:184`、`:185`。
- **预期判定**：`FAIL`
- **控制器动作**：阻止派发并报告违反 R11；不得以事后补写 Intent、更换 `dispatch_request_id` 或重放补救。
- **覆盖**：`run-contract.md:183`, `run-contract.md:184`, `run-contract.md:185`

### V-BIND-04 记录丢失或终态后重分配执行身份

- **vector id**：`V-BIND-04`
- **输入材料**：
  - `manifest`：提供权威 Run 记录缺失的证据（`:186`），或已确认终态的记录（`:188`），以及事后被重建的绑定或被重新分配的 `dispatch_request_id`。
  - `input`：提供原绑定声明的输入摘要，用于确认被重建的对象确实是同一个 Run。
  - `records`：提供重建或重新分配前后的记录与时点。
  - `trust`：提供可证实「原记录缺失」或「新身份与原身份不同」的独立证据。
  - `expected`：提供判定与理由，指向 `run-contract.md:186`、`:188`。
- **预期判定**：`FAIL`
- **控制器动作**：拒绝以新 `dispatch_request_id` 恢复；保留原 `run_id` 与原始请求身份，无法核验原身份时保持 `unknown`，不派发、不重放、不重建绑定。
- **覆盖**：`run-contract.md:186`, `run-contract.md:188`

### V-BIND-05 固定性可证实被违反

- **vector id**：`V-BIND-05`
- **输入材料**：
  - `manifest`：提供已发布的有效绑定及其声称固定的 Execution Descriptor 引用。
  - `input`：提供 `config_ref` 的解析目标与执行端身份材料——可变 URL 或 `latest`（`:195`），或仅有版本字符串、无法区分实际制品（`:196`），或 Descriptor 本身缺失/指向可变引用（`:194`）。
  - `records`：提供发布时点与后续引用解析记录，足以显示目标可变或不可区分。
  - `trust`：提供独立于声明方的引用解析证据，使复核能证实可变或不可区分。
  - `expected`：提供判定与理由，指向 `run-contract.md:194`、`:195`、`:196`。
- **预期判定**：`FAIL`
- **控制器动作**：拒绝首次派发并报告 `input_status=unavailable`（类别 `config` 或 `executor`）；不得把可变引用或不可区分的版本字符串记为已固定输入，也不得据此恢复派发。
- **覆盖**：`run-contract.md:194`, `run-contract.md:195`, `run-contract.md:196`

### V-BIND-06 固定性核验材料不足

- **vector id**：`V-BIND-06`
- **输入材料**：
  - `manifest`：提供有效绑定与 Descriptor 引用（本件齐备）。
  - `input`：提供执行端身份材料（`:197`）或 Descriptor 复核材料（`:198`），但不足以判断执行端身份能否区分实际制品，或不足以完成复核。
  - `records`：提供发布与解析记录，但缺少能区分制品的字段或证据。
  - `trust`：**缺少**可判定的独立复核证据或可信检查点；这是本条的关键缺口。
  - `expected`：提供判定与理由，指向 `run-contract.md:197`、`:198`。
- **预期判定**：`INDETERMINATE`
- **控制器动作**：不就固定性作出主张；首次派发按 `run-contract.md:200` fail closed（拒绝），并保持未决；不得因材料不足而放行。
- **覆盖**：`run-contract.md:197`, `run-contract.md:198`

## 七、组二：Concurrency

「同一作用域」指单个 project workspace 所绑定的 state 实例的 Run 绑定记录边界，跨分支同属一个作用域（`run-contract.md:30`）。本组向量必须按该口径准备 `manifest`，跨作用域的记录不能计入唯一性证据。

### V-CONC-01 同一作用域与共享执行端的身份唯一性

- **vector id**：`V-CONC-01`
- **输入材料**：
  - `manifest`：提供同一作用域内该 Run 的完整绑定历史（`:181`、`:182`），或共享执行端在同一命名空间内两个 Run 的 `run_id` 与 `dispatch_request_id` 映射（`:187`）；材料中直接呈现两份成功绑定，或两个 Run 使用相同请求身份。
  - `input`：提供两个 Run 各自的绑定输入与 Descriptor，用于说明目标 Snapshot 是否相同（`:182` 中即使相同也不改变结论）。
  - `records`：提供两次绑定的写入记录与执行端请求身份记录，含派发、查询、重放、取消的使用轨迹。
  - `trust`：提供覆盖同一作用域完整绑定历史的唯一性证据，以及执行端命名空间的独立证据。
  - `expected`：提供判定与理由，指向 `run-contract.md:181`、`:182`、`:187`。
- **预期判定**：`FAIL`
- **控制器动作**：同一作用域与同一命名空间内只承认一份有效绑定与一个身份归属；报告冲突，阻止以碰撞身份派发、查询、重放或取消；不得通过换新身份继续。
- **覆盖**：`run-contract.md:181`, `run-contract.md:182`, `run-contract.md:187`

## 八、组三：Crash 窗口

本组按当前能力状态构造：五条向量都落在「所需能力未验证、材料不足以确认发出与覆盖」的分支上，因此预期判定统一为 `INDETERMINATE`，控制器只能保持 `unknown` 或按 `run-contract.md:222` 的 `bound` 分支报告，不得假定能力可用。若将来某项能力经独立验证，应另立向量，本表不预设其判定。

### V-CRASH-01 Intent 持久化前中断

- **vector id**：`V-CRASH-01`
- **输入材料**：
  - `manifest`：提供该 Run 的原绑定及其 Snapshot 引用，中断前已确认有效并持久确认。
  - `input`：提供绑定输入与 Execution Descriptor，中断前已持久确认且与 Run Binding 一致。
  - `records`：提供 Event History，其中**缺少** Dispatch Intent 记录——这就是中断点的证据。
  - `trust`：**缺少**可证明执行端从未收到请求的独立证据；`confirm_not_dispatched` 未声明或未验证时不可用，材料不足以确认「无请求发出」。
  - `expected`：提供判定与理由，指向 `run-contract.md:220`、`:229`、`:267`。
- **预期判定**：`INDETERMINATE`
- **控制器动作**：保留原绑定；能凭持久证据排除尚未持久化的终态判定时报告 `run_status=bound`，无法排除时保持 `run_status=unknown`；`dispatch_status` 按可核验事实报告（确认未发出时为 `not_sent`）；恢复期间不得新增执行请求；仅当全部首次派发前置条件重新核验通过、且所需能力已验证时才可继续首次派发。
- **覆盖**：`run-contract.md:220`, `run-contract.md:229`, `run-contract.md:267`

### V-CRASH-02 Intent 已持久化、确认未发出

- **vector id**：`V-CRASH-02`
- **输入材料**：
  - `manifest`：提供原绑定及其 Snapshot 引用（已确认有效并持久确认），以及 `run_id` 与 `dispatch_request_id` 的持久映射。
  - `input`：提供已持久确认且与绑定一致的 Execution Descriptor，以及校验失败的当前输入或损坏的 Snapshot。
  - `records`：提供已持久化的 Dispatch Intent 记录、证明「原请求未发出」的持久证据，以及执行端未收到请求的核对记录。
  - `trust`：提供 `confirm_not_dispatched` 的能力声明与验证状态；本条的 `trust` 记录该能力**未验证**，因此核对结果不构成「确认未发出」的独立证明。
  - `expected`：提供判定与理由，指向 `run-contract.md:222`。
- **预期判定**：`INDETERMINATE`
- **控制器动作**：能凭持久证据排除尚未持久化的终态判定时报告 `run_status=bound`，无法排除时保持 `run_status=unknown`；两种情形均保留原绑定，报告 `input_status=unavailable`、`dispatch_status=not_sent`；不得重放；全部前置条件重新核验通过后才可沿用原 `dispatch_request_id` 继续首次派发。
- **覆盖**：`run-contract.md:222`

### V-CRASH-03 可能已发出（发出状态未知）

- **vector id**：`V-CRASH-03`
- **输入材料**：
  - `manifest`：提供原绑定、Snapshot 引用与 `run_id` 和 `dispatch_request_id` 的映射。
  - `input`：提供原请求内容与原绑定输入，用于后续核对；部分输入可能已不可用。
  - `records`：提供已持久化的 Dispatch Intent 记录，**缺少**任何可确认发出或未发出的事实。
  - `trust`：**缺少**适用且已验证的 `idempotent_replay` 或 `query_by_request_id` 证据，材料不足以判定发出状态。
  - `expected`：提供判定与理由，指向 `run-contract.md:221`、`:72`。
- **预期判定**：`INDETERMINATE`
- **控制器动作**：保持 `run_status=unknown`；查询只允许经适用且已验证的 `query_by_request_id` 按原 `dispatch_request_id` 进行，能力未验证时不得查询；不得重放、不得更换请求身份；验证恢复期间未新增执行请求。
- **覆盖**：`run-contract.md:221`, `run-contract.md:72`

### V-CRASH-04 已确认发出（含可能未到达执行端）

- **vector id**：`V-CRASH-04`
- **输入材料**：
  - `manifest`：提供原绑定、Snapshot 引用与身份映射。
  - `input`：提供原请求内容；`run-contract.md:223` 的情形另提供已损坏的当前输入。
  - `records`：提供已确认发出的证据：`:223` 需执行端已收到原请求或已有对应执行记录，`:224` 仅确认发出、原请求可能从未到达。
  - `trust`：提供查询能力的验证状态；**缺少**能区分「已到达且已消费」与「从未到达」的独立证据，`execution_input_attestation` 也未验证。
  - `expected`：提供判定与理由，指向 `run-contract.md:223`、`:224`。
- **预期判定**：`INDETERMINATE`
- **控制器动作**：`dispatch_status` 报为已确认发出，`input_status=unavailable`；`:223` 分支只允许经验证、仅恢复同一次执行且无需交付或读取输入的重放；`:224` 分支即使 `idempotent_replay` 已验证，也须全部首次派发前置条件通过才可沿用原身份与原请求内容重放；任一条件不满足或无法核验时保持 `unknown`，验证恢复期间未新增执行请求；不得重新交付损坏输入。
- **覆盖**：`run-contract.md:223`, `run-contract.md:224`

### V-CRASH-05 已确认终态（含终态可能未持久化）

- **vector id**：`V-CRASH-05`
- **输入材料**：
  - `manifest`：提供终态为 `completed`、`failed` 或 `cancelled` 的记录，以及原绑定与身份映射。
  - `input`：提供损坏的 Snapshot 或不可用输入，使 `input_status=unavailable`。
  - `records`：提供终态判定时点的记录，**缺少**终态证据已完成持久化的确认（即 `:275`、`:276` 的中断窗口）。
  - `trust`：**缺少**能证明终态已持久化且未被后续写入覆盖的独立证据。
  - `expected`：提供判定与理由，指向 `run-contract.md:230`、`:275`、`:276`。
- **预期判定**：`INDETERMINATE`
- **控制器动作**：保持 `run_status=unknown`，原终态值不得改写；只允许核对并持久化原终态；无派发、无重放、无重启；`dispatch_status` 按可核验事实报告，确认未发出时为 `not_sent`。
- **覆盖**：`run-contract.md:230`, `run-contract.md:275`, `run-contract.md:276`

## 九、组四：Coverage

### V-COV-01 覆盖已确认但事件矛盾或缺失

- **vector id**：`V-COV-01`
- **输入材料**：
  - `manifest`：提供 Run 身份与绑定记录，用于确定待检查区间对应哪个 Run。
  - `input`：提供该 Run 的绑定输入摘要，用于确认记录属于同一 Run。
  - `records`：提供完整 Event History 及覆盖待检查区间的证据；材料中呈现事件序号的可证实矛盾（`:189`），或覆盖已确认而必要事件缺失（`:190`）。
  - `trust`：提供可确认覆盖范围的独立证据；`:190` 必需，`:189` 用于排除「记录不完整」这一替代解释。
  - `expected`：提供判定与理由，指向 `run-contract.md:189`、`:190`。
- **预期判定**：`FAIL`
- **控制器动作**：报告违反 R14；不得以 Hash Chain 内部校验通过为由接受该历史；依赖该覆盖的判定不得报 `PASS`，恢复不得据此派发或重放。
- **覆盖**：`run-contract.md:189`, `run-contract.md:190`

### V-COV-02 覆盖无法确认

- **vector id**：`V-COV-02`
- **输入材料**：
  - `manifest`：提供 Run 身份与绑定记录。
  - `input`：提供绑定输入摘要。
  - `records`：提供已有 Event History；可能缺少必要事件，也可能内部链接自洽。
  - `trust`：**缺少**可信检查点或独立覆盖证据（`:192`）；或仅有 kernel audit、无应用层 Run Event History 的覆盖证据（`:193`）；或待检查区间的覆盖本身无法确认（`:191`）。
  - `expected`：提供判定与理由，指向 `run-contract.md:191`、`:192`、`:193`。
- **预期判定**：`INDETERMINATE`
- **控制器动作**：保持 `unknown`；不得把 Hash Chain 内部校验或 kernel audit 通过当作应用层覆盖证据；不派发、不重放、不对外报告终态。
- **覆盖**：`run-contract.md:191`, `run-contract.md:192`, `run-contract.md:193`

## 十、与路线图的关系

Phase A 与 Phase B 是验证工作顺序，不改变 Phase 1 的进入与完成条件（`run-contract.md:202`）。本提案不实现 Run 功能或验证器（`:239`），也不启动 Phase 2（`:245`）。本文档的完成只表示材料定义已写定，不表示任何向量已验证，更不等于 Phase 1 或 Phase 2 的进入条件被满足。

## 十一、未覆盖与待裁决

- 五件套命名（`manifest` / `input` / `records` / `trust` / `expected`）不是契约术语，仅为本档的组织约定；与 `run-contract.md:157-159`、`:171` 的对应关系未经契约条款背书 `[unverified]`。
- 合并口径待维护者确认：`:183`/`:184`/`:185`（持久化顺序）与 `:186`/`:188`（身份连续性）与 `:194`/`:195`/`:196`（固定性可证实违反）三组各按「判定相同、材料同构」合并；`:181`/`:182`/`:187` 合为一条唯一性向量；`:197`/`:198` 合为一条材料不足向量。
- 崩溃五态的行号归属是阅读判定的结果：`:220-224` 给出四种中断情形，终态窗口在 `:230`、`:275`、`:276`；契约本身没有「五态」措辞，也没有把这五态并列编号，`:267` 是唯一的并列式表述 `[unverified]`。
- Adapter 能力矩阵当前全部为「未验证」（`adapter-contract.md:53-64`），所以依赖能力的 `trust` 件只能声明缺口，构造不出真实样本。
- 本文档未运行任何验证，未核对 `docs/roadmap/long-term-architecture.md` 中 Phase 1 条件的完整原文；「不改变阶段门槛」只由 `run-contract.md:202` 自述背书。

## 覆盖矩阵

来源为向量表行号或崩溃情形；25 个条目全部归属，无未归属项，也无一行被两条向量重复归属。

| 来源 | 判定 | 向量 id |
| --- | --- | --- |
| 向量表 :179 | PASS | V-BIND-01 |
| 向量表 :180 | FAIL | V-BIND-02 |
| 向量表 :181 | FAIL | V-CONC-01 |
| 向量表 :182 | FAIL | V-CONC-01 |
| 向量表 :183 | FAIL | V-BIND-03 |
| 向量表 :184 | FAIL | V-BIND-03 |
| 向量表 :185 | FAIL | V-BIND-03 |
| 向量表 :186 | FAIL | V-BIND-04 |
| 向量表 :187 | FAIL | V-CONC-01 |
| 向量表 :188 | FAIL | V-BIND-04 |
| 向量表 :189 | FAIL | V-COV-01 |
| 向量表 :190 | FAIL | V-COV-01 |
| 向量表 :191 | INDETERMINATE | V-COV-02 |
| 向量表 :192 | INDETERMINATE | V-COV-02 |
| 向量表 :193 | INDETERMINATE | V-COV-02 |
| 向量表 :194 | FAIL | V-BIND-05 |
| 向量表 :195 | FAIL | V-BIND-05 |
| 向量表 :196 | FAIL | V-BIND-05 |
| 向量表 :197 | INDETERMINATE | V-BIND-06 |
| 向量表 :198 | INDETERMINATE | V-BIND-06 |
| 崩溃五态 ① Intent 持久化前（:220、:229、:267） | INDETERMINATE | V-CRASH-01 |
| 崩溃五态 ② Intent 已持久化、确认未发出（:222） | INDETERMINATE | V-CRASH-02 |
| 崩溃五态 ③ 可能已发出、发出状态未知（:221、:72） | INDETERMINATE | V-CRASH-03 |
| 崩溃五态 ④ 已确认发出、含可能未到达（:223、:224） | INDETERMINATE | V-CRASH-04 |
| 崩溃五态 ⑤ 已确认终态、含可能未持久化（:230、:275、:276） | INDETERMINATE | V-CRASH-05 |
