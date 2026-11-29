# molt installed package

Package version: `@VERSION@`

This document describes the files installed by the Debian, RPM, and Arch Linux packages.

## Installed files

- `/usr/bin/` contains the `molt`, `molt-kernel`, and `molt-tui` executables.
- `/usr/lib/molt/molt-python.whl` contains the Python client package.
- `/usr/lib/systemd/user/molt-kernel.service` contains the user service unit.
- `/usr/share/doc/molt/` contains this installed-package documentation.
- `/usr/share/licenses/molt/` contains the project and third-party licenses.

## Initialize and inspect

Initialize the kernel state directory for your user, then enable the user service:

```sh
molt-kernel init --state "$HOME/.local/share/molt/kernel"
systemctl --user enable --now molt-kernel.service
```

Point the client at the user service socket and check the installation:

```sh
export MOLT_KERNEL_SOCKET="$HOME/.local/share/molt/kernel/kernel.sock"
molt inspect
molt audit
```
