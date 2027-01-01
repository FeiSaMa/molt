# ADR-0050 有界 Run 的 Harness 接线与持久化门禁

状态 **Accepted for offline verification only**（2027-01-01）。真实 Run 未授权，须另行单次裁决。
承接 [ADR-0049](0049-bounded-real-run-offline-preparation.md)，[操作与审批草案](../operations/bounded-real-run.md#离线接线复核)。

维护者 ThinkPad 观察为 OpenCode v2.6.7、bwrap 0.13.1。默认主包 24501 B，11 个工具，
系统提示 11853 字符，另有标题请求。最小权限与关闭标题后，probe3 捕获 1855 B、两条消息、
零工具、一次请求、trap 空。隔离环境回环可用，外连 ENETUNREACH。模型展示名、日期、
平台、工作目录和临时目录都进入系统提示。配置关闭 stream 仍发送流并索取 usage。
probe4 的 500、429、断连、无效 JSON、截断和超时在 15 秒窗口观察到多次请求（约 3–4 次）。
2027-01-01 在 ThinkPad 用 `scripts/verify_opencode_mock.py` 复测八模式：normal/fixture
各 1 次合规请求、无 trap、外连 OSError:101、验证通过；六种故障各 2 次（第二请求被
403 阻断）、无 trap、未验证。证据见 `thinkpad-evidence/opencode-mock-verification.jsonl`；
仍属离线实际 Harness 接线验证，不是 Provider 实际运行证据。

仅离线接受双请求表示。受控出口先检查完整 Harness 包，再生成唯一 Q2 非流式候选包，
对合成响应先验结构、用量和排序再转 SSE。禁止直通、附加消息、重定向、第二次转发。
Q4 的 1024 B 全包限制无法容纳捕获。离线试验两侧各 4096 B，任务仍限 1 KiB，
2048 上下文仅作自报核查，实际分词未知。真实 Q4 变更与转换均待裁决。展示名和回显别名
无法证明权重版本，预留 100 分无法约束远端扣款。两项缺口均阻断真实入口。

P2-3 的 AuthorizationCoordinator 消费精确文件审批，不能把它解释为 Provider 派发许可。
独立 synthetic 槽复用目录锁、排他写入、文件与目录 fsync、身份比较和快照树摘要。
审批绑定两侧摘要及预留条件，预留先于意图、消费、发送标记和模拟尝试。
完整回执才能重算成功。其余恢复只读冻结，禁止换身份重试。目录和链依赖受信保管，
离线角色由调用端模拟。真实独立审阅者认证、外部锚点、防回滚、出口隔离与对账仍待验证。
**真实路径接线尚未实现**：该槽未接入既有 `authorization_gate` / `consumption` / `run_intent` / `execution_receipt`，也未接入真实派发入口；`after_intent` / `after_consumed` / `after_send_started` 仅作为离线状态机阶段标记，不是实际消费记录。真实实现必须另行接入同一审批/消费/回执身份、真实独立审阅者、持久化预算扣减、出口审计与外部证据，并重新验收。
真实入口持续关闭，M4 开放，P2-5、M6/M7 未启动。
