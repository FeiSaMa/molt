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
阶段异常注入模拟进程退出，掉电耐久性与恶意同 UID 篡改仍待验证。该模块是 **synthetic 原型**：未接入既有 `authorization_gate`/`consumption`/`run_intent`/`execution_receipt` 或真实派发入口，阶段名只是离线状态机标记，不是实际消费记录；真实路径必须另行接线并验证同一审批/消费/回执身份、真实审阅者、预算扣除与出口审计后才能进入单次授权。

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
