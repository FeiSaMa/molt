"""Single-use service and local control client."""

import argparse
import os
import pwd
from pathlib import Path

from molt import bounded_gate as gate
from molt.bounded_host import SOCKET, Host, call, collect, listen
from molt.bounded_run import _encode, _require
from molt.bounded_transport import production


def main():
    parser = argparse.ArgumentParser(allow_abbrev=False)
    parser.add_argument(
        "action", choices=["serve", "prepare", "preview", "approve", "revoke", "collect"]
    )
    parser.add_argument("--sandbox", type=int)
    parser.add_argument("--keeper", type=int)
    parser.add_argument("--reviewer", type=int, default=0)
    profile = parser.add_mutually_exclusive_group()
    profile.add_argument("--mock", action="store_true")
    profile.add_argument("--production", metavar="PINNED_IPV4")
    parser.add_argument("--confirm")
    parser.add_argument("--window-start")
    parser.add_argument("--window-end")
    parser.add_argument("--vault", type=Path)
    args = parser.parse_args()
    if args.action == "serve":
        _require(os.getuid() == pwd.getpwnam("molt-egress").pw_uid != 0)
        _require(args.sandbox is not None and args.keeper is not None)
        host = Host(
            Path("/var/lib/molt-production" if args.production else "/var/lib/molt-egress"),
            sandbox=args.sandbox,
            reviewer=args.reviewer,
            keeper=args.keeper,
            mock=args.mock,
            production=production(args.production, os.environ["CREDENTIALS_DIRECTORY"])
            if args.production is not None
            else None,
        )
        with listen(Path(SOCKET)) as server:
            while True:
                host.serve_one(server)
    elif args.action == "collect":
        print(collect(SOCKET, args.vault))
    else:
        if (args.window_start is None) != (args.window_end is None):
            raise SystemExit("--window-start and --window-end must be supplied together")
        window = (
            gate.normalize_window({"start": args.window_start, "end": args.window_end})
            if args.window_start is not None
            else None
        )
        frame = dict(prepare=b"P", preview=b"V", revoke=b"R", approve=b"A")[args.action]
        if args.action in ("prepare", "preview") and window is not None:
            frame += _encode({"window": window})
        elif args.action == "approve":
            if window is not None:
                frame += _encode({"confirm": args.confirm, "window": window})
            else:
                frame += args.confirm.encode("ascii")
        print(call(SOCKET, frame).decode("ascii"))


if __name__ == "__main__":
    main()
