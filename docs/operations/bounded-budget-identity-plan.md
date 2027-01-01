# ThinkPad 单次出口部署准备

2027-01-01，依据维护者提供的本地非侵入观测、#197 交接和 [ADR-0053](../decisions/0053-bounded-real-transport-and-isolation-preparation.md)。本轮仅离线。ThinkPad 为 Arch Linux，普通用户 feisama UID 1000，bwrap 0.13.1、opencode 2.6.7、/usr/bin/python3 3.14.10。sudo -n 需密码，用户 systemd degraded。已有 systemd-run、runuser、setpriv、nsenter、socat，缺 slirp4netns、pasta。保留沙箱独立 netns 内只有 lo 的策略。

2027-01-01 ThinkPad 只读 preflight（`scripts/bounded_host_preflight.py --work ... --vault ...`）
已实跑并保存 `thinkpad-evidence/preflight.json`：`offline_missing=[]`（离线前提通过），
`real_ready=false`，`real_missing=[budget proof, identity and bridge acceptance, network enforcement, custody, single-run authorization]`；
当前仅 `feisama` UID 1000，`molt-egress` 未创建，`systemd_user=degraded`，`proxy_present=false`，
443 无监听，无 slirp4netns/pasta；bwrap 0.13.1、opencode 2.6.7、python 3.14.10 摘要已记录。
上述均为只读观测，未改宿主、未读取凭据值、未验证 firewall_tool 的实际旁路封锁。

## 维护者裁决（2027-01-01 后续）

- PR #198：CI、Critic 通过后合并。
- 身份隔离：选择 A（独立 `molt-egress` 用户）。
- 凭据管理：接受短期凭据与受保护注入。
- 证据保管：默认 30 天后复审。
- 真实执行：暂不授权，真实入口保持关闭。

## 实验预算与账户暴露

本节按维护者本轮提供的公开资料与缓存余额估算。此前 ADR-0051/52 的账户证明要求由本次分项裁决取代。固定任务、请求、模型、128 输出上限、单请求、零重试、未知冻结 100 分维持。实验预算 ¥1。现有共享账户可提请单次风险接受，默认关闭，另选专户再议。

维护者提供的 deepseek-flash 文档版本 DeepSeek-V4.1-Flash-1214。北京时间工作日 09–12、14–18 为高峰，其余空闲。每百万 tokens 人民币空闲/高峰价，输入命中 0.02/0.04，未命中 1/2，输出 4/8。以 4096 B 暂按 4096 输入 tokens、高峰全未命中估算，(4096 × 2 + 128 × 8) / 10⁶ = ¥0.009216，低于一分。1024 输入情景为 ¥0.003072。字节换算、模板附加 tokens、隐藏费用、别名背后实际版本、调价、延迟及计费错误均无法从本地证明。响应校验发生在可能扣款之后。

费用可从充值及赠送余额扣减，余额不足可返回 402。官方 /user/balance 的 is_available 与 balance_infos[]（currency、total_balance、granted_balance、topped_up_balance）仅反映查询时状态。公开材料未见 Key 或账号金额硬限额。共享余额缓存约 ¥14.36，现有可见余额可能全部损失。共享并发、其他 key、额外扣款、负余额及自动充值未排除，**最大损失上界未知**。本地独占预留、单次消费、无重试、阻断旁路及未知冻结只能限制受控路径。

FeiSaMa 单独签收该风险且后续真实接线验收、单次签令全部通过后，凭据责任人手工核验带 UTC 的账户币种、赠金/充值、共享活动、自动充值与欠费条款，隔离其他使用。窗口结束或异常立即阻断、吊销实验 key，核对前后余额与逐笔账单；延迟、缺证、异常按原键冻结核查。合成记录不能用于结算。

## 身份、凭据与交接

一次安装对应一个合成实验根。系统用户独占 /var/lib/molt-egress（0700）、run、原 gate 账本与预留。_private 仅在文件所有者进程内运行。/run/molt-egress 0710、control 0660，专组仅增加发起用户。核验 SO_PEERCRED 的宿主 UID 后服务代写审批。发起人准备与派发，独立复核人经受控 sudo 使用 UID 0 预览、确认或撤销。审批 UID、沙箱 UID 和服务 UID 两两不同。固定 reviewer 仅供内部角色映射。需复核 UID 映射、无沙箱 sudo/继承特权 fd、root 会话和已安装代码来源。sudo 权限共享、管理员、同 UID 替换及服务被攻陷均可破坏边界。独立复核人须记录真实身份和独立摘要渠道。

FeiSaMa 可兼管凭据、停机、撤销及保管。离线单元只运行私网回环 mock，未加载任何凭据。生产模板使用 LoadCredential=provider:/etc/molt-egress/provider；源目录 root 0700、文件 root 0400，只允许出口短时读取，禁止环境继承、日志、沙箱和归档，Python 内存擦除不可证。受理后的撤销不能取消已外发请求。

保管人经 socket 领取合成摘要清单，自写 /var/lib/molt-custody（属保管人，0700），校验副本，另存摘要锚点，私存 30 天后按 .review UTC 复审，争议续封。保管人与发起人同 UID 时沙箱仅挂 socket，仍有同 UID 领取及伪造风险。清单仅供本地一致性核对。完整账本由服务封存。命令见[执行单](FINAL-EXECUTABLE-AUTHORIZATION.md)。

## 首次 Run

接线、root 命令、停机与单次审批集中在[执行单](FINAL-EXECUTABLE-AUTHORIZATION.md)。旧 preflight 只做离线盘点。真实入口默认关闭。事先准备账单基线和复核手段，执行时记录单次尝试，完成后核对实际响应、模型、用量、费用及吊销。共享账户与同人审批风险待维护者分别裁决。
