#!/usr/bin/bash
# A/B/C and locked inventory only. Do not confuse this with independent S1 acceptance.
set -euo pipefail
umask 077
(( $# == 5 )) || { echo 'Usage: verify-kit.sh BOOT BOOT_SHA256 KIT NEW_WORK MANIFEST_SHA256' >&2; exit 2; }
exec /usr/bin/env -i PATH=/usr/bin:/bin /usr/bin/bash --noprofile --norc -c '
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
  exec /usr/bin/bash --noprofile --norc /proc/self/fd/9 "$3" "$4" "$5" --verify-only
' molt-verify "$@"
