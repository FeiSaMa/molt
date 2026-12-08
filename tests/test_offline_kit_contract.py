"""Synthetic gate fixtures, not S1 candidate acceptance or upstream provenance."""

import gzip
import hashlib
import io
import os
import pathlib
import subprocess
import tarfile
import tempfile

import pytest

ROOT = pathlib.Path(__file__).resolve().parents[1]
DOC = ROOT / "docs/operations/offline-receiver.md"
BOOTSTRAP = ROOT / "packaging/offline/receiver-offline.bash"
SOURCE = "molt-harness-submit-recovery-0123456.tar"
WHEEL = "molt-1.0-py3-none-any.whl"
REV = "0123456" + "0" * 33
SHA = "1" * 64
LOCK = f'''[[package]]
name = "libc"
version = "0.2.191"
source = "registry+https://github.com/rust-lang/crates.io-index"
checksum = "{SHA}"
'''


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def tar(path, entries):
    with tarfile.open(path, "w:gz" if path.suffix == ".gz" else "w") as archive:
        for name, payload in entries:
            member = tarfile.TarInfo(name)
            member.mode = 0o700
            if payload is None:
                member.type = tarfile.DIRTYPE
                archive.addfile(member)
            elif isinstance(payload, str):
                member.type = tarfile.SYMTYPE
                member.linkname = payload
                archive.addfile(member)
            else:
                member.size = len(payload)
                archive.addfile(member, io.BytesIO(payload))


def manifest(kit):
    (kit / "MANIFEST.sha256").write_text(
        "".join(f"{sha(path)}  {path.name}\n" for path in sorted(kit.iterdir())
                if path.name != "MANIFEST.sha256")
    )


def snapshot(kit):
    return [(p.name, p.lstat().st_mode, sha(p) if not p.is_symlink() else p.readlink())
            for p in sorted(kit.iterdir())]


def write_source(kit, extra=()):
    entries = [("molt", None), ("molt/Cargo.lock", LOCK.encode())]
    entries += [(f"molt/{name}", b"synthetic\n") for name in (
        "Cargo.toml", "crates/molt-kernel/Cargo.toml", "pyproject.toml", "uv.lock", "LICENSE",
        "examples/project-workspace.sh", "examples/project-reader.mjs",
    )]
    tar(kit / SOURCE, entries + list(extra))
    (kit / "SHA256SUMS").write_text(f"{sha(kit / SOURCE)}  {SOURCE}\n")


def write_python(kit, extra=()):
    tar(kit / "cpython.tar.gz", [
        ("python/bin/python3.12", b"not an interpreter\n"),
        ("python/bin/python3", "python3.12"),
        ("python/lib/alias", "../bin/python3.12"),
        ("python/lib/python3.12/os.py", b"synthetic\n"),
        *extra,
    ])
    (kit / "KIT-IDENTITY").write_text(
        f"REV={REV}\nPROFILE=S1\nCPYTHON_SHA256={sha(kit / 'cpython.tar.gz')}\n"
        f"WHEEL={WHEEL}\nWHEEL_SHA256={sha(kit / WHEEL)}\n"
    )


def write_vendor(kit, extra=(), missing=False):
    entries = [("vendor", None)]
    if not missing:
        entries += [("vendor/libc-0.2.191/Cargo.toml", b"synthetic\n"),
                    ("vendor/libc-0.2.191/.cargo-checksum.json",
                     f'{{"package":"{SHA}","files":{{}}}}'.encode())]
    if missing or extra:
        entries.append(("vendor/placeholder", b""))
    tar(kit / "vendor.tar.gz", [*entries, *extra])


@pytest.fixture
def kit():
    if os.geteuid() == 0:
        pytest.fail("contract fixtures, like the receiver, require a non-root user")
    scratch = "/tmp/opencode" if pathlib.Path("/tmp/opencode").is_dir() else "/tmp"
    with tempfile.TemporaryDirectory(prefix="f04-", dir=scratch) as base:
        kit = pathlib.Path(base) / "kit"
        kit.mkdir()
        (kit / WHEEL).write_bytes(b"inert synthetic wheel\n")
        write_source(kit)
        write_python(kit)
        write_vendor(kit)
        manifest(kit)
        yield kit


def bootstrap(kit, before_b="", transform=lambda text: text, real_profile=False):
    boot = kit.parent / "boot.bash"
    text = BOOTSTRAP.read_text().replace(
        "@AUTHENTICATED_CPYTHON_SHA256@", sha(kit / "cpython.tar.gz")
    )
    if not real_profile:
        text = text.replace("\nprofile\n", "\n# synthetic fixture: profile tested separately\n")
    text = text.replace("\nstage=B:source:checksum\n", f"\n{before_b}\nstage=B:source:checksum\n")
    boot.write_text(transform(text))
    return boot


def run(kit, boot=None, expected=None, public=False, stack_kib=None, **kwargs):
    boot = bootstrap(kit, **kwargs) if boot is None else boot
    work = kit.parent / "w"
    manifest_sha = sha(kit / "MANIFEST.sha256") if expected is None else expected
    if public:
        snippet = DOC.read_text().split("<!-- offline-start:begin -->\n```bash\n")[1]
        command = snippet.split("\n```")[0]
        args = ["/usr/bin/bash", "--noprofile", "--norc", "-c", command]
        kwargs = dict(env=dict(BOOT=str(boot), BOOT_SHA256=sha(boot), KIT=str(kit),
                               WORK=str(work), MANIFEST_SHA256=manifest_sha))
    else:
        args = [str(ROOT / "packaging/offline/verify-kit.sh"), str(boot), sha(boot),
                str(kit), str(work), manifest_sha]
        kwargs = {}
    if stack_kib is not None:
        args = ["/usr/bin/bash", "-c", 'ulimit -s "$1"; shift; exec "$@"', "stack-limit",
                str(stack_kib), *args]
    return (subprocess.run(args, cwd=kit.parent, capture_output=True, text=True,
                           timeout=30, **kwargs), work)


def failed(result, work, stage, no_extraction=True):
    assert result.returncode != 0, result.stdout
    assert stage in result.stderr, (result.stdout, result.stderr)
    assert not (work / "venv").exists() and not (work / "SUCCESS").exists()
    assert not (work / "node").exists() and "Bash OK" not in result.stdout
    if no_extraction:
        assert not (work / "extract").exists()


def test_t03_bootstrap_authentication_before_execution(kit):
    boot = bootstrap(kit)
    digest = sha(boot)
    boot.write_text(f'touch "{kit.parent / "executed"}"\n')
    result = subprocess.run([str(ROOT / "packaging/offline/verify-kit.sh"), str(boot), digest,
                             str(kit), str(kit.parent / "w"), sha(kit / "MANIFEST.sha256")],
                            capture_output=True, text=True, check=False)
    assert result.returncode != 0 and "FAILED" in result.stdout
    assert not (kit.parent / "executed").exists() and not (kit.parent / "w").exists()


@pytest.mark.parametrize("case,stage", [
    ("stale_manifest", "A:manifest-auth"), ("stale_payload", "A:payload-auth"),
    ("unsafe_name", "A:inventory"), ("duplicate", "A:inventory"),
    ("unlisted", "A:inventory"), ("symlink", "A:inventory"),
])
def test_t04_separate_authentication_and_inventory_rejections(kit, case, stage):
    inventory = kit / "MANIFEST.sha256"
    expected = sha(inventory)
    if case == "stale_manifest":
        inventory.write_text(inventory.read_text() + "\n")
    elif case == "stale_payload":
        (kit / SOURCE).write_bytes(b"wrong archive bytes")
    elif case == "unsafe_name":
        inventory.write_text(inventory.read_text().replace(SOURCE, "../escape.tar"))
        expected = sha(inventory)
    elif case == "duplicate":
        inventory.write_text(inventory.read_text() + inventory.read_text().splitlines()[0] + "\n")
        expected = sha(inventory)
    elif case == "unlisted":
        (kit / ".unlisted").touch()
    else:
        (kit / WHEEL).unlink()
        (kit / WHEEL).symlink_to("SHA256SUMS")
    result, work = run(kit, expected=expected)
    failed(result, work, stage)
    assert "A OK" not in result.stdout and not list(work.glob("*.layout"))


@pytest.mark.parametrize("case", ["wrong", "multiline", "nul", "no_newline"])
def test_t05_inner_source_checksum(kit, case):
    canonical = (kit / "SHA256SUMS").read_text()
    body = {"wrong": f"{'0' * 64}  {SOURCE}\n", "multiline": canonical * 2,
            "nul": canonical + "\0", "no_newline": canonical.rstrip("\n")}[case]
    (kit / "SHA256SUMS").write_text(body)
    manifest(kit)
    failed(*run(kit), "B:source:checksum")


@pytest.mark.parametrize("extra", [
    [("molt/../escape", b"x")], [("molt/Cargo.lock", b"dup")],
    [("molt/alias", b"file"), ("molt/alias/child", b"child")],
    [("molt/link", "LICENSE")], [("molt/.git/config", b"x")],
    [("molt/execution-todo.md", b"x")],
])
def test_t06_source_layout(kit, extra):
    write_source(kit, extra)
    manifest(kit)
    failed(*run(kit), "B:source:layout")


@pytest.mark.parametrize("kind", ["source", "vendor"])
def test_archive_gate_enforces_declared_compression(kit, kind):
    if kind == "source":
        path = kit / SOURCE
        path.write_bytes(gzip.compress(path.read_bytes()))
        (kit / "SHA256SUMS").write_text(f"{sha(path)}  {SOURCE}\n")
    else:
        path = kit / "vendor.tar.gz"
        path.write_bytes(gzip.decompress(path.read_bytes()))
    manifest(kit)
    failed(*run(kit), f"B:{kind}:layout: inadmissible archive structure")


@pytest.mark.parametrize("extra", [
    [("python/bin/escape", "../../outside")], [("python/bin/python3.12", b"duplicate")],
    [("python/bin/escape", "../bin/../../python/bin/python3.12")],
    [("python/lib/chain", "../bin/python3")],
    [("python/redirect", "bin"), ("python/redirect/file", b"child")],
])
def test_t07_python_layout_with_synthetic_pin(kit, extra):
    write_python(kit, extra)
    manifest(kit)
    failed(*run(kit), "B:python:layout")


@pytest.mark.parametrize("extra", [
    [("vendor/placeholder", b"duplicate")], [("vendor/redirect", "libc-0.2.191")],
])
def test_t08_vendor_layout(kit, extra):
    write_vendor(kit, extra)
    manifest(kit)
    failed(*run(kit), "B:vendor:layout")


@pytest.mark.parametrize("case,stage", [
    ("extractor_failed", "C:source:extract"), ("wrong_size", "C:source:post"),
    ("same_size_wrong_bytes", "C:source:post"), ("archive_mutated", "C:source:post"),
    ("directory_redirect", "C:source:post"),
])
def test_t09_post_extract_before_any_use(kit, case, stage):
    injections = {
        "wrong_size": 'printf x > "$dest/molt/Cargo.toml"',
        "same_size_wrong_bytes": 'printf "different\\n" > "$dest/molt/Cargo.toml"',
        "archive_mutated": 'chmod 600 "$input/$name"; printf x >> "$input/$name"',
        "directory_redirect": ('mv "$dest/molt/examples" "$work/synthetic-outside"; '
                               'ln -s "$work/synthetic-outside" "$dest/molt/examples"'),
    }
    if case == "extractor_failed":
        def transform(text):
            call = 'kit_tar "$kind" "$input/$name" --no-same-owner --no-same-permissions'
            assert call in text
            return text.replace(call, 'false --no-same-owner --no-same-permissions')
    else:
        def transform(text):
            return text.replace("  stage=C:$kind:post", f"  {injections[case]}\n  stage=C:$kind:post")
    before = snapshot(kit)
    result, work = run(kit, transform=transform)
    failed(result, work, stage, no_extraction=False)
    assert "B:vendor OK" in result.stdout and "C OK" not in result.stdout
    assert snapshot(kit) == before


@pytest.mark.parametrize("corrupt", [False, True], ids=["valid", "same-size-corruption"])
def test_t09_large_content_comparison_under_low_arg_max(kit, corrupt):
    # Make the equivalent of the old single cat argv exceed ARG_MAX using
    # roughly the upstream-scale regular file count. Order is deliberately not
    # lexical and individual byte strings vary across the whole archive.
    files = [
        (f"python/lib/{'synthetic-fixture-' * 3}{i:04d}", i.to_bytes(2, "big"))
        for i in range(3800, 0, -1)
    ]
    work = kit.parent / "w"
    arg_max = int(subprocess.check_output(
        ["/usr/bin/bash", "-c", "ulimit -s 1024; exec /usr/bin/getconf ARG_MAX"], text=True
    ))
    argv_bytes = sum(len(os.fsencode(work / "extract/python" / path)) + 1 for path, _ in files)
    assert argv_bytes > arg_max, (argv_bytes, arg_max)
    write_python(kit, files)
    manifest(kit)

    def transform(text):
        if not corrupt:
            return text
        # The late member is past the first batch and kept exactly two bytes.
        injection = f'  if [[ $kind == python ]]; then printf xx > "$dest/{files[-1][0]}"; fi'
        return text.replace("  stage=C:$kind:post", f"{injection}\n  stage=C:$kind:post")

    result, work = run(kit, stack_kib=1024, transform=transform)
    if corrupt:
        failed(result, work, "C:python:post: extracted content mismatch", no_extraction=False)
    else:
        assert result.returncode == 0, (result.stdout, result.stderr)
        assert "C:python OK" in result.stdout and "closure OK" in result.stdout


def test_t10_delivery_swap_uses_private_bytes(kit):
    original = sha(kit / SOURCE)
    boot = bootstrap(kit, before_b=f'printf replacement > "{kit / SOURCE}"')
    result, work = run(kit, boot)
    assert result.returncode == 0, (result.stdout, result.stderr)
    assert "closure OK (1 registry crates)" in result.stdout
    assert sha(kit / SOURCE) != original and sha(work / "input" / SOURCE) == original
    assert not (work / "SUCCESS").exists()


@pytest.mark.parametrize("old,new,diagnostic", [
    ("rustc node cc", "rustc node missing-f04 cc", "missing OS tool: missing-f04"),
    ("v26.14.0", "v0.0.0", "wrong Node version"),
    ("/usr/bin/rustup", "/usr/bin/cargo", "not an OS-direct binary: cargo"),
])
def test_t10_incompatible_prerequisite_rejected_before_extraction(kit, old, new, diagnostic):
    def transform(text):
        assert old in text
        return text.replace(old, new)

    failed(*run(kit, transform=transform, real_profile=True), f"S1: {diagnostic}")


def test_t10_missing_gzip_is_identified_before_tar(kit):
    # Only the synthetic fixture changes the lookup path, after A. The real S1
    # profile and its decompressor check still run; tar is present, gzip is not.
    tools = kit.parent / "tools"
    tools.mkdir()
    (tools / "tar").symlink_to("/usr/bin/tar")

    def transform(text):
        return text.replace("\nprofile\n", f'\nPATH="{tools}"\nprofile\n')

    result, work = run(kit, transform=transform, real_profile=True)
    failed(result, work, "S1: missing OS tool: gzip (required for CPython and vendor archives)")
    assert "A OK" in result.stdout and not list(work.glob("*.layout"))


def test_t10_no_kit(kit):
    boot = bootstrap(kit)
    result = subprocess.run([str(ROOT / "packaging/offline/verify-kit.sh"), str(boot), sha(boot),
                             str(kit / "missing"), str(kit.parent / "w"), SHA],
                            capture_output=True, text=True, check=False)
    assert result.returncode != 0 and "kit is absent" in result.stderr
    assert not (kit.parent / "w").exists()


def test_t02_reauthenticated_fixture_reaches_missing_locked_input(kit):
    write_vendor(kit, missing=True)
    manifest(kit)
    result, work = run(kit)
    failed(result, work, "missing locked input: libc-0.2.191", no_extraction=False)
    assert "C OK" in result.stdout


def test_t12_public_launch_and_drift_guard(kit):
    gate = ROOT / "packaging/offline/check-receiver-doc.sh"
    subprocess.run([str(gate)], cwd=ROOT, check=True)
    drift = kit.parent / "drift.md"
    drift.write_text(DOC.read_text().replace('"$BOOT_SHA256"', '"$MANIFEST_SHA256"'))
    assert subprocess.run([str(gate), str(drift)], cwd=ROOT, check=False).returncode != 0
    before = snapshot(kit)
    result, work = run(kit, public=True)
    # The fixture interpreter is inert, but the exact launch reaches it only after C.
    assert result.returncode != 0 and "C OK" in result.stdout
    assert "install:" in result.stderr and not (work / "SUCCESS").exists()
    assert work.stat().st_mode & 0o777 == 0o700 and snapshot(kit) == before
