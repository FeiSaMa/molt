# M3 receiver with a prepared offline kit (S1)

The offline receiver installs a supplied local Molt wheel and compiles the
Rust kernel from supplied source and vendored crates. It does **not** perform
an offline `uv sync --locked`. The separate online source-archive workflow in
`project-quickstart.md` is unchanged. Only run an offline trial with a verified
kit for an explicitly authorized revision. No such candidate is recorded here.

## What the maintainer supplies

- One `receiver-offline.bash` bootstrap and a separate kit directory, on local
  storage. No checkout, Python build backend, registry, npm install, dev
  dependencies, prebuilt kernel or private evidence directory is needed.
- Through an already trusted channel, the full authorized Git revision and the
  expected lowercase SHA-256 of **both** the bootstrap and `MANIFEST.sha256`.
  A checksum learned only from the delivered bytes does not authenticate them.
- The S1 prerequisites and the procedure below. If any check fails, retain the
  stage diagnostic and ask the maintainer; do not override a digest, reuse a
  partially extracted work directory or retry online as an offline trial.

## Supported receiver: S1 only

Non-root Linux x86_64, glibc **2.44**, OS-direct `/usr/bin` tools uv **0.13.13**,
Cargo and rustc **1.100.1** (not rustup proxies), Node **26.14.0**, GNU tar **1.35**.
Rust host and target: `x86_64-unknown-linux-gnu`. Provide a working native GCC/cc,
GNU linker/binutils, GNU coreutils, GNU gzip (`/usr/bin/gzip`, for the CPython
and vendor archives), Bash, awk, jq and diffutils. Their versions are recorded,
not patch-pinned. The kit supplies GNU CPython **3.12.13**; do not supply a host
Python. Other profiles are not currently supported.

Run in a clean isolated environment with no egress or host-service channels.
Only the named system tools, their OS runtime/SDK inputs, minimal process/device
interfaces and authenticated delivery may be visible, other than fresh output.
Exclude host Python, Molt/kernel, user/host package caches and registries,
tool overrides, checkout/project state, credentials, proxies and agent sockets.
Pass only standard I/O (stdin can be `/dev/null`), and use a clean shell. The
command clears environment overrides and creates fresh caches, but is **not** a
mount/network sandbox. The maintainer must supply the qualifying S1 environment;
`env -i` or a network namespace alone does not demonstrate clean inputs.

## Start

Set `BOOT` and `KIT` to absolute local paths and `WORK` to a **new**, short
absolute path in a private, existing, repo-external parent (e.g. `/out/w` in the
sandbox). `WORK` must be at most 52 characters for Unix sockets, use only
ASCII letters, digits, `.`, `_`, `-`, and `/`, and not overlap the kit. Set
`BOOT_SHA256` and `MANIFEST_SHA256` from the trusted handoff. Run this one command:

<!-- offline-start:begin -->
```bash
/usr/bin/env -i PATH=/usr/bin:/bin /usr/bin/bash --noprofile --norc -c '
  set -euo pipefail
  umask 077
  [[ $2 =~ ^[0-9a-f]{64}$ && -f $1 && ! -L $1 ]]
  launch=$(mktemp /tmp/molt-boot.XXXXXX)
  trap "unlink -- \"$launch\"" EXIT
  install -m 0400 -- "$1" "$launch"
  exec 9<"$launch"
  unlink -- "$launch"
  trap - EXIT
  printf "%s  /proc/self/fd/9\n" "$2" | sha256sum --strict -c -
  exec /usr/bin/bash --noprofile --norc /proc/self/fd/9 "$3" "$4" "$5"
' molt-offline "$BOOT" "$BOOT_SHA256" "$KIT" "$WORK" "$MANIFEST_SHA256" </dev/null
```
<!-- offline-start:end -->

Expect bootstrap checksum `OK`, `A OK`, `S1 OK`, all three `B:* OK` before any
extraction, `C OK`, a locked-crate count, installed wheel origin under
`WORK/venv`, a compiled kernel, `Bash OK`, a separate Node kernel start and
stop, then `Node OK` and `WORK/SUCCESS`. The synthetic receipt identifies
revision, manifest and profile; compare its revision to the handoff. Inspect
`WORK/tmp/molt-demo.*/{a,b,pinned-a,pinned-b,audit-b}.json`, old/new job text and
kernel log; the old job is `full` / `Write a full report`, the post-rollback
job `short` / `Write a summary`. `WORK/node/reader.json` should match the
snapshot in `WORK/node/saved.json` and return the short job. Any nonzero exit
means there is no final receipt; partial private output may help with
diagnosing failures. Both kernels and their owned sockets must be
cleaned before the runner tears down the environment.

## Independent evidence (maintainer/Verify)

Use the exact start command and exact candidate, outside the checkout and with
OS-only S1 tool/runtime/SDK inventory (or equivalent full-run access evidence),
fresh homes/caches, a separate no-egress namespace and no inherited service
channels. Record command/cwd, identity, non-root uid, versions, mounts or access
trace, route/connection observations and before/after filesystem snapshots.
Snapshots describe writes, not reads. Check real Bash and Node outputs, the
single Node `read-tree` invocation and both kernel/socket lifetimes before
teardown. Preserve stage logs, including separate bootstrap/manifest
authentication, inventory and payload failures.

For the warm-cache negative, first prove an external disposable cache can
satisfy an exact required locked crate/version/checksum without replacement;
keep it populated outside. Remove that crate from a disposable vendor archive,
recompute the vendor and manifest digests and supply that test manifest hash.
Show the real control cache sentinel is absent inside, and record the explicit
missing-locked-input failure (not a hash rejection), no demos or receipt,
and unchanged control cache. Separately, inject a Node reader failure only after
real Bash success and the separate Node kernel is ready; retain a supervisor
inside the sandbox to observe nonzero exit, absent receipt and both kernels
and sockets cleaned before teardown. Use test-only instrumentation, not a
production bypass. Missing isolation or missing candidate evidence is **BLOCKED**.

## Independent participant feedback

- Participant:
- Date and profile:
- Authorized revision and kit identity:
- Result / failed stage:
- Needed maintainer intervention:
- Feedback:
