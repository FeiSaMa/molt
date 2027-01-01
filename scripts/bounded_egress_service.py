"""Offline service and local control client."""

import argparse
import os
import pwd
from pathlib import Path

from molt.bounded_host import SOCKET, Host, call, collect, listen
from molt.bounded_run import _require


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "action", choices=["serve", "prepare", "preview", "approve", "revoke", "collect"]
    )
    parser.add_argument("--sandbox", type=int)
    parser.add_argument("--keeper", type=int)
    parser.add_argument("--reviewer", type=int, default=0)
    parser.add_argument("--mock", action="store_true")
    parser.add_argument("--confirm")
    parser.add_argument("--vault", type=Path)
    args = parser.parse_args()
    if args.action == "serve":
        _require(os.getuid() == pwd.getpwnam("molt-egress").pw_uid != 0)
        _require(args.sandbox is not None and args.keeper is not None)
        host = Host(
            Path("/var/lib/molt-egress"),
            sandbox=args.sandbox,
            reviewer=args.reviewer,
            keeper=args.keeper,
            mock=args.mock,
        )
        with listen(Path(SOCKET)) as server:
            while True:
                host.serve_one(server)
    elif args.action == "collect":
        print(collect(SOCKET, args.vault))
    else:
        frame = dict(prepare=b"P", preview=b"V", revoke=b"R", approve=b"A")[args.action]
        if args.action == "approve":
            frame += args.confirm.encode("ascii")
        print(call(SOCKET, frame).decode("ascii"))


if __name__ == "__main__":
    main()
