# ADR-0026：跨 request ID 的提交意图去重

| 项 | 值 |
|---|---|
| 状态 | 已接受（2026-11-29，维护者批准） |
| 日期 | 2026-11-29 |

## 1. 背景

提交可能已持久化成功，但响应在返回调用方前丢失。调用方若无法查询原 request ID，却使用新 ID 携带相同的 manifest 与时间戳重试，kernel 会将其视作新提交并创建额外 generation。原 request ID 的幂等语义只能恢复原请求，无法识别这种跨 ID 的重复操作意图。

## 2. 决策

- kernel 使用 `(manifest_hash, ts)` 识别提交操作意图。
- 原 request ID 仍优先按原参数执行幂等查找并返回原结果；同一 ID 携带不同参数仍返回 `request_conflict`。
- 已提交的 `(manifest_hash, ts)` 若由不同 request ID 再次提交，返回 `request_conflict`，不创建 generation。
- 对相同文件树确需创建新提交时，调用方必须提供新的 `ts` 和新的 request ID。
- rollback 通过相同的 `commit_locked` 路径提交，因此继承相同的去重规则。
- 不修改 v1 schema 或协议字段。提交路径在已确认日志上增加一次线性扫描，以查找已提交的操作意图。

## 3. 后果

调用方必须持久化 `ts` 与 request ID，并在结果未知时优先查询、恢复原 request ID。若原 ID 已丢失，使用相同操作意图的新 ID 会安全地冲突，调用方无法凭该重试获得原提交结果。每次有意创建新的 generation 都需要新的时间戳和 request ID。日志扫描成本随已提交 generation 数线性增长。

## 4. 备选方案

| 方案 | 未采用原因 |
|---|---|
| 仅依赖调用方纪律，不做跨 ID 去重 | 响应丢失且调用方状态未能恢复时，仍会产生意外的新 generation。 |
| 拒绝所有新 request ID | 无法区分重复意图与合法的新提交，会阻止正常提交。 |
| 引入独立 operation ID | 需要新增并传递协议字段，改变冻结的 v1 schema/协议；当前 manifest 与 ts 已足以表达该决策所需的意图标识。 |
