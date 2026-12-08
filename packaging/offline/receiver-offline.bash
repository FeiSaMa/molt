#!/usr/bin/bash
# Standalone, authenticated bootstrap. Only prepare-kit.sh renders the pin below.
set -euo pipefail
# The launch already opened the checked script; do not inherit its extra fd.
exec 9<&-
shopt -s nullglob dotglob globstar
shopt -u nocasematch
umask 077
export LC_ALL=C TZ=UTC0 PYTHONDONTWRITEBYTECODE=1
PATH=/usr/bin:/bin
export PATH

python_sha='@AUTHENTICATED_CPYTHON_SHA256@'
hex='[0-9a-f]{64}'
stage=arguments
reject() { printf '%s: %s\n' "$stage" "$*" >&2; exit 1; }
trap 'printf "%s: command failed (exit %s)\n" "$stage" "$?" >&2' ERR
hash_is() {
  local actual
  actual=$(sha256sum < "$1") && [[ ${actual%% *} == "$2" ]]
}

(( $# == 3 || $# == 4 )) || reject 'usage: receiver-offline.bash KIT NEW_WORK MANIFEST_SHA256 [--verify-only]'
[[ ${4-} == '' || $4 == --verify-only ]] || reject 'invalid mode'
[[ $3 =~ ^$hex$ ]] || reject 'expected a lowercase manifest SHA-256 from the trusted handoff'
(( EUID != 0 )) || reject 'run as non-root'
kit=$(realpath -e -- "$1") || reject 'kit is absent'
work=$(realpath -m -- "$2")
[[ -d $kit && $work =~ ^/[A-Za-z0-9._/-]+$ && ${#work} -le 52 &&
   $work != "$kit" && $work != "$kit/"* && $kit != "$work/"* ]] || reject 'use separate kit and short absolute work paths'
mkdir -m 700 -- "$work" || reject 'work must be new, with an existing parent'
mkdir -- "$work/input" "$work/home" "$work/tmp" "$work/build" "$work/cargo" "$work/cache" \
  "$work/config" "$work/data" "$work/run" "$work/uv" "$work/uv-python" "$work/rustup"
cd -- "$work/build"
export HOME="$work/home" TMPDIR="$work/tmp" XDG_CONFIG_HOME="$work/config" XDG_CACHE_HOME="$work/cache"
export XDG_DATA_HOME="$work/data" XDG_RUNTIME_DIR="$work/run" XDG_STATE_HOME="$work/home"
export UV_CACHE_DIR="$work/uv" UV_PYTHON_INSTALL_DIR="$work/uv-python" UV_PYTHON_DOWNLOADS=never
export CARGO_HOME="$work/cargo" RUSTUP_HOME="$work/rustup" CARGO_NET_OFFLINE=true
export CC=/usr/bin/cc RUSTC=/usr/bin/rustc CARGO_TARGET_X86_64_UNKNOWN_LINUX_GNU_LINKER=/usr/bin/cc

# A: no payload parsing except manifest data. No delivery path used after A.
snapshot() {
  local src=$1 dest=$2
  [[ -f $src && ! -L $src ]] && cp -P -- "$src" "$dest" &&
    [[ -f $dest && ! -L $dest ]] && chmod 400 -- "$dest"
}
input=$work/input
stage=A:manifest-auth
snapshot "$kit/MANIFEST.sha256" "$input/MANIFEST.sha256" || reject 'missing regular manifest'
hash_is "$input/MANIFEST.sha256" "$3" || reject 'manifest does not match trusted handoff'
printf '%s OK\n' "$stage"
stage=A:inventory
source_leaf='molt-harness-submit-recovery-[0-9a-f]{7}\.tar'
wheel_leaf='molt-[0-9][A-Za-z0-9_.]*-py3-none-any\.whl'
manifest_line="^($hex)  ([A-Za-z0-9][A-Za-z0-9._-]*)$"
declare -A digest=()
source= wheel= previous= canonical=
while IFS= read -r line; do
  [[ $line =~ $manifest_line ]] || reject 'noncanonical inventory entry'
  sha=${BASH_REMATCH[1]} name=${BASH_REMATCH[2]}
  [[ $previous < $name ]] || reject 'unsorted or duplicate inventory entry'
  previous=$name
  case $name in
    SHA256SUMS|KIT-IDENTITY|cpython.tar.gz|vendor.tar.gz) ;;
    *)
      if [[ $name =~ ^$source_leaf$ && -z $source ]]; then source=$name
      elif [[ $name =~ ^$wheel_leaf$ && -z $wheel ]]; then wheel=$name
      else reject 'unexpected inventory entry'; fi ;;
  esac
  digest[$name]=$sha
  canonical+="$line"$'\n'
done < "$input/MANIFEST.sha256"
[[ ${#digest[@]} == 6 && -n $source && -n $wheel ]] &&
  cmp -s -- "$input/MANIFEST.sha256" <(printf '%s' "$canonical") || reject 'incomplete or noncanonical inventory'
entries=("$kit"/*)
[[ ${#entries[@]} == 7 ]] || reject 'delivery inventory differs from manifest'
for name in "${!digest[@]}"; do
  snapshot "$kit/$name" "$input/$name" || reject "missing or unsafe payload: $name"
done
stage=A:payload-auth
for name in "${!digest[@]}"; do
  hash_is "$input/$name" "${digest[$name]}" || reject "payload digest mismatch: $name"
done
printf 'A OK\n'

stage=S1
profile() {
  local tool info host elf dir
  [[ $(command -v gzip) == /usr/bin/gzip && -x /usr/bin/gzip ]] || reject 'missing OS tool: gzip (required for CPython and vendor archives)'
  for tool in bash awk jq diff tar uv cargo rustc node cc gcc ld as ar getconf uname \
    id realpath readlink mkdir mktemp cmp cp chmod sha256sum cat stat unlink sleep mv sort; do
    [[ -x /usr/bin/$tool ]] || reject "missing OS tool: $tool"
  done
  [[ $(uname -s -m) == 'Linux x86_64' && $(getconf GNU_LIBC_VERSION) == 'glibc 2.44' ]] || reject 'expected Linux x86_64 with glibc 2.44'
  for tool in uv cargo rustc; do
    host=$(realpath -e -- "/usr/bin/$tool")
    IFS= read -r -n4 elf < "$host"
    [[ $elf == $'\x7fELF' && $host == "/usr/bin/$tool" && ! $host -ef /usr/bin/rustup ]] || reject "not an OS-direct binary: $tool"
  done
  # Do not even invoke a purported direct tool from a directory governed by
  # ambient Cargo config or a rustup toolchain file. The source tree is separate.
  dir=$PWD
  while :; do
    for tool in .cargo rust-toolchain rust-toolchain.toml; do
      [[ ! -e $dir/$tool && ! -L $dir/$tool ]] || reject "ambient tool override in a work ancestor: $tool"
    done
    [[ $dir == / ]] && break
    dir=${dir%/*}; dir=${dir:-/}
  done
  info=$(rustc -vV) || reject 'cannot run direct rustc'
  [[ $'\n'$info$'\n' == *$'\nhost: x86_64-unknown-linux-gnu\n'* ]] || reject 'wrong Rust host target'
  [[ $(uv --version) == 'uv 0.13.13 '* ]] || reject 'wrong uv version'
  [[ $(cargo --version) == 'cargo 1.100.1 '* ]] || reject 'wrong Cargo version'
  [[ $(rustc --version) == 'rustc 1.100.1 '* ]] || reject 'wrong rustc version'
  [[ $(node --version) == v26.14.0 ]] || reject 'wrong Node version'
  info=$(tar --version)
  [[ ${info%%$'\n'*} == 'tar (GNU tar) 1.35' ]] || reject 'wrong GNU tar version'
  [[ $(cc -dumpmachine) == x86_64-*-linux-gnu ]] || reject 'expected native x86_64 GNU cc'
  [[ -x $(cc -print-prog-name=cc1) && -r $(cc -print-file-name=crt1.o) && -d $(rustc --print target-libdir --target x86_64-unknown-linux-gnu) ]] || reject 'missing native linker startup or Rust target files'
  for tool in cc gcc ld as ar cp; do
    info=$("$tool" --version) || reject "cannot get version: $tool"
    [[ ${info%%$'\n'*} == *GNU* || ( $tool == cc || $tool == gcc ) && $info == *'(GCC)'* ]] || reject "expected GNU tool: $tool"
  done
  for tool in bash awk jq diff cc gcc ld as ar cp uv cargo rustc node tar gzip; do
    info=$("$tool" --version) || reject "cannot get version: $tool"
    printf 'S1 %s: %s\n' "$tool" "${info%%$'\n'*}"
  done
}
profile
printf 'S1 OK\n'

# Use tar's stdin mode so a raw source tar cannot auto-select a decompressor.
# The only compressed inputs are the two gzip archives; choose gzip explicitly.
kit_tar() {
  local kind=$1 file=$2
  local -a compression=()
  shift 2
  case $kind in
    source) ;;
    python|vendor) compression=(--gzip) ;;
    *) return 2 ;;
  esac
  tar "${compression[@]}" --file=- "$@" < "$file"
}

# B: GNU tar reports effective names (including PAX and long-name overrides).
# Compare a strict portable grammar rather than splitting on the last field.
list_archive() {
  local file=$1 root=$2 kind=$3
  kit_tar "$kind" "$file" --absolute-names --numeric-owner --quoting-style=escape -tv 2>"$work/$kind.list.err" |
    awk -v root="$root" -v kind="$kind" '
      function fail() { bad=1; exit 1 }
      # Lexically resolve a relative link, never popping the extraction root.
      # The second pass requires an ordinary archived file at the endpoint
      # and ordinary directories at intermediate traversal points.
      function resolve(path, target,    base, parts, n, i, step, nextpath) {
        base=path; sub(/\/[^/]+$/, "", base)
        n=split(target, parts, "/")
        for (i=1; i<=n; i++) {
          step=parts[i]
          if (step == "..") {
            if (base == root) fail()
            sub(/\/[^/]+$/, "", base)
          } else {
            if (step == "." || step == "") fail()
            nextpath=base "/" step
            if (i < n && types[nextpath] != "d" && !(nextpath in implicit)) fail()
            base=nextpath
          }
        }
        return base
      }
      {
        line=$0
        if (!sub(/^[-dl][-rwx]{9} [0-9]+\/[0-9]+ +/, "", line)) fail()
        size=line; if (!sub(/ .*/, "", size) || size !~ /^[0-9]+$/) fail()
        if (!sub(/^[0-9]+ [0-9]{4}-[0-9]{2}-[0-9]{2} [0-9]{2}:[0-9]{2} /, "", line)) fail()
        type=substr($0,1,1); target=""
        if (type == "l") {
          if (kind != "python" || split(line, link, " -> ") != 2) fail()
          line=link[1]; target=link[2]
          if (target !~ /^[A-Za-z0-9_+.@-]+(\/[A-Za-z0-9_+.@-]+)*$/ || line == root) fail()
        }
        if (type != "d" && line ~ /\/$/) fail()
        sub(/\/$/, "", line)
        if (line != root && index(line, root "/") != 1) fail()
        if (line !~ /^[A-Za-z0-9_+.@\/-]+$/ || line ~ /\/\// ||
            line ~ /(^|\/)(\.|\.\.)(\/|$)/ ||
            (kind == "source" && (line !~ /^[A-Za-z0-9._\/-]+$/ ||
              line ~ /(^|\/)(\.git|execution-todo\.md)(\/|$)/))) fail()
        if (line in types) fail()
        types[line]=type; count++
        print type "\t" size "\t" line "\t" target
        if (type == "l") links[line]=target
      }
      END {
        if (bad || !count || (root in types && types[root] != "d") ||
            (kind == "source" && types[root] != "d")) exit 1
        for (path in types) {
          parent=path
          while (sub(/\/[^/]+$/, "", parent)) {
            if (parent in types && types[parent] != "d") exit 1
            if (!(parent in types)) implicit[parent]=1
          }
        }
        for (path in links) if (types[resolve(path, links[path])] != "-") exit 1
        for (path in implicit) print "d\t0\t" path "\t"
      }
    ' >"$work/$kind.layout" && [[ ! -s $work/$kind.list.err ]]
}
archive_gate() {
  local name=$1 sha=$2 root=$3 kind=$4
  stage=B:$kind:checksum
  hash_is "$input/$name" "$sha" || reject 'archive checksum mismatch'
  stage=B:$kind:layout
  list_archive "$input/$name" "$root" "$kind" || reject 'inadmissible archive structure (see list diagnostic)'
  printf 'B:%s OK\n' "$kind"
}
stage=B:source:checksum
cmp -s -- "$input/SHA256SUMS" <(printf '%s  %s\n' "${digest[$source]}" "$source") || reject 'adjacent SHA256SUMS does not match the canonical source entry'
archive_gate "$source" "${digest[$source]}" molt source
stage=B:python:checksum
[[ $python_sha =~ ^$hex$ ]] || reject 'upstream CPython pin not authenticated; production prep is blocked'
archive_gate cpython.tar.gz "$python_sha" python python
archive_gate vendor.tar.gz "${digest[vendor.tar.gz]}" vendor vendor

# Stream in member order while keeping each exec well below the S1 ARG_MAX,
# including argv pointer/terminator overhead. LC_ALL=C makes lengths bytes.
stream_files() {
  local -a batch=()
  local path size used=0
  for path; do
    size=$((${#path} + 16))
    if (( used + size > 65536 && used > 0 )); then
      cat -- "${batch[@]}" || return
      batch=()
      used=0
    fi
    batch+=("$path")
    (( used+=size ))
  done
  (( used == 0 )) || cat -- "${batch[@]}"
}

# C: all archive gates above passed. Extract from private files only; check
# topology, types, measured lengths and bytes, including the source recheck.
extract_checked() {
  local name=$1 sha=$2 kind=$3 dest="$work/extract/$3"
  local type size path target actual all seen=0
  local -a regular=()
  stage=C:$kind:extract
  mkdir -- "$dest"
  hash_is "$input/$name" "$sha" || reject 'archive changed before extraction'
  kit_tar "$kind" "$input/$name" --no-same-owner --no-same-permissions --keep-old-files -x -C "$dest" || reject 'archive extraction failed'
  stage=C:$kind:post
  hash_is "$input/$name" "$sha" || reject 'archive changed after extraction'
  # Check parent directories in ancestor-first order before following any
  # extracted path; keep the original member order for the content check.
  awk -F '\t' '$1 == "d" {print $3}' "$work/$kind.layout" | sort > "$work/$kind.dirs"
  while IFS= read -r path; do
    actual=$dest/$path
    [[ ! -L $actual && -d $actual ]] || reject "directory mismatch: $path"
  done < "$work/$kind.dirs"
  while IFS=$'\t' read -r type size path target; do
    (( seen+=1 ))
    actual=$dest/$path
    case $type in
      -) [[ -f $actual && ! -L $actual && $(stat -c %s -- "$actual") == "$size" ]] || reject "file mismatch: $path"
         regular+=("$actual") ;;
      d) ;;
      l) [[ -L $actual ]] && readlink -z -- "$actual" | cmp -s - <(printf '%s\0' "$target") || reject "link mismatch: $path" ;;
    esac
  done < "$work/$kind.layout"
  all=("$dest"/**/*)
  [[ ${#all[@]} == "$seen" && ${#regular[@]} != 0 ]] || reject 'extracted inventory mismatch'
  # tar -xO reads regular bytes in member order without writing. Individual
  # lengths were checked above, so concatenation preserves file boundaries.
  local archived extracted
  archived=$(kit_tar "$kind" "$input/$name" -xO | sha256sum) || reject 'cannot compare archive content'
  extracted=$(stream_files "${regular[@]}" | sha256sum) || reject 'cannot compare extracted content'
  [[ $archived == "$extracted" ]] || reject 'extracted content mismatch'
  printf 'C:%s OK\n' "$kind"
}
mkdir -- "$work/extract"
extract_checked "$source" "${digest[$source]}" source
extract_checked cpython.tar.gz "$python_sha" python
extract_checked vendor.tar.gz "${digest[vendor.tar.gz]}" vendor

stage=C:inputs
src=$work/extract/source/molt
python=$work/extract/python/python/bin/python3.12
vendor=$work/extract/vendor/vendor
for name in Cargo.lock Cargo.toml crates/molt-kernel/Cargo.toml pyproject.toml uv.lock LICENSE \
  examples/project-workspace.sh examples/project-reader.mjs; do
  [[ -f $src/$name && ! -L $src/$name ]] || reject "missing source input: $name"
done
[[ -f $python && ! -L $python && -x $python && -f ${python%/bin/*}/lib/python3.12/os.py ]] || reject 'missing CPython runtime files'
[[ -d $vendor && ! -L $vendor ]] || reject 'missing vendor root'
identity_pattern="^(REV=)([0-9a-f]{40})$"
IFS= read -r line < "$input/KIT-IDENTITY"
[[ $line =~ $identity_pattern ]] || reject 'invalid revision metadata'
rev=${BASH_REMATCH[2]}
[[ $source == "molt-harness-submit-recovery-${rev:0:7}.tar" ]] &&
  cmp -s -- "$input/KIT-IDENTITY" <(printf 'REV=%s\nPROFILE=S1\nCPYTHON_SHA256=%s\nWHEEL=%s\nWHEEL_SHA256=%s\n' \
    "$rev" "$python_sha" "$wheel" "${digest[$wheel]}") &&
  hash_is "$input/$wheel" "${digest[$wheel]}" || reject 'inconsistent source, profile, interpreter or wheel identity'
printf 'C OK\n'

stage=closure
# Prep vendors the unchanged workspace lock, not just the kernel's transitive
# subset. Verify the exact versioned inventory before Cargo can resolve anything.
awk '
  function emit() {
    if (source == "") return
    if (source != "registry+https://github.com/rust-lang/crates.io-index" ||
        name !~ /^[A-Za-z0-9_-]+$/ || version !~ /^[0-9][A-Za-z0-9.+-]*$/ ||
        length(checksum) != 64 || checksum !~ /^[0-9a-f]+$/) { bad=1; return }
    print name "-" version, checksum
  }
  /^\[\[package\]\]$/ { emit(); name=version=source=checksum="" }
  /^(name|version|source|checksum) = "/ {
    split($0, fields, "\"")
    if ($1 == "name") name=fields[2]
    if ($1 == "version") version=fields[2]
    if ($1 == "source") source=fields[2]
    if ($1 == "checksum") checksum=fields[2]
  }
  END { emit(); if (bad) exit 1 }
' "$src/Cargo.lock" > "$work/locked-crates" || reject 'unsupported Cargo.lock source'
count=0
while read -r crate sha; do
  [[ -f $vendor/$crate/Cargo.toml && -f $vendor/$crate/.cargo-checksum.json ]] || reject "missing locked input: $crate ($sha)"
  jq -e --arg sha "$sha" '.package == $sha and (.files | type == "object")' \
    "$vendor/$crate/.cargo-checksum.json" >/dev/null || reject "wrong checksum metadata: $crate"
  (( count+=1 ))
done < "$work/locked-crates"
crates=("$vendor"/*)
[[ $count != 0 && $count == "${#crates[@]}" ]] || reject 'vendor inventory differs from Cargo.lock'
printf 'closure OK (%s registry crates)\n' "$count"
[[ ${4-} != --verify-only ]] || exit 0

stage=install
"$python" -I -B -S -c 'import sys; assert sys.implementation.name == "cpython" and sys.version_info[:3] == (3, 12, 13)'
uv venv --offline --no-config --python "$python" "$work/venv"
uv pip install --offline --no-config --no-index --no-deps --link-mode copy \
  --python "$work/venv/bin/python" "$input/$wheel"
"$work/venv/bin/python" -I -B - "$work/venv" "$python" <<'PY'
import importlib.metadata
import pathlib
import sys
import molt

venv, interpreter = map(pathlib.Path, sys.argv[1:])
assert pathlib.Path(sys.prefix) == venv
assert pathlib.Path(sys._base_executable).resolve() == interpreter.resolve()
assert pathlib.Path(molt.__file__).resolve().is_relative_to(venv)
dist = importlib.metadata.distribution("molt")
assert len([ep for ep in dist.entry_points if ep.group == "console_scripts"
            and ep.name == "molt" and ep.value == "molt.cli:main"]) == 1
print("installed origin:", molt.__file__)
PY
stage=build
cat > "$CARGO_HOME/config.toml" <<EOF_CARGO
[source.crates-io]
replace-with = "kit"
[source.kit]
directory = "$vendor"
EOF_CARGO
lock_before=$(sha256sum < "$src/Cargo.lock")
cargo build --manifest-path "$src/Cargo.toml" --target-dir "$work/build" \
  --target x86_64-unknown-linux-gnu --locked --offline -p molt-kernel
[[ $(sha256sum < "$src/Cargo.lock") == "$lock_before" ]] || reject 'Cargo.lock changed during build'

cli=$work/venv/bin/molt
kernel=$work/build/x86_64-unknown-linux-gnu/debug/molt-kernel
stage=Bash
bash --noprofile --norc "$src/examples/project-workspace.sh" "$cli" "$kernel"
bash_demos=("$TMPDIR"/molt-demo.*)
[[ ${#bash_demos[@]} == 1 && ! -e ${bash_demos[0]}/w/state/kernel.sock ]] || reject 'Bash workspace or cleanup mismatch'
printf 'Bash OK (example finished and owned socket absent)\n'

stage=Node
node_reader() (
  demo=$work/node
  mkdir -- "$demo" "$demo/edit" "$demo/exports"
  socket=$demo/w/state/kernel.sock
  v() { "$cli" version --workspace "$demo/w" "$@"; }
  p() { "$cli" project --config "$demo/project.json" "$@"; }
  pid=
  cleanup() {
    local status=$?
    trap - EXIT
    if [[ -n $pid ]]; then
      kill "$pid" 2>/dev/null || true
      wait "$pid" 2>/dev/null || true
      if [[ -S $socket ]]; then unlink -- "$socket" || exit 1; fi
      [[ ! -e $socket ]] || reject 'owned socket not cleaned'
      printf 'Node kernel stopped: pid=%s socket absent\n' "$pid"
    fi
    exit "$status"
  }
  trap cleanup EXIT
  trap 'exit 130' INT
  trap 'exit 143' TERM
  v init --kernel "$kernel" --synthetic 2>"$demo/init.err"
  "$cli" version --workspace "$demo/w" serve --kernel "$kernel" >"$demo/kernel.log" 2>&1 &
  pid=$!
  ready=0
  for attempt in {1..100}; do
    if v status >"$demo/status.json" 2>"$demo/status.err"; then ready=1; break; fi
    kill -0 "$pid" 2>/dev/null || break
    sleep .05
  done
  (( ready )) || reject 'kernel did not become ready'
  printf 'Node kernel ready: pid=%s socket=%s\n' "$pid" "$socket"
  cat > "$demo/project.json" <<'JSON'
{"workspace":"w","edits":"edit","exports":"exports","files":["settings.json","prompt.txt"]}
JSON
  edit=$(p begin | jq -er '.edit')
  printf '%s\n' '{"mode":"short"}' > "$edit/settings.json"
  printf '%s\n' 'Write a summary' > "$edit/prompt.txt"
  p save --reason 'Save a short baseline' > "$demo/saved.json"
  node "$src/examples/project-reader.mjs" "$cli" "$demo/project.json" settings.json prompt.txt > "$demo/reader.json"
  jq -e --slurpfile saved "$demo/saved.json" '
    (.snapshot | type == "string" and length > 0) and .snapshot == $saved[0].snapshot and
    (.tree | type == "string" and length > 0) and
    (.files["settings.json"] | fromjson | .mode == "short") and
    .files["prompt.txt"] == "Write a summary\n"
  ' "$demo/reader.json" >/dev/null || reject 'reader snapshot or file contents mismatch'
)
node_reader
printf 'Node OK\n'
stage=receipt
printf 'provenance=synthetic\nrev=%s\nmanifest_sha256=%s\nprofile=S1\nBash=ok\nNode=ok\n' "$rev" "$3" > "$work/receipt.tmp"
mv -T -- "$work/receipt.tmp" "$work/SUCCESS"
printf 'Synthetic receiver receipt: %s/SUCCESS\n' "$work"
