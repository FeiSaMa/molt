#!/usr/bin/bash
# Maintainer only: dependency acquisition, never part of the receiver path.
set -euo pipefail
shopt -s nullglob dotglob
umask 077
export LC_ALL=C PYTHONDONTWRITEBYTECODE=1
unset GIT_CONFIG_COUNT GIT_CONFIG_PARAMETERS
reject() { printf 'prep: %s\n' "$*" >&2; exit 1; }
(( $# == 2 )) || reject 'usage: prepare-kit.sh AUTHORIZED_FULL_REV NEW_OUTPUT'
repo=$(git -C "$(dirname -- "$0")" rev-parse --show-toplevel)
rev=$1
[[ $rev =~ ^[0-9a-f]{40}$ && $(git -C "$repo" rev-parse HEAD) == "$rev" ]] || reject 'REV must be the authorized checked-out commit'
[[ -z $(git -C "$repo" status --porcelain=v1 --untracked-files=all) ]] || reject 'checkout must be clean'
out=$(realpath -m -- "$2")
[[ $out != "$repo" && $out != "$repo/"* ]] || reject 'output must be outside checkout'
# Trusted maintainer data from the authorized Git object, not live or delivered bytes.
pins=$(git -C "$repo" show "$rev:packaging/offline/pins.env") || reject 'REV lacks the prep pins'
# shellcheck source=packaging/offline/pins.env
source <(printf '%s\n' "$pins")
[[ $CPYTHON_SHA256 =~ ^[0-9a-f]{64}$ ]] || reject 'BLOCKED: obtain independently authenticated upstream CPython digest, layout and ABI evidence'
[[ $(uv --version) == 'uv 0.13.13 '* && $(cargo --version) == 'cargo 1.100.1 '* ]] || reject 'use the pinned prep uv and Cargo'
mkdir -m 700 -- "$out" || reject 'output must not already exist'
mkdir -- "$out/kit" "$out/prep" "$out/prep/src" "$out/prep/wheel" "$out/prep/home" "$out/prep/tmp"
kit=$out/kit
prep=$out/prep
src=$prep/src/molt
bootstrap=$out/receiver-offline.bash
archive=molt-harness-submit-recovery-${rev:0:7}.tar
cd -- "$prep"
git -C "$repo" archive --format=tar --prefix=molt/ -o "$kit/$archive" "$rev"
(cd "$kit" && sha256sum -- "$archive" > SHA256SUMS)
[[ $(git -C "$repo" get-tar-commit-id < "$kit/$archive") == "$rev" ]] || reject 'embedded revision mismatch'
[[ $(git -C "$repo" archive --format=tar --prefix=molt/ "$rev" | sha256sum) == "$(sha256sum < "$kit/$archive")" ]] || reject 'regenerated archive differs'
env -u TAR_OPTIONS tar --no-same-owner --no-same-permissions -xf "$kit/$archive" -C "$prep/src"
cd -- "$src"
# Acquisition may use the network, but not ambient package configuration or caches.
run() {
  env -i PATH=/usr/bin:/bin HOME="$prep/home" TMPDIR="$prep/tmp" LC_ALL=C PYTHONDONTWRITEBYTECODE=1 \
    XDG_CONFIG_HOME="$prep/config" XDG_CACHE_HOME="$prep/cache" XDG_DATA_HOME="$prep/data" \
    CARGO_HOME="$prep/cargo" UV_CACHE_DIR="$prep/uv" UV_PYTHON_INSTALL_DIR="$prep/python" "$@"
}
run uv --no-config lock --project "$src" --check --python 3.12.13
run uv --no-config build --wheel --python 3.12.13 --require-hashes \
  --build-constraints "$src/packaging/release/build-requirements.txt" --out-dir "$prep/wheel" "$src"
wheels=("$prep/wheel"/molt-*-py3-none-any.whl)
[[ ${#wheels[@]} == 1 ]] || reject 'expected one pure Python runtime wheel'
wheel=${wheels[0]##*/}
run uv --no-config run --no-project --python 3.12.13 python - "${wheels[0]}" "$src" <<'PY'
import configparser
import email.parser
import pathlib
import sys
import zipfile

wheel, source = map(pathlib.Path, sys.argv[1:])
runtime = set('''
molt/__init__.py molt/__main__.py molt/cli.py molt/kernel_client.py
molt/project_advise.py molt/project_cli.py molt/project_state.py molt/version_cli.py
molt/version_files.py molt/version_workers.py molt/versioning.py molt/core/__init__.py
molt/core/errors.py molt/core/fsutil.py molt/core/hash.py molt/core/write_policy.py
'''.split())
with zipfile.ZipFile(wheel) as z:
    names = set(z.namelist())
    info = wheel.name.removesuffix('-py3-none-any.whl') + '.dist-info/'
    metadata_names = {'METADATA', 'WHEEL', 'entry_points.txt', 'RECORD', 'licenses/LICENSE'}
    assert len(names) == len(z.namelist()) and names == runtime | {info + n for n in metadata_names}
    metadata = email.parser.BytesParser().parsebytes(z.read(info + 'METADATA'))
    assert metadata['Name'] == 'molt' and wheel.name == f'molt-{metadata["Version"]}-py3-none-any.whl'
    assert all(dep.endswith('; extra == \'dev\'') or dep.endswith('; extra == "dev"')
               for dep in metadata.get_all('Requires-Dist', [])), metadata.get_all('Requires-Dist')
    entry_points = configparser.ConfigParser(interpolation=None)
    entry_points.read_string(z.read(info + 'entry_points.txt').decode())
    assert entry_points.sections() == ['console_scripts']
    assert dict(entry_points['console_scripts']) == {'molt': 'molt.cli:main'}
    assert (source / 'LICENSE').read_bytes() == z.read(info + 'licenses/LICENSE')
    for name in runtime:
        assert (source / name).read_bytes() == z.read(name), name
PY
install -m 0400 -- "${wheels[0]}" "$kit/$wheel"
lock_before=$(sha256sum < Cargo.lock)
run cargo vendor --locked --versioned-dirs "$prep/vendor" > "$prep/cargo-vendor.log"
[[ $(sha256sum < Cargo.lock) == "$lock_before" ]] || reject 'Cargo.lock changed'
run tar -czf "$kit/vendor.tar.gz" -C "$prep" vendor
printf 'Fetching pinned upstream asset: %s\n' "$CPYTHON_ASSET"
run curl --disable --fail --show-error --silent --location --proto '=https' --proto-redir '=https' \
  --output "$kit/cpython.tar.gz" "$CPYTHON_URL"
printf '%s  %s\n' "$CPYTHON_SHA256" "$kit/cpython.tar.gz" | sha256sum --strict -c -
wheel_line=$(sha256sum < "$kit/$wheel")
printf 'REV=%s\nPROFILE=S1\nCPYTHON_SHA256=%s\nWHEEL=%s\nWHEEL_SHA256=%s\n' \
  "$rev" "$CPYTHON_SHA256" "$wheel" "${wheel_line%% *}" > "$kit/KIT-IDENTITY"
(cd "$kit" && sha256sum -- * > "$prep/manifest" && install -m 0400 "$prep/manifest" MANIFEST.sha256)
sed "s/@AUTHENTICATED_CPYTHON_SHA256@/$CPYTHON_SHA256/" "$src/packaging/offline/receiver-offline.bash" > "$bootstrap"
chmod 400 -- "$bootstrap"
printf 'Prep artifacts (not approved for handoff until independent Verify):\n'
sha256sum -- "$bootstrap" "$kit/MANIFEST.sha256"
