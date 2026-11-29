from __future__ import annotations

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
HARDENING_KEYS = (
    "TimeoutStopSec",
    "NoNewPrivileges",
    "PrivateTmp",
    "ProtectSystem",
    "ReadWritePaths",
)


def _service_values(relative_path: str) -> dict[str, str]:
    service_path = ROOT / relative_path
    values: dict[str, str] = {}
    in_service_section = False
    for line in service_path.read_text(encoding="utf-8").splitlines():
        if line.startswith("["):
            in_service_section = line == "[Service]"
            continue
        if in_service_section and "=" in line:
            key, value = line.split("=", maxsplit=1)
            values[key] = value
    return values


def test_native_service_has_matching_hardening_and_system_binary() -> None:
    native = _service_values("packaging/native/molt-kernel.service")
    systemd = _service_values("packaging/systemd/molt-kernel.service")

    for key in HARDENING_KEYS:
        assert key in native
        assert native[key] == systemd[key]
    assert native["ExecStart"] == "/usr/bin/molt-kernel serve --state %h/.local/share/molt/kernel"
    assert native["ExecStartPost"] == (
        "/usr/bin/molt-kernel ping --socket %h/.local/share/molt/kernel/kernel.sock"
    )
    assert native["UMask"] == "0077"


def test_arch_package_service_has_hardening() -> None:
    pkgbuild = (ROOT / "PKGBUILD").read_text(encoding="utf-8")
    match = re.search(
        r'cat >"\$pkgdir/usr/lib/systemd/user/molt-kernel\.service" <<\x27EOF\x27\n(.*?)\nEOF',
        pkgbuild,
        re.DOTALL,
    )
    assert match is not None
    values: dict[str, str] = {}
    in_service_section = False
    for line in match.group(1).splitlines():
        if line.startswith("["):
            in_service_section = line == "[Service]"
            continue
        if in_service_section and "=" in line:
            key, value = line.split("=", maxsplit=1)
            values[key] = value

    assert values["TimeoutStopSec"] == "10s"
    assert values["NoNewPrivileges"] == "yes"
    assert values["PrivateTmp"] == "yes"
    assert values["ProtectSystem"] == "strict"
    assert values["ReadWritePaths"] == "%h/.local/share/molt/kernel"
    assert values["Restart"] == "on-failure"
    assert values["UMask"] == "0077"
