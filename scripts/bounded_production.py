"""Render or compare reviewed files offline. Never install, resolve or start."""

import argparse
import stat
from pathlib import Path

from molt.bounded_transport import pinned_address


def files(address, sandbox, egress):
    if pinned_address(address) != address:
        raise ValueError("canonical IPv4 required")
    if not (0 < sandbox < 2**32 - 1 and 0 < egress < 2**32 - 1 and sandbox != egress):
        raise ValueError("dedicated UIDs required")
    return {
        "molt-production.nft": f"""table inet molt_once {{
 chain output {{
  type filter hook output priority 0; policy accept;
  meta skuid {egress} ip daddr {address} tcp dport 443 counter accept
  meta skuid {egress} counter drop
 }}
}}
""",
        "molt-production.service": f"""[Unit]
Description=Molt single approved dispatch
Conflicts=molt-egress.service
[Service]
User=molt-egress
Group=molt-egress
WorkingDirectory=/opt/molt-production
ExecStart=/usr/bin/python3 -B -E -s -S -m scripts.bounded_egress_service serve --sandbox {sandbox} --keeper {sandbox} --reviewer 0 --production {address}
LoadCredential=provider:/etc/molt-egress/provider
Restart=no
UMask=0077
RuntimeDirectory=molt-egress
RuntimeDirectoryMode=0710
StateDirectory=molt-production
StateDirectoryMode=0700
ProtectHome=yes
ProtectSystem=strict
NoNewPrivileges=yes
ProtectKernelTunables=yes
PrivateTmp=yes
PrivateDevices=yes
ProtectControlGroups=yes
CapabilityBoundingSet=
RestrictAddressFamilies=AF_UNIX AF_INET
IPAddressDeny=any
IPAddressAllow={address}/32
LimitCORE=0
""",
    }


def check_source(path):
    # Inspect only the protected injection point, never open the file.
    parent = path.parent.lstat()
    if not stat.S_ISDIR(parent.st_mode) or parent.st_uid or stat.S_IMODE(parent.st_mode) != 0o700:
        raise ValueError("unsafe source directory")
    info = path.lstat()
    if not (
        stat.S_ISREG(info.st_mode)
        and info.st_uid == 0
        and info.st_nlink == 1
        and stat.S_IMODE(info.st_mode) == 0o400
        and 16 <= info.st_size <= 256
    ):
        raise ValueError("unsafe credential metadata")


def main():
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("address")
    parser.add_argument("sandbox", type=int)
    parser.add_argument("egress", type=int)
    output = parser.add_mutually_exclusive_group()
    output.add_argument("--check", type=Path)
    output.add_argument("--render", choices=("molt-production.service", "molt-production.nft"))
    parser.add_argument("--source-metadata", action="store_true")
    args = parser.parse_args()
    policy = files(args.address, args.sandbox, args.egress)
    if args.source_metadata:
        check_source(Path("/etc/molt-egress/provider"))
    for name, content in policy.items():
        if args.check is None:
            if args.render is None or name == args.render:
                print(content, end="")
        elif (args.check / name).read_bytes() != content.encode():
            parser.error("policy mismatch: " + name)


if __name__ == "__main__":
    main()
