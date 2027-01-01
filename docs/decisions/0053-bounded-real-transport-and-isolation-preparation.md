# ADR-0053 有界 HTTPS 适配与宿主隔离准备

状态 Accepted for offline engineering preparation / real call separately authorized（2027-01-01）。P2-4 离线实现待评审。沿用 [ADR-0052](0052-bounded-transport-offline-preparation.md) 两项裁决及请求、响应变换。

仅在受信 Python 进程显式构造 DeepSeekTransport，注入单连接工厂和短期凭据回调。仓库仅测试双替身，无生产工厂、密钥读取器或开关。ControlledEgress 在原 gate 唯一尝试点复核，实例一次性，失败留原键核查。进程内私有方法依赖代码完整性，不能交给 Harness 调用。继续绑定 synthetic-only 与固定响应摘要，禁止用此审批发真实流量。

选择 [宿主方案 A](../operations/bounded-budget-identity-plan.md)。未来连接器须在宿主验证解析结果和路由、限制单地址和总时限，服务须独立认证、验证批准对象并独占 gate。须完成独立网络与证据验收、真实回执绑定及另行授权后才可接线。回滚停用适配器，恢复 71a5d09 对应副本，保留原记录与复核版本。M4 开放。
