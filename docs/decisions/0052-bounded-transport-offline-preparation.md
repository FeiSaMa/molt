# ADR-0052 有界出口与证据保管

状态 Accepted for offline preparation / real call separately authorized（2027-01-01，真实入口关闭，独立复核进行中；ThinkPad 真实 OpenCode + 本地 loopback 14 模式与 14 份保管清单复核通过，证据 `thinkpad-evidence/transport-*`、`environment-transport.txt`）。承接 [ADR-0051](0051-bounded-execution-path-integration.md)（#195）。仅演练 synthetic。

维护者已经接受以下有限风险边界。

- 首次 integer-sort/v1 允许 deepseek-flash 别名漂移。保存请求别名、响应 model、system_fingerprint、UTC 观察时间及来源。自报和宿主观察分别保留，无法证明的版本记 unknown。例外当次失效。
- 最大人民币 100 分。须有可核验的 Provider 硬限额，或独立预付账户余额 ≤100 分、无透支、自动充值和共享扣款的证明。缺证即关闭。未知全额冻结。

沿用双侧各 4096 B、固定归一化和 SSE。审批预览从同一决定派生派发键。根独占锁串行化撤销与派发，先取得锁的操作先完成，锁忙须只读核查。预留、Intent、消费、send_started 后将派发键写入唯一尝试阶段，出口复算双侧请求，回环端独立计数。进程中断后按原身份只读恢复。撤销只追加，覆盖后续准入，保留既有终态与未知记录。部署须信任宿主和文件所有者，不能防同 UID 删改、替换或另起根。

真实目标仅为审批元数据。真实连接无实现，禁用路径先拒绝。出口未来须独占短期凭据、验证 DNS/TLS 与网络隔离，禁止重定向、代理自动路由与重试。当前固定样本仍需精确命中。新旧实验分别用匹配提交复核。回滚停用新脚本，保留导出和对应复核源码。[手册](../operations/bounded-real-run.md) 与 [执行单](../operations/FINAL-EXECUTABLE-AUTHORIZATION.md) 记录操作边界。
