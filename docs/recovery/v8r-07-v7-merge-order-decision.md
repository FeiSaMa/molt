# V8R-07：v7 五个 PR 的合并顺序与审查处置记录

- 日期：2026-12-20
- 性质：V8R-07 决策记录（docs-only）。五个 PR 已于 2026-12-18 合并；本记录只补齐顺序决定与逐 PR 审查溯源的处置，不新合并任何 PR。

## 五个 PR 的独立性与合并顺序

`docs/recovery/v7-delivery-closure.md` 记录五个 PR 分支都是 `dae1f6f` 的独立子提交（每个分支一个提交，触及文件互不重叠；10 组两两 `git merge-tree --write-tree` 均 exit 0）。

- **顺序决定：order free（机械合并顺序自由）**，不规定先后；实际合并顺序如下（来自 `main` 历史）：

| 实际合并序 | PR | 合并提交 | 原分支 head（审查对象） |
| --- | --- | --- | --- |
| 1 | #91 | `c07cf80` | `75bcd58` |
| 2 | #90 | `6ddda10` | `eda6e73` 所含草稿链；v7 审查对象见下 |
| 3 | #89 | `c342f96` | `c342f96` 前分支 head |
| 4 | #88 | `a8c4416` | `68e9da8` |
| 5 | #92 | `bff5eb6` | `e1b31f0` |

说明：closure 分析同时记录了语义注意点（#90 引用了当时 main 不可达的文档）；本决定只对“机械合并顺序”作 order free 决定，不改变该注意点。

## 逐 PR 审查要求与处置

**要求：每个 PR 合并前至少经过一次独立审查。** GitHub 正式 reviews 在五个 PR 上均为 0（`gh pr view 88..92 --json reviews` 于 2026-12-20 复核：reviews=0、comments=0）。实际的独立审查以 repository-external 的 critic 报告记录（2026-12-18，本地时间 UTC+8）：

| 报告 | 时间（UTC+8） | 覆盖 PR | 结果 |
| --- | --- | --- | --- |
| `~/.local/state/molt/work/2026-12-18-v7-pr-review/R1.md` | 2026-12-18 22:46 | #88 / #89 / #90 | REQUEST_CHANGES（9 项阻塞） |
| `~/.local/state/molt/work/2026-12-18-v7-pr-review/R2.md` | 2026-12-18 22:49 | #91 / #92 | REQUEST_CHANGES（阻塞项见 R2） |
| `~/.local/state/molt/work/2026-12-18-v7-pr-review/RER1.md` | 2026-12-18 23:04 | #88 / #89 / #90（修复后） | **#88 APPROVE / #89 APPROVE / #90 APPROVE** |
| `~/.local/state/molt/work/2026-12-18-v7-pr-review/RER2.md` | 2026-12-18 23:01 | #91 / #92（修复后） | **#91 APPROVE / #92 APPROVE** |

合并时间为 2026-12-18 15:04–15:17 UTC（23:04–23:17 UTC+8），均在对应的修复后复核之后。审查者为独立 critic 子会话（只读审查，未改仓库），不是具名人类审批者；这些报告保存在仓库外本地证据目录，GitHub PR 上没有正式 review 记录。

## 与 V8R-07 验收项的关系

- 五个分支/提交记录为 `dae1f6f` 上的独立单提交：见 `docs/recovery/v7-delivery-closure.md` 与本表原 head；合并时内容与审查对象一致。
- 顺序：明确记录为 **order free**，并附实际合并序列。
- 审查要求：每个 PR 合并前至少一次独立审查；逐 PR 的审查报告与修复后 APPROVE 处置见上表（RER1/RER2）。
- 本任务（V8R-07）没有合并任何 PR；五个合并均发生于 2026-12-18，早于本记录。
