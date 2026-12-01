# Phase A 契约测试向量材料

**状态：研究材料，不构成实现授权。** 本文档把 [Run Contract](run-contract.md) 的 Phase A 测试向量落成可交付的材料定义：20 条向量、每条的材料索引与预期判定。本文档只定义材料，不含实现，也不含任何验收结果。

## 一、边界与范围

1. **只定义向量与材料。** 不实现 Run 功能、CLI 或验证器，不承诺 `molt run verify`，不改 kernel、schema、protocol 或既有契约（`run-contract.md:239`、`:202`；`adapter-contract.md:47`）。
2. **不新增 Run Contract 未裁决的字段。** 状态名与字段名只取自 [Run Contract](run-contract.md) 与 [Adapter Contract](adapter-contract.md)：`run_id`、`dispatch_request_id`、`run_status`、`input_status`、`dispatch_status`、`Execution Descriptor`、`config_ref` 等。不引入新状态值、新字段名，也不引入第四种判定。
3. **预期判定不是证据。** 它不是已运行、已通过、能力已验证或已完成验收的证明；`PASS` 只表示本条材料足以支持所列检查对象。
4. **与阶段门槛无关。** Phase A 与 Phase B 只表示验证工作顺序，不改变 Phase 1 的进入、完成或 review 门槛，也不满足、替代或启动 Phase 2 的进入条件（`run-contract.md:202`、`:239-245`；`adapter-contract.md:53-64`）。

## 二、判定口径与控制器事实

预期判定沿用 `run-contract.md:175`：`PASS` 表示材料足以支持所检查的契约条件，`FAIL` 表示材料可证实违反契约，`INDETERMINATE` 表示材料不足以作出判定。

- `FAIL` 须能证实违反；决定性材料不足且不能证实违反时，只能判 `INDETERMINATE`。
- `unknown` 是运行事实未决时的 `run_status`，不是三值判定的别名。已证的绑定、发出或执行事实不因 `unknown` 被抹去；输入不可用单独报告为 `input_status=unavailable`。
- 某项检查的 `PASS` 不自动授权派发。首次派发仍须全部前置条件在受控材料下核验通过，包括 Execution Descriptor 的不可变性（`run-contract.md:200`）。

## 三、材料索引：五件套

五件套是本文档的**文档索引**，不是协议、schema 或证据制度：不规定文件名、编码、载荷、必填字段、运行时读取方式，也不产生新状态值。缺某个标题属文档不合格；某件材料缺席是否影响判定，取决于它是否承载该判定所需的契约证据——不能把「缺任一件」当作统一的判定门槛，也不能用标题齐全自证。以下命名在 Run Contract 原文中并未出现，属本文档组织约定 `[unverified]`。

| 材料件 | 索引什么 | 契约出处 |
| --- | --- | --- |
| `manifest` | Run 身份、绑定、Snapshot 引用，以及适用时的原请求身份映射。 | `run-contract.md:21`、`:155-157`；`adapter-contract.md:39-40` |
| `input` | 输入副本或摘要，以及 Execution Descriptor 的核验材料（配置引用、执行端身份与版本、Adapter 修订标识）。 | `run-contract.md:158-159` |
| `records` | 权威记录、Event History 与持久化事实。 | `run-contract.md:72`、`:169-171`、`:217-218` |
| `trust` | 证据来源、可独立确认的覆盖，以及依赖 Adapter 能力时的适用范围与验证证据。 | `run-contract.md:167-171`、`:228` |
| `expected` | 所检查的条件、判定与理由。它不是输入证据。 | `run-contract.md:175-198` |

正文中「提供」指该件材料存在且足以支撑所列检查，「缺少」指该件材料缺席或不足以支撑。`trust` 里出现的能力声明只有在「适用且已验证」时才可作为证据；未验证的声明只是缺口说明（`adapter-contract.md:42`、`:53-64`）。

## 四、条目格式与合并判据

每条向量恰好五个键：`vector id`、`输入材料`、`预期判定`、`控制器动作`、`覆盖`。

合并判据：两行可合并，当且仅当 ① 原文判定相同；② 保留各行前提后，决定判定的是同一个契约问题，所需证据的角色、权威来源、证据域、作用域与时间边界、可证实或缺证的性质均等价；③ 对应分支的控制器许可与禁止不因合并而改变。允许替换事实值或同类证据角色，不允许以「五件套标题相同」「取所有证据的并集」或「A 或 B」充当同构证明。合并条目在 `输入材料` 内逐源列出各自必须出现的事实。一条向量不含两种判定。

据此本轮只保留四处合并：`:183`+`:184`、`:197`+`:198`、`:181`+`:182`、`:191`+`:192`+`:193`。`:194`/`:195`/`:196` 分列（分别证明 Descriptor 缺席、`config_ref` 可变被声明固定、版本串不能区分制品）；`:186`/`:188` 分列（记录丢失 vs 终态后换 ID）；`:185` 不并入 `:183`/`:184`（前者要证**已发出**，`收到` 不是 `发出` 的必要证据）。

## 五、分组与条数

共 20 条：Binding 10、Concurrency 2、Crash 窗口 5、Coverage 3。20 行向量表去掉 5 个合并位（`:183/184`、`:197/198`、`:181/182`、`:191/192/193` 各少 1、1、1、2 条）得 15 条表向量，加 5 条崩溃窗口，合计 20。

| 组 | 条数 | 表行 | 向量 id |
| --- | --- | --- | --- |
| Binding | 10 | `:179` `:180` `:183-184` `:185` `:186` `:188` `:194` `:195` `:196` `:197-198` | `V-BIND-01` … `V-BIND-10` |
| Concurrency | 2 | `:181-182` `:187` | `V-CONC-01` … `V-CONC-02` |
| Crash 窗口 | 5 | ①–⑤（材料划分，不是 Run 状态） | `V-CRASH-01` … `V-CRASH-05` |
| Coverage | 3 | `:189` `:190` `:191-193` | `V-COV-01` … `V-COV-03` |

## 六、组一：Binding

### V-BIND-01 合法绑定且 Descriptor 不可变性可核验

- **vector id**：`V-BIND-01`
- **输入材料**：
  - `manifest`：提供同一作用域内该 Run 的完整绑定历史——唯一一份有效绑定、其 Snapshot 引用、`run_id` 与 `dispatch_request_id` 的持久映射。
  - `input`：提供绑定输入与内容摘要；提供声明为已固定的 Execution Descriptor，含 `config_ref`、执行端身份与版本、Adapter 修订标识；另提供**不可变性核验材料**：两个时点的解析结果可独立比对，且不依赖被验证对象自报（`run-contract.md:159`）。
  - `records`：提供完整 Event History——事件序号无矛盾，Dispatch Intent 与各次持久化写入均有记录。
  - `trust`：提供覆盖同一作用域内该 Run 完整绑定历史的独立证据，并由独立复核确认 Descriptor 在 Run 生命周期内未变（`:171`、`:200`）。
  - `expected`：记录检查条件、判定与理由，指向 `run-contract.md:179`、`:200`。
- **预期判定**：`PASS`
- **控制器动作**：仅在全部前置条件（含 Descriptor 不可变性）均于受控材料下核验通过时才允许首次派发；`PASS` 本身不授权派发，也不证明实现、运行或能力已获验证。
- **覆盖**：`run-contract.md:179`, `run-contract.md:200`

### V-BIND-02 输入与绑定 Snapshot 摘要不匹配

- **vector id**：`V-BIND-02`
- **输入材料**：
  - `manifest`：提供绑定身份与 Snapshot 引用（本件齐备，不含冲突绑定）。
  - `input`：提供实际输入内容及其摘要，同时提供绑定侧声明的 Snapshot digest；两者不匹配，这是本条构造的事实。
  - `records`：提供输入进入时的记录，足以定位不匹配发生在哪一次写入。
  - `trust`：提供独立于输入提供方的 digest 来源，可证实不匹配成立。
  - `expected`：记录检查条件、判定与理由，指向 `run-contract.md:180`。
- **预期判定**：`FAIL`
- **控制器动作**：拒绝首次派发；报告 `input_status=unavailable` 并注明类别（`snapshot`）；不得以摘要不匹配的输入派发，也不得以换身份或重放补救。
- **覆盖**：`run-contract.md:180`

### V-BIND-03 记录 Dispatch Intent 时前置持久确认尚未完成

- **vector id**：`V-BIND-03`
- **输入材料**：
  - `manifest`：提供 Run Binding 与 Snapshot 引用的有效性确认与持久确认时点（`:183` 必须出现「尚未完成有效性确认或持久确认」）。
  - `input`：提供 Execution Descriptor 及其持久确认时点（`:184` 必须出现「Binding 已持久确认，但 Descriptor 尚未持久确认」）。
  - `records`：提供 Event History，使 Dispatch Intent 的记录时点可与上述时点直接比对。
  - `trust`：提供覆盖该区间的独立证据，写入顺序不依赖控制器自报。
  - `expected`：记录两个来源各自的检查条件、共同判定与理由，指向 `run-contract.md:183`、`:184`。合并理由：两源的决定性证据义务相同——证明「记录 Intent 时某项前置持久确认尚未完成」；证据角色、权威来源、作用域、时间边界与动作一致，`:184` 只是把未完成的确认从 Binding 换成 Descriptor。`:185` 不并入，因为要证明请求**已发出**，需要执行端侧证据，`收到` 不是「发出」的必要证据。
- **预期判定**：`FAIL`
- **控制器动作**：报告违反 R11；阻止首次派发；不得以事后补写 Intent、更换 `dispatch_request_id` 或重放补救。
- **覆盖**：`run-contract.md:183`, `run-contract.md:184`, `run-contract.md:23`

### V-BIND-04 Intent 未持久确认即发出可能产生副作用的请求

- **vector id**：`V-BIND-04`
- **输入材料**：
  - `manifest`：提供 Run Binding 与 Execution Descriptor 的确认记录，以及 `run_id` 与 `dispatch_request_id` 的映射。
  - `input`：提供原请求内容与参数，用于与执行端侧的发出记录对照。
  - `records`：提供两项并列事实：已持久化 Dispatch Intent **缺席**，以及请求已向执行端发出（执行端请求记录或 Adapter 发出侧记录；不要求「已收到」）。
  - `trust`：提供独立于控制器的发出证据与 Intent 缺席证据，使「先发出、后确认 Intent」这一顺序可证实。
  - `expected`：记录检查条件、判定与理由，指向 `run-contract.md:185`。
- **预期判定**：`FAIL`
- **控制器动作**：报告违反 R11；不得重放、不得更换 `dispatch_request_id`，也不得事后补写 Intent 使记录看起来合规。
- **覆盖**：`run-contract.md:185`, `run-contract.md:23`

### V-BIND-05 权威记录丢失后重建绑定或分配新请求身份

- **vector id**：`V-BIND-05`
- **输入材料**：
  - `manifest`：提供权威 Run 记录缺失的证据，以及事后出现的重建绑定（相同 `run_id`）或新分配的 `dispatch_request_id`。
  - `input`：提供原绑定声明的输入摘要，用于确认被重建的对象声称是同一个 Run。
  - `records`：提供重建动作的记录与时点、原记录缺失的范围。
  - `trust`：提供可证实「原权威记录已丢失」且「重建或重分配确实发生」的独立证据。
  - `expected`：记录检查条件、判定与理由，指向 `run-contract.md:186`。
- **预期判定**：`FAIL`
- **控制器动作**：保留原 `run_id` 与原始请求身份；不得以重建绑定或新 `dispatch_request_id` 继续；原身份无法核验时保持 `unknown`，不派发、不重放。
- **覆盖**：`run-contract.md:186`

### V-BIND-06 终态后分配新的执行请求身份

- **vector id**：`V-BIND-06`
- **输入材料**：
  - `manifest`：提供已确认 `completed`、`failed` 或 `cancelled` 的终态记录，以及终态后新分配的 `dispatch_request_id`。
  - `input`：提供原请求内容与身份映射，用于核对「新 ID 被指派给同一 Run」。
  - `records`：提供终态记录与终态后分配动作的时点。
  - `trust`：提供可证实「终态确认在前、新身份分配在后」的独立证据。
  - `expected`：记录检查条件、判定与理由，指向 `run-contract.md:188`。
- **预期判定**：`FAIL`
- **控制器动作**：保留终态，拒绝新身份；不重启、不派发、不重放（`run-contract.md:230`）。
- **覆盖**：`run-contract.md:188`, `run-contract.md:230`

### V-BIND-07 已发布绑定缺少 Descriptor 或指向可变引用

- **vector id**：`V-BIND-07`
- **输入材料**：
  - `manifest`：提供已发布的有效绑定及其声称固定的 Execution Descriptor 引用。
  - `input`：提供发布时随绑定记录的 Descriptor 内容或引用；本条构造的事实是该内容**缺席**，或引用本身指向可变对象。
  - `records`：提供发布动作的记录，显示发布时宣称的有效绑定内容。
  - `trust`：由独立复核确认 Descriptor 缺席或引用可变，不采信声明方自报。
  - `expected`：记录检查条件、判定与理由，指向 `run-contract.md:194`；与 `:195` 的分界是：本条的决定性证据为「Descriptor 结构缺失或引用指向可变对象」，不是「`config_ref` 自身可变却被声明为固定」。
- **预期判定**：`FAIL`
- **控制器动作**：拒绝首次派发；报告 `input_status=unavailable` 并注明类别（`config` 或 `executor`）；不得把可变引用当作已固定输入。
- **覆盖**：`run-contract.md:194`

### V-BIND-08 `config_ref` 可变却被声明为已固定输入

- **vector id**：`V-BIND-08`
- **输入材料**：
  - `manifest`：提供已发布的有效绑定与声明为已固定的输入描述。
  - `input`：提供 `config_ref` 的声明与其解析目标——可变 URL 或 `latest`。
  - `records`：提供发布时点与后续解析记录，显示同一引用在不同时点指向不同内容。
  - `trust`：提供独立解析证据，使「声明固定、实际可变」可证实。
  - `expected`：记录检查条件、判定与理由，指向 `run-contract.md:195`；与 `:196` 的分界是：本条证明**引用可变性**，不是身份字段的区分力不足。
- **预期判定**：`FAIL`
- **控制器动作**：拒绝首次派发；报告 `input_status=unavailable`（类别 `config`）；不得把可变引用的内容记为已固定输入，也不得据此恢复派发。
- **覆盖**：`run-contract.md:195`

### V-BIND-09 声明执行端已固定但仅有版本字符串

- **vector id**：`V-BIND-09`
- **输入材料**：
  - `manifest`：提供已发布的有效绑定与执行端引用。
  - `input`：提供执行端身份材料——声明为已固定，但材料只能给出**版本字符串**，没有其他可区分实际制品的身份字段。
  - `records`：提供发布与执行端解析记录，显示可用的身份信息仅到版本字符串。
  - `trust`：提供可证实「仅有版本字符串、无法区分实际制品」的证据（例如同一版本字符串对应不同制品的事实）。
  - `expected`：记录检查条件、判定与理由，指向 `run-contract.md:196`；与 `:197` 的分界是：本条**可证实**无法区分制品，故 `FAIL`；`:197` 是材料不足以判断能否区分，故 `INDETERMINATE`。
- **预期判定**：`FAIL`
- **控制器动作**：拒绝首次派发；报告 `input_status=unavailable`（类别 `executor`）；不得以版本字符串充当已固定身份。
- **覆盖**：`run-contract.md:196`

### V-BIND-10 固定性复核材料不足

- **vector id**：`V-BIND-10`
- **输入材料**：
  - `manifest`：提供有效绑定与 Descriptor 引用（本件齐备）。
  - `input`：提供执行端身份材料（`:197` 必须出现「材料不足以判断执行端身份能否区分实际制品」）或 Descriptor 复核材料（`:198` 必须出现「复核材料不足，无法核验」）。
  - `records`：提供发布与解析记录，但不含区分制品所需的事实。
  - `trust`：缺少可判定的独立复核证据或可信检查点；这是两个来源的共同缺口。
  - `expected`：记录两个来源各自的检查条件、共同判定与理由，指向 `run-contract.md:197`、`:198`。合并理由：两源的决定性证据义务相同——复核材料不足以作出固定性判断（`:197` 是区分力无法判断，`:198` 是复核无法完成）；证据角色是同一类复核材料，缺证性质相同，动作一致。
- **预期判定**：`INDETERMINATE`
- **控制器动作**：不就固定性作出主张；首次派发 fail closed 拒绝（`:200`）；保持未决，不得因材料不足而放行。
- **覆盖**：`run-contract.md:197`, `run-contract.md:198`, `run-contract.md:200`

## 七、组二：Concurrency

「同一作用域」指单个 project workspace 所绑定的 state 实例的 Run 绑定记录边界，跨分支同属一个作用域（`run-contract.md:30`）。本组按该口径准备 `manifest`，跨作用域记录不计入唯一性证据。执行端命名空间是另一个边界，不能与 Run 绑定记录边界互相替代。

### V-CONC-01 同一作用域内同一 Run 标识出现两份成功绑定

- **vector id**：`V-CONC-01`
- **输入材料**：
  - `manifest`：提供同一作用域内该 Run 标识的完整绑定历史——两份成功绑定及其 `run_id` 与 `dispatch_request_id` 映射（`:181` 须出现「内容相互冲突」，`:182` 须出现「两次独立成功绑定、即使目标 Snapshot 相同」）。
  - `input`：提供两次绑定的输入与目标 Snapshot 摘要，用于确认绑定对象是否相同（`:182` 中相同不改变结论）。
  - `records`：提供两次绑定的写入记录与持久化事实。
  - `trust`：提供覆盖同一作用域完整绑定历史的唯一性证据，使「没有第三份或隐藏绑定」可独立确认（`:21`）。
  - `expected`：记录两个来源各自的检查条件、共同判定与理由，指向 `run-contract.md:181`、`:182`。合并理由：决定性问题是「同一 Run 标识在同一作用域出现两份成功绑定」，冲突性只是事实变体；证据角色（完整绑定历史与唯一性证据）、权威来源（绑定记录）、作用域、时间边界与动作一致。
- **预期判定**：`FAIL`
- **控制器动作**：报告冲突，不宣称任一绑定为有效；在唯一性核验完成前不派发；不得换新身份绕过，也不得用任一绑定继续重放或查询。
- **覆盖**：`run-contract.md:181`, `run-contract.md:182`, `run-contract.md:21`

### V-CONC-02 共享执行端内两个 Run 使用相同请求身份

- **vector id**：`V-CONC-02`
- **输入材料**：
  - `manifest`：提供共享执行端的两个 Run 各自的 `run_id` 与 `dispatch_request_id` 持久映射，显示同一执行端命名空间内出现相同请求身份（`adapter-contract.md:39-40`）。
  - `input`：提供两个 Run 各自的请求内容，用于确认是身份碰撞而非内容重复。
  - `records`：提供使用该碰撞身份的派发、查询、重放或取消记录。
  - `trust`：提供执行端命名空间的独立证据与两侧映射的持久性证据，使「两个 Run 共用同一身份」可证实。
  - `expected`：记录检查条件、判定与理由，指向 `run-contract.md:187`。与 `V-CONC-01` 的分界：身份域不同（Run 绑定身份 vs 执行端请求身份）、权威来源不同（绑定记录 vs 执行端映射与执行端记录）、作用域不同（Run 绑定记录边界 vs 执行端命名空间），合并会抹去其中一项检查。
- **预期判定**：`FAIL`
- **控制器动作**：阻止以碰撞身份派发、查询、重放或取消；不宣称任一归属有效；不得更换新身份继续。
- **覆盖**：`run-contract.md:187`, `adapter-contract.md:39`

## 八、组三：Crash 窗口

五条是 Phase A 的材料划分，不是新的 Run 状态，也不改变 `run_status` 的取值。每条只给一个预期判定；`PASS` 只针对条内明确写出的检查对象。`:220` 是 Dispatch Intent **之后**四分支的总领，不作 ① 的锚点；`:267` 属「未来验收方向」，只用于定位，不承担判定、动作授权或矩阵归属。①②④⑤ 的适格证据以「已具备适用且已验证能力」的设定材料出现（例如 `confirm_not_dispatched`、`query_by_request_id`）；仓库当前能力矩阵全部未验证，真实样本尚不可构造（见第十一节）。合成材料只说明设定场景，不替真实 Adapter 补能力验证结论。

### V-CRASH-01 Intent 持久化前中断，请求确认未发出

- **vector id**：`V-CRASH-01`
- **输入材料**：
  - `manifest`：提供原绑定、Snapshot 引用（中断前已确认有效并持久确认）与身份映射。
  - `input`：提供绑定输入与 Execution Descriptor（已持久确认且与绑定一致），以及 Snapshot 校验失败的材料。
  - `records`：提供中断点事实：没有已持久化的 Dispatch Intent，以及**请求确认未发出**的适格证据；一条 Intent 记录的缺席本身不能证明未发出。
  - `trust`：提供覆盖中断窗口的独立证据，以及适用且已验证的 `confirm_not_dispatched` 或等效未发出证据。
  - `expected`：记录检查条件、判定与理由，指向 `run-contract.md:229`（前半）、`:23`、`:217-218`。
- **预期判定**：`PASS`
- **控制器动作**：保留原绑定；分别报告 `input_status=unavailable` 与 `dispatch_status=not_sent`；仅当 `run-contract.md:62` 的全部条件成立时报 `run_status=bound`，否则报 `unknown`；无请求发出，不重放、不换身份；任何新的首次派发仍须重新核验全部前置条件并沿用原执行请求身份。
- **覆盖**：`run-contract.md:229`, `run-contract.md:23`, `run-contract.md:217`, `run-contract.md:218`

### V-CRASH-02 Intent 已持久化、确认未发出

- **vector id**：`V-CRASH-02`
- **输入材料**：
  - `manifest`：提供原绑定及 Snapshot 引用（已确认有效并持久确认），以及 `run_id` 与 `dispatch_request_id` 的持久映射。
  - `input`：提供已持久确认且与绑定一致的 Execution Descriptor，以及输入校验失败的证据。
  - `records`：提供已持久化的 Dispatch Intent、原请求未发出的适格证据，以及输入失败期间无请求发出的记录。
  - `trust`：提供适用且已验证的 `confirm_not_dispatched` 或等效独立未发出证据；未验证的能力声明不计为证据。
  - `expected`：记录检查条件、判定与理由，指向 `run-contract.md:222`（`:229` 后半为交叉引用）。
- **预期判定**：`PASS`
- **控制器动作**：报告 `input_status=unavailable`、`dispatch_status=not_sent`；`bound` 与 `unknown` 的选择单独判断（能否凭持久证据排除尚未持久化的终态判定），不改变 `not_sent`；不得重放；全部前置条件重新核验通过后，才可沿用原 `dispatch_request_id` 与原请求内容继续首次派发。
- **覆盖**：`run-contract.md:222`, `run-contract.md:229`

### V-CRASH-03 可能已发出、发出状态未知

- **vector id**：`V-CRASH-03`
- **输入材料**：
  - `manifest`：提供原绑定、Snapshot 引用与身份映射。
  - `input`：提供原请求内容与原参数（若仍可用）。
  - `records`：提供已持久化的 Dispatch Intent，且**没有**任何能确认发出或未发出的事实。
  - `trust`：缺少适用且已验证的 `query_by_request_id` 与 `idempotent_replay` 证据，材料不足以判定发出状态。
  - `expected`：记录检查条件、判定与理由，指向 `run-contract.md:221`、`:72`、`:228`。
- **预期判定**：`INDETERMINATE`
- **控制器动作**：保持 `run_status=unknown`；恢复期间不得新增执行请求、不得更换 `dispatch_request_id`；查询只在能力适用且已验证时按原身份进行；本向量不给足以授权重放的材料。
- **覆盖**：`run-contract.md:221`, `run-contract.md:72`, `run-contract.md:228`

### V-CRASH-04 已确认发出（含可能未到达执行端）

- **vector id**：`V-CRASH-04`
- **输入材料**：
  - `manifest`：提供原绑定、Snapshot 引用与身份映射。
  - `input`：提供原请求内容与原参数（M2 A3 核对用），并单独标明当前输入是否可用——不可用时须有 `input_status=unavailable` 的证据，不得因发出事实已证而省略。
  - `records`：提供发出事实的证据；`:223` 另须提供「执行端已收到原请求或已有对应执行记录」的证据；`:224` 只有发出事实，**不得**把发出当作收到。
  - `trust`：提供查询能力的验证状态与可核对原参数的受控引用；缺少能区分「已到达并消费」与「从未到达」的证据，只能把 `PASS` 限定在发出事实。
  - `expected`：记录检查条件、判定与理由，指向 `run-contract.md:223`、`:224`、`:76-82`。
- **预期判定**：`PASS`
- **控制器动作**：`:223` 分支——按适用且已验证的查询能力以原身份查询；原参数经 M2 A3 核对后，只允许「仅恢复同一次执行、无需交付或读取输入」的重放；有可核验的执行开始事实且能排除尚未持久化的终态时报告 `run_status=running`，无法排除时 `unknown`；输入不可用单独报告。`:224` 分支——即使 `idempotent_replay` 已验证，也须全部首次派发前置条件通过才可沿用原身份与原请求内容重放；任一条件不满足或无法核验时保持 `unknown`，并验证恢复期间未新增执行请求。发出事实的 `PASS` 不扩展为消费、进度或重放授权。
- **覆盖**：`run-contract.md:223`, `run-contract.md:224`, `run-contract.md:76`, `run-contract.md:77`, `run-contract.md:78`, `run-contract.md:79`, `run-contract.md:80`, `run-contract.md:81`, `run-contract.md:82`

### V-CRASH-05 已确认终态与其持久化窗口

- **vector id**：`V-CRASH-05`
- **输入材料**：
  - `manifest`：提供 `completed`、`failed` 或 `cancelled` 的终态记录、原绑定与身份映射。
  - `input`：提供损坏的 Snapshot 或不可用输入，以及输入修复后的材料（`:230` 要求修复后仍保留原终态）。
  - `records`：提供终态判定时点，以及终态证据是否已持久化的记录，覆盖 `:275-276` 的中断窗口（含「任何终态证据落盘前退出」）。
  - `trust`：提供可核对「终态已持久确认」与「不得重启」的证据；持久化未确认时只用可恢复的持久证据核对，不据此宣称终态已成立。
  - `expected`：记录检查条件、判定与理由，指向 `run-contract.md:230`（依据 `:218`、`:228`；窗口 `:275-276`）。
- **预期判定**：`PASS`
- **控制器动作**：终态已持久确认时，输入损坏或修复均不改原终态，`input_status=unavailable` 单独报告；请求确认未发出的 `failed` 或 `cancelled` 保持 `dispatch_status=not_sent`。已观察终态但持久化未确认（含无终态证据落盘）时，对外报告 `run_status=unknown`，只允许核对并持久化原终态，不派发、不重放、不重启。此 `PASS` 是对门禁行为的材料判定，不是对未持久化终态的确认。
- **覆盖**：`run-contract.md:218`, `run-contract.md:228`, `run-contract.md:230`, `run-contract.md:275`, `run-contract.md:276`

## 九、组四：Coverage

### V-COV-01 Event History 存在可证实的顺序矛盾

- **vector id**：`V-COV-01`
- **输入材料**：
  - `manifest`：提供 Run 身份与绑定记录，用于确定待检查区间对应哪个 Run。
  - `input`：提供该 Run 的绑定输入摘要，用于确认记录属于同一 Run。
  - `records`：提供 Event History，其中呈现可证实的顺序矛盾（同一序号对应不同事件，或序号回退）。
  - `trust`：提供独立证据，排除「记录不完整导致看似矛盾」这一替代解释。
  - `expected`：记录检查条件、判定与理由，指向 `run-contract.md:189`。
- **预期判定**：`FAIL`
- **控制器动作**：报告违反 R14；不得以 Hash Chain 内部校验通过为由接受该历史；依赖该覆盖的判定不得报 `PASS`；不据此派发或重放。
- **覆盖**：`run-contract.md:189`

### V-COV-02 覆盖已确认完整但缺少必要事件

- **vector id**：`V-COV-02`
- **输入材料**：
  - `manifest`：提供 Run 身份与绑定记录。
  - `input`：提供绑定输入摘要。
  - `records`：提供 Event History，其中必要事件缺席，而覆盖待检查区间已被确认完整。
  - `trust`：提供可独立确认覆盖范围完整的证据——这是与 `:191` 的分界（覆盖可确认，缺的只是事件）。
  - `expected`：记录检查条件、判定与理由，指向 `run-contract.md:190`。
- **预期判定**：`FAIL`
- **控制器动作**：报告违反 R14；不得把「覆盖完整」当作「事件完整」；不据此派发或重放。
- **覆盖**：`run-contract.md:190`

### V-COV-03 应用层覆盖无法独立确认

- **vector id**：`V-COV-03`
- **输入材料**：
  - `manifest`：提供 Run 身份与绑定记录。
  - `input`：提供绑定输入摘要。
  - `records`：提供已有 Event History。三个来源各自必须出现的事实：`:191` 缺少必要事件且覆盖无法确认；`:192` 链内链接校验通过；`:193` 只有 kernel audit 记录，无应用层 Event History 覆盖证据。
  - `trust`：三个来源的共同缺口是「无法独立确认应用层覆盖」：`:191` 覆盖区间无法确认；`:192` 可信检查点或独立覆盖证据不足；`:193` 无应用层覆盖证据（`run-contract.md:167-171`）。
  - `expected`：记录三个来源各自的检查条件、共同判定与理由，指向 `run-contract.md:191`、`:192`、`:193`。合并理由：三源的决定性证据义务相同——应用层覆盖无法独立确认，覆盖判定不能作出；`:192` 的链内自洽与 `:193` 的 kernel audit 都只是「不构成应用层覆盖」的不同理由，证据角色、权威来源、边界与动作一致，三者各自必须出现的事实不得省略。
- **预期判定**：`INDETERMINATE`
- **控制器动作**：依赖该覆盖的判定保持未决，不报 `PASS`；三种缺口分别报告，不得互相替代；不得把链内校验或 kernel audit 通过当作应用层覆盖证据；若终态另有独立确认证据，保留该终态，覆盖不足只影响依赖覆盖的判定；不派发、不重放，不据此对外报告依赖覆盖的结论。
- **覆盖**：`run-contract.md:191`, `run-contract.md:192`, `run-contract.md:193`

## 十、与路线图的关系

Phase A 与 Phase B 只表示验证工作顺序，不改变 Phase 1 的进入、完成或 review 门槛（`run-contract.md:202`）。本提案不实现 Run 功能或验证器（`:239`），不启动 Phase 2（`:245`）。本文档写定只表示材料定义完成，不表示任何向量已执行、已通过或能力已验证，也不构成 Phase 1 或 Phase 2 进入条件被满足的证据。

## 十一、待裁决与未验证

- 五件套命名与「索引用途」属本文档组织约定，契约原文没有这五个词；映射关系 `[unverified]`。
- 合并判据（第四节）是本文档的判据，不是契约条文。四处合并（`:183/184`、`:197/198`、`:181/182`、`:191/192/193`）是否被维护者接受，待确认。
- 崩溃五态是 Phase A 的材料划分，不是 Run 状态；`:220` 不作 ① 锚点，`:267` 不作判定或归属依据。①②④⑤ 的 `PASS` 以「已具备适用且已验证能力」的设定材料为前提；`adapter-contract.md:53-64` 能力矩阵当前全部未验证，真实样本尚不可构造，合成材料不替真实 Adapter 补能力结论。
- `:229` 同时支撑 ① 与 ②（辅助锚点可重复引用），不产生第二个矩阵键。
- 本文档未运行任何验证；判定是材料定义，不是运行结果。

## 覆盖矩阵

25 个主键 = 向量表 `:179-198` 的 20 个 + 崩溃窗口 ①–⑤ 的 5 个。每键计数为 1；辅助锚点不构成第二归属。

| 来源类型 | 键 | 原文锚点 | 判定 | 向量 id |
| --- | --- | --- | --- | --- |
| 向量表 | 179 | `run-contract.md:179` | PASS | V-BIND-01 |
| 向量表 | 180 | `run-contract.md:180` | FAIL | V-BIND-02 |
| 向量表 | 181 | `run-contract.md:181` | FAIL | V-CONC-01 |
| 向量表 | 182 | `run-contract.md:182` | FAIL | V-CONC-01 |
| 向量表 | 183 | `run-contract.md:183` | FAIL | V-BIND-03 |
| 向量表 | 184 | `run-contract.md:184` | FAIL | V-BIND-03 |
| 向量表 | 185 | `run-contract.md:185` | FAIL | V-BIND-04 |
| 向量表 | 186 | `run-contract.md:186` | FAIL | V-BIND-05 |
| 向量表 | 187 | `run-contract.md:187` | FAIL | V-CONC-02 |
| 向量表 | 188 | `run-contract.md:188` | FAIL | V-BIND-06 |
| 向量表 | 189 | `run-contract.md:189` | FAIL | V-COV-01 |
| 向量表 | 190 | `run-contract.md:190` | FAIL | V-COV-02 |
| 向量表 | 191 | `run-contract.md:191` | INDETERMINATE | V-COV-03 |
| 向量表 | 192 | `run-contract.md:192` | INDETERMINATE | V-COV-03 |
| 向量表 | 193 | `run-contract.md:193` | INDETERMINATE | V-COV-03 |
| 向量表 | 194 | `run-contract.md:194` | FAIL | V-BIND-07 |
| 向量表 | 195 | `run-contract.md:195` | FAIL | V-BIND-08 |
| 向量表 | 196 | `run-contract.md:196` | FAIL | V-BIND-09 |
| 向量表 | 197 | `run-contract.md:197` | INDETERMINATE | V-BIND-10 |
| 向量表 | 198 | `run-contract.md:198` | INDETERMINATE | V-BIND-10 |
| 崩溃窗口 | ① | `run-contract.md:229`（前半；辅助 `:23`、`:217-218`） | PASS | V-CRASH-01 |
| 崩溃窗口 | ② | `run-contract.md:222`（辅助 `:229` 后半） | PASS | V-CRASH-02 |
| 崩溃窗口 | ③ | `run-contract.md:221`（辅助 `:72`、`:228`） | INDETERMINATE | V-CRASH-03 |
| 崩溃窗口 | ④ | `run-contract.md:223-224`（辅助 `:76-82`） | PASS | V-CRASH-04 |
| 崩溃窗口 | ⑤ | `run-contract.md:230`（依据 `:218`、`:228`；窗口 `:275-276`） | PASS | V-CRASH-05 |
