# P2-4 有界 Run 离线演练

[ADR-0049](../decisions/0049-bounded-real-run-offline-preparation.md) 仅授权离线准备。真实入口
`real_run` 无条件拒绝。没有可配置的真实 transport。

## 进程内复现

在可信、当前用户独占的 0700 临时父目录中准备 snapshot 子目录，仅含
`input.json`，内容为 ASCII `[4,-1,2,4,0]`，无换行。路径为无链接的绝对路径。
实现强制检查 Run 的父目录属主与 0700 模式；Snapshot 目录本身只核对绝对无链接路径、单文件与内容，调用方仍须保护该目录。
向 [rehearse](../../molt/bounded_run.py) 传 snapshot 路径与尚不存在的同级 Run 路径。
Run 路径即身份，调用端固定并保留。仅用默认元数据或合成 bytes 占位。
`fault` 取模块 FAULTS 中的一项，`price_fen` 为合成单次总价（整数分，默认 1）。
仓库根可用 `PYTHONDONTWRITEBYTECODE=1 uv run --offline --extra dev --python 3.12.13 pytest -q tests/test_bounded_run.py` 复现。

模拟端点只在内存检查目标三元组与紧凑、按键排序的完整 JSON。
固定 system 为 `Return only compact JSON.`，user 为 `Sort ascending: ` 加原数组。
按整个 JSON 每字节估算一个输入 token，输出还限 128 ASCII 字节。该估算覆盖本地模板，
远端分词、封装和隐藏上下文仍需独立核查。模拟响应来自固定样本，验证器另用整数稳定排序重算。

排他创建 Run 目录即占用唯一机会。离线模拟将 100 分预留、失败保守冻结与成功结算
记录在 evidence.json 中；**本离线切片尚未实现派发前持久化预留或进程中断后的自动
unknown/frozen 记录**。真实实现必须在派发前持久化预留，并对中断、缺件或损坏封存
目录、交操作者按全额冻结且不补发，此要求与本次合成演练分开验收。
前置拒绝为 denied，响应违规为 failed，交付或费用不明为 unknown。
只接受完整的 mock_verified。0600 临时文件同步后以硬链接原子发布 evidence.json；
发布失败保留封存目录与临时文件，不补发。离线 `review(run)` 只接受目录中恰有
`evidence.json` 的完整记录，缺件、额外文件或损坏一律拒绝复核而非声称已冻结；
复核在受保护副本上按合成参数重算完整记录，只读比对，不派发。
复算依赖可信控制端与目录，不能证明真实执行或抵抗整包替换。

## 证据与单次授权草稿

- 本地可复算任务、Snapshot 与输入摘要、请求字节及摘要、目标、尝试次数、预算、错误阶段和答案摘要。原文不落盘。
- 模拟 reported_model 与 provider_self_report 用量均为 synthetic。真实版本、价格、实际费用、请求总数和输入消费仍未知。
- 独立验收须取得可信出口观察、宿主隔离探针、可关联的供应商明细与独立费用核对。若 Harness 不能证明最终上下文为空增量、Provider 无版本固定或逐次消费凭证，保留缺口并送维护者裁决。仅模拟通过不能授权真实派发。

维护者在独立 Critic 通过、真实控制另行实现并验证后填写并签署以下单次清单。

- [ ] 操作者 ___、独立审批人 ___、账户与 Run/请求键 ___、起止时刻 ___、精确提交、包和 OpenCode/bwrap 摘要 ___。
- [ ] ThinkPad 宿主与探针记录 ___，独立临时工作区 ___，只读挂载上述 integer-sort/v1 Snapshot 摘要 ___，屏蔽宿主 HOME、SSH、socket、插件与工具。
- [ ] DeepSeek 官方 deepseek-flash 实际版本与固定证据 ___，关闭 thinking，stream=false，max_tokens=128，最终请求摘要和上下文审查 ___。
- [ ] 只许受控代理出口到 https://api.deepseek.com:443 POST /chat/completions。代理校验 DNS、TLS 主机与证书、方法、路径、头部和完整 body，单次放行，阻断直连、重定向、自动路由、遥测和隐藏调用，保存脱敏计数 ___。
- [ ] ThinkPad 环境变量 DEEPSEEK_API_TEST_KEY，引用 tp-env:DEEPSEEK_API_TEST_KEY。仅可信出口受保护注入，Harness 不持有值。短期凭据撤销责任人 ___。
- [ ] 人民币 ¥1，最多一次，零重试。价格版本与硬限依据 ___，超额风险裁决 ___。本地预留无法约束远端扣费。
- [ ] 停止命令 ___、证据保管位置 ___、独立复核人 ___。任一条件不满足即关闭入口。失败或未知立即停派、吊销凭据、保留现场与账本，原身份只读核查副本，未知冻结预算。不可撤回外发数据与费用。

回退时停用离线调用方，保留版本匹配的复核器和证据。旧工作区继续由原版本读取。

## 离线接线复核

[ADR-0050](../decisions/0050-bounded-run-harness-wiring-and-durable-gate.md) 增加独立 synthetic 切片。
tests/fixtures/p2-4/captured.json 为 probe3 原始固定任务包，仅含已审核的合成上下文。
测试仅把两处工作区替换为 /workspace。bounded_wire.normalize(raw, day) 要求审批方指定
英文日期、Linux、无 Git、固定临时目录及逐字段模板，禁止重复键。批准原始字节摘要与
规范序列化摘要，stream 改 false，移除 stream_options。旧 rehearse 的短包不能用于接线。
completion.json 和 stream.sse 按 DeepSeek chat completion 形态人工合成，均无线上来源。
包含官方响应示例中的 `choices[].logprobs=null` 与 `usage.prompt_tokens_details.cached_tokens`
字段（后者校验 0≤cached≤prompt 且与成对缓存命中/未命数字段一致；logprobs 仅接受 null）。
只收单 choice、stop、精确别名、无推理、完整 usage（缓存命中与未命中成对可选，
可选 completion_tokens_details.reasoning_tokens 必须为 0），合计 ≤2048，输出 ≤128 tokens
且 ≤128 B。未知字段拒绝。SSE 子集为 assistant 首块、内容续块、空 delta 终块带 usage、
[DONE]。仅内存处理答案，摘要和自报分列。版本、价格和真实兼容性未知。

在新建的绝对 0700 实验根放 snapshot/input.json，沿用上文内容。调用 molt.bounded_gate
的 proposal(root, raw, day)，独立模拟 reviewer 核对后 approve(root, raw, day,
reviewer="reviewer", decision="approve", reviewed=已核对对象)，仅内存交接返回的 key。
dispatch(root, raw, day, key, response) 只接受固定 completion.json 字节。
同根仅一个 p2-4.synthetic.model.invoke 目录，独立消费身份绑定审批哈希和完整提案。
各阶段独占创建并同步。recover 同参数只读核对整个链。仅完整回执为 synthetic_verified，
包括成功也保留 100 分。丢失 key、缺件、损坏或中断均按 unknown 冻结，禁止重新建根、
删除记录或续发。根路径由操作者预先固定，假定独占且防回滚，调用者负责保管身份。
阶段异常注入模拟进程退出，掉电耐久性与恶意同 UID 篡改仍待验证。
**历史说明（ADR-0050 原型阶段）**：该原型当时未接入既有机制；**ADR-0051 已将其整合为唯一实验执行路径**：接入 `authorization_gate`、ApprovalStore/Session/Run/Descriptor、`run_intent`、`consumption.AuthorizationCoordinator`（Intent/consumed/send_started/terminal）、受控出口与受保护配置文件；Receipt 采用 `offline_actions` 版本化动作回执格式（`molt.p2-4.synthetic.model.invoke.receipt/1`），尚未映射到 `execution_receipt` 的 `run-state/execution-receipts.jsonl`，真实入口开放前须明确兼容/映射策略。真实人工审阅者认证、真实出口强制与外部锚点仍待验证，真实入口关闭。

### ThinkPad 实机验证（2027-01-01 已完成）

每模式新建 bwrap `--unshare-net`，仅 `lo`，空 `/workspace`、独立 tmpfs `/tmp`、只读源码与
依赖、清空继承环境并隔离宿主 HOME、凭据目录、代理套接字及服务。脚本用
`socket.if_nameindex()` 检查仅 `lo`（不依赖未挂载的 `/sys/class/net`），并在 netns 内
探测 `192.0.2.1:443` 得到 `OSError:101`；外层保存 bwrap 参数、退出码和 stdout 到独立证据。
退出销毁整个沙箱。脚本只创建回环服务，复用实测 JSONC 的 permissions、title、baseURL、
limit 字段，不读取 `DEEPSEEK_API_TEST_KEY` 或任何真实凭据。

2027-01-01 在 ThinkPad（OpenCode v2.6.7、bubblewrap 0.13.1）实跑 `normal`、`fixture`、
`error500`、`error429`、`close`、`invalid_json`、`truncated`、`timeout` 八种模式，
证据 `~/.local/state/molt/work/2027-01-01-p2-4/thinkpad-evidence/opencode-mock-verification.jsonl`、
`environment.txt`（OpenCode/bwrap 版本与各二进制/脚本 SHA-256）、`bwrap-argv.txt`（完整 argv）与
`modes-index.jsonl`（每模式 wrapper 退出码）：

- `normal` / `fixture`：`count=1`、`blocked=0`、`trap=[]`、`external_interfaces=["lo"]`、
  `external_probe=OSError:101`、`rc=0`、`verified=true`，tokens `input=512/output=12/reasoning=0`；
  实际 OpenCode 请求 1829 B（system harness + user 固定任务，无 tools/title），规范化
  Provider 非流式请求 1790 B，响应经严格规范化/本地排序验证。
- 六种故障模式：`count=2`（首个合规请求被接受并注入异常，OpenCode 自动重试的第二请求
  被 403 拒绝、不转发）、`blocked=1`、`trap=[]`、`rc=1`、`verified=false`。这与 probe4
  观察到的自动重试一致；受控出口必须且确实只允许一次上游尝试。
- 外层 bwrap 网络隔离与 `lo` + trap 证据均通过；OpenCode 仅在隔离 XDG 目录写入
  data/db/log 与 tmpfs .bun 临时文件，退出销毁。代理 trap 仍不能证明查询外网络的所有
  旁路（需外层系统/网络审计）；实际 Provider 版本、价格、服务端用法/计费仍为 unknown。

### 最终单次执行授权清单草案（全部待裁决）

- [ ] 独立复核上述实机材料、版本、日期、Snapshot、隐式上下文、两份请求摘要及
  4096 B 候选变更，批准唯一受控出口、非流式转换、SSE 回送与一次机会。固定 HTTPS
  目标沿用 Q5，实证封锁旁路、标题、工具、遥测、重试和重定向。
- [ ] 复核真实操作者和独立审批身份、受保护短期凭据注入与撤销、派发前 100 分独占预留、
  意图、消费、发送标记、终态和回执锚点。缺件只读核查，全额冻结，禁止补发。
- [ ] 要求可验证的版本固定。若无法固定，单独裁决是否仅本次接受别名漂移，记录时间、
  请求模型、响应自报及指纹，版本仍记 unknown，偏差立即停止。
- [ ] 要求 Provider 远端硬限额。若无法证明，单独裁决是否仅本次接受超支风险，
  限独立短期实验账户、核查余额与禁自动充值、一次请求后立即撤销并人工核账。
  无法界定最大暴露金额时保持关闭。价格、计费、隐藏上下文和实际 token 仍待独立核查。
- [ ] 维护者明确记录两项裁决及单 Run 授权、有效期和退出责任人。真实实现与验收另行授权。
  M4 保持开放，P2-5、M6/M7 不启动。

## P2-4 最终路径离线整合（待评审）

[ADR-0051](../decisions/0051-bounded-execution-path-integration.md) 采用一个合成槽。
prepare → approve → dispatch → recover → verify 使用同一实验根和原始决定引用。
旧接线通过记录只覆盖此前的探针。

2027-01-01 在 ThinkPad（OpenCode v2.6.7、bwrap 0.13.1，`--unshare-net` 仅 `lo`、空 `/workspace`、
清空环境、只读源码/依赖）用 `scripts/verify_bounded_execution_mock.py` 实跑 14 模式，
证据 `~/.local/state/molt/work/2027-01-01-p2-4/thinkpad-evidence/bounded-execution-verification.jsonl`、
`bounded-execution-index.jsonl`（全部 wrapper rc=0）、`environment-integration.txt`（含 `consumption.py`、
脚本与源码树摘要，绑定最终修复提交）、`bounded-execution-bwrap-argv.txt`；全部 14 模式均记录
`external_interfaces=["lo"]` 与 `external_probe=OSError:101`：

- `normal` / `fixture`：`passed=true`、实际 OpenCode 请求 1 次、`blocked=0`、`trap=0`、
  上游 Provider 接收 1 次、OpenCode 输出验证通过、`independent_review=true`、
  恢复状态 `synthetic_verified`、预算 `reserved_fen=100/retained_fen=100`、`real_cost=0`、
  `provider_cost=unknown`；完整阶段含审批、预留、Intent、消费、发送标记、响应、终态、Receipt。
- 12 个故障模式（500/429/close/invalid_json/truncated/timeout/crash/unknown/wrong_model/
  missing_usage/bad_answer/redirect）：`passed=true`、实际 OpenCode 首请求后自动重试的第二请求
  被 403 阻断（`requests=2, blocked=1, trap=0`）、上游最多 1 次（`crash` 为 0 次）、
  未验证、只读恢复 `unknown` 且 `retained_fen=100`、重复派发拒绝、无重放；
  所有模式均复算双侧摘要/转换/行链/协调器/费用上限。
- 真实入口、真实 Provider/凭据/费用仍未授权；上游仅是本地模拟 Provider；审批者为合成角色，
  真实身份认证、真实出口强制性与 Provider 版本/费用/服务端硬预算仍未知。
  `independent_review=true` 是脚本内独立重算函数 `gate.verify` 的结果；外部独立复核由独立 Critic
  对导出件运行 `review` 并重算摘要/行链完成。导出件不包含完整协调器账本原文，完整账本只在实验根销毁前复核；真实路径需保留可复核副本或外部锚点。

在 ThinkPad 用已核对的源码副本、空环境、只读依赖，每个模式一次新命名空间。
将下面的 repo、work、evidence 设为宿主绝对路径，work 为空目录，evidence 在仓库外。
每次确认目标 JSON 路径尚不存在。复用旧探针的最小配置和临时路径。OpenCode 2.6.7
必须在 /usr/bin/opencode。宿主负责保留 bwrap 参数、版本摘要、退出码、隔离证据及日志。
禁止绑定用户 HOME、工作 state、密钥、代理凭据或宿主服务 socket。

```bash
set -euC
for mode in normal fixture error500 error429 close invalid_json truncated timeout crash unknown wrong_model missing_usage bad_answer redirect
do
  bwrap --die-with-parent --new-session --unshare-user --disable-userns --unshare-pid \
    --unshare-ipc --unshare-uts --unshare-cgroup --unshare-net --cap-drop ALL \
    --ro-bind /usr /usr --ro-bind /bin /bin --ro-bind /lib /lib --ro-bind /lib64 /lib64 \
    --ro-bind /etc/ld.so.cache /etc/ld.so.cache --ro-bind "$repo" /repo \
    --bind "$work" /workspace --dev /dev --proc /proc --tmpfs /tmp --clearenv \
    --setenv PATH /usr/bin:/bin --setenv PYTHONPATH /repo --setenv HOME /tmp \
    --setenv PYTHONDONTWRITEBYTECODE 1 --chdir /repo -- \
    /usr/bin/python3 /repo/scripts/verify_bounded_execution_mock.py "$mode" \
    >"$evidence/$mode.json" 2>"$evidence/$mode.err"
done
```

从匹配源码根离线复核单个导出件，使用隔离解释器与仓库依赖。
`PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=. python3 scripts/verify_bounded_execution_mock.py review < "$evidence/normal.json"`。
通过要求退出 0 且原始 JSON passed 为 true。review 独立重建当日请求、检查两侧摘要、行链、
动作决定、协调器摘要、预留、结果和 fixture 用量。未导出的原账本需在可信副本上用 recover 复核。
本地证据无法认证整个包的来源。缺独立出口观察或证据冲突即停止。

normal 与 fixture 都走相同的固定非流式响应和 SSE 回送，检查 Harness 实际排序与 tokens。
crash 在协调器发送标记同步后中断，模拟端观察零请求。unknown 在读回响应后中断。
HTTP 故障、畸形响应、模型偏差、缺 usage、验算失败、未知均要求一次模拟上游观察，
重试 403、重派拒绝、只读未知与 100 分冻结。故障注入覆盖逻辑中断，进程强退另见
tests/test_bounded_execution.py。两侧只留摘要和大小。synthetic 证据引用原 fixture 和固定任务。
OpenCode 自行呈现的 tokens、模拟响应 usage 与真实账单各自保留来源。

### 最终单次授权清单增补（待签署）

- [ ] 固定完整源码、依赖、Harness 制品、隔离参数、模板日期及有效窗口。逐项复核以上模式的退出码、请求接收计数、陷阱计数、不可重放、只读冻结、账本与回执交叉摘要。独立保管证据摘要。
- [ ] 记录发起者和独立审阅者身份凭据来源、Run、Session、Checkpoint、Snapshot、动作决定摘要、只读文件审批、Intent、消费与唯一派发 ID。核对任务全文摘要、两条消息、字节上限、转换、SSE 规则和答案验算版本。批准对象变更须重新裁决。
- [ ] 仅本次允许别名漂移的备选草案：维护者限时签署一个别名、一次请求及固定无敏感任务。保留请求和响应模型、时间和指纹，模型版本未知，拒绝偏差及重试。独立评审后才可考虑该例外。
- [ ] 人民币最大暴露 100 分。前述超支风险选项不满足此上限。须独立证明服务端强制封顶或专用预付账户可扣总额至多 100 分、无透支/共享扣款/自动充值/额外收费。费率及计费上界、唯一出口、短时授权、对账与撤销负责人逐项签署。无法证明上限则继续关闭。真实费用未知时永久保留本次占额，人工只读核账。
- [ ] 维护者另行授权真实实现、隔离验收与单次执行。M4 开放，P2-5、M6、M7 及 Reflection Shadow 自然运行保持原边界。
