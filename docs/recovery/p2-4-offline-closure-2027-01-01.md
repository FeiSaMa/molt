# P2-4 离线工程准备收口与首次真实 Run 剩余差距（2027-01-01）

**结论：P2-4 离线工程准备关闭（CLOSED，offline only）；首次真实 Run 未授权；M4 保持开放；P2-5 不启动。**

承接 [ADR-0049](../decisions/0049-bounded-real-run-offline-preparation.md)、[ADR-0050](../decisions/0050-bounded-run-harness-wiring-and-durable-gate.md)、[ADR-0051](../decisions/0051-bounded-execution-path-integration.md)、[ADR-0052](../decisions/0052-bounded-transport-offline-preparation.md)、[ADR-0053](../decisions/0053-bounded-real-transport-and-isolation-preparation.md)。停止新增离线功能、模拟场景与治理机制；后续仅处理首次真实 Run 的必要差距。

## 已验收的离线准备

- PR #193–#199 已合并；main `0920b36`（P2-4 剩余离线工程准备 PR #199）。本地回归、ruff、schema/protocol 冻结、独立 Critic 复核记录保留；最终 PR #199 CI 7/7 通过。
- ThinkPad 实际 OpenCode v2.6.7 + bwrap 0.13.1 + 本地 mock 验证：14 模式 `passed=true`、撤销后复派拒绝、trap 0、external_probe OSError:101、14 份保管清单本地独立摘要复核通过。
- **ThinkPad 实机 mock 部署验收**（A 方案专用 `molt-egress` UID、root 审批 UID、受保护源码副本、单次服务、真实 OpenCode 经 bwrap bridge、人工键入确认摘要、撤销、证据领取、只读复核、自动停机）通过。
  - 验收源码固定提交 `0920b36c7e013169b509789afa0914d0e143d017`；源归档 SHA-256 `4e0214ad45317bf42043ea6162c31c61fbb8e4b0caba1587f850e4015556a11d`。
  - 证据锚点 `aec3d4ff0fed72bc7f89fb8119cae33e2a8467e2be66107615518294fde8970f`；本地归档副本 `~/.local/state/molt/work/2027-01-01-p2-4/archive/thinkpad-mock-manifest-aec3d4ff.json`（SHA-256 与锚点一致）；ThinkPad 保管位置 `/var/lib/molt-custody/<anchor>`（0600，30 天复审标记）。
  - 清单状态 `synthetic_verified`、`retained_fen=100`、撤销记录已绑定；未知项 `cost/provider_version/operator_identity/external_authenticity`；服务 inactive，`MOLT_REAL_TRANSPORT=disabled`，仅 mock。
  - 现场/历史状态已保留：`/var/lib/molt-egress`、`/var/lib/molt-custody`、`/var/lib/molt-review.*`（含失败重试前状态 `previous-molt-egress`）；未清理证据。
  - 本地证据归档索引：`~/.local/state/molt/work/2027-01-01-p2-4/archive/EVIDENCE-ARCHIVE.md`。

## 一、尚缺的必要技术实现

1. **真实传输启用与生产服务接线**：当前 unit 仍为 `--mock` + `MOLT_REAL_TRANSPORT=disabled`，`PrivateNetwork=yes`；真实 `DeepSeekTransport` connector 仅有离线注入测试，尚无生产 connector/systemd 配置、真实 DNS/TLS/CA 校验、出口地址允许列表与网络旁路封锁部署。
2. **真实服务启用/重启验收**：mock 服务已通过；真实出口服务需另行评审的 unit/配置、受保护凭据加载（systemd `LoadCredential` 或受保护 fd）、真实服务启动/异常停止/故障注入验收；不改现有安全边界。
3. **真实 Provider 兼容与对账**：真实响应样本（含 chunked/空行/logprobs/cached_tokens）、实际服务模型版本/指纹记录、Provider 侧请求计数、用量/费用/余额查询与逐笔对账工具/流程未在真实调用中验证。
4. **独立人工审批证明**：现有 root UID 审批仅实现 OS UID 角色分离；若要求独立自然人审批，需要独立可信人员执行审批或另行可核验身份机制，现有实现不能证明。
5. **外部证据锚定与保管副本**：本地 0600 摘要清单、独立摘要渠道、交接签收、30 天复审流程尚未实际执行；同 UID/宿主管理员整包替换仍不能由本地摘要防止。
6. **真实凭据生命周期外部验证**：Provider 侧短期 key 创建/吊销与失效验证、延迟结算/余额检查、Python 内存不可擦除限制尚未在真实账户验证。

## 二、尚需 FeiSaMa 接受的剩余风险

1. **共享账户风险（未裁决）**：现有共享 DeepSeek 账户缓存余额约 ¥14.36；公开价格与 4096B/128 token 上限下正确单次请求理论费用约 ¥0.009216（空闲/高峰、缓存命中未命中、价格变更、实际 tokenizer、隐藏/额外扣费均无法本地证明）；共享账户最大潜在损失与额外扣款上界未知；可选择接受现有共享账户单次风险、拒绝保持关闭或另议专用账户。
2. **审批独立性风险**：若由 FeiSaMa 本人同时发起与审批（sudo/root），属于同一个人角色分离而非独立人工复核；需接受该风险或指定另一名可信审批人。
3. **真实执行残余风险**：模型别名实际权重版本未知（已接受单次别名漂移原则，底层版本仍记 unknown）、价格/计费/延迟结算、真实网络封锁/旁路、服务/桥实现缺陷、凭据泄露或撤销延迟、同 UID/管理员替换证据等。
4. **已接受但保留的边界**：30 天后复审（争议续封）、短期受保护凭据注入、A 方案专用 UID、本地私有证据保存；均不构成 Provider 硬限额或独立人工身份证明。

## 三、需要 FeiSaMa 亲自执行的操作

1. **裁决共享账户风险**（接受 / 拒绝关闭 / 专用账户另议），并确认是否接受同一个人审批的角色分离风险或指定独立审批人。
2. **真实生产接线部署**：另行批准真实 connector/unit/网络配置变更后，执行经复核的 root 安装/启用与网络封锁验收；当前 mock 安装/证据保持不动，回退可用保留证据的 rollback 流程。
3. **真实单次执行签令与操作**：仅在前述技术实现与独立验收完成后，填写并提供执行前余额/账单证据、UTC 窗口、Run/请求键、对象/输入/双侧请求摘要、独立审批人签署（或明确角色分离接受）、注入短期凭据、发出单次开始指令、执行停机/吊销/核账、完成证据交接与签收。
4. **证据保管**：指定保管人/库址/独立摘要渠道；默认 30 天后复审，事故/未决费用续封；当前证据已本地保留，无删除操作待执行。

## 四、状态与范围

- P2-4 **离线工程准备 CLOSED**；**真实 Run 未授权**，真实入口关闭；共享账户风险待裁决。
- **M4 保持开放**，不启动 P2-5；M6/M7 pre-research 不变；Windows/KVM 延期至 Phase 2 完成；Reflection Shadow 自然运行。
