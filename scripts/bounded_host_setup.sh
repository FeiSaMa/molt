#!/usr/bin/bash
set -euo pipefail
export PATH=/usr/bin:/bin
umask 077
[[ -f molt/bounded_host.py && -f scripts/bounded_bridge.py ]]
apply=false
case ${1:---dry-run} in
    --apply) [[ $EUID == 0 ]] || exit 1; apply=true ;;
    --dry-run) ;;
    *) exit 2 ;;
esac
[[ $# -le 1 ]]
run() {
    printf '%q ' "$@"
    printf '\n'
    if "$apply"; then "$@"; fi
}
owner=feisama
uid=OFFLINE_UID
if "$apply"; then
    uid=$(id -u "$owner")
    [[ $uid =~ ^[1-9][0-9]*$ ]]
fi
code=/opt/molt-egress
state=/var/lib/molt-egress
vault=/var/lib/molt-custody
unit=/etc/systemd/system/molt-egress.service
if "$apply"; then
    for item in /etc/systemd/system/molt-production.service /var/lib/molt-production "$code" "$state" "$vault" /etc/molt-egress "$unit" /run/molt-egress; do
        [[ ! -e $item && ! -L $item ]] || exit 1
    done
    if getent passwd molt-egress || getent group molt-egress; then exit 1; fi
fi
run useradd --system --user-group --no-create-home --shell /usr/bin/nologin molt-egress
run usermod -aG molt-egress "$owner"
run install -d -o molt-egress -g molt-egress -m 0700 "$state"
run install -d -o "$owner" -m 0700 "$vault"
run install -d -o root -m 0700 /etc/molt-egress
run install -d -m 0755 "$code"
while IFS= read -r -d '' file; do
    [[ -f $file && ! -L $file ]]
    run install -D -o root -g root -m 0444 "$file" "$code/$file"
done < <(find molt scripts -name '*.py' -type f -print0)
for file in tests/fixtures/p2-4/{completion,captured}.json; do
    run install -D -m 0444 "$file" "$code/$file"
done
if "$apply"; then
    find "$code" -type d -exec chmod 0555 {} +
fi
write_unit() {
    if "$apply"; then
        install -m 0644 /dev/stdin "$unit"
    else
        cat
    fi
}
write_unit <<EOF
[Unit]
Description=Molt single synthetic dispatch
[Service]
User=molt-egress
Group=molt-egress
WorkingDirectory=$code
ExecStart=/usr/bin/python3 -B -E -s -S -m scripts.bounded_egress_service serve --sandbox $uid --keeper $uid --reviewer 0 --mock
UMask=0077
RuntimeDirectory=molt-egress
RuntimeDirectoryMode=0710
ProtectHome=yes
ProtectSystem=strict
ReadWritePaths=$state
NoNewPrivileges=yes
PrivateTmp=yes
PrivateNetwork=yes
RestrictAddressFamilies=AF_UNIX AF_INET
CapabilityBoundingSet=
LimitCORE=0
Environment=MOLT_REAL_TRANSPORT=disabled
# Future reviewed unit only: LoadCredential=provider:/etc/molt-egress/provider
EOF
run systemctl daemon-reload
