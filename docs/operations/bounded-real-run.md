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
