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

## 历史证据说明

- 本地可复算任务、Snapshot 与输入摘要、请求字节及摘要、目标、尝试次数、预算、错误阶段和答案摘要。原文不落盘。
- 模拟 reported_model 与 provider_self_report 用量均为 synthetic。真实版本、价格、实际费用、请求总数和输入消费仍未知。
- 独立验收须取得可信出口观察、宿主隔离探针、可关联的供应商明细与独立费用核对。若 Harness 不能证明最终上下文为空增量、Provider 无版本固定或逐次消费凭证，保留缺口并送维护者裁决。仅模拟通过不能授权真实派发。

现行操作以文末 ADR-0052 和[执行单](FINAL-EXECUTABLE-AUTHORIZATION.md)为准。

回退时停用离线调用方，保留版本匹配的复核器和证据。旧工作区继续由原版本读取。

## 离线接线复核

[ADR-0050](../decisions/0050-bounded-run-harness-wiring-and-durable-gate.md) 增加独立 synthetic 切片。
tests/fixtures/p2-4/captured.json 为 probe3 原始固定任务包，仅含已审核的合成上下文。
测试仅把两处工作区替换为 /workspace。bounded_wire.normalize(raw, day) 要求审批方指定
英文日期、Linux、无 Git、固定临时目录及逐字段模板，禁止重复键。批准原始字节摘要与
规范序列化摘要，stream 改 false，移除 stream_options。旧 rehearse 的短包不能用于接线。
completion.json 和 stream.sse 按 DeepSeek chat completion 形态人工合成，均无线上来源。
另有 `completion-safety-usage.json` 人工合成 fixture，加入 `completion_tokens_details.safety_tokens=0`。
包含官方响应示例中的 `choices[].logprobs=null` 与 `usage.prompt_tokens_details.cached_tokens`
字段（后者校验 0≤cached≤prompt 且与成对缓存命中/未命数字段一致；logprobs 仅接受 null）。
只收单 choice、stop、精确别名、无推理、完整 usage（缓存命中与未命中成对可选；
`completion_tokens_details` 仅接受键集 `{"reasoning_tokens"}` 或 `{"reasoning_tokens","safety_tokens"}`，
且值必须均为严格整数 0），合计 ≤2048，输出 ≤128 tokens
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

## P2-4 最终路径离线整合（#195 已合并）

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

## P2-4 出口离线准备（待复核）

[ADR-0052](../decisions/0052-bounded-transport-offline-preparation.md) 取代上文历史清单。两项有限风险已接受。[单次执行单](FINAL-EXECUTABLE-AUTHORIZATION.md) 全部待执行。真实入口关闭，M4 开放。

### 人工演练

在空环境、隔离解释器、仓库根使用当前日期与新 32 位小写十六进制 UUID。root 为仓库外新建绝对路径，0700，按上文放置唯一 snapshot/input.json。审批前核查 plan 中 Snapshot、任务、actor、目标、模型、双侧摘要与长度、变换、100 分、日期和审批起算 3600 秒 TTL、Run 与派发键；生产 real-explicit 还需核对绑定到 confirm 的 UTC 窗口 start/end（start < end，end 在 TTL 内，派发时 start <= now < end）。key 是离线关联标识。分别由审阅者和撤销操作者运行对应行。保留 preview 输出，人工抄取 confirm。审批后可在派发前演练撤销。

```bash
export PYTHONDONTWRITEBYTECODE=1
window_start='2027-01-02T12:35:00+00:00'
window_end='2027-01-02T12:50:00+00:00'
# synthetic/mock 可省略两个 --window-* 参数；生产 real-explicit 必须提供
python3 -m scripts.bounded_approve preview "$root" "$day" "$key" --reviewer reviewer \
  --window-start "$window_start" --window-end "$window_end"
python3 -m scripts.bounded_approve approve "$root" "$day" "$key" --reviewer reviewer --confirm "$digest" \
  --window-start "$window_start" --window-end "$window_end"
python3 -m scripts.bounded_approve revoke "$root" "$day" "$key" --reviewer operator --reason stop
```

审批角色固定 reviewer，发起者 harness。revoke 允许 reviewer 或 operator、原因 stop/expired/incident。须用原日期和键，忙时先核查状态。派发持锁期间无法打断已发请求，撤销后停止后续准入，原消费和冻结保留。真实身份需 OS 独立认证与受保护控制目录，真实短期凭据由宿主负责人在外部撤销。tp-env:DEEPSEEK_API_TEST_KEY 只作引用，回环使用无密钥占位。真实入口需另行改码、隔离验收、单次签发。

### 带清单实跑

上文 14 模式命令使用 umask 077。宿主新建仓库外 0700 的 "$vault"。给 bwrap 加 `--bind "$vault" /custody`，脚本模式后加 `--custody "/custody/$mode.manifest"`。禁止复用目标。每次空 workspace、全新 netns。前置探针仅在只有 lo 的隔离空间使用，要求 OSError:101。脚本附加审批预览、缺确认与错误确认拒绝、原键复派拒绝、只读核账、追加撤销、复派再拒绝、导出与复核。所有模式须 passed、revoked_replay_denied 为 true，manifest_sha256 与宿主独立计算一致。缺件、计数不匹配、重放或退出码异常即停止。

实验根销毁前完成共享锁内核账和导出。清单仅包含各阶段及协调器文件大小与 SHA-256、动作和事件摘要、撤销摘要、模拟出口观察引用与未知项。文件名哈希化。0600 临时文件同步后同目录硬链接独占发布，再同步父目录。保管人由维护者指定，在宿主独立只读交接单记录源码版本、模式、JSON 与清单各自摘要和 UTC 时间。保留期限由维护者在单次执行单中指定，到期由保管人复审处置，未决费用或事故继续封存。复制件用 0700 父目录、0600 单链接普通文件。用交接单提供的摘要执行下列命令，并按上文 review 验证 JSON，逐项比对 stages、dispatch、coordinator.events 和 upstream。清单只能证明与已保管摘要一致。保管前同 UID 整包替换、回环计数真实性与远端来源需独立观察。

```bash
PYTHONDONTWRITEBYTECODE=1 python3 -m scripts.bounded_review "$vault/$mode.manifest" "$anchor" --report "$evidence/$mode.json"
```

2027-01-01 在 ThinkPad（OpenCode v2.6.7、bwrap 0.13.1、`--unshare-net` 仅 `lo`、空 `workspace`、
清空环境、只读源码/依赖）以最终代码提交复跑 14 模式：全部 `passed=true`、`trap=0`、
`external_interfaces=["lo"]`、`external_probe=OSError:101`、`revoked_replay_denied=true`；
normal/fixture 为 1 次实际 OpenCode 请求、0 重试放行、1 次上游模拟请求、`synthetic_verified`、
100 分预留保留；12 故障/崩溃/未知模式为 2 请求/1 阻断、上游最多 1 次（crash 0 次）、
恢复 unknown + 100 分冻结。14 份保管清单已导出并用宿主独立摘要在本地运行
`scripts.bounded_review` 全部通过（review_rc=0）；环境/脚本/模块/源码树摘要与代码提交绑定记录在
`thinkpad-evidence/environment-transport.txt`，逐模式清单在 `thinkpad-evidence/transport-custody/`。
清单中的 `model_observation.observed_at` 为导出时钟占位（真实路径标记 `export_clock_UTC`），不是响应接收时间；真实路径的实际响应接收 UTC、实际模型标识/指纹与 usage 由操作者在执行中观察记录并纳入执行后验收，清单仅保留自报与摘要。响应原文例外：仅固定 `integer-sort/v1` 任务完整响应以 JSON 编码 hex 保存在服务私有 `run/response`（0600，30 天复审，不进入导出清单）；保管人 `collect` 只领取摘要清单，独立复算由 root/出口 UID 在私有根读取执行。
真实 Provider/凭据/费用、真实人工身份、真实出口强制与外部锚点仍未验证；真实入口关闭。
最新 `bounded_transport.py` 代码已在 ThinkPad 以同一 bwrap + 真实 OpenCode + 本地模拟 Provider
复跑 14 模式全部 `passed=true`，14 份保管清单本地独立复核 `review_rc=0`；只读 preflight
证据为 `thinkpad-evidence/preflight.json`、环境摘要 `thinkpad-evidence/environment-real-transport.txt`。
DeepSeek HTTPS 适配器仅以注入 connector/凭据回调与本地 mock 测试验证，未建立真实连接。

## P2-4 HTTPS 与隔离准备（#197 已合并，ADR-0053 待评审）

[部署方案](bounded-budget-identity-plan.md) · [ADR-0053](../decisions/0053-bounded-real-transport-and-isolation-preparation.md)。在 ThinkPad 仓库根，选择两个已存在的仓库外独立 0700 当前用户目录，运行只读清点。用系统解释器避免 uv 同步或新建环境。

```sh
PYTHONDONTWRITEBYTECODE=1 /usr/bin/python3 -I -B scripts/bounded_host_preflight.py --work "$HOME/molt-lab" --vault "$HOME/molt-vault"
```

JSON 的 offline_missing 为空时返回 0，缺工具、包版本或目录条件返回 1。附加 `--real` 恒返回 2。只查系统路径、pacman 本地归属版本、可执行文件摘要、本机 UID、systemd 用户状态、代理变量名存在性、本机 443 监听和防火墙工具。凭据字段固定为引用。工具存在、包版本与监听观察无法证明 sudo 权限、二进制真实性、规则生效或远端可达。另核对可信摘要与版本，按上文复验隔离。真实保管目录由独立保管人核查。

当前 HTTPS 限制见 ADR-0053 补充。固定捕获请求 1829 B → 非流式 1790 B → 经校验 SSE。非流式样例含 logprobs:null 与 cached_tokens，实际响应自报若超出固定模型、字段或用量范围则冻结。未验证在线 TLS、实际价格、密钥及服务端返回。

**生产路径边界**：完整响应持久化仅适用于已批准的固定 `integer-sort/v1` 合成任务，写入服务私有 `run/response`（hex，0600，受保护本地私有目录，30 天后复审，不进入导出清单/日志/仓库）；`usage.completion_tokens_details` 仅接受 `{"reasoning_tokens":0}` 或 `{"reasoning_tokens":0,"safety_tokens":0}`（均为严格整数 0，其他键/类型/非零值拒绝）；被业务校验拒绝且通过安全/资源边界检查的响应写入独立私有 `run/response-rejected`（同权限/30 天复审），元数据 `run/diagnostic` 记录 `validator_version`、`rejection_reason` 与是否保留，无法确认安全时仅保留元数据；不得扩展到其他任务、模型或输入。离线逐项诊断：`python3 -m scripts.bounded_diagnose <私有文件> [--metadata run/diagnostic]`，不放宽校验、不改变 unknown/冻结/审批/消费语义。程序门禁强制审批创建后 3600 秒 TTL 与固定日期；生产 real-explicit 的 UTC 窗口 start/end 绑定到 decision/confirm，approve 时要求 end 在审批 TTL 内，dispatch 在预算/消费前、协调器取时及真正网络发送前强制 `start <= now < end`（start 含、end 不含），并以窗口剩余时间限制传输超时；入口拒绝不消费、不写 observed；消费后跨窗在发送前拒绝且不发送，可能留下 unknown/冻结、不重试。旧 synthetic/mock 与历史记录兼容、不迁移。

### 宿主 mock 验收

按[执行单](FINAL-EXECUTABLE-AUTHORIZATION.md)在经复核的干净副本运行。安装前核对脚本 owner、系统 Python、两个 fixture、独立 UID 与 sudo 记录。服务端一次一连接，4 B 无符号大端长度加操作字节及负载，写后半关闭，入站至多 4097 B，5 秒读时限。桥只转发 D 加完整捕获正文，固定监听沙箱回环，一次即退出。SO_PEERCRED 拒绝服务与发起 UID 审批。独立复核人核对 preview 的任务、日期、Run、派发键、对象和 confirm，错误摘要必须拒绝。沙箱只见只读程序与单个 socket。检查独立网络空间只有 lo、OpenCode verified、一次观察、撤销后清单 synthetic_verified 和 100 分冻结。失败或超时停止并核查原根，unknown 保留，禁止重新建根重跑。服务串行处理，撤销可能排队，紧急时先阻断并停服务。重启仅可沿用原根。回滚停服务、撤销组访问，保留只读程序和私有证据供复核。
