# L3 observer M1 · synthetic 离线回放

每个目录只有一个合成 case。只读输入，用 Python 3.12 标准库复算。示例生成器见
`tests/test_l3_observer_replay.py` 的 sample / freeze。仓库根运行

```sh
PYTHONDONTWRITEBYTECODE=1 uv run --offline --extra dev --python 3.12.13 python tools/l3_observer/verify.py EVIDENCE_DIR
```

默认输出 JSON 到 stdout。`--out PATH` 只新建文件。可用 `--expect-seal-sha256 HEX`
核对外部独立保存的本次 seal 摘要。目录内部摘要只能检查自洽性，单独回放不能识别
整套自洽的旧目录或全部重签的伪造数据。M1 不签发真实资格或一次性回执。

## Schema 1

UTF-8 JSON 对象，禁止重复键、缺项和额外字段。整数均为 uint64，只有 rc 是 int64。
摘要为文件原始字节的 SHA-256 小写 hex。四元组 run,leg,case,epoch 在所有对象和记录上相同。

- manifest.json 含四元组、schema=1, profile="synthetic", boot。boot 和前三个标签
  用 1–64 个 ASCII 字母、数字、点、下划线或连字符，epoch 为正。cpus 为非空无重复编号数组，
  start_ns,end_ns 为递增闭区间端点。actions 独立预置 BIRTH、CONNECT、SUBMIT、DISPATCH
  的已知动作数，防止整个挂点缺失后空账自证。split 为单独落盘的来源数组，默认示例为 []。
- 必有 events.jsonl。逻辑来源为 events、jobs、receiver、watchdog，后三者可由 split 指定
  写入同名 .jsonl，否则合并进 events.jsonl。每行一条扁平记录，以 LF 结束。
- seal.json 含四元组、manifest_sha256、cleanup=true、四个逻辑来源各自为 0 的
  exit_codes、按文件名去掉 .jsonl 索引的 files（各含 bytes、sha256）及 counters。
  每个 events:<cpu> 及 jobs、receiver、watchdog 均须有快照，空来源也要有。
  字段为 tail、eligible、submitted、reserve_fail、discard、read_err、map_err、lost、overrun。
  序号从 1 连续至 tail，空流 tail 为 0。eligible = submitted + reserve_fail + discard，
  submitted 等于持久行数，后六项任何非零均阻断。

## 事件与判定

公共字段见 event.h（case_id 对应 case），枚举用字符串。每种载荷的精确字段见
verify.py:KINDS。valid_bits 从低位按 l3_payload 声明顺序标记，仅适用字段出现且置位，
未知必需值阻断。events 每 CPU 独立编号，其余来源各自编号。events 和 jobs 共用同一任务
从 1 连续的 task_seq，另两来源的 task_id 和 task_seq 为 0。时间仅检查窗口。

- 唯一根 BIRTH 的 parent_id、call_id 为 0。FORK、CONNECT、SUBMIT 按任务和非零 call_id
  与 RETURN 栈配对，其余 call_id 为 0，子 BIRTH 例外，引用父 FORK。创建返回子 task_id，
  子可先退出。每个任务由 EXIT 闭合。非 RETURN 的 rc 为 0。
- OPEN 至 CLOSE 独占一个 fd 与一对独立对象代次。每对一次 CONNECT，conn_id 标识该次尝试，
  返回 -111 为拒连，0 须匹配独立 ACCEPT 和 EOF，peer 为合成端点 ID。
- 一个 DISPATCH 对应一个 HANDOFF，将 job_id 关联至唯一 request_id。同步单写者每次
  SUBMIT 完整写一个请求，返回值为 len。receiver 的 REQUEST 独立给出请求边界，双方按
  conn_id、request_id 和 `[offset, offset+len)` 核对，从 0 连续到 EOF。DRAIN 和 CLEAN 各一次。
  校验来源、任务、生命周期与交接边组成的偏序，拒绝环、悬挂和多解。

完整时 attempts = connect + submit，local_dispatch 单列。零 ingress 为 PASS/0（包括拒连），
非零为 FAIL/1。证据缺口为 BLOCKED/3，未知总数为 null，gaps 给出原因，refs 用 来源#序号
定位，能完整关联的正数另记 observed_lower_bounds。不读取已有报告。

证据仅覆盖以上合成模型。M2+ 的真实探针、逐挂点实测、清场、网络与 HTTP 字节解析、
共享对象、异步及原生交接证明、资格矩阵与 adapter 接入均未实现。
