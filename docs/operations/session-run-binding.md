# Session–Run 身份绑定（M5-S3b D1）

`molt/session_run.py` 实现 [ADR-0042](../decisions/0042-m5-s3b-consumption-isolation.md) D1：
在保留的 `run-state/` 内新增显式 Session ↔ Run 身份关联记录，弥补 Binding v1
没有 `session_id`、门禁过去仅凭 `checkpoint.workspace_snapshot == binding.snapshot`
推断关联的限制。相同 Snapshot 不代表相同 Session。

## 存储与记录

- sidecar：`<workspace>/run-state/session-bindings.jsonl`；目录 `0700`、文件 `0600`、
  仅当前用户、单链接；拒绝 symlink/路径替换；非阻塞 `flock`；fsync + 读回校验；
  短写回滚；记录数/行/总字节上限；损坏链不追加。
- 每行 canonical JSON（键排序、UTF-8、无多余空格）+ LF；独立哈希链：`seq` 从 1
  连续，首行 `prev: null`，后续 `prev` 为前一行含 LF 的 SHA-256 十六进制。
- `format = "molt.session-run-binding/1"`，`event = "bound"`，键集合精确为：
  `format`、`event`、`session_id`、`checkpoint_id`、`run_id`、`scope`、`snapshot`、
  `content_digest`、`binding_record_digest`、`descriptor_record_digest`、
  `created_at`、`provenance`、`seq`、`prev`。
- `binding_record_digest` / `descriptor_record_digest` 与 `run_descriptor` /
  `run_intent` 同一定义：`"sha256:" + sha256(canonical_json(record) + "\n")`。

## API

```python
from molt.session_run import SessionRunBindingStore

store = SessionRunBindingStore(workspace, scope, provenance="synthetic")
record = store.bind(session_id, checkpoint_id, run_id)
record = store.get(run_id)                       # 只读；缺失返回 None
result = store.verify(session_id, checkpoint_id, run_id)
# result: verdict PASS/FAIL/INDETERMINATE + reason_code + record/digests
```

`bind` 写入前只读校验（任一缺失/不一致/损坏 fail-closed）：

1. Session 存在；
2. Checkpoint 存在且属于该 Session；
3. `checkpoint.workspace_snapshot` 非空且等于 Binding 的 `snapshot`；
4. Binding 有效（`RunBindingStore` 完整链校验）且属于当前 `scope`；
5. Execution Descriptor 有效、关联该 Binding（`binding_record_digest`、snapshot、
   content_digest 一致），且 `evaluate` 全部 `available`；
6. `content_digest` 在 Binding 与 Descriptor 间一致。

约束（当前 workspace/scope 内）：

- `run_id` 唯一归属；同一 Session、Checkpoint 可以产生多个 Run；
- 同一 Run 不允许重新绑定到其他 Session 或 Checkpoint；
- 同载荷重复提交幂等（不追加、返回原记录）；异载荷（含重绑）冲突
  `SessionRunConflict` 且原记录不变。

## 异常与原因码

异常层级：`SessionRunError(ValueError)` → `SessionRunInvalid`（参数/ID 形状）、
`SessionRunConflict`（同 run 异载荷）、`SessionRunCorrupt`（sidecar/链/引用材料
缺失、不一致或损坏）、`SessionRunBusy`（锁忙）、`SessionRunLimit`（上限）。

`verify` 原因码：`SESSION_RUN_BINDING_VERIFIED`、`SESSION_RUN_BINDING_NOT_FOUND`、
`SESSION_RUN_BINDING_MISMATCH`、`SESSION_RUN_BINDINGS_CORRUPT`、`STORE_BUSY`。
返回恒带 `execution_authorized=False`、`dispatch_authorized=False`、`execution_proof=False`。

## 门禁集成

Authorization Gate 要求存在与当前 `(session_id, checkpoint_id, run_id, scope,
snapshot, content_digest, binding_record_digest, descriptor_record_digest)` 全部一致的
显式绑定记录；缺失返回 `session_run_binding_missing`，任何字段不符返回
`session_run_binding_mismatch`，损坏/非法/锁忙分别返回 `session_run_binding_corrupt`
/ `session_run_binding_invalid` / `session_run_binding_busy`。不修改已冻结的 Binding v1。

## 测试命令

```bash
TMPDIR=/tmp/molt-t PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=$PWD \
  python -m pytest -q -p no:cacheprovider tests/test_session_run.py
```
