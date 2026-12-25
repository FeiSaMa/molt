# C1-IA/1 诊断矩阵复跑套件

独立方可通过此入口一次编排现有 R/E2/W/E3/E1/LK/U1/U2 的 OpenCode、Codex 诊断。结果使用 `diagnostic=true`、`formal=false`、`synthetic=true`、`c1_status=unmet`。每格 PASS 仅表示该次诊断通过。输出属于复跑记录，正式 C1-IA 证据和独立评审仍需各自的验收安排。

历史单次结果、固定资产及边界见 [诊断矩阵](C1-IA-DIAGNOSTIC-MATRIX.md)，实现与接线见 [PROVIDER-WIRING-NOTES.md](PROVIDER-WIRING-NOTES.md)。

## 前置条件与安装

- 从仓库根执行，使用已安装的 Python 3.12.13。编排器仅依赖标准库，离线运行无需安装新包。已有诊断所需的 Python 环境、kernel、CLI、bubblewrap、OpenCode、Codex 和本地模型应提前备齐。
- 使用普通用户，本地离线运行，无需 root。现有 `real_*` 入口负责网络命名空间、provider 和 MCP 的隔离及相关检查。
- 默认资产路径和 SHA-256 固定为矩阵文档记录的七项资产。每次启动前重新读取并校验所选 harness 需要的五项资产，`both` 校验全部七项。模型文件较大，校验会产生完整顺序读盘。
- 支持通过 `--kernel`、`--cli`、`--model`、`--opencode`、`--codex`、`--stock-server`、`--patched-server` 及各自的 `--<名称>-sha256` 成对覆盖。路径必须绝对，摘要为 64 位小写十六进制。新资产产生新的诊断记录，验收需重新核对。
- Codex 使用支持 Responses namespace 的 patched server。所有 Codex case 强制传入 `--empty-base-instructions`，上下文 8192，线程 12。OpenCode 使用 stock server，同样固定上下文 8192 和线程 12。
- `--evidence-root` 必须为仓库外的绝对目录，路径各级禁止符号链接及 `..`。允许复用容纳历史批次的根目录，每批创建独占的 UTC 微秒时间戳加序号目录，遇到目录名碰撞会尝试下一序号，序号耗尽时才拒绝。各级目录须由当前用户或 root 拥有，且禁止非 sticky 的组或全局可写目录。已有批次保留。

## 典型命令

以下命令使用本机已备齐的 Python 环境。其他机器可替换解释器绝对路径，并用资产参数覆盖历史路径及对应摘要。全程设置 `PYTHONDONTWRITEBYTECODE=1`。

```bash
# OpenCode 八类
PYTHONDONTWRITEBYTECODE=1 /home/feisama/dev/molt/.venv/bin/python -m tools.c1_equivalent.rerun_matrix \
  --harness opencode --evidence-root /home/feisama/.local/state/molt/work/c1-reruns

# Codex 八类
PYTHONDONTWRITEBYTECODE=1 /home/feisama/dev/molt/.venv/bin/python -m tools.c1_equivalent.rerun_matrix \
  --harness codex --evidence-root /home/feisama/.local/state/molt/work/c1-reruns

# 双端全部十六格，both 和 all 也是默认值
PYTHONDONTWRITEBYTECODE=1 /home/feisama/dev/molt/.venv/bin/python -m tools.c1_equivalent.rerun_matrix \
  --harness both --cases all --evidence-root /home/feisama/.local/state/molt/work/c1-reruns

# 单 case，或 --cases R,E2,U2 选择多格
PYTHONDONTWRITEBYTECODE=1 /home/feisama/dev/molt/.venv/bin/python -m tools.c1_equivalent.rerun_matrix \
  --harness codex --cases W --fail-fast \
  --evidence-root /home/feisama/.local/state/molt/work/c1-reruns

# 审查计划，写 manifest 和 SUMMARY，启动真实进程数为零
PYTHONDONTWRITEBYTECODE=1 /home/feisama/dev/molt/.venv/bin/python -m tools.c1_equivalent.rerun_matrix \
  --harness both --dry-run --evidence-root /home/feisama/.local/state/molt/work/c1-rerun-plans
```

`--dry-run` 同样校验资产，保留完整 argv 计划，所有 case 标记 `BLOCKED / dry_run_not_executed`。因此正常 dry-run 的退出码为 1。资产预检失败会阻止整批启动，写入 `preflight_errors` 和 BLOCKED 汇总。证据目录不安全、序号耗尽或编排器无法读写必要文件时退出 2，错误写到 stderr。命令行语法错误也退出 2。未成对提供的资产覆盖选项会阻止整批启动。

## 参数与预算

| Harness | Case | 探针秒数 | 输出 token 上限 | 现有入口整案秒数 |
| --- | --- | --- | --- | --- |
| OpenCode | R/W/E3/LK/U1/U2 | 120 | 512 | 190 |
| OpenCode | E2/E1 | 120 | 512 | 175 |
| Codex | R | 150 | 512 | 190 |
| Codex | E2 | 150 | 512 | 205 |
| Codex | W/E3/E1/LK/U1/U2 | 240 | 1024 | 300 |

串行调用现有模块，命令以 argv list 传给 `Popen`。外层看门狗为每个入口整案预算另加 30 秒，供入口退出与清理使用，入口自身预算仍按表内设置。超时或 Ctrl-C/SIGTERM 时先向入口发 TERM，允许最多 10 秒执行原有清理，然后使用 Linux pidfd 对已跟踪的存活后代发送 TERM/KILL，并记录 PID、残留 PID、清理错误、超时、中断及实际退出码。检测到中断或无法确认已跟踪进程的清理时，其余格标为 BLOCKED。默认失败后继续收集，`--fail-fast` 会将后续未执行格标为 BLOCKED。

OpenCode 整案预算合计 24 分 50 秒，Codex 合计 36 分 35 秒，双端共 61 分 25 秒。双端看门狗合计 69 分 25 秒。还需考虑逐案清理、资产哈希读盘和证据写入时间，实际耗时取决于硬件。请提前检查模型文件和临时工作区容量，证据含原始 stdout/stderr 和各入口原始数据，建议至少预留数 GiB 并按实际输出增长监控磁盘。失败记录全部保留。

## 输出与判定

```text
<evidence-root>/<UTC timestamp>-0001/
  manifest.json
  SUMMARY.md
  opencode-R.stdout.log
  opencode-R.stderr.log
  opencode-R/RESULT.json
  opencode-R/raw/...
  ...
  codex-U2/RESULT.json
```

`manifest.json` 记录开始/结束时间、Git HEAD、运行 cwd、资产路径与 expected/actual SHA-256、逐格 argv、预算、实际退出码、耗时、证据路径、清理信息及原始 RESULT。`SUMMARY.md` 提供逐格 verdict/reason 与 PASS/FAIL/BLOCKED 数量。运行期间逐格以原子替换方式分别更新两个汇总文件，未启动的格保留 BLOCKED。两个文件之间没有共同事务。Git 元数据不可读时记录 unknown。子进程从仓库根启动，去掉继承的 PYTHON* 变量，并设置 PYTHONDONTWRITEBYTECODE=1。

只有全部所选格拥有有效诊断 RESULT、PASS verdict 和退出码 0，且无超时、中断、已发现的残留进程时，总退出码为 0。PASS 的 RESULT 须与所选案例、harness 及本批证据路径一致。缺失、超过 1 MiB 或非法的 RESULT，以及启动失败等为 BLOCKED。超时和中断保留已确认的 FAIL，其余标为 BLOCKED。RESULT 自报 PASS 但进程非零退出，或发现残留进程或清理错误，判为 FAIL。正式门禁状态始终为 `unmet`。

## 已知限制

- 每类每端只执行一次合成诊断。模型结果可能波动，复跑不提供统计覆盖或独立评审结论。
- Codex 仅覆盖 empty base instructions 与指定 patched server 组合，历史矩阵中的未知原生请求身份、未覆盖重启后恢复等边界继续适用。
- 哈希固定入口资产文件，CLI 解释器、动态库和安装目录中的其他依赖仍由现有入口检查及运行环境约束。运行期间调用者须保持资产、工作树和证据目录稳定，并使用可信的本地解释器及宿主环境。文件哈希和 RESULT 字段用于复跑核对，无法证明实际执行身份或证据真实性。
- Linux 通过 /proc 轮询跟踪后代，原有入口承担其内部进程和沙箱清理。突然断电、SIGKILL、轮询间隙内脱离的后代无法获得完整清理证明，清理报告仅涵盖观察到的 PID。
- 输出用于本地诊断复跑。归档、签名、第三方审阅和正式证据封存均需另行安排。
