# Offline kit producer and preflight

`prepare-kit.sh AUTHORIZED_FULL_REV NEW_OUTPUT` is the only dependency
acquisition step. Run it from a clean authorized commit containing this tooling,
with an existing output parent outside the checkout. It does not overwrite
outputs. Prep needs approved access to acquire the hash-constrained wheel build
requirements, the complete locked Cargo registry closure and the upstream
CPython archive. It retains isolated staging and vendor logs under `prep/`;
do not distribute staging. The exact original M3 source tar and its adjacent
`SHA256SUMS` are regenerated from `REV`, not from the working copy.

**Production prep is blocked while `pins.env` has no authenticated digest.**
Before filling it, obtain the official exact asset's independently authenticated
checksum and platform/ABI evidence; compare its effective archive layout to the
receiver policy on a disposable copy. Do not use an installed Python tree as
asset provenance. The current policy admits only confined relative symlinks to
regular files in the CPython archive, forbids directory links/chains/hardlinks,
and does not traverse symlink components. The source tar and vendor tar admit
only directories and regular files. The source tar is uncompressed; S1 must
include `/usr/bin/gzip` for the CPython and vendor archives. Other decompressors
are not used. Actual upstream admission and operation under S1 are independent
Verify inputs.

The output `kit/` is flat and closed: `MANIFEST.sha256` covers `KIT-IDENTITY`,
`SHA256SUMS`, the M3 source tar, one `molt-…-py3-none-any.whl`, `cpython.tar.gz`,
and `vendor.tar.gz`. The bootstrap is outside `kit/`. Its trusted digest and
the expected manifest digest must be handed off separately from the kit bytes.
The bootstrap snapshots validated inputs into mode-0700 custody; it is not
intended to defend against a hostile host/root or a process with same-UID access
to that private root. No validation step modifies delivery or source.

`verify-kit.sh BOOT BOOT_SHA256 KIT NEW_WORK MANIFEST_SHA256` authenticates the
bootstrap and runs the same A/B/C and locked-closure gates without installing,
compiling or running demos. It is a diagnostic, **not** offline acceptance.
`check-receiver-doc.sh` checks the participant launch snippet against the
verify-only launcher and its shared receiver CLI. See
[the participant instructions](../../docs/operations/offline-receiver.md).

Under the existing sdist include rules, this directory and the operations doc
are passive sdist additions. They do not change installed wheel contents,
launchers, release installer, or existing accepted packages. Do not hand off
an offline candidate before independent S1 verification; keep existing M3
trial-ready material and participant records separate.
