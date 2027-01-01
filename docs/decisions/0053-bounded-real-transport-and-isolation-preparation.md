# ADR-0053 有界 HTTPS 适配与宿主隔离准备

状态 **Accepted / P2-4 offline engineering preparation CLOSED（offline only, 2027-01-01）**；真实调用另行单次授权，真实入口关闭。历史依据 [ADR-0052](0052-bounded-transport-offline-preparation.md) 两项裁决及请求、响应变换；收口与剩余差距见[P2-4 离线收口记录](../recovery/p2-4-offline-closure-2027-01-01.md)。

仅在受信 Python 进程显式构造 DeepSeekTransport，注入单连接工厂和短期凭据回调。仓库仅测试双替身，无生产工厂、密钥读取器或开关。ControlledEgress 在原 gate 唯一尝试点复核，实例一次性，失败留原键核查；`DeepSeekTransport` 额外要求提案 `transport="real-explicit"`，当前 `bounded_gate.prepare` 只产生 `synthetic-only`，因此 synthetic 审批无法触发真实 connector（测试覆盖）。进程内私有方法依赖代码完整性，不能交给 Harness 调用。继续绑定 synthetic-only 与固定响应摘要，禁止用此审批发真实流量。

2027-01-01 后续裁决：身份隔离选 A、接受短期凭据/受保护注入、证据 30 天后复审；真实执行暂不授权，真实入口关闭。

选择 [宿主方案 A](../operations/bounded-budget-identity-plan.md)。未来连接器须在宿主验证解析结果和路由、限制单地址和总时限，服务须独立认证、验证批准对象并独占 gate。须完成独立网络与证据验收、真实回执绑定及另行授权后才可接线。回滚停用适配器，恢复 71a5d09 对应副本，保留原记录与复核版本。M4 开放。

## P2-4 集中收尾补充（已合并 #199，离线验收通过）

维护者将 ¥1 界定为单次实验预算。共享账户暴露另按[风险方案](../operations/bounded-budget-identity-plan.md)单独裁决，取代旧账户前置建议。独立 UID 审批与撤销经本地 socket 进入原 gate。服务根只由出口用户操作，保管人领取摘要。单根跨重启沿用同一日期与键，跨重启拒绝已观察的重放，预留、Intent、消费、派发与回执仍由 gate 管理。服务默认拒绝派发，仅 --mock 可进回环。真实入口关闭。ThinkPad 实机跨 UID 与网络边界、独立审批复核及真实回执仍待验收。

HTTPS 请求要求关闭连接。10 秒 monotonic 总时限覆盖连接、握手、写与逐片读；注入方必须遵守剩余时间。仅接收 200 JSON，状态前允许至多四个 CRLF，正文允许 JSON 空白。单一 Content-Length 或 HTTP/1.1 单一 chunked。块长 1–8 位十六进制、严格 CRLF、零块空行结束。拒绝扩展、尾部字段、混合分帧、压缩、多余数据及未按时 EOF。头字段合计 8192 B、正文解码 8192 B、总 wire 65536 B。
