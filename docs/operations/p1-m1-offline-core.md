# P1 M1 离线权限核心与审批状态机（首切片）

日期：2026-12-29。范围：纯离线、纯内存；不执行工具、不联网、不写持久化、不改 kernel/TUI。
本文记录的是 **M1 离线核心原型**，不是 P1 验收通过记录，也不改变正式 C-1（仍为 `unmet`，
`tools/c1_equivalent/run.py` 仍为 `BLOCKED`）。

## 交付

- `agent/src/permissions.ts`
  - 请求按 `action + resource` 联合分类：`fs.read` / `fs.write` 只接受 workspace 内文件资源，
    `proc.exec` 只接受 `cmd:`，`net.fetch` 只接受 `net:<host>` 或 http(s) URL，
    `mcp.call` 只接受 `mcp:<server>/<tool>`；不匹配、未知或畸形组合拒绝。
  - workspace 只来自可信调用上下文 `options.workspace`；请求携带 `workspace` 字段直接拒绝；
    请求携带不支持的 `args` 字段也直接以 `invalid_request` 拒绝（不静默忽略）；
    workspace 根必须真实存在且为目录，并检查祖先链 symlink；目标路径拒绝 `..`、反斜杠、
    祖先/末端 symlink 和越界路径。
  - 文件资源统一规范化为 `fs:<绝对路径>`（去掉尾斜杠，目录等价）；deny / ask / allow / saved rule
    使用同一表示匹配。请求与规则共用规范化，规则可用 `\*` / `\?` / `\\` 转义字面量。
    `fs:` 规则要求绝对路径（`fs:/...`）；相对 `fs:`（如 `fs:.env`）按 `invalid_rule` fail closed，
    `workspace:` 仍为 workspace 相对路径且拒绝绝对路径。规则显式资源家族必须与 action 模式匹配到的
    **全部** action 家族兼容，否则 `invalid_rule`（如 `action: "*"` + `resource: "cmd:*"` 拒绝）。
  - 网络资源统一为 `net:<host>`：精确规则与请求使用完整 URL/IDNA 主机规范化（含 IDN、百分号编码、IPv4 简写如 `127.1`、全角数字、IDNA 分隔符）；glob 规则按标签匹配（IDN/UTS46 大写 Sigma、Punycode 通配标签回退仅限该标签、Unicode/ASCII glob）；独立 `*` 标签匹配一个或多个子域标签（`net:*.test` 覆盖 `bad.a.test` 等多级子域），其他标签内通配只匹配单个标签。规则中的百分号编码主机按 UTF-8 解码规范化（如 `net:blo%63ked.*` 等价 `net:blocked.*`），非法编码或编码出保留/控制/glob 元字符按 `invalid_rule` fail closed；URL 规则忽略端口与查询/片段，但 `net:` 资源语法中 `?` 恒为单字符 glob 通配符、不是查询分隔符（`net:example.test?x=1` 等含 `=` 形式仍拒绝），请求 `net:` 拒绝路径/查询/片段/userinfo；规则与请求端口必须在 0..65535。
  - 规则模型使用 `order` 做 last-match，`deny` 先扫描且不可被 allow / `always` 覆盖；
    同 `order` 的 allow/ask 冲突转 ask；glob 支持 `*` 与 `?`，正则元字符按字面量处理。
  - 多资源通过 `resources[]` 传入（可含多文件或 command 子命令拆分）；逐资源判定后按
    `deny > ask > allow` 聚合，任一资源 deny 则整体拒绝。`cmd:` 按 `;`、`&&`、`||`、`|` 拆分
    子命令（引号内不拆分）。
  - 网络与 MCP 默认拒绝；allow 规则需显式 `network_allowlisted: true`，与本地规则采用同一
    last-match/冲突规则；`scope` 支持 `global` / `project` / `session`，session 规则必须有
    `session_id`、`expires_at`，并绑定 workspace。
  - 策略层表达 P-09 沙箱要求：`proc.exec` 请求必须带 `sandbox_mode: "bwrap"`，否则返回
    `sandbox_unavailable`。这只是策略层要求，不包含真实 bwrap 执行。
  - 统一 UTF-8 / C1 控制字符及 U+2028/U+2029 行分隔符 / 严格 ISO 时间戳校验；文件资源或规则
    含这些不可见字符时按 `invalid_request` / `invalid_rule` fail closed，不进入 glob 匹配。
  - 已知边界：`lstat` 检查与真实使用之间存在检查-使用竞态；M1 没有执行器，不提供 OS 级隔离。
    真实执行器阶段必须用 `openat` / `O_NOFOLLOW` 等重新校验。
  - 网络规则按 host 粒度匹配（忽略端口），不是 origin/路径级 allowlist；如需端口/路径级
    隔离必须另行设计，不得把当前 host 规则当作完整网络边界。
- `agent/src/approvals.ts`
  - 构造时绑定可信 `session_id` 与 `workspace`（与权限入口共用 workspace 解析，拒绝原始 `..`/
    symlink）；审批记录和 `always` 规则均带 session/workspace。
  - 审批创建时确定 24 h 截止时间；`get`、`previewAlwaysRule`、`decide`、`expire`、`cancel`
    都检查真实截止时间，到期进入不可逆 `timeout`；未到期调用 `expire` 返回 `not_expired`。
  - `payload_fingerprint` 为规范化 JSON（含 `__proto__` 自有字段）的 SHA-256 摘要；记录只返回
    脱敏后的 `payload_preview` 深拷贝，字符串/URL/header 值按敏感模式脱敏（含 URL userinfo
    如 `https://user:pass@host` 的 userinfo 整体替换，以及 `Authorization: Basic ...` 等方案+凭据
    整体替换）；资源对外展示使用规范化/脱敏形式，不保存原始 payload；非法 JSON payload 拒绝。
    记录、预览及返回的 saved/list 规则使用同一脱敏表示（`resource` 与 `rule_id` 一并脱敏）；
    含敏感值的资源或显式 `rule_id` 不能写 `always`（fail closed，返回 `invalid_rule`），
    避免预览/规则泄漏原始秘密。
  - 终态幂等绑定完整决策与编辑后的规则；同决策异规则、异 payload 返回 `409 request_conflict`；
    规则 ID 与 `existing_rules` 也保持唯一；空/纯空白资源、非法 action/scope/TTL、非 session
    scope 拒绝。
  - 时间规则：状态变更入口 `decide`/`expire`/`cancel` 对 `now < created_at`（含终态幂等重放）
    返回 `400 invalid_now`；`create()` 对已存在 `request_id` 的幂等重放（pending 或终态）同样
    拒绝 `now < created_at`（`400 invalid_now`），否则检查截止时间后返回；新建 `create()` 以
    `now` 为 `created_at`。`previewAlwaysRule` 对 `now < created_at` 返回 `null`；查询 `get`
    对 `now < created_at` 返回 `null`（视为尚不存在），其余合法时间执行截止检查（到期转不可逆
    `timeout`）后返回记录。
  - 预览与提交共用同一构造/校验函数并绑定预览指纹：预览后规则集合/顺序变化需要重新预览
    （`409 preview_mismatch`）；默认过期时间由审批创建时间确定，不再随调用时间漂移。
  - 审批创建与实际决定都绑定可信 `existing_rules` 做 deny 门禁；`existing_rules` 缺省 order 按
    数组下标计算。新 `always` 规则 `order` 排在已有规则之后；默认保存精确字面资源（转义 glob
    元字符），显式回传与已批准 `record.resource` 相等的资源视为未编辑、同样按字面量转义
    （`fs.read`/`fs.write`/generic 的字面 `*`/`?` 不变成 glob 放宽授权），只有确实编辑资源时
    才按模式处理且保留既有安全限制；`proc.exec` 显式回传资源必须是已批准的同一规范化命令，
    默认与显式回传都按字面量转义保存（含反斜杠，不能改变命令或扩大匹配），不同命令拒绝。
    复合命令、无显式 allowlist 策略的网络/MCP 不允许写 `always`；网络/MCP `always` 继承已有
    显式 allowlist 资格且不得扩大资源；exec 复合命令即使编辑规则资源也不能写 `always`。
  - Q9 TTL 与来源授权：`always` 仅写 `scope=session` 规则，有效期不超过决定后 24 h。网络/MCP
    saved rule 的有效期受来源 allowlist 覆盖限制：来源 allowlist 有 `expires_at` 且早于默认
    审批 TTL 时，默认规则截断到来源到期时刻；显式 `expires_at` 晚于来源到期时按
    `invalid_rule` 拒绝；来源无 `expires_at` 时按审批 TTL（默认审批记录 `expires_at`，显式编辑
    仍需在 24 h 内）。预览、决定与重放使用同一计算；来源到期后 saved rule 同时失效，不能继续
    放行受限网络/MCP 请求。
- `contracts/{schema.sql,openapi-v3.json,events.schema.json}`
  - SQLite schema：审批终态 CHECK 用 CASE 避免 NULL 穿透；once/always/reject/timeout/cancelled
    与 `decision`、`decided_at`（相对 `expires_at` 的合法区间）、`saved_rule_id`、
    `allowed_tool_call_id` 一致；并强制 `created_at < expires_at`，非 timeout 终态要求
    `created_at <= decided_at < expires_at`，timeout 要求 `decided_at >= expires_at`（不允许
    非 timeout 的 `decided_at = expires_at` 或早于 `created_at`）；`approvals.session_id` 与
    `payload_preview_json`、`expires_at` 必填；`saved_rules` scope 为 `global|project|session`，
    session 规则强制 `session_id` + `expires_at` + `workspace`，并与
    `sessions.workspace_id -> workspaces.state_root` 一致，INSERT/UPDATE 都校验 workspace 与
    session 一致且 session 规则的 session/workspace/scope 绑定不可改写；`sessions.workspace_id`
    与 `workspaces.state_root` 由 UPDATE 触发器拒绝改写（绑定不可变，改绑需新 session/workspace）；
    `saved_rules` 与 `approvals` 双向关联唯一且同 session（延迟外键 + INSERT/UPDATE 触发器，终态审批不可 UPDATE）；
    保存/建立关联时还强制内存状态机不变量：关联规则 `effect='allow'`、`scope='session'`、
    `action` 与审批 `action` 一致、`expires_at` 非空且满足
    `decided_at < expires_at <= decided_at + 24h`（INSERT/UPDATE 均校验并给出独立拒绝原因）；
    无审批来源（`approval_id` 为空且无审批引用）的普通 global/project 规则能力保持不变。
    approval-linked saved_rules 关键字段（session/workspace/action/resource/effect/scope/
    expires_at/order/allowlist 等）由 UPDATE 触发器冻结不可改写，且 BEFORE INSERT 路径拒绝
    `INSERT OR REPLACE` 替换既有 approval-linked 规则（同 id 旧行为 approval-linked 或被
    `approvals.saved_rule_id` 引用时中止）；`rule_order` 为非负整数。
    审批/规则关联的受支持写入顺序：① 预先决定为 `always` 时，同一事务内先 `INSERT approvals`
    （`saved_rule_id` 延迟外键）再 `INSERT saved_rules`（`approval_id` 匹配）；② `pending` 转
    `always` 时，同一事务内先 `UPDATE approvals` 写终态与 `saved_rule_id`，再 `INSERT saved_rules`。
    规则先于审批关联可见（或提交时延迟外键缺失）的顺序被一致性触发器/外键拒绝。
    `events` 表含 `session_id`、可空 `turn_id`（当前 M1 无事件写入 mapper；M2 写入器按事件
    payload 的 `turn_id`（若有）填充，无 turn 归属的事件保持 NULL）、必填 `redacted=1`
    CHECK 以及 spec §9 的 12 类 `type` CHECK；`events.seq` 由持久化 `event_seq_cursor`
    触发器保证全局整数、单调、删除/清理后不复用，已分配序号不可 UPDATE；游标缺失/非法时
    INSERT fail closed，游标行禁止 `INSERT OR REPLACE` 重置、禁止改小/改 id/删除。
  - OpenAPI：按 spec §8 对齐全部 29 条路径与模板 path 参数；fork/cancel/MCP/snapshot/SSE
    （`since`、`Last-Event-ID`、`410` 单层错误体）对齐；变更操作声明 `Idempotency-Key` 头与
    `Idempotent-Replay` 响应头，`request_id`/header 二选一运行期关系说明保留；所有变更请求的
    `request_id` 与 header 别名使用 Crockford ULID 模式 `^[0-9A-HJKMNP-TV-Z]{26}$`；rollback
    `targets`（请求与 `rollback.applied` 事件 payload）结构化为 `session`/`config`/`files` 三个
    布尔字段且至少一个为 `true`；审批请求按 decision 分支限制 `rule` 仅用于 `always`；权限
    规则 `order` 为整数并为 session 规则加条件必填。组件只保留被路径引用的 schema，契约测试
    逐变更端点检查 `request_id` ULID 模式并拒绝未引用死组件（含非 ULID 请求 ID、空 rollback
    targets 正负例），但未执行第三方完整 OpenAPI 3.0 校验器，M2 前仍需评审冻结。
  - events schema：只允许 spec §9 的 12 类持久化事件，按类型约束必填 payload；`redacted`
    必填且必须为 `true`（脱敏必须在写事件前完成）。SQLite `events` 表列与 CHECK 按此 schema
    对齐，见上；`turn_id` 映射待 M2 事件写入器实现。
- `agent/test/*.test.ts`：Node 24 原生 TypeScript 测试，覆盖 P-01…P-12 离线矩阵映射
  （P-09 真实 bwrap 除外）、多轮审查反例回归（路径/网络规范化、可信 workspace、字面量
  `always` 与 exec 显式回传转义、fs/generic 显式同值资源不放宽及重放、deny 门禁与可达决定
  阶段策略拒绝、24 h 入口与时间语义、来源 allowlist 过期前后 TTL 截断/拒绝（before/after
  断言仅使用 saved rule，不以仍有效的来源 allow 规则掩盖）、重放/预览绑定、脱敏深拷贝、
  SQLite 时间窗与双向关联独立负例夹具、审批关联规则语义不变量与 INSERT OR REPLACE 拒绝、
  events turn_id/redacted/type 与游标 fail-closed/保护正负例、session/workspace 绑定不可变与
  pending→always 正反顺序、OpenAPI ULID/rollback targets/逐端点 request_id/死组件正负例、
  事件 schema 全字段负例）、隔离 HOME/XDG/cwd/TMPDIR 的文件系统树摘要零写入测试。当前测试
  数量见执行记录。

## P 矩阵覆盖映射（M1 离线部分）

| 用例 | M1 覆盖 |
| --- | --- |
| P-01 | 空规则 → ask |
| P-02 | 显式 allow → allow |
| P-03 | allow + deny `.env`（等价路径）→ deny，deny 不可被后续 allow/always 覆盖 |
| P-04 | saved always `.env` 与 deny 冲突 → deny |
| P-05 | ask all + allow git → `git status` allow |
| P-06 | `git status; rm -rf /` 逐子命令判定 → deny/ask 聚合 |
| P-07 | 多资源 deny 聚合 |
| P-08 | net 默认 deny、显式 allowlist、allow/ask 冲突 ask、deny 优先 |
| P-09 | 仅策略层：无 `sandbox_mode: "bwrap"` 拒绝；真实 bwrap 执行仍待 M3 |
| P-10 | session 规则跨 session / 跨 workspace → ask |
| P-11 | global deny → deny |
| P-12 | 24 h 超时 → timeout 且不可逆 |

## 运行

```sh
PATH=/var/lib/miyu-hub/home/.local/share/molt/toolchains/node-v24/bin:$PATH \
  npm test --prefix agent
```

## 明确未做

没有 Approval UI 接线、真实工具执行、沙箱/bwrap 真实执行、SQLite 会话服务、TS broker、
SSE/HTTP agent、配置 DAG/路由；M1 仍只是离线核心原型。P-09 真实执行验收仍 BLOCKED，
正式 C-1 仍 `unmet`，`tools/c1_equivalent/run.py` 仍 `BLOCKED`。

## 已知残余（DSH 复核 P2，本切片未关闭）

- P2-3 其余“被掩盖负例”未做全量测试审计（本轮只修正 P2-4 TTL 断言掩盖与新增独立负例）。
- P2-7 已补 fs workspace 根 glob 元字符转义与 exec 反斜杠字面回归；完整 multi-family 组合
  审计仍建议在 M2 存储/执行接线前复核。
- P2-8 历史测试命名（如 P1-01/P1-02 等编号）未重命名，仅保留稳定引用。
- 事件 `turn_id` 写入映射、SQLite 迁移与真实存储/HTTP/SSE 接线留给 M2。
