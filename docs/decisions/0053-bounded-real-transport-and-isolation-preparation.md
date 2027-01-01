# ADR-0053 有界 HTTPS 适配与宿主隔离准备

状态 Accepted for offline engineering preparation / real call separately authorized（2027-01-01）。P2-4 离线实现待评审。沿用 [ADR-0052](0052-bounded-transport-offline-preparation.md) 两项裁决及请求、响应变换。

仅在受信 Python 进程显式构造 DeepSeekTransport，注入单连接工厂和短期凭据回调。仓库仅测试双替身，无生产工厂、密钥读取器或开关。ControlledEgress 在原 gate 唯一尝试点复核，实例一次性，失败留原键核查；`DeepSeekTransport` 额外要求提案 `transport="real-explicit"`，当前 `bounded_gate.prepare` 只产生 `synthetic-only`，因此 synthetic 审批无法触发真实 connector（测试覆盖）。进程内私有方法依赖代码完整性，不能交给 Harness 调用。继续绑定 synthetic-only 与固定响应摘要，禁止用此审批发真实流量。

2027-01-01 后续裁决：身份隔离选 A（需补全跨 UID 审批/证据交接适配后部署）、接受短期凭据/受保护注入、证据 30 天后复审；真实执行暂不授权，真实入口关闭。¥1 最大暴露验收建议改为专用预付账户总余额 ≤100 分且无透支/自动充值/共享扣款 + 官方 `/user/balance` 带时间证明（详见操作方案）；公开文档未见 API 金额硬限额开关，无法证明则关闭。

选择 [宿主方案 A](../operations/bounded-budget-identity-plan.md)。未来连接器须在宿主验证解析结果和路由、限制单地址和总时限，服务须独立认证、验证批准对象并独占 gate。须完成独立网络与证据验收、真实回执绑定及另行授权后才可接线。回滚停用适配器，恢复 71a5d09 对应副本，保留原记录与复核版本。M4 开放。
