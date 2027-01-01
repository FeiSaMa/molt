"""Local inventory only. Exit 0 for offline prerequisites, 1 for gaps, 2 for real."""

import argparse
import hashlib
import json
import os
import platform
import shutil
import stat
import subprocess
from pathlib import Path

TOOLS = (
    "bwrap",
    "opencode",
    "python3",
    "sudo",
    "slirp4netns",
    "pasta",
    "systemd-run",
    "runuser",
    "setpriv",
    "nsenter",
    "socat",
    "nft",
    "iptables",
    "firewall-cmd",
    "ufw",
)
ROOT = Path(__file__).resolve().parents[1]


def probe(*args):
    try:
        result = subprocess.run(
            args,
            env={"PATH": "/usr/bin", "XDG_RUNTIME_DIR": f"/run/user/{os.getuid()}"},
            capture_output=True,
            timeout=3,
            check=False,
        )
        return result.stdout.decode("ascii").strip()
    except (OSError, subprocess.TimeoutExpired, UnicodeError):
        return ""


def binary(path):
    if not path:
        return None
    try:
        with open(path, "rb") as handle:
            digest = hashlib.file_digest(handle, "sha256").hexdigest()
        version = probe("/usr/bin/pacman", "-Qoq", path)
        package = probe("/usr/bin/pacman", "-Q", version) if version else ""
        return {"sha256": digest, "package": package or None}
    except OSError:
        return None


def private(path):
    try:
        info = path.lstat()
        return (
            path.is_absolute()
            and path.resolve() == path
            and not path.is_relative_to(ROOT)
            and info.st_uid == os.getuid()
            and stat.S_ISDIR(info.st_mode)
            and stat.S_IMODE(info.st_mode) == 0o700
            and os.access(path, os.R_OK | os.W_OK | os.X_OK)
        )
    except (OSError, RuntimeError):
        return False


def listening(port):
    try:
        for name in ("tcp", "tcp6"):
            for line in Path("/proc/net", name).read_text().splitlines()[1:]:
                fields = line.split()
                if fields[3] == "0A" and int(fields[1].split(":")[1], 16) == port:
                    return True
        return False
    except (OSError, ValueError, IndexError):
        return None


def main(argv=None):
    parser = argparse.ArgumentParser()
    parser.add_argument("--real", action="store_true")
    parser.add_argument("--work", type=Path, required=True)
    parser.add_argument("--vault", type=Path, required=True)
    args = parser.parse_args(argv)
    paths = {name: shutil.which(name, path="/usr/bin:/usr/local/bin") for name in TOOLS}
    binaries = {name: binary(paths[name]) for name in TOOLS[:3]}
    try:
        release = platform.freedesktop_os_release()
    except OSError:
        release = {}
    users = dict.fromkeys(("feisama", "molt-egress"))
    # Local accounts only. NSS may consult a remote directory.
    try:
        for line in Path("/etc/passwd").read_text().splitlines():
            fields = line.split(":")
            if fields[0] in users:
                users[fields[0]] = int(fields[2])
    except (OSError, ValueError, IndexError):
        users = dict.fromkeys(users)
    state = probe("/usr/bin/systemctl", "--user", "is-system-running")
    checks = dict(
        work=private(args.work),
        vault=private(args.vault),
        linux=os.uname().sysname == "Linux",
        separate=args.work != args.vault
        and args.work not in args.vault.parents
        and args.vault not in args.work.parents,
        **{name: bool(item and item["package"]) for name, item in binaries.items()},
    )
    missing = [name for name, ok in checks.items() if not ok]
    print(
        json.dumps(
            dict(
                os=release.get("PRETTY_NAME"),
                kernel=os.uname().release,
                uid=os.getuid(),
                users=users,
                tools={name: bool(path) for name, path in paths.items()},
                binaries=binaries,
                systemd_user=state
                if state in ("running", "degraded", "starting", "offline", "failed")
                else "unknown",
                proxy_present=any(name.lower().endswith("_proxy") for name in os.environ),
                local_443_listener=listening(443),
                firewall_tool=any(paths[n] for n in TOOLS[-4:]),
                credential="tp-env:DEEPSEEK_API_TEST_KEY (reference only)",
                recommended="A: molt-egress",
                offline_missing=missing,
                real_ready=False,
                real_missing=[
                    "budget proof",
                    "identity and bridge acceptance",
                    "network enforcement",
                    "custody",
                    "single-run authorization",
                ],
            ),
            indent=2,
        )
    )
    return 2 if args.real else int(bool(missing))


if __name__ == "__main__":
    raise SystemExit(main())
