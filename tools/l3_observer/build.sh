#!/usr/bin/env bash
# Build the M2 observer prototype outside the repository.
# Usage: build.sh [OUTPUT_DIR]
# vmlinux.h is generated from /sys/kernel/btf/vmlinux into OUTPUT_DIR and is
# never committed to the repository.
set -euo pipefail

here=$(cd "$(dirname "$0")" && pwd)
out=${1:-${MOLT_L3_OBSERVER_BUILD:-/tmp/molt-l3-observer-m2}}
btf=${MOLT_L3_OBSERVER_BTF:-/sys/kernel/btf/vmlinux}
cc=${CC:-cc}

mkdir -p "$out" "$out/synth"

if [ ! -f "$btf" ]; then
    echo "build: kernel BTF not found at $btf" >&2
    exit 1
fi
if [ ! -f "$out/vmlinux.h" ] || [ "$btf" -nt "$out/vmlinux.h" ]; then
    bpftool btf dump file "$btf" format c > "$out/vmlinux.h.tmp"
    mv "$out/vmlinux.h.tmp" "$out/vmlinux.h"
fi

clang -target bpf -O2 -g -D__TARGET_ARCH_x86 -Wno-missing-declarations \
    -I"$out" -I"$here" \
    -c "$here/observer.bpf.c" -o "$out/observer.bpf.o"

"$cc" -O2 -g -Wall -Wextra -std=gnu11 \
    -I"$here" "$here/collector.c" -o "$out/collector" -lbpf -lelf -lz

"$cc" -O2 -g -Wall -Wextra -std=gnu11 \
    "$here/watchdog.c" -o "$out/watchdog"

"$cc" -O2 -g -Wall -Wextra -std=gnu11 -pthread \
    "$here/synth/task.c" -o "$out/synth/task"

# M3a frictionless stream prototype objects/binaries.
clang -target bpf -O2 -g -D__TARGET_ARCH_x86 -Wno-missing-declarations \
    -I"$out" -I"$here" \
    -c "$here/socket.bpf.c" -o "$out/socket.bpf.o"

"$cc" -O2 -g -Wall -Wextra -std=gnu11 \
    -I"$here" "$here/socket_collector.c" -o "$out/socket_collector" \
    -lbpf -lelf -lz

"$cc" -O2 -g -Wall -Wextra -std=gnu11 \
    "$here/synth/producer.c" -o "$out/synth/producer"

# M4a bypass-path stimulus.
"$cc" -O2 -g -Wall -Wextra -std=gnu11 -pthread \
    "$here/synth/bypass.c" -o "$out/synth/bypass"

printf 'built: %s\n' "$out"
printf '  %s\n' "$out/observer.bpf.o" "$out/collector" "$out/watchdog" \
    "$out/synth/task" "$out/socket.bpf.o" "$out/socket_collector" \
    "$out/synth/producer" "$out/synth/bypass"
