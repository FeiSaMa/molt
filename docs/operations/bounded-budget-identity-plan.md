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
- ¥1 硬限额：重新审视验收要求（见下）。

## ¥1 最大暴露要求修订建议

公开官方资料（本轮只读查询，不调用 Provider/不使用凭证）：
`https://api-docs.deepseek.com/zh-cn/api/get-user-balance` 提供 `GET /user/balance`，返回
`is_available`、`currency`、`total_balance`、`granted_balance`、`topped_up_balance`；
`https://api-docs.deepseek.com/zh-cn/quick_start/pricing/` 说明费用从充值/赠送余额扣减，
存在缓存命中/未命中、高峰/空闲、输入/输出及价格调整；
`https://api-docs.deepseek.com/zh-cn/quick_start/rate_limit` 的并发限制是账号粒度，
不是金额上限；错误码文档列 402 余额不足。公开页面未发现 API Key 级/账号级金额硬限额功能。

据此，建议不再要求一个公开文档未提供的“API 硬限额开关”，改为可核验的替代验收定义：
**专用预付账户的可见总余额（含赠金，CNY）≤100 分，且无透支/负余额、无自动充值、无共享
API Key/共享扣款**；窗口前后由账户所有人通过控制台或只读 `/user/balance` 提供带时间证据，
并确认服务条款/控制台不允许超额结算；单次请求、输出 ≤128 tokens、零重试、本地 100 分冻结
同时保留。仍存在延迟结算、条款解释、价格变更或负余额例外风险；若无法证明总余额/无透支/
无共享/条款，则保持关闭，不将客户端估价/提醒/限速当作硬上限。

当前本地 `~/bin/quota` 缓存（2027-01-01 16:03 前后观测）显示共享 DeepSeek 官方 API 账户
余额约 ¥14.36，不能作为专用 ≤100 分证明；本轮未调用 Provider、无费用。

## 跨 UID 所有权与交接协议（A 方案设计补充）

现有 `bounded_gate`/`_private` 要求根目录属主等于当前进程 UID，**不能直接以跨 UID 方式
部署**；A 方案需在未来生产接线中实现并验收以下受控适配，未实现前不得将当前脚本直接作为
`molt-egress` 服务运行：

- 执行根 `/var/lib/molt-egress/runs/<run-id>` 由 `molt-egress` 独占 0700；动作审批由独立
  审批 UID（如 `feisama` 或独立 `molt-approver`）经 `/run/molt-egress/approve.sock` 提交计划
  摘要与显式确认，服务通过 `SO_PEERCRED` 校验审批 UID 属于审批组且不等于服务 UID，重新
  计算计划/摘要/有效期后在服务属主根内创建审批、预留、Intent/消费与回执；原始审批请求
  不直接写服务根。人工身份仍需 OS 登录/认证，不能只靠请求中的字符串。
- 证据导出由 `molt-egress` 写到服务自有 outbox（0700/0600），保管人以独立 UID 经原生
  `evidence.sock`（`SO_PEERCRED` 校验、单次读取）接收，写入保管人自己的 0700 库；服务
  不能直接写保管人目录，保管人不能改服务根。双方记录 UTC、Run/请求键和独立摘要锚点。
- `/var/lib/molt-custody` 应归指定保管人 UID（或 root 管理的受控交接组）而非默认 root 独占
  使非 root 保管人无法接收；安装命令按实际保管人填写属主，模板不自动执行。

## 预算取证

~/bin/quota 的缓存显示共享 DeepSeek 官方 API 账户约 ¥14.36。本地未见每 key 或每请求服务端硬限证明。报价、隐藏 token、失败计费、结算延迟均未知。按 ADR-0052，默认使用独立预付账户，余额 ≤100 分且关闭透支、自动充值和共享扣款。也可提供覆盖全部计费项的 Provider 强制硬限。缺证关闭。

窗口前由账户所有人在受保护控制台核对账户归属、币种、限额生效范围、重置周期、并发扣款与超额拒绝条款。向独立审批人出示带时间的脱敏设置、余额与条款证明，核对短期 key 的计费账户绑定及有效窗口，签收证明编号。提醒、客户端估价与限速均不足以证明硬限。结束后对账人按同一账户复核交易和延迟账单，未知沿用冻结。

## A 专用 UID（推荐，以下仅为将来部署模板）

FeiSaMa 批准主机变更后先核对 getent passwd 和 group 中名称空闲、nologin 路径、systemd 版本和管理员权限。下列一次性命令仅供人工执行。最后一行仅适用于另行验收的 unit，当前无可启动服务。

```sh
sudo useradd --system --user-group --no-create-home --shell /usr/bin/nologin molt-egress
sudo install -d -o molt-egress -g molt-egress -m 0700 /var/lib/molt-egress
sudo install -d -o root -g root -m 0700 /etc/molt-egress /var/lib/molt-custody
sudo install -o root -g root -m 0644 ./reviewed/molt-egress.service /etc/systemd/system/molt-egress.service
```

拟用系统级服务，User/Group=molt-egress，UMask=0077，ProtectHome=yes，ProtectSystem=strict，ReadWritePaths=/var/lib/molt-egress，NoNewPrivileges=yes，PrivateTmp=yes，LimitCORE=0，Restart=no，LoadCredential=provider:/etc/molt-egress/provider。程序与依赖须 root 只读安装，启动缺件拒绝。宿主另行验证出口 DNS、CA 包、地址允许列表、默认拒绝旁路、审批人独立 UID 与停止手段。管理员与受信出口仍能接触秘密，服务漏洞与错误放行是残余风险。

桥仅为设计。每次新建宿主 Unix socket，父目录限制遍历，ACL 仅给发起人连接。bwrap 以 feisama 运行，只挂该 socket，沙箱内 loopback 前端仅转交有界原始帧。宿主用 SO_PEERCRED 核验 UID，按独立签署的根和请求键查唯一审批，出口持有控制目录、预留与消费，复算固定请求。禁止通用 CONNECT、传目标或客户端认证头。仅验证后 SSE 返回。实测跨 UID 拒绝、同 UID 抢跑、撤销、旁路和断线冻结后才能部署。单靠 UID 无法区分同一用户的不同进程。

## B 与 C

B 须明确接受同 UID 风险。可在宿主用 systemd-run --user 管理一次性进程，以 0700 运行目录和受保护 fd 取密，挂同样的 Unix socket，bwrap 隔离 PID、挂载和网络。先修复或查明用户管理器 degraded，实测隔离。宿主同 UID 可替换程序、证据或冒用身份，无法形成独立 OS 身份。C 容器或 VM 需独立镜像、网络策略和密钥通道，Windows/KVM 延至 Phase 2 完成后。

## 凭据与交接

现有 tp-env:DEEPSEEK_API_TEST_KEY 仅为元数据，本轮未取值。窗口前账户所有者创建独立最小权限短期 key，登记引用、绑定证明号和到期 UTC。窗口内宿主管理员经受保护输入写入 root 独占 0600 临时文件，由 systemd 投递至服务私有凭据目录。仅出口握手后读取一次，仅用于 Authorization。禁止环境继承、命令行、调试转储、日志、Snapshot、OpenCode、请求体或证据携带值。当前回调只接受 16–256 字节 ASCII 字母、数字、下划线和连字符，实际格式待核实。Python 内存无法保证擦除，结束即退出进程。

完成、异常、撤销或超时由停机人先阻断出口、停服务，由账户所有者吊销并核验失效，销毁临时源和运行副本，记录 UTC、责任人、撤销凭证编号和处置签收。泄露疑虑立即执行同一流程，轮换须新建引用绑定并重新审批，未知禁止补发。

建议 /var/lib/molt-egress 下分次 0700 实验根，保管人接收到 /var/lib/molt-custody 下独立 0700 目录，文件 0600。使用 bounded_custody 清单和独立交接的 anchor，双人核对提交、二进制、清单与报告摘要、观察来源和 UTC，按手册 bounded_review 复算合成包。仅留脱敏摘要和签收，禁止原文和密钥。默认签收后 30 天由保管人复审，事故或费用未决续封。锚定前同 UID 可替换整包，摘要无法证明来源。实跑须另验真实 UTC、独立出口观察与远端对账，现有 synthetic 清单只覆盖模拟。
