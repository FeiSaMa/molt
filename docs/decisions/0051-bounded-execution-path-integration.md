# ADR-0051：有界调用离线执行路径整合

状态：Accepted for offline integration / real call separately authorized（2027-01-01，真实入口关闭，独立评审进行中；2027-01-01 ThinkPad 真实 OpenCode + 本地模拟 Provider 14 模式实跑通过，详见操作手册与 `thinkpad-evidence/bounded-execution-*`）。

## 裁决与信任边界

沿用 [ADR-0048](0048-offline-proc-exec-model-invoke.md) 的授权生命周期、[ADR-0049](0049-bounded-real-run-offline-preparation.md) 的单次边界和 [ADR-0050](0050-bounded-run-harness-wiring-and-durable-gate.md) 的接线路径。维护者接受两侧完整请求各 ≤4096 B，任务 ≤1024 B。按当前仓库固定模型与字段名执行。一次完成请求取消流式选项，规范编码后交给本地模拟端，再将通过检查的固定响应转换为 SSE。没有可配置的上游目标。旧进程内费用算例与接线探针仅作历史复现。

1. 在可信 0700 新根用 prepare 生成固定计划。审批前根据已捕获模板与日期重建完整预期请求。合成 reviewer 与 harness 分离，明确批准动作、目标、根、Snapshot、任务、两侧摘要、变换、日期、期限与 100 分独占额。身份只模拟角色。真实人工身份认证待验证。
2. 在槽内新建 synthetic 存储。Session、Checkpoint、Run、Descriptor 和读取审批都由动作决定派生。Descriptor 绑定完整决定摘要。ApprovalStore 仅授予读取 input.json，动作还需精确匹配独立决定和一次性键。授权门核验文件对象。Coordinator 再验并在同一消费锁下写 Intent、消费、send_started。任何外部旧工作区都不作为参数传入。
3. 根目录非阻塞独占锁覆盖校验到落回执。独占标记与 100 分预留先同步，再进入协调器。领取后复算对象、有效期与出口字节。模拟端只接受一次固定 POST。发送前记录尝试名额，实际接收数由第二个回环端点单独观察。网关只向首个符合已审字节的请求返回验证过的 SSE，重试拒绝。故障无重定向、重试或换 ID。
4. 响应必须命中固定 fixture，并经结构、usage、排序和 SSE 往返验证。协调器终态后按离线动作回执格式记录状态摘要、授权引用和结果。终态只表示本地模拟完成。Harness 进程输出单独核查。费用自报及远端实际模型版本保留未知。
5. recover 在共享锁下按原键只读核账，verify 从落盘行和消费材料独立验链、验金额、重算请求、结果和事件引用。目录锁忙、截断、缺件或阶段不全均按未知冻结 100 分。冻结不触发补写、退款或重发。整目录替换、删除全部锚点及伪造来源仍依赖外部可信保管。导出 JSON 仅支持内部一致性复核，完整账本复核在实验根销毁前进行。

## 回滚与阶段

停用脚本并原样保管实验材料。旧实验只能用匹配源码和完整副本核查。真实入口 real_run 继续无条件拒绝。执行步骤与待裁决风险见[操作手册](../operations/bounded-real-run.md)。M4 开放，P2-5、M6、M7 尚未启动。
