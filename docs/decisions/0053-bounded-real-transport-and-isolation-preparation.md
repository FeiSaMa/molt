# ADR-0053 有界 HTTPS 适配与宿主隔离准备

状态 **Accepted / P2-4 offline engineering preparation CLOSED（offline only, 2027-01-01）**；真实调用另行单次授权，真实入口关闭。历史依据 [ADR-0052](0052-bounded-transport-offline-preparation.md) 两项裁决及请求、响应变换；收口与剩余差距见[P2-4 离线收口记录](../recovery/p2-4-offline-closure-2027-01-01.md)。

收口时仅在受信 Python 进程显式构造 DeepSeekTransport，注入单连接工厂和短期凭据回调。当时仅测试双替身。ControlledEgress 在原 gate 唯一尝试点复核，实例一次性，失败留原键核查；`DeepSeekTransport` 额外要求提案 `transport="real-explicit"`，当时 `bounded_gate.prepare` 只产生 `synthetic-only`，因此 synthetic 审批无法触发真实 connector（测试覆盖）。进程内私有方法依赖代码完整性，不能交给 Harness 调用。继续绑定 synthetic-only 与固定响应摘要，禁止用此审批发真实流量。

2027-01-01 后续裁决：身份隔离选 A、接受短期凭据/受保护注入、证据 30 天后复审；真实执行暂不授权，真实入口关闭。

选择 [宿主方案 A](../operations/bounded-budget-identity-plan.md)。未来连接器须在宿主验证解析结果和路由、限制单地址和总时限，服务须独立认证、验证批准对象并独占 gate。启动前须验证独立网络、证据验收手段与动态回执机制，并另获单次授权。回滚停用适配器，恢复 71a5d09 对应副本，保留原记录与复核版本。M4 开放。

## P2-4 集中收尾补充（已合并 #199，离线验收通过）

维护者将 ¥1 界定为单次实验预算。共享账户暴露另按[风险方案](../operations/bounded-budget-identity-plan.md)单独裁决，取代旧账户前置建议。独立 UID 审批与撤销经本地 socket 进入原 gate。服务根只由出口用户操作，保管人领取摘要。单根跨重启沿用同一日期与键，跨重启拒绝已观察的重放，预留、Intent、消费、派发与回执仍由 gate 管理。服务默认拒绝派发，仅 --mock 可进回环。真实入口关闭。ThinkPad 实机跨 UID 与网络边界、独立审批复核及真实回执仍待验收。

HTTPS 请求要求关闭连接。10 秒 monotonic 总时限覆盖连接、握手、写与逐片读；注入方必须遵守剩余时间。仅接收 200 JSON，状态前允许至多四个 CRLF，正文允许 JSON 空白。单一 Content-Length 或 HTTP/1.1 单一 chunked。块长 1–8 位十六进制、严格 CRLF、零块空行结束。拒绝扩展、尾部字段、混合分帧、压缩、多余数据及未按时 EOF。头字段合计 8192 B、正文解码 8192 B、总 wire 65536 B。

## 首次生产接线（待独立验收）

本节更新上文连接器可用性。默认停用，mock 继续 PrivateNetwork。仅显式 --production 与受审单元使用单个钉住的 IPv4、系统 CA、固定域名和受保护 provider 文件。无 DNS、代理、跳转与重试。真实审批绑定 real-explicit 与响应契约，沿用同一 SLOT 和合成排序任务。响应正文、SSE 各限 4096 B。动态响应经严格校验后保存在本机私根供只读复算，对外仅交接摘要和有限观测。历史 synthetic 工作区标记描述合成输入，派发证据以 transport、回执来源与清单为准。服务观测无法证明外部执行或账单。失败冻结原键。执行条件和事后验收见[签令](../operations/FINAL-EXECUTABLE-AUTHORIZATION.md)。M4 开放，P2-5、M6、M7 保持原状态。

### 已批准的响应持久化例外（仅固定 integer-sort/v1 任务）

维护者明确接受本次固定合成任务（`integer-sort/v1`，输入/模型/输出上限固定）的完整响应保存在受保护本地私有目录，用于独立复算与 30 天后复审；**不扩展至其他任务、模型或输入**。实现仅在 production 路径、且 proposal 的 task/input/model/provider 与固定常量一致时，将响应正文 JSON 编码为 hex 字符串写入服务私有根 `run/response`（umask 077，0600，目录 0700）；该文件不属于对外导出清单/报告，清单只记录摘要、大小与哈希；日志、SSE 证据、凭据和仓库均不保存原文。服务私有根由 `molt-egress`/root 保护；保管人 `collect` 只领取摘要清单，独立复算由 root 或服务 UID 在私有根读取执行；响应文件 30 天复审/删除/续封由维护者指定责任人执行（争议续封）；此例外不改变其他历史的“默认不落原文”约定，合成 mock 路径不写该文件。

### 2027-01-02 最小诊断能力修订（已批准，暂不重新真实调用）

在不放宽既有业务校验、不修改历史记录/冻结/消费语义的前提下：

- 拒绝原因使用稳定非敏感枚举（`molt/bounded_wire.py` 的 `RejectionCode`，验证器版本 `VALIDATOR_VERSION="bounded-wire-validator/2"`（Run #1/#2 历史记录保留 `/1`））；异常消息只含枚举值，不保留异常原文、响应正文或凭据；覆盖 HTTP 分帧、JSON 解码、completion schema/字段/usage/内容及 SSE 往返的具体校验条件。
- 响应保留例外仅对固定 `integer-sort/v1` production 任务、固定输入/模型/provider 的**业务校验拒绝**响应扩展：通过安全与资源边界检查（`raw` 为 bytes、长度 ≤8192、可成功 JSON 解码且原始/标准化内容均不含本次凭据）时，以 JSON 编码 hex 写入 `run/response-rejected`（目录 0700、文件 0600，独立于成功用的 `run/response`）；否则只写非敏感诊断元数据。`run/diagnostic`（0600）记录验证器版本、拒绝原因、是否保留（私有字段 `response_retained`，导出观察 `rejected_response_retained`）、响应长度/摘要（仅保留时）与 `review_after`（30 天复审）。
- 保留证据与业务验证结果分离：`run/response-rejected` 不被 `recover`、`verify`、`custody` 或成功路径读取；`stages` 无 `after_response` 及后续阶段，`status` 保持 `unknown`，`retained_fen=100`，审批/消费/恢复/副作用语义不变。导出清单只可带非敏感 `rejection_reason`/`validator_version`/`rejected_response_retained`，不包含被拒响应原文或摘要；普通日志、模型上下文与仓库均不包含原文件；合成 mock 路径不写该文件。
- 离线只读诊断：`scripts/bounded_diagnose.py` 读取私有保留文件与可选 `diagnostic` 元数据，逐项运行同一组严格校验并报告验证器版本、逐项结果与首个拒绝原因；只诊断，不接受、不修改状态、不忽略版本差异、不重新调用 Provider。
- 2027-01-02 Run #2 字段级诊断确认保留响应的 `usage.completion_tokens_details` 为 `{"reasoning_tokens":0,"safety_tokens":0}`（仅提取结构/类型/必要数值，未输出完整响应）。最小兼容修复仅允许 `completion_tokens_details` 的键集为 `{"reasoning_tokens"}` 或 `{"reasoning_tokens","safety_tokens"}`，且值必须均为严格整数 `0`；缺少 `reasoning_tokens`、未知键、非严格整数、布尔、负数或非零值均保持拒绝，语义、用量、排序、预算与冻结校验不变。使用人工合成 fixture `tests/fixtures/p2-4/completion-safety-usage.json` 离线回归（无真实响应/凭据）。

### 签令 UTC 窗口与程序门禁关系（2027-01-02 修复）

历史实现只强制审批记录的 `expires_at`（默认 3600 秒 TTL）与固定日期，人工 UTC 窗口仅在操作单中声明，曾出现 Run #2 早于签令窗口派发（程序未拦截）的缺陷。2027-01-02 最小修复：

- 生产 `real-explicit` 审批必须提供 canonical UTC `window`（`start/end`，ISO 8601、UTC 偏移 0、`start < end`）；窗口写入 decision 并由 `confirm` 摘要绑定；`approve` 要求窗口 end 位于审批创建后 3600 秒 TTL 内（`end > issued` 且 `end <= expires`）。缺少窗口的 production 审批拒绝。
- `dispatch` 在进入预算/消费阶段前、授权协调器每次取时、`after_provider_attempt` 前及实际网络发送前检查 `start <= now < end`（start 含、end 不含），并将窗口剩余时间作为传输超时上限；过早、到/过 end、跨边界派发在发送前拒绝。入口窗口拒绝不消费、不写 `observed`；若已进入消费后因跨窗在发送前拒绝，不会发出 Provider 请求，但可能留下 unknown/冻结，禁止重试；原 `now < expires` 与当日/固定日期约束继续保留。
- 预览（preview）、Host/服务批准帧和离线 `bounded_approve` CLI 同步支持 `--window-start/--window-end`；旧 synthetic/mock 与历史 Run #1/#2 记录保持兼容，不迁移、不改写、不追溯。
- 失败/超窗仍按既有流程停机、撤销、保留证据；`valid_day` 仍是提案元数据，人工窗口不再只靠人工自觉。
