# Project workspace quickstart / 项目工作区快速开始

Run this example on Linux x86_64 with Bash, `jq`, and diffutils (`diff`). For the
bundle and source paths, also install [uv](https://docs.astral.sh/uv/) and Python
3.12.13. The example starts its own kernel and uses synthetic files. It requires
no model account or provider configuration.

在 Linux x86_64 上准备 Bash、`jq` 和 diffutils（`diff`）。使用 bundle 或源码时，还需准备 uv 和 Python 3.12.13。
示例启动独立 kernel 并使用合成文件，无需模型账号或 provider 配置。

## Run the example / 运行示例

### From a locally built bundle / 使用本地构建发布包

Build a bundle with `packaging/release/build-linux-x86_64.sh`, then extract it
and run the following from the extracted bundle directory.

使用 `packaging/release/build-linux-x86_64.sh` 构建 bundle，解包后在解包目录内执行以下命令。

```bash
unset molt_demo_cli molt_demo_kernel molt_demo_reader
demo_env=$(mktemp -d /tmp/molt-demo-env.XXXXXX)
(
  set -e
  test -d "$demo_env"
  export PYTHONDONTWRITEBYTECODE=1
  uv venv --python 3.12.13 "$demo_env/venv"
  uv pip install --no-index --python "$demo_env/venv/bin/python" ./wheels/molt-*.whl
  TMPDIR=/tmp bash ./share/molt/examples/project-workspace.sh \
    "$demo_env/venv/bin/molt" ./bin/molt-kernel
)
demo_status=$?
if [[ $demo_status -eq 0 ]]; then
  molt_demo_cli="$demo_env/venv/bin/molt"
  molt_demo_kernel="$(pwd)/bin/molt-kernel"
  molt_demo_reader="$(pwd)/share/molt/examples/project-reader.mjs"
else
  printf 'Bundle demo failed; handoff paths stay unset.\n' >&2
  false
fi
```

### From an installed native package / 从已安装的原生包运行示例

When using a native package candidate that includes this change and has passed
acceptance testing, the examples are in `/usr/share/molt/examples/`. The published
v1.2.0rc10 native packages do not include the examples. For v1.2.0rc10, use the
bundle or source instructions in this guide.
After installing the package, `jq`, and diffutils (`diff`), run the following in Bash.

使用包含本变更并已通过验收的原生候选包时，示例位于 `/usr/share/molt/examples/`。
已发布的 v1.2.0rc10 原生包不含示例，使用该版本时请按本指南的 bundle 或源码步骤运行。
安装原生包、`jq` 和 diffutils（`diff`）后，在 Bash 中执行以下命令。

```bash
unset molt_demo_cli molt_demo_kernel molt_demo_reader
if TMPDIR=/tmp bash /usr/share/molt/examples/project-workspace.sh /usr/bin/molt /usr/bin/molt-kernel; then
  molt_demo_cli=/usr/bin/molt
  molt_demo_kernel=/usr/bin/molt-kernel
  molt_demo_reader=/usr/share/molt/examples/project-reader.mjs
else
  false
fi
```

To use the reader, install Node.js, start your project's kernel and save a
version. From the directory containing `project.json`, run the following.

如需使用 reader，请安装 Node.js，启动项目的 kernel 并保存一个版本，再在
`project.json` 所在目录执行以下命令。

```bash
node /usr/share/molt/examples/project-reader.mjs /usr/bin/molt ./project.json settings.json prompt.txt
```

### From source / 使用源码

Install [Rust](https://rustup.rs/) to build with the repository's selected
`stable` toolchain. `rust-toolchain.toml` requests the stable channel and only
takes effect when rustup is installed. Rust 1.100.1 with cargo 1.100.1 is the
historical validated value; a newer stable also works as long as the build
succeeds.
Clone the repository and run the following in Bash.
安装 Rust 后克隆仓库，在 Bash 中执行以下命令。仓库选择 `stable` 工具链；
`rust-toolchain.toml` 请求 stable 通道，仅在安装 rustup 时生效。1.100.1 +
cargo 1.100.1 是历史验证值；更新的 stable 只要构建通过也可用。

```bash
unset molt_demo_cli molt_demo_kernel molt_demo_reader
molt_repo_base=$(pwd)
build=$(mktemp -d /tmp/molt-build.XXXXXX)
(
  set -e
  test -d "$build"
  git clone https://github.com/FeiSaMa/molt.git
  cd molt
  export PYTHONDONTWRITEBYTECODE=1
  UV_PROJECT_ENVIRONMENT="$build/venv" uv sync --locked --python 3.12.13
  cargo build --locked -p molt-kernel --target-dir "$build/target"
  TMPDIR=/tmp bash examples/project-workspace.sh \
    "$build/venv/bin/molt" "$build/target/debug/molt-kernel"
)
demo_status=$?
if [[ $demo_status -eq 0 ]]; then
  molt_demo_cli="$build/venv/bin/molt"
  molt_demo_kernel="$build/target/debug/molt-kernel"
  molt_demo_reader="$molt_repo_base/molt/examples/project-reader.mjs"
else
  printf 'Source demo failed; handoff paths stay unset.\n' >&2
  false
fi
```

The script prints two results after rollback. The previously pinned job reads
`full` and `Write a full report`. The new job reads `short` and
`Write a summary`. The audit output includes `Use the full report format`.

回退后，已固定快照的作业读取 `full` 和 `Write a full report`，新作业读取
`short` 和 `Write a summary`。审计输出会显示第二次保存的理由
`Use the full report format`。

The script stops its kernel on exit. The printed demo directory holds the save
receipts, the two fixed export trees (a fixed export tree is unrelated to the
retention `pinned` flag in `meta.json` and `trees.jsonl`), the audit result, and
`kernel.log`. Choose a short temporary path if you change `TMPDIR`, as the kernel
uses a Unix socket.

脚本退出时停止本次启动的 kernel。输出中的示例目录保留提交回执、两棵固定导出树
（fixed export tree，与 `meta.json`、`trees.jsonl` 里的 retention `pinned` 字段无关）、
审计结果和 `kernel.log`。如需自定义 `TMPDIR`，请使用短路径以容纳 Unix socket。

### From a source archive / 从源码归档

For an independent trial, deliver exactly one tar built from an authorized clean
commit (`REV`). Keep the archive directory and checksum file outside the
repository checkout; the tar itself is the only delivered artifact. The archive
section below is the public erratum (ERRATUM) for the trial materials, not a
private evidence directory. The recipient block below is pinned to the published
`ef730ab` candidate; a different candidate needs its own `REV`, SHA-256, file
name and member count.

独立试用只交付一个由已验收干净提交（`REV`）构建的 tar。归档目录和校验文件放在
仓库 checkout 之外；tar 本身是唯一交付制品。下文 archive 段即试用材料的公开勘误
（ERRATUM），不是私有证据目录。下方接收者块绑定已发布的 `ef730ab` 候选；换候选时
须同时更新 `REV`、SHA-256、文件名与成员数。

#### Producer or verifier: create and verify the archive / 制作者或 Verify：生成并核验归档

Requires a clean source checkout. Recipients do not run this block and do not
need a checkout. The producer or verifier regenerates the archive digest to
confirm the delivered tar matches `REV`.

需要干净的源码 checkout。接收者不要运行本块，也不需要 checkout。制作者或 Verify
重新生成归档摘要，确认交付的 tar 与 `REV` 一致。

```bash
set -euo pipefail
REV=$(git rev-parse --verify HEAD)
TAG=$(git rev-parse --short=7 "$REV")
ARTDIR=/absolute/repo-external/artifact-dir
ARTNAME="molt-harness-submit-recovery-$TAG.tar"
mkdir -m 700 -p "$ARTDIR"
git archive --format=tar --prefix=molt/ -o "$ARTDIR/$ARTNAME" "$REV"
( cd "$ARTDIR" && sha256sum -- "$ARTNAME" > SHA256SUMS )
( cd "$ARTDIR" && sha256sum --strict -c SHA256SUMS )
test "$(git get-tar-commit-id < "$ARTDIR/$ARTNAME")" = "$REV"
test "$(git archive --format=tar --prefix=molt/ "$REV" | sha256sum | cut -d' ' -f1)" \
  = "$(cut -d' ' -f1 "$ARTDIR/SHA256SUMS")"
```

`SHA256SUMS` contains exactly one basename entry, and `sha256sum --strict -c`
runs from `ARTDIR`. `git get-tar-commit-id` must print `REV`; the archive digest
must equal a freshly regenerated `git archive --format=tar --prefix=molt/
"$REV"` digest. These checks are for the producer or verifier; the recipient
uses the published SHA-256 and the no-checkout block below.

`SHA256SUMS` 只有一行 basename 条目，`sha256sum --strict -c` 在 `ARTDIR` 内运行。
`git get-tar-commit-id` 必须输出 `REV`；tar 摘要必须等于重新生成的
`git archive --format=tar --prefix=molt/ "$REV"` 摘要。这些检查属于制作者或
Verify；接收者使用公开 SHA-256 与下方不需要 checkout 的接收者块。

#### Recipient: verify, extract, build, and run / 接收者：校验、解包、构建并运行

Run this in a clean Bash on an independent, non-privileged Linux x86_64
environment, from the directory that contains only the delivered tar and
`SHA256SUMS`. Do not run the producer block and do not use a source checkout.
Keep both files unchanged while the block runs. Prerequisites: Git (only to read
the tar's embedded commit ID), GNU tar and coreutils (`sha256sum`), awk, uv and
Python 3.12.13, Rust/Cargo (if `cargo` comes from a rustup shim, the block
installs the repository's `stable` toolchain into the isolated `RUSTUP_HOME`),
`jq` and diffutils (`diff`) for the Bash demo, and Node.js for the reader block.
The kernel build also needs a C toolchain: `gcc` or `cc` and `binutils`, or the
distribution's `build-essential` package. On a machine with empty uv and Cargo
caches, the first build fetches the managed Python and locked crates from
approved public sources and needs network access; the demo itself needs no
account or provider.

在独立、无凭据、非特权的 Linux x86_64 环境中，用干净 Bash 在只含已交付 tar 与
`SHA256SUMS` 的目录执行本块。不要运行制作者块，也不要使用源码 checkout；本块运行
期间两个文件保持只读稳定。前置条件：Git（仅用于读取 tar 内嵌提交 ID）、GNU tar 与
coreutils（`sha256sum`）、awk、uv 与 Python 3.12.13、Rust/Cargo（若 `cargo` 来自
rustup shim，本块会在隔离的 `RUSTUP_HOME` 中安装仓库要求的 `stable` 工具链）、
Bash 示例所需的 `jq` 与 diffutils（`diff`），以及 Node reader 所需的 Node.js。
kernel 构建还需要 C 工具链：`gcc` 或 `cc` 与 `binutils`，或发行版提供的
`build-essential` 包。在 uv 与 Cargo 缓存为空的机器上，首次构建会从批准的公开源下载
受管 Python 与锁定 crates，需要网络；示例本身不需要账号或 provider。

```bash
set -euo pipefail
umask 077
unset TAR_OPTIONS
unset molt_demo_cli molt_demo_kernel molt_demo_reader
[[ $(id -u) != 0 ]] || { printf '%s\n' 'Run as a non-root user.' >&2; exit 1; }
export PYTHONDONTWRITEBYTECODE=1

rev=ef730abdff5ec005801f0098f2375fecef7efd94
sha=0498311437199e88f3a70ed0ecad19ee3737bec7223f1c9a245dc97f11903e48
name=molt-harness-submit-recovery-ef730ab.tar
artifact_dir=$(pwd -P)
archive="$artifact_dir/$name"

[[ -f "$archive" && ! -L "$archive" && -f SHA256SUMS && ! -L SHA256SUMS ]]
cmp -s SHA256SUMS <(printf '%s  %s\n' "$sha" "$name")
sha256sum --strict -c SHA256SUMS
actual_rev=$(git get-tar-commit-id < "$archive")
[[ "$actual_rev" == "$rev" ]]

LC_ALL=C tar --quoting-style=escape -tf "$archive" | LC_ALL=C awk '
  $0 == "molt/" { root++ }
  $0 !~ /^molt\// || /\\/ || /\/\// || /(^|\/)\.\.?($|\/)/ { bad=1 }
  /(^|\/)execution-todo\.md($|\/)/ { todo++ }
  seen[$0]++ { bad=1 }
  END { if (NR != 296 || root != 1 || todo || bad) exit 1 }
'
LC_ALL=C tar --quoting-style=escape -tvf "$archive" | LC_ALL=C awk '
  substr($0,1,1) !~ /^[-d]$/ { bad=1 }
  END { if (NR != 296 || bad) exit 1 }
'

# No extraction or build until every archive check above has passed.
work=$(mktemp -d /tmp/molt-trial.XXXXXX)
mkdir -m 700 -- "$work/extract" "$work/build" "$work/home" "$work/tmp"
build="$work/build"
export HOME="$work/home" TMPDIR="$work/tmp"
export XDG_CONFIG_HOME="$HOME/config" XDG_DATA_HOME="$HOME/data"
export XDG_CACHE_HOME="$HOME/cache" XDG_STATE_HOME="$HOME/state"
export XDG_RUNTIME_DIR="$HOME/runtime"
export UV_PROJECT_ENVIRONMENT="$build/venv" UV_CACHE_DIR="$build/uv-cache"
export UV_PYTHON_INSTALL_DIR="$build/python" CARGO_HOME="$build/cargo"
export RUSTUP_HOME="$build/rustup" CARGO_TARGET_DIR="$build/target"
mkdir -m 700 -- "$XDG_CONFIG_HOME" "$XDG_DATA_HOME" "$XDG_CACHE_HOME" \
  "$XDG_STATE_HOME" "$XDG_RUNTIME_DIR"
if command -v rustup >/dev/null 2>&1; then
  rustup toolchain install stable --profile default
fi
tar --no-same-owner --no-same-permissions -C "$work/extract" -xf "$archive"
cd "$work/extract/molt"
uv sync --locked --python 3.12.13
cargo build --locked -p molt-kernel
bash examples/project-workspace.sh "$UV_PROJECT_ENVIRONMENT/bin/molt" \
  "$CARGO_TARGET_DIR/debug/molt-kernel"

molt_demo_cli="$UV_PROJECT_ENVIRONMENT/bin/molt"
molt_demo_kernel="$CARGO_TARGET_DIR/debug/molt-kernel"
molt_demo_reader="$PWD/examples/project-reader.mjs"
printf '%s\n' 'Now run the public end-to-end Node reader block below in this same Bash.'
```

The block stops at the first failed check: it does not extract or build until
the archive checks pass, and it sets `molt_demo_cli`, `molt_demo_kernel` and
`molt_demo_reader` only after the Bash demo exits 0. A failure exits the block
and leaves those three paths unset. It creates fresh `extract`, `build`, `home`
and `tmp` directories under a new temporary root, with private `HOME`, XDG, uv
and Cargo/RUSTUP state; it does not reuse a checkout or an old build. The kernel
uses a Unix socket, so keep `TMPDIR` on a short absolute path (the block sets one
under `/tmp`).

代码块在第一个失败的校验处停止：归档检查全部通过前不解包、不构建；Bash 示例 exit 0
后才设置 `molt_demo_cli`、`molt_demo_kernel` 和 `molt_demo_reader`。任一步失败都会
退出该块并让三个路径保持未赋值。块在新的临时根下创建空的 `extract`、`build`、
`home`、`tmp`，使用私有 `HOME`、XDG、uv 与 Cargo/RUSTUP 状态，不复用 checkout 或
旧构建。kernel 使用 Unix socket，请让 `TMPDIR` 保持为较短的绝对路径（块内设在
`/tmp` 下）。

After the Bash demo exits 0, run the
[Run the reader end to end on synthetic files](#run-the-reader-end-to-end-on-synthetic-files--用合成文件完整跑通读者)
block below in the same Bash. It creates a separate workspace and starts its own
live kernel; do not clone or build again. The Bash demo stops its kernel on
exit, so the reader block must not reuse that stopped server.

Bash 示例 exit 0 后，在同一个 Bash 中继续运行下文的
[Run the reader end to end on synthetic files](#run-the-reader-end-to-end-on-synthetic-files--用合成文件完整跑通读者)
代码块。它会创建另一个工作区并自启 live kernel；不要再次 clone 或构建。Bash 示例
退出时会停止 kernel，reader 块不能复用那个已停止的服务。

The expected results are: the old reader sees `full` and `Write a full report`;
after rollback the new reader sees `short` and `Write a summary`; the audit
result carries `Use the full report format`. The reader's `snapshot` equals the
saved snapshot, and it calls `read-tree` once.

期望结果：旧读者读到 `full` 与 `Write a full report`；回退后新读者读到 `short` 与
`Write a summary`；审计结果包含 `Use the full report format`。reader 的 `snapshot`
等于保存时的快照 ID，且只调用一次 `read-tree`。

## Connect your own reader / 接入自己的读者

List the relative paths of your config, prompts, or tool definitions in the
project's `files` array. After a save, run
`molt project --config project.json read-tree` once when the job starts. Pass
the resulting `tree` path to the job and record `snapshot` with the job result.
Keep reading from that tree for the entire run.
[Project CLI guide](version-cli.md#项目级-cli)

在项目配置的 `files` 中列出配置、提示词或工具定义的相对路径。提交后，每个作业启动时
调用一次 `read-tree`，把返回的 `tree` 传给作业，并将 `snapshot` 和结果一并保存。
同一次运行始终使用这一棵树。[项目级 CLI 手册](version-cli.md#项目级-cli)

### Use a Node.js reader / 接入 Node.js 作业

The CLI contract also works from Node.js without a Molt package dependency.
Start your project's kernel and save a version before running the reader.
Pass your Molt executable, project config and the UTF-8 files you want to read.
Choose the reader command that matches where you got the example (`examples/`
in the source checkout, `share/molt/examples/` in the extracted bundle, or
`/usr/share/molt/examples/` with an installed native candidate that includes it).

先启动项目的 kernel 并保存一个版本，再传入 Molt 可执行文件、项目配置和要读取的 UTF-8
文件。按来源选择 reader 命令，源码用 `examples/`，解包后的 bundle 用
`share/molt/examples/`，含示例的原生候选包用 `/usr/share/molt/examples/`。

```bash
# From the source checkout / 在源码目录运行
node examples/project-reader.mjs /path/to/molt ./project.json settings.json prompt.txt

# From the extracted bundle / 在解包后的 bundle 目录运行
node share/molt/examples/project-reader.mjs /path/to/molt ./project.json settings.json prompt.txt

# From an installed native candidate / 使用已安装的原生候选包
node /usr/share/molt/examples/project-reader.mjs /usr/bin/molt ./project.json settings.json prompt.txt
```

Replace the executable, config path and file names with those for your project.
The quickstart stops its demo kernel when it exits.
请替换为自己项目的可执行文件、配置路径和受管文件名。快速开始示例退出时会停止演示 kernel。

#### Run the reader end to end on synthetic files / 用合成文件完整跑通读者

The demo blocks above stop their kernel on exit. Each block clears
`molt_demo_cli`, `molt_demo_kernel` and `molt_demo_reader` when it starts and
sets them only after every step succeeds, so a failed run stops at that step,
reports a non-zero status and leaves the three paths unset. Run one demo block
first, wait for it to exit, then paste the block below in the same shell. The
new workspace and its kernel live in a fresh temporary directory; the earlier
demo and any real project are not touched.

上方示例退出时会停止各自 kernel。每个代码块开始时清空 `molt_demo_cli`、
`molt_demo_kernel` 和 `molt_demo_reader`，仅在每一步都成功后才写入，因此失败会停在
该步、返回非零并让三个路径保持未赋值。先在同一 shell 中运行其中一个示例并等它退出，
再粘贴下面的代码块。新工作区与 kernel 位于新的临时目录，不重启或清理之前的示例，也
不接触真实项目。

```bash
(
  set -eo pipefail
  export PYTHONDONTWRITEBYTECODE=1

  molt=${molt_demo_cli:-}
  kernel=${molt_demo_kernel:-}
  reader=${molt_demo_reader:-}
  if [[ -z $molt || -z $kernel || -z $reader ]] \
    || [[ ! -x $molt || ! -x $kernel || ! -r $reader ]]; then
    printf 'Demo paths are missing or unreadable; re-run the demo block above\n' >&2
    printf 'in this shell and let it finish, then paste this block again.\n' >&2
    exit 1
  fi

  demo=$(mktemp -d /tmp/molt-reader.XXXXXX)
  demo=$(realpath -e -- "$demo")
  printf 'Reader demo directory: %s\n' "$demo"

  v() { "$molt" version --workspace "$demo/w" "$@"; }
  p() { "$molt" project --config "$demo/project.json" "$@"; }

  kernel_pid=
  cleanup() {
    if [[ -n $kernel_pid ]]; then
      kill "$kernel_pid" 2>/dev/null || true
      wait "$kernel_pid" 2>/dev/null || true
    fi
    if [[ -S $demo/w/state/kernel.sock ]]; then
      unlink "$demo/w/state/kernel.sock"
    fi
  }
  trap cleanup EXIT
  trap 'exit 130' INT
  trap 'exit 143' TERM

  if ! v init --kernel "$kernel" --synthetic 2>"$demo/init.err"; then
    printf 'Reader demo initialization failed. See %s/init.err\n' "$demo" >&2
    exit 1
  fi
  "$molt" version --workspace "$demo/w" serve --kernel "$kernel" \
    >"$demo/kernel.log" 2>&1 &
  kernel_pid=$!

  ready=0
  for attempt in {1..100}; do
    if v status >"$demo/status.json" 2>"$demo/status.err"; then
      ready=1
      break
    fi
    kill -0 "$kernel_pid" 2>/dev/null || break
    sleep .05
  done
  if (( ! ready )); then
    printf 'Reader demo did not start. See %s/kernel.log and %s/status.err\n' "$demo" "$demo" >&2
    exit 1
  fi

  mkdir -m 700 "$demo/edit" "$demo/exports"
  cat >"$demo/project.json" <<'JSON'
{"workspace":"w","edits":"edit","exports":"exports","files":["settings.json","prompt.txt"]}
JSON

  edit=$(p begin | jq -er '.edit')
  printf '%s\n' '{"mode":"short"}' >"$edit/settings.json"
  printf '%s\n' 'Write a summary' >"$edit/prompt.txt"
  p save --reason 'Save a short baseline' >"$demo/saved.json"

  node "$reader" "$molt" "$demo/project.json" settings.json prompt.txt \
    >"$demo/reader.json"
  jq -e '.snapshot and .tree and .files' "$demo/reader.json" >/dev/null
  jq -jr '.files["settings.json"], .files["prompt.txt"]' "$demo/reader.json"
)
```

The block prints `Reader demo directory:` first, `init` prints its own status
line in between, and the last two lines are the file contents the reader
returned. `init.err` records initialization diagnostics before the kernel
starts, `kernel.log` holds the foreground kernel server output, and
`status.err` holds the last readiness probe error; any of them may be empty
when that step succeeded. The expected tail of the output is:

```
Reader demo directory: /tmp/molt-reader.<random>
{"mode":"short"}
Write a summary
```

`reader.json` in that directory holds the full result: `snapshot` is the saved
snapshot ID, `tree` is the absolute path of the fixed export tree (unrelated to
the retention `pinned` flag), and `files` maps each requested relative path to
its UTF-8 text, including the newline written by `printf`:

```json
{
  "snapshot": "<snapshot ID>",
  "tree": "<absolute fixed export tree path>",
  "files": {
    "settings.json": "{\"mode\":\"short\"}\n",
    "prompt.txt": "Write a summary\n"
  }
}
```

Any failing command stops the block. On success, failure, `Ctrl-C` or `TERM`,
the trap stops only the kernel this block started and removes its socket; the
earlier demos and any real project stay untouched. The temporary directory is
kept for inspection (`init.err`, `kernel.log`, `status.err`, `saved.json`,
`reader.json`); delete it by hand when done.

代码块先打印 `Reader demo directory:`，`init` 在中间打印自己的状态行，最后两行是读者
读回的文件内容。`init.err` 记录 kernel 启动前的初始化诊断，`kernel.log` 保存前台 kernel
服务输出，`status.err` 保存最后一次就绪探测的错误；对应步骤成功时这些文件可能为空。
`reader.json` 保存完整结果：`snapshot` 为快照 ID，`tree` 为固定导出树的
绝对路径（与 retention `pinned` 字段无关），`files` 把每个请求的相对路径映射到其 UTF-8 文本
（含 `printf` 写入的换行）。任何一步失败都会停止该代码块；无论成功、失败、`Ctrl-C` 还是 `TERM`，trap 只
停止本代码块启动的 kernel 并移除其 socket，之前的示例与真实项目不受影响。临时目录
保留供查看（`init.err`、`kernel.log`、`status.err`、`saved.json`、`reader.json`），看完请手工删除。

An application can import the function and parse its own file formats.
应用可以导入函数并按自己的格式解析文件。

```js
import { readPinnedProject } from "./examples/project-reader.mjs";

const pin = readPinnedProject(process.env.MOLT_BIN, "./project.json");
const settings = JSON.parse(pin.files["settings.json"]);
startJob({ settings, instructions: pin.files["prompt.txt"], snapshot: pin.snapshot });
```

The example calls `read-tree` once, reads the selected paths from the
`project.json` file list and returns the snapshot ID with the contents.
Store that ID with the job record.

示例只调用一次 `read-tree`，从固定目录读取 `project.json` 清单中选定的路径。
返回的快照 ID 可随作业结果保存。

If a save is interrupted and the result is unknown, run
`molt project --config project.json recover` to query or recover the original
request. Rollback switches the active local snapshot. External side effects
follow the external system's own recovery process.
[Recovery guide](version-cli.md#断线查询与恢复)

提交中断且结果未知时，先运行 `recover` 查询或恢复原请求。回退切换本地活动快照，
外部操作的恢复由外部系统处理。[断线查询与恢复](version-cli.md#断线查询与恢复)

Share what worked, where you got stuck, and the version you tried.
[Independent trial template](independent-trial.md) · [Issues](https://github.com/FeiSaMa/molt/issues)
