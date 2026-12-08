#!/usr/bin/bash
# The verify-only launcher shares the public authenticated launch sequence.
set -euo pipefail
root=$(cd -- "$(dirname -- "$0")/../.." && pwd)
doc=${1:-$root/docs/operations/offline-receiver.md}
launcher=$root/packaging/offline/verify-kit.sh
# Compare the executable lines; only verify-only and argument bindings differ.
if ! cmp -s \
  <(awk '/^<!-- offline-start:begin -->$/ { in_block=1; next }
         /^<!-- offline-start:end -->$/ { in_block=0 }
         in_block && !/^```/ { print }' "$doc") \
  <(sed -n '/^exec \/usr\/bin\/env/,$p' "$launcher" |
     sed -e '1s/^exec //' -e 's/ --verify-only$//' \
         -e '$c\'\'' molt-offline "$BOOT" "$BOOT_SHA256" "$KIT" "$WORK" "$MANIFEST_SHA256" </dev/null'); then
  echo 'offline receiver launch command drift' >&2
  exit 1
fi
