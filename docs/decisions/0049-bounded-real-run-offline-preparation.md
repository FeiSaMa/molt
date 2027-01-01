# ADR-0049：首次有界真实 Run 的离线准备

状态 **Accepted for design/offline preparation**（2027-01-01，FeiSaMa）。真实 Run 须另行单次授权。

裁决依据为维护者本次指令与本机草案
`/var/lib/miyu-hub/home/.local/state/molt/work/2027-01-01-p2-4/DESIGN.md`。
承接 [ADR-0048](0048-offline-proc-exec-model-invoke.md) 的单次限制。离线样本独立于审批、消费与生产账本。
[操作与验收](../operations/bounded-real-run.md) 定义下一次裁决所需材料。

|问题|决定|
|---|---|
|Q1|固定 synthetic Snapshot 单文件整数数组，独立本地升序验证，保留重复值。|
|Q2|候选 DeepSeek 官方 deepseek-flash，thinking disabled、非流式、128 tokens。实际版本 unknown，固定能力 unverified，别名漂移 high。同名响应无法证明版本，无法固定则保持关闭并单独裁决。|
|Q3|ThinkPad 独立短期实验凭据，仅受保护注入。离线仅有来源引用或合成占位，禁止凭据进入上下文、Snapshot、日志和证据。|
|Q4|输入 ≤1 KiB，完整 JSON body ≤1024 B（更保守的硬上限），字节级输入估算 ≤1024 tokens，输出 ≤128 tokens。只接受固定 system、user 和输入，逐字节检查最终序列化。|
|Q5|唯一外部 Harness 为 OpenCode。仅候选 HTTPS api.deepseek.com:443 POST /chat/completions。禁重定向、重试、路由、后台请求、遥测、工具与其他外联。|
|Q6|每 Run 全额预留 100 分，最多一次请求，零重试。价格未知，真实硬预算无保证，离线价格仅合成。|
|Q7|优先 ThinkPad，独立临时目录、只读 Snapshot、实测 bwrap 与出口。缺任一控制即拒绝，禁止宿主降级。|
|Q8|默认仅结构化用量、摘要与必要控制元数据，原文只在内存，无发布和工具执行。|
|Q9|结果未知保留额度，仅原身份只读核查，不换模型、身份、请求键或重发。|
|Q10|分列本地观察、自报、独立核验和未知。哈希仅供关联和复算。|
|Q11|真实验收需独立复核一次实际请求、输入消费、版本、隔离、用量与费用，证据缺失保留未验证。M4 开放。|
|Q12|失败即停止派发、关闭入口、保留现场和账本、撤销短期凭据，副本只读核查。|

冻结 kernel、schema、protocol。P2-5、M6/M7 和通用路由、计费均未启动。
