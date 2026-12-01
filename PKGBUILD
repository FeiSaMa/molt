pkgname=molt
pkgver=1.2.0rc10+git3e7d01b
pkgrel=1
pkgdesc='Agent workflow state transactions, versioning, and evidence audit'
arch=('x86_64')
url='https://github.com/FeiSaMa/molt'
license=('MIT')
depends=('python' 'glibc>=2.43')
makedepends=('cargo' 'uv' 'python' 'unzip')
options=(!lto)
_commit=3e7d01bb1ea32f307fbb109553f7bf9b968861b6
source=("molt-${pkgver}.tar.gz::https://github.com/FeiSaMa/molt/archive/${_commit}.tar.gz")
sha256sums=('8b76c05bf6cadb13f0d4a615b375a7caadf71b0d65bdc1cf2a4059068c64a046')

build() {
  cd "$srcdir/molt-${_commit}"
  export PYTHONDONTWRITEBYTECODE=1
  uv lock --check --python 3.12.13
  uv build --python 3.12.13 --require-hashes \
    --build-constraints packaging/release/build-requirements.txt --out-dir "$srcdir/dist"
  export RUSTFLAGS="${RUSTFLAGS:+$RUSTFLAGS }-C link-arg=-fuse-ld=bfd"
  cargo build --locked --release -p molt-kernel -p molt-tui
  uv run --no-project --python 3.12.13 python packaging/release/rust-notices.py --check
}

package() {
  cd "$srcdir/molt-${_commit}"
  install -d "$pkgdir/usr/bin" "$pkgdir/usr/lib/systemd/user" \
    "$pkgdir/usr/share/doc/molt" "$pkgdir/usr/share/molt/examples"
  cat >"$pkgdir/usr/bin/molt" <<'EOF'
#!/usr/bin/env bash
set -euo pipefail
  export PYTHONPATH=/usr/lib/molt/molt-python.whl${PYTHONPATH:+:$PYTHONPATH}
exec /usr/bin/python3 -c 'import sys; from molt.cli import main; sys.exit(main())' "$@"
EOF
  chmod 755 "$pkgdir/usr/bin/molt"
  install -Dm755 target/release/molt-kernel "$pkgdir/usr/bin/molt-kernel"
  install -Dm755 target/release/molt-tui "$pkgdir/usr/bin/molt-tui"
  install -d "$pkgdir/usr/lib/molt"
  install -m644 "$srcdir"/dist/molt-*.whl "$pkgdir/usr/lib/molt/molt-python.whl"
  cat >"$pkgdir/usr/lib/systemd/user/molt-kernel.service" <<'EOF'
[Unit]
Description=Molt transaction kernel
After=default.target

[Service]
Type=simple
ExecStart=/usr/bin/molt-kernel serve --state %h/.local/share/molt/kernel
ExecStartPost=/usr/bin/molt-kernel ping --socket %h/.local/share/molt/kernel/kernel.sock
Restart=on-failure
RestartSec=2
UMask=0077
TimeoutStopSec=10s
NoNewPrivileges=yes
PrivateTmp=yes
ProtectSystem=strict
ReadWritePaths=%h/.local/share/molt/kernel

[Install]
WantedBy=default.target
EOF
  chmod 644 "$pkgdir/usr/lib/systemd/user/molt-kernel.service"
  install -m755 examples/project-workspace.sh "$pkgdir/usr/share/molt/examples/"
  install -m644 examples/project-reader.mjs "$pkgdir/usr/share/molt/examples/"
  if [[ -f packaging/native/README.installed.md ]]; then
    sed "s/@VERSION@/${pkgver}/g" packaging/native/README.installed.md \
      >"$pkgdir/usr/share/doc/molt/README.md"
  else
    cat >"$pkgdir/usr/share/doc/molt/README.md" <<'README'
# molt installed package

Package version: `@VERSION@`

## Installed files

- `/usr/bin/molt` and `/usr/bin/molt-kernel`
- `/usr/lib/molt/molt-python.whl`
- `/usr/lib/systemd/user/molt-kernel.service`
- `/usr/share/molt/examples/` contains the workspace example (Bash, `jq`, and `diff` from diffutils) and the reader (Node.js).

## Run the synthetic example

With Bash, `jq`, and `diff` (diffutils) installed, run the example with its own kernel:

```sh
TMPDIR=/tmp bash /usr/share/molt/examples/project-workspace.sh /usr/bin/molt /usr/bin/molt-kernel
```

To use the reader with Node.js, start your project's kernel and save a version, then run:

```sh
node /usr/share/molt/examples/project-reader.mjs /usr/bin/molt ./project.json settings.json prompt.txt
```

## Initialize and inspect

```sh
molt-kernel init --state "$HOME/.local/share/molt/kernel"
systemctl --user enable --now molt-kernel.service
export MOLT_KERNEL_SOCKET="$HOME/.local/share/molt/kernel/kernel.sock"
molt inspect
molt audit
```
README
    sed -i "s/@VERSION@/${pkgver}/g" "$pkgdir/usr/share/doc/molt/README.md"
  fi
  chmod 644 "$pkgdir/usr/share/doc/molt/README.md"
  install -Dm644 LICENSE "$pkgdir/usr/share/licenses/molt/LICENSE"
  install -Dm644 packaging/release/THIRD-PARTY-LICENSES.txt \
    "$pkgdir/usr/share/licenses/molt/THIRD-PARTY-LICENSES.txt"
}
