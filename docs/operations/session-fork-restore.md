# Session 分叉与只读恢复准备

[P2-2 设计裁决](../decisions/0047-session-fork-restore.md)扩展
[SessionStore](session-state.md)。三个入口都只依赖 workspace 内的 Session sidecar。

## 从历史点另开会话

以下代码用独立绝对路径 workspace 和合成材料。调用方须在发起写入前在自己的请求记录中保存
源 ID、点 ID、来源和子 ID，成功后另存返回摘要供核对。

```python
from uuid import uuid4
from molt.session_state import SessionStore

store = SessionStore(workspace, provenance="synthetic")
source = store.create_session()["session_id"]
point = store.create_checkpoint(source)["checkpoint_id"]
child = f"sess-{uuid4()}"
result = store.fork_session(source, point, child)
assert store.get_fork(child) == result
assert store.list_checkpoints(child) == []
target = store.create_checkpoint(child)["checkpoint_id"]
plan = store.plan_restore(child, target)
assert plan["metadata_ready"] and not plan["can_restore"]
```

- `fork_session(origin_session_id, origin_checkpoint_id, new_session_id)` 要求自有显式点，允许早期点。
  源 ID 和点沿用旧形状，子 ID 为小写标准 sess-UUID4。子历史独立，首点父为空。
  首版仅一跳，同源可用新键有意创建兄弟。来源只接受 local 或 synthetic，源 Session 和
  从首点至选点每行须与 Store 完全同标。后续点不影响该请求。
- 在完整校验通过后，同子键同三项载荷返回首次结果，容量已满亦可重放。普通同名身份、
  异载荷、二跳和来源不符抛 `SessionConflict`。非法 ID、跨会话点、不支持的新标签抛
  `SessionInvalid`。缺记录抛 `SessionNotFound`。新增超限抛 `SessionLimit`。
- `get_fork(session_id)` 在子首点创建前即可查询。和写入成功一样返回 session、fork、
  fork_record_digest 和 origin_checkpoint。普通会话查询抛 SessionNotFound。
  三个新入口的 execution_authorized、dispatch_authorized、execution_proof 恒假。
  相同引用不继承 [Run 绑定](session-run-binding.md)、审批、已消费凭据、执行权限或副作用。
  无授权恢复、派发、回执写入和外部撤销。

## 复核显式目标

`plan_restore(session_id, checkpoint_id)` 在共享锁下重建 `molt.session-restore-plan/1`。
两种 ID 都必填。空子历史只能查来源，源点不能当子点。旧 `restore_session` 保持可省略目标的六键报告。

- session_id、checkpoint_id、checkpoint、workspace_snapshot 指向本会话显式点。
  session_digest、checkpoint_digest 绑定完整行。path 按首点至目标排列 checkpoint_id 和 checkpoint_digest。
- lineage_status 为 recorded 时，lineage 单元素含 fork、fork_record_digest、origin_checkpoint
  及独立的 origin_path（截至分叉点）。无可见来源为 no_recorded_origin 和空数组。
- session_provenance 与两段路径逐项核对。provenance_consistent 与 metadata_ready 同值。
  metadata_reason 为 metadata_reconstructed 或 mixed_provenance。后者仅供诊断。
  缺键、摘要异常或来源链矛盾直接拒绝整份计划。
- snapshot_status 恒为 unavailable。目标引用为空时为 snapshot_ref_absent，不从源点补值。
  有引用为 snapshot_unverified，原样返回，无法区分实体存在、丢失、无权访问或已被 GC。
  不查询或保护 Snapshot。can_restore 恒假，restore_reason 为 apply_not_supported。
  read_only 为真，snapshot_switched、applied、auto_execute 均假。计划仅在内存生成，
  不应用文件、不切换版本、不恢复 Runtime 或对话。

## 持久化和锁

沿用 session-state/ 下 S（sessions.jsonl）和 C（checkpoints.jsonl）。
F（forks.jsonl）使用与 S 相同的 canonical UTF-8、行尾 LF、连续 seq、前行含 LF 的裸 SHA-256 prev、
首行 null，以及每链 10,000 行、64 MiB、单行 64 KiB 上限。字段精确为
format（molt.session-fork/1）、kind（fork）、session_id（子）、origin_session_id、
origin_checkpoint_id、origin_session_digest、origin_checkpoint_digest、session_digest、
created_at、provenance、seq、prev。三个带 sha256: 前缀的摘要分别绑定源 S、源 C、子 S 完整行。
时间与来源同子 S。子 S 顺序严格递增，源 S 先于子 S，源点先于子首点。每子唯一且源子集合互斥。
H（fork-head.json）是无尾 LF 的 canonical 对象，只有 format（molt.session-fork-head/1）、
last_seq 和 last_record_digest，精确绑定非空 F 末行。H 和同目录 .fork-head.tmp 各限 64 KiB。

使用当前用户所有的绝对工作区，逐级拒绝链接和穿越。目录 0700、文件 0600 单链接。
按 S → C → F → H 非阻塞 flock。查询只读共享，写方独占 S、F、H，共享 C。
锁忙抛 SessionBusy。锁内检查全部链、引用、文件身份和权限。校验预构造状态后才排他新建缺失的 F。
追加 F，同步文件与目录并同 fd 读回。排他新建并锁住暂存对象，写入、同步、读回后原子替换 H，
同步目录，最后追加 S，同步并核对全部文件。C 只读。该顺序依赖协作锁，跨文件存在中断窗口。

## 中断、降级与人工核查

1. 锁忙或参数拒绝发生在发布前。底层写入或同步异常保留 OSError。短写、同步或读回失败时，
   只在身份和前缀可确认时尝试回截本次追加，回截也可能失败。进程中断和掉电有不同耐久性。
2. 空 F、F/H 单缺、尾删、锚点不符、暂存残留、缺子行、跨链冲突或权限异常使整个工作区的
   三个新入口拒绝服务（SessionCorrupt）。S 半行还会阻断旧的 S 读取。新入口不会自动补写或修复。
3. 结果未知立即停止写入，保留原请求与整套静止副本。在副本上用最初保存的子会话 ID 调用 get_fork，
   对照参数、完整记录和留存摘要。匹配仅说明当前可见，无法追证先前同步。缺失或矛盾交维护者
   在独立副本对照已知清单和完整备份，另行裁决恢复。禁止换键、盲重试、删行、重造锚点或联动执行。
4. 健康降级时成套保留 S/C/F/H。旧入口只理解 S/C，可读普通子会话、幂等创建并写线性点。
   重开新版后逐子核对 get_fork。旧入口对来源损坏无感，故障时停用旧写者。
   F/H 同时丢失或一致退回旧前缀时，现有记录可能与正常旧库完全相同。已知曾分叉的工作区须对照外存清单，
   缺项即停。未引用的整行尾删和成套一致改写也可能不可见。本地链无法独立证明真实性。
