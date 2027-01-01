```yaml
as_of: 2027-01-01
baseline: fbf5589 (initial re-evaluation); 2bae735 (R1/R10 evidence follow-up)
branch: work/p2-1-m4-reacceptance (initial); work/r1-r10-first-binding-evidence (follow-up)
scope: P2-1 M4 re-evaluation of R1–R16, ADR-0035 invariants and ADR-0036/0037 limits against S3b–S3d evidence, with remaining gaps for follow-up
ruling: 2027-01-01 maintainer FeiSaMa accepted the re-evaluation conclusion; M4 remains open (not CLOSED)
does_not_own: Gate definitions — long-term-architecture.md; phase/status tokens — docs/roadmap.md; acceptance ledger — maintainer-held outside the repository; ADR decisions — docs/decisions/
```

# M4 验收矩阵（2027-01-01 重评）

**维护者裁决（2027-01-01）：接受本次重评结论，M4 暂不关闭。** 5 项本地实现、10 项部分覆盖、1 项非声明、0 项 `OPEN`。重评时缺少非实现方可据以确认**同一首条绑定及其 Snapshot 当时已提交**的材料；裁决要求优先补齐 R1/R10 共用的首条绑定提交证据，沿用 ADR-0029 D3 且不扩大架构范围。本次跟进已提供同样本复核路径，并由非实现方完成独立构建与采样复算（见差集 A）；A 类共用证据缺口已补，R1/R10 仍为 `PARTIAL`；M4 暂不关闭，最终由维护者裁决。M5-S3 的关闭结论仅适用于该切片。Phase 2 仍在进行中。

## M4 门槛与证据口径

[长期架构 M4](../roadmap/long-term-architecture.md) 与 [ADR-0029 D1–D3](../decisions/0029-run-snapshot-binding.md) 规定最低语义。[Run Contract 核心不变量](../research/run-contract.md#核心不变量) 是逐项比对的研究草案，不把全部研究要求升级为关闭条件。

| 门槛 | 本次判断 | 证据边界 |
| --- | --- | --- |
| 启动时固定确定且已提交的 Snapshot | 真实 kernel 测试路径已验证，通用记录层部分验证 | 保存 A 后取提交回执和 `show`，绑定具体摘要。直接 `bind` 仍信任调用方（R1、R4、R10）。 |
| 活动指针变化不漂移 | 本地已验证 | 保存 B、回退 A 后核对 A 的清单和导出内容。V2 另测旧 Run 拒绝改绑、源树漂移阻断（R2、R3、R9）。 |
| 首条绑定可由独立一方复核 | 受控样本与独立采样复算已通过 | 差集 A 单独核对同一 Run 的原始绑定、kernel 提交与导出字节，不拼接 V8 的合成摘要；非实现方独立构建 kernel、全新 state 复算通过（2027-01-01）。 |

### 状态与验证等级

- 行状态沿用四个标签。`LOCAL-IMPLEMENTED` 限本地层已实现且有测试的语义，`PARTIAL` 仅覆盖部分子句，`OPEN` 缺实现或证据，`NONCLAIM` 记录明确不主张的能力。
- **已验证**指 `EXECUTED` 且仅限所列环境和路径。**部分验证**指只覆盖部分子句或环境。**未验证**包括 `NOT-RUN`、跳过、Router 真实沙箱不可用、真实模型和外部服务未执行。**明确非目标/非声明**用 `NONCLAIM` 标记。源码阅读（`SOURCE-READ`）、自报或转述摘要都不单独计为实跑。
- `EXECUTED` 引用下列历史验收记录，本文按 `main@fbf5589` 核对源码与测试。V8 使用生产者之外的[复算器](../../scripts/s3d_independent_verify.py)，由[矩阵脚本](../../scripts/s3d_acceptance.py)的 `independent` 以 `-I -S -B` 启动独立解释器，只用标准库，不采信既有报告。两者同仓库，**没有一行经过第三方独立复核**。

### 证据索引

| 范围 | 记录与可引用结论 |
| --- | --- |
| 2026-12-30 M4 | 旧矩阵基线 `eea3ab3`，`work/m4-run-binding`，依赖 PR #175，PR #176 合入 `d0de200`。真实 `MOLT_KERNEL_BIN` 和 `opencode` 环境下 122 passed / 0 skipped，持久化故障注入 45 cases，本地 ruff clean。[CI 52767152372](https://github.com/FeiSaMa/molt/actions/runs/52767152372) 12 checks 通过，含 3 个发行版构建安装。DSH/OpenCode critic 发现的 4 HIGH 和 adapter `artifact_digest` 阻塞已修（`13bd41a`、`eae0895`）。历史本机索引 `~/.local/state/molt/work/2026-12-30-m4-*`、harness-bridge `tasks/m4-step45-matrix-01`。 |
| S3b / S3c | [M5-S3 关闭记录](m5-s3-closure-2026-12-31.md)与[无模型四步矩阵](../operations/opencode-wiring.md)。S3b 只验证合成执行边界。S3c 在 ThinkPad 真实 bwrap + OpenCode 2.6.7 上读通过、越权读拒绝、批准写通过、中断未知。Router 四项均停在沙箱预检。 |
| S3d ThinkPad | [修复后 `6c2ad86`](../operations/s3d-acceptance.md)，七文件 325 passed / 0 skipped，矩阵 8/8 符合预期，退出 0。归档 `~/.local/state/molt/work/2026-12-31-s3d-thinkpad/matrix-final.json`。与修复前 `c927868` 的 `matrix.json` 分开。 |
| S3d Router | 修复后七文件 319 passed / 6 skipped，矩阵退出 1。V1–V4、V6、V7 仅 `GOVERNANCE_PASS`。bwrap 自检 `backend_setup_failed`，V5/V8 为 `SANDBOX_UNAVAILABLE`，真实路径未验证。合成单测及 ThinkPad 结果均不能替代。 |

历史路径供授权复核定位，本次未读取仓外原始归档或重跑真实集成矩阵。下文 V 编号、变体及测试均见 [S3d 验收](../operations/s3d-acceptance.md)及[组合测试](../../tests/test_s3d_acceptance.py)。真实 CLI 使用 `synthetic` 工作区和审批。V3/V4 使用合成副作用。V8 仅覆盖各含单个 Run 的完成读、写两例，V5 的未知回执不在其内。

## R1–R16 矩阵

模块位于 `molt/`，测试名链接到基线对应的用例。差集字母按下文分类，可按不同子句并列。

| 要求摘要 | 2026-12-30 | 本次重评 | 实现、测试与 S3b–S3d 增量 | 剩余限制 | 分类 |
| --- | --- | --- | --- | --- | --- |
| **R1** 启动时恰好绑定一个已提交 Snapshot | `PARTIAL` | `PARTIAL` | `run_integration.read_kernel_material`、`verify_kernel_material` 对照 `show`。S3b `SessionRunBindingStore.verify` 检查关联。S3c `opencode_wiring._checked_pin` 消费前复查源树和副本，V2 [`test_v2_silent_drift`](../../tests/test_s3d_acceptance.py#L35)。差集 A 在首条绑定前取得 checkpoint 和审计结果，按同一 state 的日志和回执核对 generation。 | `RunBindingStore.bind` 不查询提交，`verify` 的 `snapshot_committed` 由调用方提供。`show` 不含 `generation`，该样本不覆盖任意调用方。 | A |
| **R2** 生命周期内绑定不可变，活动指针、切分支和 rollback 不改变输入 | `LOCAL-IMPLEMENTED` | `LOCAL-IMPLEMENTED` | [`test_real_kernel_binding_descriptor_intent_closed_loop`](../../tests/test_run_integration.py#L152) 核对 A → B → rollback A。V2 [`test_v2_rebind`](../../tests/test_s3d_acceptance.py#L41) 检查旧 Run 冲突且无写入，新 Run 可绑定变更后的 Snapshot，旧绑定不变。 | 仅覆盖本地绑定与固定副本。Session 分叉恢复未验，无法防整链替换或撤销外部副作用。 | B、D |
| **R3** Run 身份稳定，重复查询返回原绑定 | `LOCAL-IMPLEMENTED` | `LOCAL-IMPLEMENTED` | [`test_get_stable_after_workspace_changes_and_reopen`](../../tests/test_run_binding.py#L268)。S3b `session_run` 的 [`test_bind_idempotent_same_payload_and_conflicts`](../../tests/test_session_run.py#L138)，V4 `recover_authorization` 按原 Run 核对 `derive_dispatch_request_id`。 | 同一 state 作用域内成立，未覆盖 Session fork/restore 与备份点后历史对账。 | B、D |
| **R4** 最新版本须先解析，不能直接用作 Run 输入 | `LOCAL-IMPLEMENTED` | `LOCAL-IMPLEMENTED` | `normalize_snapshot`、[`test_rejects_mutable_references_and_invalid_fields`](../../tests/test_run_binding.py#L138) 拒绝可变引用。S3c `descriptor_inputs` 固定任务摘要，V2 [`test_v2_snapshot_drift`](../../tests/test_s3d_acceptance.py#L31) 检查绑定材料错配。 | 拒绝未解析输入。字面及格式检查不能识别所有伪装引用，外部配置内容未核验。 | C、D |
| **R5** 未知或启动失败不得二次绑定，沿原身份查询或恢复 | `PARTIAL` | `PARTIAL` | `DispatchIntentStore.recover` 保留原 ID。V4 检查六个崩溃窗口。V5 `harness` / `unknown` 与 [`test_v5_v8_real_opencode`](../../tests/test_s3d_acceptance.py#L410) 在真实 CLI 连接事件流后中断，回执 `unknown`、`possibly_sent`、无终态、不重放。 | 只读恢复无法消除外部未知，四项能力见 R15。真实模型中断未验，回执写失败也不能换 ID。 | C、D |
| **R6** 执行端和配置只记不透明引用，不推断业务语义 | `LOCAL-IMPLEMENTED` | `LOCAL-IMPLEMENTED` | `run_descriptor` 保存引用。S3b `permissions.compute_execution_object_digest` 绑定具体对象，S3c [`test_tagged_artifacts`](../../tests/test_opencode_wiring.py#L41) 与 V8 核对摘要。 | 解释任务的是接线层。记录层不证明服务或 `version_binding_verified` 声明真实。 | D |
| **R7** 可选 Evidence/Artifact 显式关联，查询区分未关联、可用、缺失，缺少必需材料判不完整 | `OPEN` | `PARTIAL` | S3c [`opencode_wiring._record`](../../molt/opencode_wiring.py) 写 `execution-evidence.jsonl`、`execution-receipts.jsonl`。`evidence_refs` 关联 Intent、消费行、任务和观察。[`verify_receipt_consistency`](../../molt/execution_receipt.py) 在材料缺失或损坏时拒绝，观察不全可报 `incomplete_observation`。[`test_evidence_required_and_rehashed`](../../tests/test_execution_receipt.py#L295)、V8 [`test_v8_missing_or_truncated`](../../tests/test_s3d_acceptance.py#L354)。 | 仅回执及其必需引用。`get_evidence` 查无记录不能表达通用三态，无通用可选 Artifact 模型和完整性查询。 | D |
| **R8** 本地绑定不证明实际执行或按记录执行，不撤销外部副作用 | `NONCLAIM` | `NONCLAIM` | `RunBindingStore.verify`、`verify_receipt_consistency` 保持 `execution_proof=False`。V8 [`test_v8_standalone`](../../tests/test_s3d_acceptance.py#L210) 可对合成观察做复算。 | 回执是可核验的观察记录，不是独立真实性证明。即使关联一致也不改变该边界。 | D |
| **R9** 同作用域同 Run 只能原子绑定一次，并发幂等、冲突报告 | `LOCAL-IMPLEMENTED` | `LOCAL-IMPLEMENTED` | `run_binding` 的 `flock`、[`test_concurrent_bind_same_run_produces_one_record`](../../tests/test_run_binding.py#L314) 和 [`test_multiprocess_bind_descriptor_intent_no_lost_updates`](../../tests/test_run_fault_injection.py#L932)。V2 验改绑冲突，V3 [`test_v3_competing_consumers`](../../tests/test_s3d_acceptance.py#L48) 另验每组四方竞争仅一次消费。 | V3 不替代 Binding 并发测试。协作锁不抵抗恶意重写，原 Binding 错误属主分支常规非 root 难构造。 | D |
| **R10** Snapshot 身份对应不可变内容，内容变化或摘要不符判完整性失败 | `PARTIAL` | `PARTIAL` | `verify_export_tree` 按 kernel 清单逐文件核验。S3b `isolated_executor.compute_snapshot_tree_digest` 与 S3c `_checked_pin` 检测实际树漂移。V2 `silent_drift` 门禁仍允许，导出报 `resource_mismatch / source_changed`，未产生消费、Intent 或工作区写入。V8 重算合成树摘要。差集 A 从导出字节重算描述符和内容摘要，并核对已提交对象。 | 采样只能发现检查时可见的漂移。受控样本不覆盖恶意整体重写或外部可信检查点。 | A、D |
| **R11** 先持久确认 Binding 与引用，再 Descriptor、Intent，最后发送，恢复沿用原身份 | `PARTIAL` | `PARTIAL` | [`test_create_intent_requires_binding_descriptor_reference_and_input`](../../tests/test_run_intent.py#L212)。S3b `AuthorizationCoordinator.authorize_and_begin` 复核门禁 → Intent → consumed → send_started。S3c `execute_controlled_task` 再进入沙箱 OpenCode，完成时先终态再证据与回执。V1 [`test_v1_replaced_ask_policy`](../../tests/test_s3d_acceptance.py#L23)、V4 [`test_v4_crash_windows`](../../tests/test_s3d_acceptance.py#L63)、V8 核对拒绝、恢复与完成顺序。 | 分文件持久化和读回，无共同原子提交。V4 为合成故障，V8 为无模型实跑，新增动作及真实模型链路未验。 | B、C、D |
| **R12** 分别复核输入绑定与执行端实际消费，后者需独立可信证据 | `OPEN` | `PARTIAL` | S3c `_verify_output` 比对读字节或写入结果，`record_evidence` 持久化沙箱回执和输出摘要，`sandbox_receipt_ref` 关联执行回执。V8 [`test_v5_v8_real_opencode`](../../tests/test_s3d_acceptance.py#L410) 验 `read_snapshot_digest`、`approved_write` 均 `completed`，`Audit.verify_observation` 核对读输出，验证器从流摘要复算 `output_digest`。 | 已能分开检查声明与观察。回执由 molt 侧产生，未获执行端签名或其他独立消费证明。写任务 stdout 等仅核对关联，真实模型与外部服务未验。 | C、D |
| **R13** 有效绑定的 Snapshot 引用一致、可恢复，回收沿用 kernel 契约 | `PARTIAL` | `PARTIAL` | `SnapshotReferenceManager.lookup` 从绑定派生三值投影，`assert_reclaimable` 保护 active 引用，[`test_aggregates_references_across_runs_and_record_digest`](../../tests/test_run_reference.py#L122)。S3b `SessionRunBindingStore.bind` 检查引用材料，[`test_bind_validates_referenced_materials_fail_closed`](../../tests/test_session_run.py#L176)。 | Session 关联未增加 GC 保护。无 release、tombstone 或 kernel GC 强制接入，整文件缺失时 `unreferenced` 也不授权删除。 | B、D |
| **R14** 事件顺序与一致性可独立核验，覆盖不明须判未决 | `PARTIAL` | `PARTIAL` | S3b [`test_anchor_identity_bound_to_genesis_and_tail`](../../tests/test_consumption.py#L712)。V8 从 `consumption-anchor.json` 的 `ledger_id` 重算 genesis，`Audit.chain` 查首行 `prev`、序号和链接，再核对尾摘要与派发事件。[`test_v8_reanchored_consumption_still_bound_by_receipt`](../../tests/test_s3d_acceptance.py#L372)。 | 消费锚点是本地 sidecar。无法排除账本和锚点整体回退或一致替换，无外部检查点。依赖未证实区间覆盖的结论仍为 `INDETERMINATE`。 | D |
| **R15** 恢复限已声明且验证的 Adapter 能力，不足时拒绝且不换身份 | `OPEN` | `PARTIAL` | S3c `_preflight_task` 拒绝 `query_by_request_id`、`idempotent_replay`、`confirm_not_dispatched`、`cancel`。V6 `negative` / [`test_v6_unverified_capabilities`](../../tests/test_s3d_acceptance.py#L126) 逐项核对 `capability_unverified`，V5 未知不重发。 | 仅验证预检拒绝和保守恢复。没有已验证的正向恢复能力，也没有按 Adapter 版本及场景验证的能力矩阵。 | D |
| **R16** 固定配置、执行端身份与版本、Adapter 修订等声明输入，缺失、可变或无法核验须报告 `unavailable`、分类并拒绝派发 | `PARTIAL` | `PARTIAL` | `ExecutionDescriptorStore.evaluate`、[`test_provider_artifact_digest_and_shape_rules`](../../tests/test_run_descriptor.py#L805)。S3c `adapter_ref`、`executor_ref` 生成带 `sha256:` 前缀的 `artifact_digest`，V8 `Audit.artifacts` 从受信源码根复算 Adapter 的 Python 文件与 `opencode_wiring.py`、`os_sandbox.py` 两个执行模块的摘要，[`test_v8_coordinated_artifact_forgery`](../../tests/test_s3d_acceptance.py#L236) 验联动改写。 | 调用方须确认源码版本，二进制只对允许列表。模型和 provider 为 null，外部配置、真实构建来源和服务未核验。 | B、C、D |

## 与 2026-12-30 基线的差异

| 新增证据 | 对重评的影响 |
| --- | --- |
| S3b `4050b4b`（#182） | 在 S3a `19c28c7` 的只读门禁上增加 Session–Run 关联、审批 v2、消费锚点和合成隔离。增强 R1、R3、R5、R6、R9–R11、R13–R14 的关联与恢复证据，未改变这些行的状态。 |
| S3c `0e18434`（#183） | 单一 OpenCode 无模型接线提供持久化回执、输出观察和能力拒绝路径。R5、R11 不再只有记录层证据。R8 的非声明仍适用。 |
| S3d `89388cd`（#184） | 结合 S3c，**R7、R12、R15 从 `OPEN` 升为 `PARTIAL`**。依据依次为 V8 引用与损坏负例、V8 真实读写观察复算、V6 四项拒绝及 V5 不重放。V2、V7、V8 增强内容和制品核验。其他 13 行状态不变。 |

[ADR-0040](../decisions/0040-permission-evaluator-approval-store.md) 与 [ADR-0041](../decisions/0041-m5-s3-runtime-enforcement.md) 区分[权限判定与审批](../operations/permission-state.md)、[只读门禁](../operations/authorization-gate.md)和实际派发。`allowed=True` 仅允许进入下一步。

- S3b 用 [`test_compute_execution_object_digest_is_canonical_and_field_sensitive`](../../tests/test_permissions.py#L1495) 检查审批对象摘要，用 [`test_snapshot_view_is_read_only_and_exported_with_private_permissions`](../../tests/test_isolated_executor.py#L268) 检查[合成隔离](../operations/isolated-executor.md)中的私有副本。
- S3c 的 [OS 沙箱](../operations/os-sandbox.md)要求自检与子进程隔离都通过。[`test_probe_requires_both_checks`](../../tests/test_os_sandbox.py#L141) 验预检条件，[`test_bwrap_boundaries`](../../tests/test_os_sandbox.py#L116) 检查真实边界。`probe_sandbox_capabilities` 失败即停止，无宿主裸执行。
- V7 [`test_v7_replacement_at_pin`](../../tests/test_s3d_acceptance.py#L145) 在消费前检查导出过程中的源、私有副本与工作目录替换。另有两项接线测试 [`test_wiring_requires_task_and_observation_refs`](../../tests/test_opencode_wiring.py#L566) 与 [`test_no_retry_after_receipt_failure`](../../tests/test_opencode_wiring.py#L325)，分别检查必需引用的缺失/替换校验与执行后回执持久化失败。

## 五项不变量矩阵（ADR-0035）

[ADR-0035](../decisions/0035-execution-descriptor.md) 的五项判定保持原范围，新增消费和复算证据如下。

| 不变量 | 状态 | 已覆盖 | 仍有限制 |
| --- | --- | --- | --- |
| 身份关联 | `LOCAL-IMPLEMENTED` | `register` 要求有效 Binding，写 `binding_seq` 和 `binding_record_digest`。[`test_binding_tamper_or_missing_fails_closed`](../../tests/test_run_descriptor.py#L444)、S3b [`test_session_run_binding_missing_corrupt_and_mismatch`](../../tests/test_authorization_gate.py#L1405)。 | Descriptor 单向引用 Binding，成对替换仍可能逃过本地校验。 |
| 不可变性 | `LOCAL-IMPLEMENTED` | [`test_idempotent_register_and_conflict_do_not_overwrite`](../../tests/test_run_descriptor.py#L302) 验同载荷幂等、异载荷冲突。[`test_execution_object_mismatch_when_materials_change`](../../tests/test_authorization_gate.py#L1491) 验旧审批不能沿用。 | 整文件删除、重写或完整尾截断不能靠本地链排除。 |
| 内容身份 | `PARTIAL` | 拒字面 `latest`、`head` 和可变 URL。外部配置需 `content_digest`，执行端、Adapter 和已声明的模型、provider 需 `artifact_digest`。V8 复算任务和两项源码制品。 | 版本字符串不足以证明固定性。格式检测有盲区，外部内容来源未验。 |
| 缺失语义 | `LOCAL-IMPLEMENTED` | [`test_evaluate_unavailable_branches`](../../tests/test_run_descriptor.py#L700) 覆盖必要输入缺失时的 `unavailable`、原因和类别。`evaluate` 区分 `available`、`unavailable` 和存储未决 `indeterminate`。 | `available` 仅依赖可见材料，不认证摘要来源。 |
| 派发边界 | `PARTIAL` | `create_intent` 要求 `referenced` 且 `input_status=available`，`mark_send_started` 再验。[`test_descriptor_missing_unavailable_and_binding_conflict`](../../tests/test_authorization_gate.py#L894)、V2/V7 在无模型路径拒绝不匹配输入。 | `evaluate_dispatch_ready.ready` 恒为 `False`。只有独立的受控接线可执行，未验通用真实派发。 |

## ADR-0036 两项限制

[ADR-0036](../decisions/0036-dispatch-intent-recovery.md) 的限制继续生效。

1. 进程内一次性 `IntentHandle` 仅在创建它的 store 有效，不能保证跨进程恰好执行一次。
2. 确定性 `dispatch_request_id` 保持本地请求身份，不能保证外部 Harness 去重或幂等执行。

**更正旧矩阵的重启描述。** 重启后没有句柄可重新标记发送。已有持久化 `send_started` 时，`record_terminal(run_id, "completed")` 仍可登记已观察到的终态，见 [test_crash_after_send_started_then_terminal_completed](../../tests/test_run_fault_injection.py)。恢复不得自行推断完成。[Intent 记录层](../../molt/run_intent.py)无 Intent 时报告 `unknown/unknown` 和 `DISPATCH_STATUS_UNVERIFIED`，不推断 `bound/not_sent`。有 Intent 无终态时保留 `unknown/possibly_sent`。Intent 层不派发，`dispatch_authorized` 和 `execution_proof` 恒为 false。Binding 的 `verify` 与 Descriptor 的 `evaluate` 均保持 `execution_authorized=False`。

[消费协调器](../operations/consumption.md)另分六个 V4 窗口。Intent 前、Intent 后、消费后分别为 `no_intent`、`intent_unconsumed`、`consumed_not_started`。标记发送后和终态前均为 `possibly_sent_unknown`，终态后保留 `terminal`。不自动续发、释放审批或补造回执。`intent_unconsumed` 拒绝重开，需人工处置。跨文件关联检查限当前 Run，见 [ADR-0042 已知限制](../decisions/0042-m5-s3b-consumption-isolation.md)。

## ADR-0037 有限验证结论

[ADR-0037 D7](../decisions/0037-real-closure-verification.md) 接受的范围仍是[真实 kernel](../../tests/test_run_integration.py)和[真实 OpenCode 无模型 pinned read](../../tests/test_run_integration_harness.py)。`scope` 取 `state_id`，`generation` 取提交回执，`content_digest` 按 `molt.snapshot-content/1` 和 `show.files` 重算。`opencode debug agents` 读固定导出树，未保存编辑不进入该读路径。

临时 HOME/XDG、`OPENCODE_DISABLE_AUTOUPDATE=true`、`OPENCODE_DISABLE_MODELS_FETCH=true` 是环境控制，无法证明后代进程零流量。缺二进制或不能安全运行时显式跳过，跳过不算通过。该历史闭环不证明派发、模型执行、执行端实际消费、外部副作用或恢复能力。S3c/S3d 的沙箱接线另计。

## 剩余差集分类

### A. 当前必须修复

**R1、R10 共用的首条提交材料已补，非实现方独立采样复算通过；A 类证据缺口已解除。** 2027-01-01 非实现方在独立 worktree 以提交 `4ad34ab` 独立构建 kernel、全新 state 采集样本，`reaudit` 与样本 audit 逐字节一致，标准库复算器 `PASS`（`generation=1`，`snapshot=sha256:5c632d3d…`，`execution_proof=false`/`execution_authorized=false`）；篡改导出字节负例 `FAIL`。样本与日志保存在本机独立证据目录 `~/.local/state/molt/work/2027-01-01-r1-r10-independent/`；R1/R10 仍保留 `PARTIAL`，M4 不因此自动关闭。 [ADR-0033 D5](../decisions/0033-m4-run-binding-minimal-slice.md) 的 `PASS` 仅表明调用方提供的身份、摘要及提交断言匹配。V8 按 `molt.synthetic-snapshot-tree/1` 重算树，按 `{"synthetic": content}` 派生 Snapshot，检查 `generation=1`，未读取 kernel 提交记录。不能把两个工作区的局部通过拼成一次 D3 复核。

解除条件沿用 ADR-0029 D3 和 [Run Contract 独立复核](../research/run-contract.md#独立复核)。复核方在私有临时目录自行采集或见证采集，留存绑定前的 checkpoint 和 Run ID。用本次源码构建的真实 `MOLT_KERNEL_BIN`，在仓库根执行以下命令。`D` 为仓库外新目录，`RUN` 填入采集时留存的 `run_id`。

```bash
export PYTHONDONTWRITEBYTECODE=1
export MOLT_KERNEL_BIN=/absolute/path/to/molt-kernel  # 复核方自行构建的当前源码二进制
work=$(mktemp -d)
D="$work/sample"
MOLT_FIRST_BINDING_OUT="$D" uv run --python 3.12.13 pytest -q -s -rs tests/test_first_binding_evidence.py
"$MOLT_KERNEL_BIN" audit --state "$D/state" --checkpoint "$D/checkpoint.json" > "$work/reaudit.json"
cmp "$D/audit.json" "$work/reaudit.json"
read -r -p '采集时留存的 run_id > ' RUN
uv run --python 3.12.13 python -I -S -B scripts/verify_first_binding.py "$D" --run-id "$RUN"
```

[采集测试](../../tests/test_first_binding_evidence.py) 在全新 `synthetic` 工作区用 `commit_file_contents` 保存 A，取回执、`show` 和指定版本的导出树。停服后导出 checkpoint、审计同一 state，再首次 `bind`。仅此样本用 `synthetic-` 加 checkpoint 原始字节的 SHA-256 十六进制摘要作为 Run ID，关联绑定前已确认的日志前缀。保留原始 sidecar 和离线 state，kernel audit 只覆盖 kernel 侧。

[标准库复算器](../../scripts/verify_first_binding.py) 限一次提交、一个 Run，只校验证据包中被引用的对象；完整 CAS/日志清洁性同时依赖上方 `molt-kernel audit` 命令。同仓库定向 Critic 只读复核为 PASS-WITH-FINDINGS（空文件归因与文档前提已修）；非实现方独立采样复算已通过（独立构建 kernel/全新 state；`reaudit` 逐字节一致；PASS；篡改负例 FAIL；证据目录 `~/.local/state/molt/work/2027-01-01-r1-r10-independent/`）。核对唯一原始行、`state_id`、Run、提交日志与 HEAD、checkpoint、audit、回执及 manifest 中的索引和事件。从导出字节重算文件清单、Snapshot 描述符身份和 `molt.snapshot-content/1`，对照已提交对象、`show` 与绑定。缺件为 `INDETERMINATE`（2），损坏或矛盾为 `FAIL`（1）。`PASS`（0）仅支持上述受控首条事实。跳过不算通过。无法确认采集来源或顺序时仍未决，本地时间与 checkpoint 不能独立见证历史。此项不证明执行、实际消费、真实模型或外部副作用，亦不授权执行。

### B. 后续 P2 切片覆盖

- **R2、R3、R13** 对应 P2-2 Session 最小 fork/restore。[Session 状态](../operations/session-state.md)仅支持线性 checkpoint，恢复只返回材料。[Session–Run 关联](../operations/session-run-binding.md)已显式记录，后续需在分叉恢复场景核对旧绑定、身份及引用不漂移。此场景超出当前单 Run 证据。
- **R11、R16** 对应 P2-3 `proc.exec` 和受控 `model.invoke`。按 [ADR-0043](../decisions/0043-m5-s3c-opencode-wiring.md) 现有接线仅覆盖无模型固定任务，后续动作的输入固定、门禁拒绝和持久化顺序须分别验证。归类依据为[冻结路线](../roadmap.md)，不预判设计或授权。

### C. 需要真实 Run 验证

- **R4、R16** 的实际外部配置、模型、provider、服务版本和运行制品需要真实来源对照，合成 `task.json` 无法给出这些事实。
- **R5、R11、R12** 的真实模型中断、派发时序和执行端实际消费需要相应运行环境及独立可信材料。[执行回执](../operations/execution-receipt.md)只能记录本地观察。即便真实 Run 完成，缺少执行端证据仍不得确认消费。

以上按 [ADR-0043 D5](../decisions/0043-m5-s3c-opencode-wiring.md) 和路线留给需单独授权的 P2-4 有界真实 Run 按获准范围验证。未授权的外部服务或副作用不执行。它们不决定首条本地绑定是否成立。

### D. 明确延期 / 非目标

| 涉及要求 | 限制、理由和来源 |
| --- | --- |
| R2、R3、R9、R10、R14 | [ADR-0033](../decisions/0033-m4-run-binding-minimal-slice.md)、[ADR-0042](../decisions/0042-m5-s3b-consumption-isolation.md) 限本地协作写入。完整历史覆盖、备份对账、恶意整体重写防护及外部检查点超出首条事实核对。R9 的属主测试限制保留。 |
| R4、R6、R8、R16 | [ADR-0035](../decisions/0035-execution-descriptor.md) 限不透明声明及格式检测，不做通用引用解析和业务真实性认证。[ADR-0029](../decisions/0029-run-snapshot-binding.md) 不承诺外部执行证明或副作用撤销。 |
| R5、R11、R15 | [ADR-0036](../decisions/0036-dispatch-intent-recovery.md)、ADR-0037 D7 和 ADR-0042 保留未验证能力不可用、分文件保守恢复。全能力矩阵、跨文件原子事务和跨系统恰好一次不作为 M4 新要求。 |
| R7、R12 | [ADR-0044 V8](../decisions/0044-m5-s3d-acceptance.md) 只验所给材料的关联。临时路径和沙箱选项、原始流未完整保存，`config_digest`、`stderr_digest` 及写任务 `stdout_digest` 为 `linked_only`。通用 Evidence/Artifact 查询超出本次回执范围。Router 真实 V5/V8 仍未验证，不承诺该宿主可部署。 |
| R13 | [ADR-0034](../decisions/0034-snapshot-reference-lifecycle.md) 以 Binding 的 fsync 为唯一提交点。释放、墓碑和回收强制接入另议。若回收依赖该投影，`lookup` 或 `assert_reclaimable` 只是前置条件之一。 |

## 结论、维护者裁决与后续

维护者 FeiSaMa 于 2027-01-01 **接受上述三项证据升级与重评结论，M4 暂不关闭**。`OPEN` 归零不代表全部子句通过。该次裁决要求优先补齐 A 中同一首条绑定的提交事实与内容材料，沿用 ADR-0029 D3，不扩大架构范围；证据充分后再由维护者裁决 M4 状态。B、C 按既有路线和授权处理，D 保留边界。[ADR-0038](../decisions/0038-phase2-entry-and-m5-slice.md) 已接受 Phase 2 进入资格，[ADR-0045](../decisions/0045-molt-responsibility-boundary-and-agent-facing-interface.md) 与 [ADR-0046](../decisions/0046-architecture-principles.md) 未扩大本次验收范围。本文不改变阶段门槛、不替代维护者台账，也不声明 M4 或 Phase 2 完成。
