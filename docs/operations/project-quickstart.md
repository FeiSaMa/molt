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

For an independent trial, deliver one tar built from an authorized clean
commit (`REV`), with an adjacent `SHA256SUMS` file. Keep both outside the
repository checkout. This archive section is the public erratum for the trial
materials; recipients do not need access to a private evidence directory.

独立试用交付一个由已授权的干净提交（`REV`）构建的 tar，并附上相邻的 `SHA256SUMS`。
两者都放在仓库 checkout 之外。此 archive 段是试用材料的公开勘误；接收者不需要访问
私有证据目录。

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

The block below remains the online, empty-cache source-archive path. For a
separately supplied and verified S1 offline kit, follow the maintainer-provided
`offline-receiver.md` procedure instead; do not mix the two paths.

Run this in a clean, dedicated Bash as a non-root user on Linux x86_64. Paste
it in the shell that will run the Node reader, from a directory containing only
the delivered tar and `SHA256SUMS`. A failed check exits that shell. Do not run
the producer block or use a checkout; keep both delivered files unchanged while
the block runs. The block checks integrity against the supplied checksum. It
does not authenticate the origin of either file; trust the delivery channel for
`SHA256SUMS` before building or running code from the tar.

Prerequisites: GNU tar and coreutils (`sha256sum`), awk, diffutils (`cmp` and
`diff`), uv and Python 3.12.13, Rust/Cargo, `jq`, and Node.js for the reader.
The kernel build needs a C toolchain (`gcc` or `cc` and `binutils`, or the
distribution's `build-essential` package). If rustup is installed, the block
installs the repository's `stable` toolchain into an isolated `RUSTUP_HOME`.
With empty caches, the first build needs network access to approved public
sources for managed Python, locked dependencies, and any toolchain download.
The demo itself needs no account or provider.

在 Linux x86_64 上以非 root 用户打开专用的干净 Bash。在只含已交付 tar 与
`SHA256SUMS` 的目录粘贴本块，并用同一个 Bash 运行后续 Node reader。校验失败会退出
该 shell。不要运行制作者块，不要使用源码 checkout；运行期间不要改动两个交付文件。
本块只确认 tar 与收到的校验和一致，不验证文件来源。构建或运行归档里的代码之前，
须确认 `SHA256SUMS` 来自可信的交付渠道。

前置条件：GNU tar 与 coreutils（`sha256sum`）、awk、diffutils（`cmp` 和 `diff`）、
uv 与 Python 3.12.13、Rust/Cargo、`jq`，以及 reader 所需的 Node.js。kernel 构建还需
C 工具链（`gcc` 或 `cc` 与 `binutils`，或发行版的 `build-essential` 包）。如已安装
rustup，本块会在隔离的 `RUSTUP_HOME` 中安装仓库要求的 `stable` 工具链。缓存为空时，
首次构建需联网从批准的公开源下载受管 Python、锁定依赖及所需工具链；示例本身不需要
账号或 provider。

```bash
unset molt_demo_cli molt_demo_kernel molt_demo_reader
set -euo pipefail
umask 077
unset TAR_OPTIONS
shopt -u nocasematch
export LC_ALL=C PYTHONDONTWRITEBYTECODE=1

reject() { printf '%s\n' "$1" >&2; exit 1; }
uid=$(id -u) || reject 'Could not identify the current user.'
[[ $uid != 0 ]] || reject 'Run as a non-root user.'

entry='^([0-9a-f]{64})  ([A-Za-z0-9][A-Za-z0-9._-]*\.tar)$'
[[ -f SHA256SUMS && ! -L SHA256SUMS ]] || reject 'Missing regular SHA256SUMS file.'
IFS= read -r checksum < SHA256SUMS && [[ $checksum =~ $entry ]] ||
  reject 'Expected one canonical SHA256SUMS entry.'
sha=${BASH_REMATCH[1]}
name=${BASH_REMATCH[2]}
cmp -s -- SHA256SUMS <(printf '%s  %s\n' "$sha" "$name") ||
  reject 'Expected exactly one newline-terminated SHA256SUMS entry.'
[[ -f $name && ! -L $name ]] || reject 'Missing regular tar file named in SHA256SUMS.'

work=$(mktemp -d /tmp/molt-trial.XXXXXX) || reject 'Could not create a private work directory.'
copy="$work/archive.tar"
cp -- "./$name" "$copy" && chmod 400 -- "$copy" || reject 'Could not make a private archive copy.'
exec {fd}< "$copy" || reject 'Could not open the private archive.'
unlink -- "$copy" || reject 'Could not unlink the private archive copy.'
held="/proc/self/fd/$fd"

# Opening this path afresh starts at byte zero of the same inode on every pass.
check_hash() {
  local actual
  actual=$(sha256sum -- "$held") && [[ ${actual%% *} == "$sha" ]] ||
    reject 'Archive SHA-256 does not match SHA256SUMS.'
}
check_hash

members=$(
  LC_ALL=C TZ=UTC0 tar --absolute-names --numeric-owner --quoting-style=escape \
    -tvf "$held" 2>"$work/tar-list.err" |
    LC_ALL=C awk '
      # Require an unambiguous metadata prefix and unescaped portable names.
      $0 !~ /^[-d][-rwxstST]{9} [0-9]+\/[0-9]+ +[0-9]+ [0-9]{4}-[0-9]{2}-[0-9]{2} [0-9]{2}:[0-9]{2} molt\/[A-Za-z0-9._\/-]*$/ {
        bad=1; exit 1
      }
      {
        type=substr($0,1,1)
        path=$NF
        if (path == "molt/" && type == "d") root++
        if (path ~ /\/\// || path ~ /(^|\/)(\.|\.\.|\.git|execution-todo\.md)(\/|$)/ ||
            (type == "-" && path ~ /\/$/)) { bad=1; exit 1 }
        sub(/\/$/, "", path)
        if (path in types) { bad=1; exit 1 }
        types[path]=type
      }
      END {
        if (bad || root != 1) exit 1
        for (path in types) {
          parent=path
          while (sub(/\/[^/]+$/, "", parent))
            if (parent in types && types[parent] == "-") exit 1
        }
        print NR
      }
    '
) || reject 'Archive listing is unreadable or has unsafe members.'
[[ ! -s $work/tar-list.err ]] || reject 'GNU tar reported a diagnostic while listing the archive.'
printf 'Validated archive members: %s\n' "$members"

mkdir -m 700 -- "$work/extract" "$work/build" "$work/home" "$work/tmp"
check_hash
tar --no-same-owner --no-same-permissions -C "$work/extract" -xf "$held" ||
  reject 'Archive extraction failed.'
check_hash
exec {fd}<&-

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

The block makes a private read-only copy, opens it, and removes its name. It
hashes the held inode before reading it as a tar, then lists effective member
names and types, including any names supplied by archive extensions. The list
must contain exactly one `molt/` root directory. It permits only ordinary files
and directories, with unescaped names made of ASCII letters, digits, dots,
underscores, hyphens and single `/` path separators. It rejects duplicate paths
(including after removing a directory's trailing `/`), the components `.`,
`..`, `.git` and `execution-todo.md`, and any file that is also a parent path.
It prints the measured member count, rechecks the checksum before extracting
with normal GNU tar path protections, and checks it again before building.

The first failed check stops the run; an unsafe archive or invalid checksum
fails with exit 1 before extraction. The handoff paths are cleared in the owning
shell and are set only after the Bash demo succeeds. The block builds with
fresh private HOME, XDG, uv, Cargo and rustup state and does not reuse a checkout
or a previous build. Keep `TMPDIR` short for the Unix socket (the block sets a
private path under `/tmp`).

本块创建私有只读副本，打开后解除它的目录条目。先校验所持 inode 的摘要，再读取 tar
并列举实际使用的成员名和类型，包括归档扩展提供的名称。成员必须恰有一个 `molt/`
根目录；只允许普通文件与目录，且名称不含转义，仅使用 ASCII 字母、数字、点、下划线、
连字符和单个 `/` 路径分隔符。拒绝路径重复（包括目录去掉末尾 `/` 后的重复）、含
`.`、`..`、`.git` 或 `execution-todo.md` 的路径，以及用文件作为父路径的条目。块会
打印实测成员数，解包前复验摘要并保留 GNU tar 的常规路径保护，构建前再次复验。

首个校验失败即停止；归档不安全或校验和无效时，在解包前以状态码 1 退出。本块在
当前 shell 中先取消三个交接变量的赋值，仅在 Bash 示例成功后才设置。构建使用全新的
私有 HOME、XDG、uv、Cargo 和 rustup 状态，不复用 checkout 或旧构建。kernel 使用
Unix socket，请保持 `TMPDIR` 为较短的路径（块内使用 `/tmp` 下的私有路径）。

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
