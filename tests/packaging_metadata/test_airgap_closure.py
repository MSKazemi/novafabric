"""Air-gap closure bundle + standard-library offline verifier (ADR-0249, #234).

What this pins:

* ``scripts/verify_airgap_bundle.py`` runs with the standard library alone
  (it ships inside the bundle and runs before anything is installed) and
  fails closed, naming the member, on: a tampered, missing, extra, duplicated
  or non-regular member, an unsafe path, a wrong key, a ``SHA256SUMS`` that
  disagrees with the signed manifest, and a host with no usable verifier.
* ``--extract-to`` leaves nothing behind on failure and only verified bytes
  on success.
* the verifier stays byte-compatible with ``novafabric.export_blob.airgap``.
* ``scripts/build_airgap_bundle.py --closure-wheel`` assembles wheel +
  wheelhouse + hashed requirements + bundle-info + SHA256SUMS + verifier,
  exercised here with stub ``uv``/``pip`` executables (no network).
* the signing key can never become a bundle member.
"""

from __future__ import annotations

import ast
import gzip
import hashlib
import importlib.util
import io
import json
import os
import re
import shutil
import struct
import subprocess
import sys
import sysconfig
import tarfile
import textwrap
import tomllib
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest
import yaml

from novafabric.evidence.intoto import dsse_pae
from novafabric.evidence.signing import generate_keypair
from novafabric.export_blob import airgap
from novafabric.export_blob.airgap import AirgapBundleError, build_bundle

REPO_ROOT = Path(__file__).resolve().parents[2]
VERIFIER = REPO_ROOT / "scripts" / "verify_airgap_bundle.py"
BUILDER = REPO_ROOT / "scripts" / "build_airgap_bundle.py"


def _load(name: str, path: Path) -> ModuleType:
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


verifier = _load("airgap_verify_script", VERIFIER)
builder = _load("airgap_build_script", BUILDER)


def _run_verifier(*args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-I", str(VERIFIER), *args],
        capture_output=True,
        text=True,
        check=False,
        timeout=60,
    )


@pytest.fixture()
def keys(tmp_path: Path) -> tuple[Path, Path]:
    return generate_keypair(tmp_path / "keys")


def _bundle(tmp_path: Path, priv: Path, files: dict[str, bytes], name: str = "b.tar") -> Path:
    src = tmp_path / f"src-{name}"
    members: dict[str, Path] = {}
    for i, (arc, data) in enumerate(files.items()):
        p = src / f"f{i}"
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(data)
        members[arc] = p
    return build_bundle(
        tmp_path / name, members, signing_key=priv, nova_version="0.0.0-test", created_at=1.0
    )


def _rewrite(src: Path, dst: Path, *, edit=None, drop=(), add=()) -> Path:
    """Copy tar *src* to *dst*, editing member bytes, dropping names, appending entries."""
    with tarfile.open(src) as s, tarfile.open(dst, "w") as d:
        for info in s.getmembers():
            if info.name in drop:
                continue
            data = s.extractfile(info).read()  # type: ignore[union-attr]
            if edit is not None:
                data = edit(info.name, data)
            info.size = len(data)
            d.addfile(info, io.BytesIO(data))
        for info, data in add:
            d.addfile(info, io.BytesIO(data) if data is not None else None)
    return dst


FILES = {"wheels/a-1.0-py3-none-any.whl": b"wheel-a", "docs/readme.txt": b"hello"}


# ── the stdlib verifier, as a subprocess (how an operator runs it) ──────────


def test_round_trip_with_extract(tmp_path: Path, keys: tuple[Path, Path]) -> None:
    priv, pub = keys
    bundle = _bundle(tmp_path, priv, FILES)
    out = tmp_path / "out"
    r = _run_verifier("--bundle", str(bundle), "--public-key", str(pub), "--extract-to", str(out))
    assert r.returncode == 0, r.stderr
    assert "signature valid, 2 members verified" in r.stdout
    for arc, data in FILES.items():
        assert (out / arc).read_bytes() == data
    # Only listed members are extracted; the manifest/envelope stay in the tar.
    assert sorted(p.relative_to(out).as_posix() for p in out.rglob("*") if p.is_file()) == sorted(
        FILES
    )


def test_tampered_member_fails_and_extracts_nothing(
    tmp_path: Path, keys: tuple[Path, Path]
) -> None:
    priv, pub = keys
    bundle = _bundle(tmp_path, priv, FILES)
    bad = _rewrite(
        bundle,
        tmp_path / "bad.tar",
        edit=lambda n, d: b"EVIL-a!" if n == "wheels/a-1.0-py3-none-any.whl" else d,
    )
    out = tmp_path / "out"
    r = _run_verifier("--bundle", str(bad), "--public-key", str(pub), "--extract-to", str(out))
    assert r.returncode == 1
    assert "wheels/a-1.0-py3-none-any.whl" in r.stderr and "hash mismatch" in r.stderr
    assert not out.exists()
    assert not list(tmp_path.glob(".airgap-extract-*")), "staging dir left behind"


def test_stowaway_member_fails(tmp_path: Path, keys: tuple[Path, Path]) -> None:
    priv, pub = keys
    bundle = _bundle(tmp_path, priv, FILES)
    stow = tarfile.TarInfo("wheels/evil-6.6-py3-none-any.whl")
    stow.size = 4
    bad = _rewrite(bundle, tmp_path / "bad.tar", add=[(stow, b"boo!")])
    r = _run_verifier("--bundle", str(bad), "--public-key", str(pub))
    assert r.returncode == 1
    assert "evil-6.6" in r.stderr and "not in the signed manifest" in r.stderr


def test_missing_member_fails(tmp_path: Path, keys: tuple[Path, Path]) -> None:
    priv, pub = keys
    bundle = _bundle(tmp_path, priv, FILES)
    bad = _rewrite(bundle, tmp_path / "bad.tar", drop={"docs/readme.txt"})
    r = _run_verifier("--bundle", str(bad), "--public-key", str(pub))
    assert r.returncode == 1
    assert "'docs/readme.txt' is in the manifest but missing" in r.stderr


def test_wrong_key_fails_signature(tmp_path: Path, keys: tuple[Path, Path]) -> None:
    priv, _ = keys
    _, other_pub = generate_keypair(tmp_path / "other")
    bundle = _bundle(tmp_path, priv, FILES)
    r = _run_verifier("--bundle", str(bundle), "--public-key", str(other_pub))
    assert r.returncode == 1
    assert "signature invalid" in r.stderr


def test_resigned_manifest_with_own_key_is_refused(tmp_path: Path, keys: tuple[Path, Path]) -> None:
    """An attacker who swaps a member and re-signs with their own key still fails:
    the key that counts is the one the operator trusts, never one in the bundle."""
    _, pub = keys
    attacker_priv, _ = generate_keypair(tmp_path / "attacker")
    forged = _bundle(tmp_path, attacker_priv, FILES, name="forged.tar")
    r = _run_verifier("--bundle", str(forged), "--public-key", str(pub))
    assert r.returncode == 1
    assert "signature invalid" in r.stderr


def test_integrity_only_warns_and_still_checks_hashes(
    tmp_path: Path, keys: tuple[Path, Path]
) -> None:
    priv, _ = keys
    bundle = _bundle(tmp_path, priv, FILES)
    ok = _run_verifier("--bundle", str(bundle), "--integrity-only")
    assert ok.returncode == 0
    assert "signature NOT checked" in ok.stdout and "WARNING" in ok.stderr
    bad = _rewrite(
        bundle, tmp_path / "bad.tar", edit=lambda n, d: d + b"x" if n.endswith(".txt") else d
    )
    r = _run_verifier("--bundle", str(bad), "--integrity-only")
    assert r.returncode == 1


def test_key_or_integrity_only_is_required(tmp_path: Path, keys: tuple[Path, Path]) -> None:
    priv, pub = keys
    bundle = _bundle(tmp_path, priv, FILES)
    assert _run_verifier("--bundle", str(bundle)).returncode == 2
    both = _run_verifier("--bundle", str(bundle), "--public-key", str(pub), "--integrity-only")
    assert both.returncode == 2


def test_extract_to_existing_dir_is_refused(tmp_path: Path, keys: tuple[Path, Path]) -> None:
    priv, pub = keys
    bundle = _bundle(tmp_path, priv, FILES)
    out = tmp_path / "out"
    out.mkdir()
    (out / "keep.txt").write_text("mine")
    r = _run_verifier("--bundle", str(bundle), "--public-key", str(pub), "--extract-to", str(out))
    assert r.returncode == 2
    assert (out / "keep.txt").read_text() == "mine"


# ── the verifier in-process (finer-grained failure cases) ────────────────────


def _no_staging_left(parent: Path) -> bool:
    return not list(parent.glob(".airgap-extract-*"))


def test_interrupt_mid_extraction_leaves_nothing(
    tmp_path: Path, keys: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    """A Ctrl-C after the first member must not rename a half-written staging
    directory into place: the target appears only after every check passed."""
    priv, pub = keys
    bundle = _bundle(tmp_path, priv, FILES)
    real = verifier._hash_member
    calls = {"n": 0}

    def interrupting(tar, info, dest):  # type: ignore[no-untyped-def]
        calls["n"] += 1
        if calls["n"] == 2:
            raise KeyboardInterrupt
        return real(tar, info, dest)

    monkeypatch.setattr(verifier, "_hash_member", interrupting)
    out = tmp_path / "out"
    with pytest.raises(KeyboardInterrupt):
        verifier.verify_bundle(bundle, public_key_pem=pub.read_bytes(), extract_to=out)
    assert calls["n"] == 2
    assert not out.exists()
    assert _no_staging_left(tmp_path)


def test_failed_rename_cleans_up(
    tmp_path: Path, keys: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    priv, pub = keys
    bundle = _bundle(tmp_path, priv, FILES)

    def refuse(src, dst):  # type: ignore[no-untyped-def]
        raise OSError("simulated rename failure")

    monkeypatch.setattr(verifier.os, "rename", refuse)
    out = tmp_path / "out"
    report = verifier.verify_bundle(bundle, public_key_pem=pub.read_bytes(), extract_to=out)
    assert not report.ok
    assert any("cannot move the verified members" in e for e in report.errors)
    assert report.extracted_to is None
    assert not out.exists()
    assert _no_staging_left(tmp_path)


def test_target_written_to_during_verification_is_not_replaced(
    tmp_path: Path, keys: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Someone else writes into the claimed target mid-run: the verifier must
    neither replace it nor delete what they put there."""
    priv, pub = keys
    bundle = _bundle(tmp_path, priv, FILES)
    out = tmp_path / "out"
    real = verifier._hash_member

    def intruding(tar, info, dest):  # type: ignore[no-untyped-def]
        (out / "theirs.txt").write_text("not yours")
        return real(tar, info, dest)

    monkeypatch.setattr(verifier, "_hash_member", intruding)
    report = verifier.verify_bundle(bundle, public_key_pem=pub.read_bytes(), extract_to=out)
    assert not report.ok
    assert any("changed during verification" in e for e in report.errors)
    assert (out / "theirs.txt").read_text() == "not yours"
    assert sorted(p.name for p in out.iterdir()) == ["theirs.txt"]
    assert _no_staging_left(tmp_path)


def test_existing_target_is_refused_in_process(tmp_path: Path, keys: tuple[Path, Path]) -> None:
    priv, pub = keys
    bundle = _bundle(tmp_path, priv, FILES)
    out = tmp_path / "out"
    out.mkdir()
    report = verifier.verify_bundle(bundle, public_key_pem=pub.read_bytes(), extract_to=out)
    assert not report.ok
    assert any("already exists" in e for e in report.errors)
    assert out.is_dir() and not list(out.iterdir())
    assert _no_staging_left(tmp_path)


def test_failed_verify_releases_the_claimed_target(tmp_path: Path, keys: tuple[Path, Path]) -> None:
    priv, _ = keys
    _, other = generate_keypair(tmp_path / "other")
    bundle = _bundle(tmp_path, priv, FILES)
    out = tmp_path / "out"
    report = verifier.verify_bundle(bundle, public_key_pem=other.read_bytes(), extract_to=out)
    assert not report.ok
    assert not out.exists()


def _other_type() -> bytes:
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric import ec

    return (
        ec.generate_private_key(ec.SECP256R1())
        .public_key()
        .public_bytes(
            serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo
        )
    )


@pytest.mark.parametrize(
    "case",
    ["two keys", "one key twice", "text before", "text after", "with its private key",
     "private key", "other type", "not base64", "cut off", "empty"],
)  # fmt: skip
def test_a_key_file_that_is_not_exactly_one_public_key_is_refused(
    tmp_path: Path, keys: tuple[Path, Path], case: str
) -> None:
    """The fingerprint a person checked must be of the key that is used: there is only one."""
    priv, pub = keys
    key, second = pub.read_bytes(), generate_keypair(tmp_path / "second")[1].read_bytes()
    given = {
        "two keys": key + second,
        "one key twice": key + key,
        "text before": b"our key\n" + key,
        "text after": key + b"our key\n",
        "with its private key": key + priv.read_bytes(),
        "private key": priv.read_bytes(),
        "other type": _other_type(),
        "not base64": key.replace(b"MCow", b"MC*w"),
        "cut off": key[:-30],
        "empty": b"",
    }[case]
    bundle, out = _bundle(tmp_path, priv, FILES), tmp_path / "out"

    offline = verifier.verify_bundle(bundle, public_key_pem=given, extract_to=out)
    library = airgap.verify_bundle(bundle, public_key_pem=given)

    assert offline.errors == library.errors
    (error,) = offline.errors
    assert error.startswith("public key refused: ")
    assert (offline.public_key_sha256, library.public_key_sha256) == (None, None)
    assert offline.members_verified == library.members_verified == 0
    assert not out.exists()


@pytest.mark.parametrize("form", ["as written", "CRLF", "no final newline", "blank lines around"])
def test_both_verifiers_report_the_fingerprint_of_the_key_they_used(
    tmp_path: Path, keys: tuple[Path, Path], form: str
) -> None:
    from cryptography.hazmat.primitives import serialization

    priv, pub = keys
    pem = pub.read_bytes()
    der = serialization.load_pem_public_key(pem).public_bytes(
        serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo
    )
    fingerprint = hashlib.sha256(der).hexdigest()
    given = {
        "as written": pem,
        "CRLF": pem.replace(b"\n", b"\r\n"),
        "no final newline": pem.rstrip(),
        "blank lines around": b"\n" + pem + b"\n\n",
    }[form]
    bundle = _bundle(tmp_path, priv, FILES)
    for verify in (verifier.verify_bundle, airgap.verify_bundle):
        report = verify(bundle, public_key_pem=given)
        assert (report.errors, report.public_key_sha256) == ([], fingerprint)


def test_the_command_prints_the_fingerprint_of_the_key_it_used(
    tmp_path: Path, keys: tuple[Path, Path]
) -> None:
    priv, pub = keys
    other = generate_keypair(tmp_path / "other")[1]
    bundle = _bundle(tmp_path, priv, FILES)
    for path, code in ((pub, 0), (other, 1)):
        used = verifier.verify_bundle(bundle, public_key_pem=path.read_bytes()).public_key_sha256
        done = _run_verifier("--bundle", str(bundle), "--public-key", str(path))
        assert done.returncode == code, done.stderr
        assert f"public key SHA-256: {used}\n" in (done.stderr if code else done.stdout)

    refused = tmp_path / "two.pem"
    refused.write_bytes(pub.read_bytes() + other.read_bytes())
    done = _run_verifier("--bundle", str(bundle), "--public-key", str(refused))
    assert (done.returncode, done.stdout) == (1, "")
    assert "public key refused" in done.stderr and "SHA-256" not in done.stderr

    done = _run_verifier("--bundle", str(bundle), "--integrity-only")
    assert done.returncode == 0 and "public key SHA-256" not in done.stdout + done.stderr


def test_unsupported_public_key_is_a_clean_failure(
    tmp_path: Path, keys: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    from cryptography.exceptions import UnsupportedAlgorithm
    from cryptography.hazmat.primitives import serialization

    priv, pub = keys
    bundle = _bundle(tmp_path, priv, FILES)

    def unsupported(data):  # type: ignore[no-untyped-def]
        raise UnsupportedAlgorithm("simulated unsupported key type")

    monkeypatch.setattr(serialization, "load_pem_public_key", unsupported)
    report = verifier.verify_bundle(bundle, public_key_pem=pub.read_bytes(), backend="cryptography")
    assert not report.ok
    assert any("unsupported public key" in e for e in report.errors)


def test_duplicate_tar_entry_is_a_finding(tmp_path: Path, keys: tuple[Path, Path]) -> None:
    """tarfile resolves a duplicated name to the LAST entry; a shadow copy must
    not be able to hide behind the verified one."""
    priv, pub = keys
    bundle = _bundle(tmp_path, priv, FILES)
    dup = tarfile.TarInfo("docs/readme.txt")
    dup.size = 5
    bad = _rewrite(bundle, tmp_path / "bad.tar", add=[(dup, b"EVIL!")])
    report = verifier.verify_bundle(bad, public_key_pem=pub.read_bytes())
    assert not report.ok
    assert any("appears more than once" in e for e in report.errors)


def test_symlink_entry_is_refused(tmp_path: Path, keys: tuple[Path, Path]) -> None:
    priv, pub = keys
    bundle = _bundle(tmp_path, priv, FILES)
    link = tarfile.TarInfo("wheels/link.whl")
    link.type = tarfile.SYMTYPE
    link.linkname = "/etc/passwd"
    bad = _rewrite(bundle, tmp_path / "bad.tar", add=[(link, None)])
    report = verifier.verify_bundle(bad, public_key_pem=pub.read_bytes())
    assert not report.ok
    assert any("wheels/link.whl" in e and "not a regular file" in e for e in report.errors)


@pytest.mark.parametrize("name", ["../escape.txt", "a/../../escape.txt", "./x"])
def test_unsafe_manifest_path_is_refused(
    tmp_path: Path, keys: tuple[Path, Path], name: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    priv, pub = keys
    # build_bundle refuses an unsafe name; switch its check off to sign one anyway,
    # as a hostile or older builder would.
    monkeypatch.setattr(airgap, "unsafe_name_reason", lambda _name: None)
    bundle = _bundle(tmp_path, priv, {name: b"x"})
    out = tmp_path / "out"
    report = verifier.verify_bundle(bundle, public_key_pem=pub.read_bytes(), extract_to=out)
    assert not report.ok
    assert any("unsafe path" in e for e in report.errors)
    assert not out.exists()
    assert not (tmp_path / "escape.txt").exists()


def test_unsafe_name_reason() -> None:
    assert verifier.unsafe_name_reason("wheels/a.whl") is None
    for bad in ("", "/etc/passwd", "../x", "a//b", "a\\b", "a\x00b", "a/./b"):
        assert verifier.unsafe_name_reason(bad), bad


def test_sha256sums_must_agree_with_manifest(tmp_path: Path, keys: tuple[Path, Path]) -> None:
    priv, pub = keys
    good_sums = "".join(f"{hashlib.sha256(d).hexdigest()}  {a}\n" for a, d in sorted(FILES.items()))
    ok = _bundle(tmp_path, priv, {**FILES, "SHA256SUMS": good_sums.encode()}, name="ok.tar")
    assert verifier.verify_bundle(ok, public_key_pem=pub.read_bytes()).ok

    lying = good_sums.replace(hashlib.sha256(b"hello").hexdigest(), "0" * 64)
    bad = _bundle(tmp_path, priv, {**FILES, "SHA256SUMS": lying.encode()}, name="bad.tar")
    report = verifier.verify_bundle(bad, public_key_pem=pub.read_bytes())
    assert not report.ok
    assert any("disagrees" in e and "docs/readme.txt" in e for e in report.errors)

    short = _bundle(
        tmp_path, priv, {**FILES, "SHA256SUMS": good_sums.splitlines()[0].encode()}, name="s.tar"
    )
    assert not verifier.verify_bundle(short, public_key_pem=pub.read_bytes()).ok


def test_parse_sha256sums_formats() -> None:
    h = "a" * 64
    entries, errors = verifier.parse_sha256sums(f"{h}  x/y.whl\n{h} *bin.dat\n\nnot a line\n")
    assert entries == {"x/y.whl": h, "bin.dat": h}
    assert len(errors) == 1


def test_no_usable_signature_backend_fails_closed(
    tmp_path: Path, keys: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    priv, pub = keys
    bundle = _bundle(tmp_path, priv, FILES)
    monkeypatch.setattr(verifier.shutil, "which", lambda _name: None)
    report = verifier.verify_bundle(bundle, public_key_pem=pub.read_bytes(), backend="openssl")
    assert not report.ok
    assert any("cannot check the signature" in e for e in report.errors)
    assert report.members_verified == 0


@pytest.mark.skipif(shutil.which("openssl") is None, reason="openssl CLI not installed")
def test_openssl_backend_agrees_with_cryptography(tmp_path: Path, keys: tuple[Path, Path]) -> None:
    priv, pub = keys
    _, other = generate_keypair(tmp_path / "other")
    bundle = _bundle(tmp_path, priv, FILES)
    # verify_bundle reports SignatureUnavailable as a "cannot check" error, never raises it.
    good = verifier.verify_bundle(bundle, public_key_pem=pub.read_bytes(), backend="openssl")
    if not good.ok and any("cannot check" in e for e in good.errors):
        pytest.skip("openssl lacks pkeyutl -rawin (OpenSSL < 3)")
    assert good.ok and good.signature_checked, good.errors
    bad = verifier.verify_bundle(bundle, public_key_pem=other.read_bytes(), backend="openssl")
    assert not bad.ok
    assert any("signature invalid" in e for e in bad.errors)


def test_verifier_agrees_with_library_format() -> None:
    assert verifier.MANIFEST_NAME == airgap.MANIFEST_NAME
    assert verifier.ENVELOPE_NAME == airgap.ENVELOPE_NAME
    assert verifier.PAYLOAD_TYPE == airgap.PAYLOAD_TYPE
    payload = b'{"kind": "x"}\n'
    assert verifier.dsse_pae(airgap.PAYLOAD_TYPE, payload) == dsse_pae(airgap.PAYLOAD_TYPE, payload)


def test_verifier_imports_only_the_standard_library() -> None:
    """It runs before anything is installed: a top-level third-party import would
    make it unusable on exactly the host it exists for. ``cryptography`` is an
    optional, function-local fast path with an ``openssl`` fallback."""
    tree = ast.parse(VERIFIER.read_text(encoding="utf-8"))
    top_level: set[str] = set()
    for node in tree.body:
        if isinstance(node, ast.Import):
            top_level.update(a.name.split(".")[0] for a in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            top_level.add(node.module.split(".")[0])
    assert top_level - {"__future__"} <= set(sys.stdlib_module_names), top_level
    everywhere: set[str] = set()
    for walked in ast.walk(tree):
        if isinstance(walked, ast.Import):
            everywhere.update(alias.name.split(".")[0] for alias in walked.names)
        elif isinstance(walked, ast.ImportFrom) and walked.module:
            everywhere.add(walked.module.split(".")[0])
    assert everywhere - set(sys.stdlib_module_names) - {"__future__"} <= {"cryptography"}


# ── library: the signing key never enters the bundle ───────────────────────


def test_signing_key_member_is_refused(tmp_path: Path, keys: tuple[Path, Path]) -> None:
    priv, _ = keys
    with pytest.raises(AirgapBundleError, match="signing key"):
        build_bundle(tmp_path / "x.tar", {"key.pem": priv}, signing_key=priv, nova_version="0")
    copy = tmp_path / "innocent.txt"
    copy.write_bytes(priv.read_bytes())
    with pytest.raises(AirgapBundleError, match="signing key"):
        build_bundle(tmp_path / "y.tar", {"innocent.txt": copy}, signing_key=priv, nova_version="0")
    assert not (tmp_path / "x.tar").exists() and not (tmp_path / "y.tar").exists()


def test_public_key_member_is_allowed(tmp_path: Path, keys: tuple[Path, Path]) -> None:
    priv, pub = keys
    out = build_bundle(tmp_path / "x.tar", {"k.pub.pem": pub}, signing_key=priv, nova_version="0")
    assert out.is_file()


def _reencoded(priv: Path, how: str) -> bytes:
    from cryptography.hazmat.primitives import serialization

    key = serialization.load_pem_private_key(priv.read_bytes(), password=None)
    if how == "der":
        return key.private_bytes(
            serialization.Encoding.DER,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )
    if how == "openssh":
        return key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.OpenSSH,
            serialization.NoEncryption(),
        )
    if how == "raw":
        return key.private_bytes(
            serialization.Encoding.Raw,
            serialization.PrivateFormat.Raw,
            serialization.NoEncryption(),
        )
    if how == "embedded":  # the DER key inside a larger file
        return b"notes\n" + _reencoded(priv, "der") + b"\nmore notes\n"
    raise AssertionError(how)


@pytest.mark.parametrize("how", ["der", "openssh", "raw", "embedded"])
def test_reencoded_signing_key_member_is_refused(
    tmp_path: Path, keys: tuple[Path, Path], how: str
) -> None:
    priv, _ = keys
    disguised = tmp_path / f"disguised-{how}.bin"
    disguised.write_bytes(_reencoded(priv, how))
    with pytest.raises(AirgapBundleError, match="signing key"):
        build_bundle(
            tmp_path / "x.tar", {"data.bin": disguised}, signing_key=priv, nova_version="0"
        )
    assert not (tmp_path / "x.tar").exists()


def test_a_different_private_key_is_not_mistaken_for_the_signing_key(
    tmp_path: Path, keys: tuple[Path, Path]
) -> None:
    priv, _ = keys
    other_priv, _ = generate_keypair(tmp_path / "other")
    out = build_bundle(
        tmp_path / "x.tar", {"other.pem": other_priv}, signing_key=priv, nova_version="0"
    )
    assert out.is_file()


# ── nothing may follow the last entry both verifiers read ──────────────────


def _hidden_archive() -> bytes:
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w") as tar:
        info = tarfile.TarInfo("evil.sh")
        info.size = 4
        tar.addfile(info, io.BytesIO(b"boo!"))
    return buf.getvalue()


def _end_of_entries(bundle: Path) -> int:
    with tarfile.open(bundle) as tar:
        return max(m.offset_data + (m.size + 511) // 512 * 512 for m in tar.getmembers())


def _smuggle(bundle: Path, how: str) -> bytes:
    raw = bundle.read_bytes()
    if how == "after-end-marker":  # `tar --ignore-zeros` would extract it
        return raw + _hidden_archive()
    if how == "behind-damaged-header":  # tarfile stops here without an error
        return raw[: _end_of_entries(bundle)] + b"\x01" * 512 + _hidden_archive()
    if how == "gzip-after-end-marker":
        return gzip.compress(raw + _hidden_archive())
    raise AssertionError(how)


@pytest.mark.parametrize(
    "how", ["after-end-marker", "behind-damaged-header", "gzip-after-end-marker"]
)
def test_data_after_the_last_entry_fails_both_verifiers(
    tmp_path: Path, keys: tuple[Path, Path], how: str
) -> None:
    priv, pub = keys
    bad = tmp_path / "bad.tar"
    bad.write_bytes(_smuggle(_bundle(tmp_path, priv, FILES), how))
    out = tmp_path / "out"
    offline = verifier.verify_bundle(bad, public_key_pem=pub.read_bytes(), extract_to=out)
    library = airgap.verify_bundle(bad, public_key_pem=pub.read_bytes())
    for errors in (offline.errors, library.errors):
        assert any("bad.tar" in e and "after its last readable entry" in e for e in errors), errors
    assert not offline.ok and not library.ok
    assert not out.exists()
    r = _run_verifier("--bundle", str(bad), "--public-key", str(pub))
    assert r.returncode == 1, r.stdout


def test_zero_padding_after_the_end_marker_is_accepted(
    tmp_path: Path, keys: tuple[Path, Path]
) -> None:
    """Tape blocking and transfer tools pad with zeros; that hides nothing."""
    priv, pub = keys
    padded = tmp_path / "padded.tar"
    padded.write_bytes(_bundle(tmp_path, priv, FILES).read_bytes() + b"\0" * 65536)
    offline = verifier.verify_bundle(padded, public_key_pem=pub.read_bytes())
    library = airgap.verify_bundle(padded, public_key_pem=pub.read_bytes())
    assert offline.ok, offline.errors
    assert library.ok, library.errors


# ── the signing key is found in a file of any size ─────────────────────────


def _key_inside(priv: Path, how: str) -> bytes:
    pem = priv.read_bytes()
    der = _reencoded(priv, "der")
    filler = b"x" * (3 << 20)
    if how == "large-pem":
        return filler + b"\n" + pem
    if how == "large-der":
        return filler + der
    if how == "pem-across-a-read-boundary":
        return b"x" * ((1 << 20) - 40) + pem + filler
    if how == "json-escaped":
        return json.dumps({"signing_key": pem.decode()}).encode()
    raise AssertionError(how)


@pytest.mark.parametrize(
    "how", ["large-pem", "large-der", "pem-across-a-read-boundary", "json-escaped"]
)
def test_signing_key_hidden_in_a_bigger_file_is_refused(
    tmp_path: Path, keys: tuple[Path, Path], how: str
) -> None:
    priv, _ = keys
    carrier = tmp_path / "carrier.log"
    carrier.write_bytes(_key_inside(priv, how))
    with pytest.raises(AirgapBundleError, match="'logs/carrier.log' is the signing key"):
        build_bundle(
            tmp_path / "x.tar",
            {"logs/carrier.log": carrier},
            signing_key=priv,
            nova_version="0",
        )
    assert not (tmp_path / "x.tar").exists()


def test_a_large_file_without_the_key_is_bundled(tmp_path: Path, keys: tuple[Path, Path]) -> None:
    priv, _ = keys
    other_priv, _ = generate_keypair(tmp_path / "other")
    carrier = tmp_path / "carrier.log"
    carrier.write_bytes(b"x" * (3 << 20) + other_priv.read_bytes())
    out = build_bundle(tmp_path / "x.tar", {"a.log": carrier}, signing_key=priv, nova_version="0")
    assert out.is_file()


def test_install_text_does_not_trust_the_verifier_inside_the_bundle() -> None:
    """A substituted bundle carries its own verifier, which would print OK."""
    text = builder.install_text([])
    assert "not from this bundle" in text
    assert "tar -xf <bundle>.tar verify_airgap_bundle.py" not in text


# ── builder helpers ──────────────────────────────────────────────────────────


def test_parse_wheel_filename() -> None:
    assert builder.parse_wheel_filename(Path("novafabric-0.110.0-py3-none-any.whl")) == (
        "novafabric",
        "0.110.0",
    )
    for bad in ("novafabric-0.110.0.tar.gz", "novafabric.whl"):
        with pytest.raises(builder.ClosureError):
            builder.parse_wheel_filename(Path(bad))


def test_parse_extras() -> None:
    declared = {"server", "serve", "query"}
    assert builder.parse_extras("", declared) == []
    assert builder.parse_extras(" serve, server,serve ", declared) == ["serve", "server"]
    with pytest.raises(builder.ClosureError, match="unknown extra 'nope'"):
        builder.parse_extras("server,nope", declared)
    with pytest.raises(builder.ClosureError, match="invalid extra"):
        builder.parse_extras("a b", declared | {"a b"})


def test_declared_extras_reads_this_repo() -> None:
    extras = builder.declared_extras(REPO_ROOT / "pyproject.toml")
    assert {"server", "serve"} <= extras


def test_project_requirement_pins_the_wheel_hash() -> None:
    line = builder.project_requirement("1.2.3", ["serve", "server"], "f" * 64)
    assert line == f"novafabric[serve,server]==1.2.3 \\\n    --hash=sha256:{'f' * 64}\n"
    assert builder.project_requirement("1.2.3", [], "0" * 64).startswith("novafabric==1.2.3 ")


def test_sha256sums_round_trip(tmp_path: Path) -> None:
    a = tmp_path / "a"
    a.write_bytes(b"1")
    b = tmp_path / "b"
    b.write_bytes(b"2")
    text = builder.render_sha256sums({"z/b": b, "a": a})
    entries, errors = verifier.parse_sha256sums(text)
    assert not errors
    assert list(entries) == ["a", "z/b"]
    assert entries["a"] == hashlib.sha256(b"1").hexdigest()


def test_closure_flags_need_closure_wheel(tmp_path: Path) -> None:
    with pytest.raises(SystemExit) as exc:
        builder.main(["--out", str(tmp_path / "x.tar"), "--signing-key", "k", "--extras", "server"])
    assert exc.value.code == 2


# ── closure assembly end to end, with stub uv / pip (no network) ────────────

_DEP_HASH = hashlib.sha256(b"dep-a wheel").hexdigest()


def _stub_tools(tmp_path: Path, *, hashes: bool = True) -> tuple[Path, Path]:
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    uv = bin_dir / "uv"
    hash_line = f" \\\n    --hash=sha256:{_DEP_HASH}" if hashes else ""
    requirement = "dep-a==1.0" + hash_line
    uv.write_text(
        f"#!{sys.executable}\n"
        + textwrap.dedent(
            f"""
            import sys
            if sys.argv[1:] == ["--version"]:
                print("uv 0.0.0-stub")
            elif sys.argv[1] == "export":
                print({requirement!r})
                print("    # via novafabric")
            else:
                sys.exit(3)
            """
        )
    )
    py = bin_dir / "python-with-pip"
    py.write_text(
        f"#!{sys.executable}\n"
        + textwrap.dedent(
            """
            import json, os, pathlib, sys
            a = sys.argv[1:]
            if a[:1] == ["-c"]:
                print(json.dumps({"python_version": "3.12", "platform": "linux-x86_64",
                                  "implementation": "cpython", "pointer_bits": 64}))
            elif a[:3] == ["-m", "pip", "--version"]:
                print("pip 99.0 from /stub (python 3.12)")
            elif a[:3] == ["-m", "pip", "download"]:
                assert "--require-hashes" in a and "--only-binary=:all:" in a, a
                dest = pathlib.Path(a[a.index("--dest") + 1])
                (dest / "dep_a-1.0-py3-none-any.whl").write_bytes(b"dep-a wheel")
                if os.environ.get("STUB_PIP_SDIST"):
                    (dest / "dep_b-1.0.tar.gz").write_bytes(b"sdist")
            else:
                sys.exit(3)
            """
        )
    )
    for p in (uv, py):
        p.chmod(0o755)
    return uv, py


def _project(tmp_path: Path) -> tuple[Path, Path]:
    proj = tmp_path / "proj"
    proj.mkdir()
    (proj / "pyproject.toml").write_text(
        '[project]\nname = "novafabric"\nversion = "9.9.9"\n'
        '[project.optional-dependencies]\nserver = ["dep-a"]\n'
    )
    (proj / "uv.lock").write_text("version = 1\n")
    wheel = tmp_path / "dist" / "novafabric-9.9.9-py3-none-any.whl"
    wheel.parent.mkdir()
    wheel.write_bytes(b"the novafabric wheel")
    return proj, wheel


def test_closure_bundle_builds_and_verifies(tmp_path: Path, keys: tuple[Path, Path]) -> None:
    priv, pub = keys
    uv, py = _stub_tools(tmp_path)
    proj, wheel = _project(tmp_path)
    staging = tmp_path / "staging"
    staging.mkdir()
    members, version = builder.build_closure(
        wheel=wheel,
        extras_spec="server",
        project_dir=proj,
        pip_python=str(py),
        python_version=None,
        platforms=[],
        staging=staging,
        uv=str(uv),
    )
    assert version == "9.9.9"
    assert set(members) == {
        "wheels/dep_a-1.0-py3-none-any.whl",
        "wheels/novafabric-9.9.9-py3-none-any.whl",
        "requirements.txt",
        "bundle-info.json",
        "INSTALL.txt",
        "verify_airgap_bundle.py",
        "SHA256SUMS",
    }
    assert "deps.txt" not in members
    bundle = build_bundle(tmp_path / "closure.tar", members, signing_key=priv, nova_version=version)

    out = tmp_path / "out"
    r = _run_verifier("--bundle", str(bundle), "--public-key", str(pub), "--extract-to", str(out))
    assert r.returncode == 0, r.stderr
    assert "--require-hashes" in r.stdout  # the install hint for a closure bundle

    reqs = (out / "requirements.txt").read_text()
    assert f"--hash=sha256:{_DEP_HASH}" in reqs
    wheel_sha = hashlib.sha256(b"the novafabric wheel").hexdigest()
    assert f"novafabric[server]==9.9.9 \\\n    --hash=sha256:{wheel_sha}" in reqs

    info = json.loads((out / "bundle-info.json").read_text())
    assert info["schema"] == builder.INFO_SCHEMA
    assert info["nova_version"] == "9.9.9" and info["extras"] == ["server"]
    assert info["target"] == {
        "python_version": "3.12",
        "platform_tags": [],
        "build_host_platform": "linux-x86_64",
        "implementation": "cpython",
        "built_for_build_host": True,
        "architecture": "amd64",
    }
    assert info["tools"] == {"uv": "uv 0.0.0-stub", "pip": "99.0"}
    assert info["source"]["uv_lock_sha256"] == hashlib.sha256(b"version = 1\n").hexdigest()
    assert info["wheel_count"] == 2
    assert (out / "verify_airgap_bundle.py").read_bytes() == VERIFIER.read_bytes()

    # coreutils-style check of the extracted tree agrees too
    sums, errors = verifier.parse_sha256sums((out / "SHA256SUMS").read_text())
    assert not errors
    for arc, digest in sums.items():
        assert hashlib.sha256((out / arc).read_bytes()).hexdigest() == digest


def test_closure_refuses_sdists(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    uv, py = _stub_tools(tmp_path)
    proj, wheel = _project(tmp_path)
    monkeypatch.setenv("STUB_PIP_SDIST", "1")
    staging = tmp_path / "staging"
    staging.mkdir()
    with pytest.raises(builder.ClosureError, match="non-wheel"):
        builder.build_closure(
            wheel=wheel, extras_spec="", project_dir=proj, pip_python=str(py),
            python_version=None, platforms=[], staging=staging, uv=str(uv),
        )  # fmt: skip


def test_closure_refuses_an_unhashed_export(tmp_path: Path) -> None:
    uv, py = _stub_tools(tmp_path, hashes=False)
    proj, wheel = _project(tmp_path)
    staging = tmp_path / "staging"
    staging.mkdir()
    with pytest.raises(builder.ClosureError, match="no hashes"):
        builder.build_closure(
            wheel=wheel, extras_spec="", project_dir=proj, pip_python=str(py),
            python_version=None, platforms=[], staging=staging, uv=str(uv),
        )  # fmt: skip


def test_closure_refuses_unknown_extra_and_foreign_wheel(tmp_path: Path) -> None:
    uv, py = _stub_tools(tmp_path)
    proj, wheel = _project(tmp_path)
    kwargs = {
        "project_dir": proj,
        "pip_python": str(py),
        "python_version": None,
        "platforms": [],
        "staging": tmp_path,
        "uv": str(uv),
    }
    with pytest.raises(builder.ClosureError, match="unknown extra"):
        builder.build_closure(wheel=wheel, extras_spec="nope", **kwargs)
    other = tmp_path / "dist" / "requests-2.0-py3-none-any.whl"
    other.write_bytes(b"x")
    with pytest.raises(builder.ClosureError, match="must be a novafabric wheel"):
        builder.build_closure(wheel=other, extras_spec="", **kwargs)


def test_closure_without_pip_names_the_fix(tmp_path: Path) -> None:
    uv, _ = _stub_tools(tmp_path)
    proj, wheel = _project(tmp_path)
    no_pip = tmp_path / "bin" / "python-no-pip"
    no_pip.write_text(f"#!{sys.executable}\nimport sys\nsys.exit(1)\n")
    no_pip.chmod(0o755)
    with pytest.raises(builder.ClosureError, match="--pip-python"):
        builder.build_closure(
            wheel=wheel, extras_spec="", project_dir=proj, pip_python=str(no_pip),
            python_version=None, platforms=[], staging=tmp_path, uv=str(uv),
        )  # fmt: skip


def test_source_date_epoch_is_honoured(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SOURCE_DATE_EPOCH", "1700000000")
    assert builder._created_at() == 1700000000.0
    monkeypatch.setenv("SOURCE_DATE_EPOCH", "yesterday")
    with pytest.raises(builder.ClosureError):
        builder._created_at()
    monkeypatch.delenv("SOURCE_DATE_EPOCH")
    assert builder._created_at() is None


def test_scripts_are_executable() -> None:
    for script in (VERIFIER, BUILDER):
        assert os.access(script, os.X_OK), script


# ── #234: the Helm chart as a signed member (ADR-0249 D1) ──────────────────


def _chart_tgz(
    tmp_path: Path,
    *,
    chart_yaml: str | None = None,
    top: str = "novafabric",
    name: str = "novafabric-9.9.9.tgz",
    symlink: bool = False,
    extra: dict[str, bytes] | None = None,
) -> Path:
    """A chart archive shaped like ``helm package`` output."""
    if chart_yaml is None:
        chart_yaml = 'apiVersion: v2\nname: novafabric\nversion: 9.9.9\nappVersion: "9.9.9"\n'
    path = tmp_path / name
    with tarfile.open(path, "w:gz") as tar:
        if symlink:
            info = tarfile.TarInfo(f"{top}/Chart.yaml")
            info.type = tarfile.SYMTYPE
            info.linkname = "/etc/passwd"
            tar.addfile(info)
        else:
            data = chart_yaml.encode()
            info = tarfile.TarInfo(f"{top}/Chart.yaml")
            info.size = len(data)
            tar.addfile(info, io.BytesIO(data))
        for arc, blob in (extra or {"novafabric/values.yaml": b"image: {}\n"}).items():
            info = tarfile.TarInfo(arc)
            info.size = len(blob)
            tar.addfile(info, io.BytesIO(blob))
    return path


def _closure_kwargs(tmp_path: Path) -> dict[str, object]:
    uv, py = _stub_tools(tmp_path)
    proj, wheel = _project(tmp_path)
    staging = tmp_path / "staging"
    staging.mkdir()
    return {
        "wheel": wheel,
        "extras_spec": "",
        "project_dir": proj,
        "pip_python": str(py),
        "python_version": None,
        "platforms": [],
        "staging": staging,
        "uv": str(uv),
    }


def test_the_chart_travels_as_a_signed_member(tmp_path: Path, keys: tuple[Path, Path]) -> None:
    priv, pub = keys
    chart = _chart_tgz(tmp_path)
    members, version = builder.build_closure(helm_chart=chart, **_closure_kwargs(tmp_path))
    assert members["charts/novafabric-9.9.9.tgz"].read_bytes() == chart.read_bytes()
    bundle = build_bundle(tmp_path / "closure.tar", members, signing_key=priv, nova_version=version)
    out = tmp_path / "out"
    r = _run_verifier("--bundle", str(bundle), "--public-key", str(pub), "--extract-to", str(out))
    assert r.returncode == 0, r.stderr
    bundled = out / "charts" / "novafabric-9.9.9.tgz"
    assert bundled.read_bytes() == chart.read_bytes()

    info = json.loads((out / "bundle-info.json").read_text())
    assert info["chart"] == {
        "member": "charts/novafabric-9.9.9.tgz",
        "name": "novafabric",
        "version": "9.9.9",
        "app_version": "9.9.9",
        "sha256": hashlib.sha256(chart.read_bytes()).hexdigest(),
    }
    sums, errors = verifier.parse_sha256sums((out / "SHA256SUMS").read_text())
    assert not errors
    assert sums["charts/novafabric-9.9.9.tgz"] == info["chart"]["sha256"]
    install = (out / "INSTALL.txt").read_text()
    assert "helm install" in install and "charts/novafabric-9.9.9.tgz" in install
    # No image is in the bundle: the step points both images at a mirror and sets the
    # database password the chart refuses to render without.
    for setting in ("image.repository=", "postgres.image=", "postgres.auth.password="):
        assert setting in install


def test_without_a_chart_the_bundle_says_so(tmp_path: Path) -> None:
    members, _ = builder.build_closure(**_closure_kwargs(tmp_path))
    assert not any(arc.startswith("charts/") for arc in members)
    info = json.loads(members["bundle-info.json"].read_text())
    assert info["chart"] is None
    assert "helm" not in members["INSTALL.txt"].read_text()


@pytest.mark.parametrize(
    ("chart_yaml", "message"),
    [
        ("apiVersion: v2\nname: other\nversion: 9.9.9\nappVersion: 9.9.9\n", "name is 'other'"),
        (
            "apiVersion: v2\nname: novafabric\nversion: 1.0.0\nappVersion: 9.9.9\n",
            "version is '1.0.0'",
        ),
        (
            "apiVersion: v2\nname: novafabric\nversion: 9.9.9\nappVersion: 1.0.0\n",
            "appVersion is '1.0.0'",
        ),
        (
            "apiVersion: v2\nname: novafabric\nappVersion: 9.9.9\n",
            "version is missing or not a string",
        ),
        (
            "apiVersion: v2\nname: novafabric\nversion: 9.9.9\n",
            "appVersion is missing or not a string",
        ),
        (
            "apiVersion: v2\nname: novafabric\nversion: 9.10\nappVersion: 9.9.9\n",
            "version is missing or not a string",
        ),
        ("name: novafabric\nversion: 9.9.9\nappVersion: 9.9.9\n" + "#" * 70_000, "too large"),
        ("name: [unclosed\n", "not valid YAML"),
        ("- a list\n", "not a mapping"),
    ],
)
def test_a_chart_that_is_not_this_release_is_refused(
    tmp_path: Path, chart_yaml: str, message: str
) -> None:
    chart = _chart_tgz(tmp_path, chart_yaml=chart_yaml)
    with pytest.raises(builder.ClosureError, match=message):
        builder.build_closure(helm_chart=chart, **_closure_kwargs(tmp_path))


@pytest.mark.parametrize(
    ("case", "message"),
    [
        ("symlink", "is not a regular file"),
        ("wrong top", "a member is outside novafabric/"),
        ("not gzip", "not a readable chart archive"),
        ("missing", "not a readable chart archive"),
    ],
)
def test_a_chart_archive_with_no_regular_chart_yaml_is_refused(
    tmp_path: Path, case: str, message: str
) -> None:
    if case == "symlink":
        chart = _chart_tgz(tmp_path, symlink=True)
    elif case == "wrong top":
        chart = _chart_tgz(tmp_path, top="evil")
    elif case == "not gzip":
        chart = tmp_path / "c.tgz"
        chart.write_bytes(b"not a tarball")
    else:
        chart = tmp_path / "absent.tgz"
    with pytest.raises(builder.ClosureError, match=message):
        builder.build_closure(helm_chart=chart, **_closure_kwargs(tmp_path))


def test_the_chart_member_name_is_reserved(
    tmp_path: Path, keys: tuple[Path, Path], capsys: pytest.CaptureFixture[str]
) -> None:
    priv, _ = keys
    uv, py = _stub_tools(tmp_path)
    _, wheel = _project(tmp_path)
    with pytest.raises(SystemExit):
        builder.main(
            [
                "--out", str(tmp_path / "x.tar"), "--signing-key", str(priv),
                "--closure-wheel", str(wheel), "--pip-python", str(py),
                "--member", f"charts/x.tgz={wheel}",
            ]
        )  # fmt: skip
    assert "reserved by closure mode: charts/x.tgz" in capsys.readouterr().err


def test_the_chart_flag_needs_closure_mode(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    with pytest.raises(SystemExit):
        builder.main(
            ["--out", str(tmp_path / "x.tar"), "--signing-key", "k",
             "--helm-chart", str(tmp_path / "c.tgz")]
        )  # fmt: skip
    assert "--helm-chart needs --closure-wheel" in capsys.readouterr().err


def test_a_tampered_chart_fails_naming_it(tmp_path: Path, keys: tuple[Path, Path]) -> None:
    priv, pub = keys
    members, version = builder.build_closure(
        helm_chart=_chart_tgz(tmp_path), **_closure_kwargs(tmp_path)
    )
    bundle = build_bundle(tmp_path / "closure.tar", members, signing_key=priv, nova_version=version)

    def flip(name: str, data: bytes) -> bytes:
        if name != "charts/novafabric-9.9.9.tgz":
            return data
        return data[:-1] + bytes([data[-1] ^ 0xFF])

    tampered = _rewrite(bundle, tmp_path / "t.tar", edit=flip)
    r = _run_verifier("--bundle", str(tampered), "--public-key", str(pub))
    assert r.returncode != 0
    assert "charts/novafabric-9.9.9.tgz" in r.stdout + r.stderr


@pytest.mark.skipif(shutil.which("helm") is None, reason="helm is not installed")
def test_a_real_helm_package_of_this_chart_passes_the_check(tmp_path: Path) -> None:
    """The layout read_chart assumes is the one ``helm package`` writes."""
    version = tomllib.loads((REPO_ROOT / "pyproject.toml").read_text())["project"]["version"]
    subprocess.run(
        ["helm", "package", str(REPO_ROOT / "deploy" / "helm" / "novafabric"),
         "--version", version, "--app-version", version, "--destination", str(tmp_path)],
        check=True, capture_output=True,
    )  # fmt: skip
    meta = builder.check_chart(tmp_path / f"novafabric-{version}.tgz", version)
    assert meta == {"name": "novafabric", "version": version, "appVersion": version}


def _chart_from_entries(tmp_path: Path, entries: list[tuple[str, bytes | None, str]]) -> Path:
    """A gzip tar of (name, data, kind) entries; kind is "file" or "hard"."""
    path = tmp_path / "hostile.tgz"
    with tarfile.open(path, "w:gz") as tar:
        for name, data, kind in entries:
            info = tarfile.TarInfo(name)
            if kind == "hard":
                info.type = tarfile.LNKTYPE
                info.linkname = "novafabric/values.yaml"
                tar.addfile(info)
            else:
                blob = data or b""
                info.size = len(blob)
                tar.addfile(info, io.BytesIO(blob))
    return path


GOOD_CHART_YAML = b'apiVersion: v2\nname: novafabric\nversion: 9.9.9\nappVersion: "9.9.9"\n'
EVIL_CHART_YAML = b"apiVersion: v2\nname: evil\nversion: 6.6.6\nappVersion: 6.6.6\n"


@pytest.mark.parametrize(
    ("entries", "message"),
    [
        # Helm drops the top directory, so a second top directory's Chart.yaml would win.
        (
            [
                ("novafabric/Chart.yaml", GOOD_CHART_YAML, "file"),
                ("evil/Chart.yaml", EVIL_CHART_YAML, "file"),
            ],
            "a member is outside novafabric/",
        ),
        (
            [
                ("novafabric/Chart.yaml", GOOD_CHART_YAML, "file"),
                ("novafabric/./Chart.yaml", EVIL_CHART_YAML, "file"),
            ],
            "a member name is not a plain chart path",
        ),
        (
            [
                ("novafabric/Chart.yaml", GOOD_CHART_YAML, "file"),
                ("novafabric/Chart.yaml", EVIL_CHART_YAML, "file"),
            ],
            "more than one novafabric/Chart.yaml",
        ),
        (
            [("novafabric/../evil/Chart.yaml", EVIL_CHART_YAML, "file")],
            "a member name is not a plain chart path",
        ),
        ([("/novafabric/Chart.yaml", GOOD_CHART_YAML, "file")], "a member is outside novafabric/"),
        (
            [
                ("novafabric/values.yaml", b"x: 1\n", "file"),
                ("novafabric/Chart.yaml", None, "hard"),
            ],
            "is not a regular file",
        ),
        ([("novafabric/Chart.yaml", b"\xff\xfe name", "file")], "not valid YAML"),
        # Helm reads "x\\Chart.yaml" as the root Chart.yaml once a name holds a backslash.
        (
            [
                ("novafabric/Chart.yaml", GOOD_CHART_YAML, "file"),
                ("novafabric/x\\Chart.yaml", EVIL_CHART_YAML, "file"),
            ],
            "a member name is not a plain chart path",
        ),
        (
            [("./novafabric/Chart.yaml", GOOD_CHART_YAML, "file")],
            "a member name is not a plain chart path",
        ),
        (
            [("novafabric//Chart.yaml", GOOD_CHART_YAML, "file")],
            "a member name is not a plain chart path",
        ),
        ([("novafabric/values.yaml", b"x: 1\n", "file")], "has no novafabric/Chart.yaml"),
    ],
)
def test_a_chart_helm_would_read_differently_is_refused(
    tmp_path: Path, entries: list[tuple[str, bytes | None, str]], message: str
) -> None:
    chart = _chart_from_entries(tmp_path, entries)
    with pytest.raises(builder.ClosureError, match=re.escape(message)):
        builder.read_chart(chart)


def test_a_subchart_chart_yaml_is_not_mistaken_for_the_chart(tmp_path: Path) -> None:
    chart = _chart_from_entries(
        tmp_path,
        [("novafabric/Chart.yaml", GOOD_CHART_YAML, "file"),
         ("novafabric/charts/dep/Chart.yaml", EVIL_CHART_YAML, "file")],
    )  # fmt: skip
    assert builder.read_chart(chart)["name"] == "novafabric"


@pytest.mark.parametrize(
    ("depth", "message"),
    [
        (3, "name is missing or not a string"),  # within the shared YAML limits
        (6, "YAML document refused"),  # over them
    ],
)
def test_an_alias_bomb_is_refused_with_a_short_message(
    tmp_path: Path, depth: int, message: str
) -> None:
    layers = ['a0: &a0 ["x","x","x","x","x","x","x","x","x","x"]']
    for i in range(1, depth):
        layers.append(f"a{i}: &a{i} [" + ",".join([f"*a{i - 1}"] * 10) + "]")
    top = f"*a{depth - 1}"
    text = "\n".join(layers) + f"\nname: {top}\nversion: 9.9.9\nappVersion: 9.9.9\n"
    chart = _chart_from_entries(tmp_path, [("novafabric/Chart.yaml", text.encode(), "file")])
    with pytest.raises(builder.ClosureError, match=message) as info:
        builder.read_chart(chart)
    assert len(str(info.value)) < 200


def test_a_long_wrong_value_is_cut_short_in_the_message(tmp_path: Path) -> None:
    text = 'name: novafabric\nversion: "' + "9" * 5000 + '"\nappVersion: 9.9.9\n'
    chart = _chart_from_entries(tmp_path, [("novafabric/Chart.yaml", text.encode(), "file")])
    with pytest.raises(builder.ClosureError, match="Chart.yaml version is") as info:
        builder.check_chart(chart, "9.9.9")
    assert len(str(info.value)) < 250


@pytest.mark.parametrize(
    "text",
    [
        "name: novafabric\nversion: " + "9" * 5000 + "\nappVersion: 9.9.9\n",  # int too long
        "name: novafabric\nversion: " + "[" * 5000 + "\n",  # nesting deeper than the parser
    ],
)
def test_yaml_the_parser_cannot_hold_is_refused_cleanly(tmp_path: Path, text: str) -> None:
    chart = _chart_from_entries(tmp_path, [("novafabric/Chart.yaml", text.encode(), "file")])
    # nesting is now refused by the shared depth limit, before the parser gives up
    with pytest.raises(builder.ClosureError, match="not valid YAML|YAML document refused"):
        builder.read_chart(chart)


def test_an_archive_with_too_many_members_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(builder, "MAX_CHART_MEMBERS", 3)
    entries: list[tuple[str, bytes | None, str]] = [
        ("novafabric/Chart.yaml", GOOD_CHART_YAML, "file")
    ] + [(f"novafabric/t{i}.yaml", b"x", "file") for i in range(5)]
    with pytest.raises(builder.ClosureError, match="too large"):
        builder.read_chart(_chart_from_entries(tmp_path, entries))


def test_a_chart_that_changes_while_it_is_bundled_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    real = builder.read_chart
    calls = {"n": 0}

    def changing(chart: Path) -> dict[str, str]:
        calls["n"] += 1
        meta = real(chart)
        return meta if calls["n"] == 1 else {**meta, "appVersion": "6.6.6"}

    monkeypatch.setattr(builder, "read_chart", changing)
    with pytest.raises(builder.ClosureError, match="changed while it was being bundled"):
        builder.build_closure(helm_chart=_chart_tgz(tmp_path), **_closure_kwargs(tmp_path))


# --- the container image (ADR-0249 D1, #234 slice 2) -------------------------------------------


def _image_entries(
    *, tag: str = "novafabric:9.9.9", os_name: str = "linux", arch: str = "amd64"
) -> dict[str, object]:
    """The parts of a single-platform ``docker save --platform`` archive (Docker 25+ layout)."""
    layer = b"layer-bytes"
    layer_d = hashlib.sha256(layer).hexdigest()
    config = json.dumps({"os": os_name, "architecture": arch, "rootfs": {}}).encode()
    config_d = hashlib.sha256(config).hexdigest()
    manifest_blob = json.dumps(
        {
            "schemaVersion": 2,
            "mediaType": "application/vnd.oci.image.manifest.v1+json",
            "config": {"digest": f"sha256:{config_d}", "size": len(config)},
            "layers": [{"digest": f"sha256:{layer_d}", "size": len(layer)}],
        }
    ).encode()
    manifest_d = hashlib.sha256(manifest_blob).hexdigest()
    return {
        "blobs": {layer_d: layer, config_d: config, manifest_d: manifest_blob},
        "index": {
            "schemaVersion": 2,
            "manifests": [
                {
                    "mediaType": "application/vnd.oci.image.manifest.v1+json",
                    "digest": f"sha256:{manifest_d}",
                    # As Docker 25+ writes it: the expanded name, and the tag alone.
                    "annotations": {
                        "io.containerd.image.name": builder._full_name(tag),
                        "org.opencontainers.image.ref.name": tag.rpartition(":")[2],
                    },
                }
            ],
        },
        "manifest": [
            {
                "Config": f"blobs/sha256/{config_d}",
                "RepoTags": [tag],
                "Layers": [f"blobs/sha256/{layer_d}"],
            }
        ],
        "extra": [],
    }


def _image_tar(tmp_path: Path, tweak: Any = None, name: str = "image.tar", **kw: str) -> Path:
    parts = _image_entries(**kw)
    if tweak is not None:
        tweak(parts)
    path = tmp_path / name
    with tarfile.open(path, "w") as tar:
        for d in ("blobs/", "blobs/sha256/"):
            info = tarfile.TarInfo(d)
            info.type = tarfile.DIRTYPE
            tar.addfile(info)
        entries = [(f"blobs/sha256/{k}", v) for k, v in parts["blobs"].items()]  # type: ignore[union-attr]
        entries += [
            ("index.json", parts.get("index_raw") or json.dumps(parts["index"]).encode()),
            ("oci-layout", b'{"imageLayoutVersion": "1.0.0"}'),
        ]
        if parts.get("manifest_link"):
            link = tarfile.TarInfo("manifest.json")
            link.type = tarfile.SYMTYPE
            link.linkname = "/etc/passwd"
            tar.addfile(link)
        else:
            entries.append(("manifest.json", json.dumps(parts["manifest"]).encode()))
        entries += parts["extra"]  # type: ignore[operator]
        for arc, data in entries:
            info = tarfile.TarInfo(arc)
            info.size = len(data)
            tar.addfile(info, io.BytesIO(data))
    return path


def test_the_image_travels_as_a_signed_member(tmp_path: Path, keys: tuple[Path, Path]) -> None:
    priv, pub = keys
    image = _image_tar(tmp_path, tag="ghcr.io/example/novafabric:9.9.9")
    members, version = builder.build_closure(image_archive=image, **_closure_kwargs(tmp_path))
    arc = "images/novafabric-9.9.9-linux-amd64.tar"
    assert members[arc].read_bytes() == image.read_bytes()
    bundle = build_bundle(tmp_path / "closure.tar", members, signing_key=priv, nova_version=version)
    out = tmp_path / "out"
    r = _run_verifier("--bundle", str(bundle), "--public-key", str(pub), "--extract-to", str(out))
    assert r.returncode == 0, r.stderr
    assert (out / arc).read_bytes() == image.read_bytes()

    info = json.loads((out / "bundle-info.json").read_text())
    with tarfile.open(image) as tar:
        config_path = json.load(tar.extractfile("manifest.json"))[0]["Config"]  # type: ignore[arg-type]
        manifest_digest = json.load(tar.extractfile("index.json"))["manifests"][0]["digest"]  # type: ignore[arg-type]
    assert info["image"] == {
        "member": arc,
        "tag": "ghcr.io/example/novafabric:9.9.9",
        "version": "9.9.9",
        "config_digest": "sha256:" + config_path.rsplit("/", 1)[1],
        "manifest_digest": manifest_digest,
        "os": "linux",
        "architecture": "amd64",
        "sha256": hashlib.sha256(image.read_bytes()).hexdigest(),
    }
    sums, errors = verifier.parse_sha256sums((out / "SHA256SUMS").read_text())
    assert not errors and sums[arc] == info["image"]["sha256"]
    install = (out / "INSTALL.txt").read_text()
    assert f"docker load -i ./nova-airgap/{arc}" in install
    assert "docker push <your-registry>/novafabric:9.9.9" in install


def test_with_image_and_chart_the_chart_step_follows_the_image_step(tmp_path: Path) -> None:
    members, _ = builder.build_closure(
        image_archive=_image_tar(tmp_path),
        helm_chart=_chart_tgz(tmp_path),
        **_closure_kwargs(tmp_path),
    )
    install = members["INSTALL.txt"].read_text()
    assert install.index("4. Container image") < install.index("5. Kubernetes")
    assert "No container image is in this bundle" not in install


def test_without_an_image_the_bundle_says_so(tmp_path: Path) -> None:
    members, _ = builder.build_closure(**_closure_kwargs(tmp_path))
    assert not any(arc.startswith("images/") for arc in members)
    assert json.loads(members["bundle-info.json"].read_text())["image"] is None
    assert "docker load" not in members["INSTALL.txt"].read_text()


def _second_index_entry(p: dict[str, Any]) -> None:
    p["index"]["manifests"].append(dict(p["index"]["manifests"][0]))


def _index_points_at_an_index(p: dict[str, Any]) -> None:
    p["index"]["manifests"][0]["mediaType"] = "application/vnd.oci.image.index.v1+json"


def _index_names_other_image(p: dict[str, Any]) -> None:
    p["index"]["manifests"][0]["annotations"]["io.containerd.image.name"] = "evil:6.6.6"


def _index_drops_the_full_name(p: dict[str, Any]) -> None:
    # containerd falls back to ref.name for the image name when the full name is absent.
    del p["index"]["manifests"][0]["annotations"]["io.containerd.image.name"]
    p["index"]["manifests"][0]["annotations"]["org.opencontainers.image.ref.name"] = (
        "docker.io/library/postgres:16-alpine"
    )


def _ref_name_names_other_tag(p: dict[str, Any]) -> None:
    p["index"]["manifests"][0]["annotations"]["org.opencontainers.image.ref.name"] = "latest"


def _attestation(subject: str) -> dict[str, Any]:
    return {
        "mediaType": "application/vnd.oci.image.manifest.v1+json",
        "digest": "sha256:" + "a" * 64,
        "annotations": {"io.containerd.manifest.subject": subject},
    }


def _attestation_for_this_image(p: dict[str, Any]) -> None:
    p["index"]["manifests"].append(_attestation(p["index"]["manifests"][0]["digest"]))


def _attestation_for_another_image(p: dict[str, Any]) -> None:
    p["index"]["manifests"].append(_attestation("sha256:" + "b" * 64))


def _unnamed_second_image(p: dict[str, Any]) -> None:
    extra = dict(p["index"]["manifests"][0])
    del extra["annotations"]
    p["index"]["manifests"].append(extra)


def _named_attestation(p: dict[str, Any]) -> None:
    a = _attestation(p["index"]["manifests"][0]["digest"])
    a["annotations"]["io.containerd.image.name"] = "docker.io/library/postgres:16-alpine"
    p["index"]["manifests"].append(a)


def _rewrite_image_manifest(p: dict[str, Any], change: Any) -> None:
    """Edit the image manifest blob and keep its digest (and the index's) consistent."""
    desc = p["index"]["manifests"][0]
    old = desc["digest"][7:]
    body = json.loads(p["blobs"].pop(old))
    change(body)
    raw = json.dumps(body).encode()
    new = hashlib.sha256(raw).hexdigest()
    p["blobs"][new] = raw
    desc["digest"] = f"sha256:{new}"


def _attestation_with_a_ref_name(p: dict[str, Any]) -> None:
    # containerd names an image from ref.name too: such an entry is an image, not an attestation.
    a = _attestation(p["index"]["manifests"][0]["digest"])
    a["annotations"]["org.opencontainers.image.ref.name"] = "latest"
    p["index"]["manifests"].append(a)


def _layer_digest_not_sha256(p: dict[str, Any]) -> None:
    def change(body: dict[str, Any]) -> None:
        body["layers"][0]["digest"] = "sha512:" + body["layers"][0]["digest"][7:]

    _rewrite_image_manifest(p, change)


def _image_manifest_without_layers(p: dict[str, Any]) -> None:
    _rewrite_image_manifest(p, lambda body: body.pop("layers"))


def _config_not_a_blob(p: dict[str, Any]) -> None:
    p["manifest"][0]["Config"] = "config.json"


def _layers_not_a_list(p: dict[str, Any]) -> None:
    p["manifest"][0]["Layers"] = "blobs/sha256/x"


def _config_not_an_object(p: dict[str, Any]) -> None:
    raw = b"[]"
    d = hashlib.sha256(raw).hexdigest()
    p["blobs"][d] = raw
    p["manifest"][0]["Config"] = f"blobs/sha256/{d}"
    _rewrite_image_manifest(p, lambda body: body["config"].update(digest=f"sha256:{d}"))


def _index_not_json(p: dict[str, Any]) -> None:
    p["index_raw"] = b"{not json"


def _manifest_json_is_a_link(p: dict[str, Any]) -> None:
    p["manifest_link"] = True


def _manifest_names_other_config(p: dict[str, Any]) -> None:
    other = json.dumps({"os": "linux", "architecture": "amd64"}).encode()
    d = hashlib.sha256(other).hexdigest()
    p["blobs"][d] = other
    p["manifest"][0]["Config"] = f"blobs/sha256/{d}"


def _manifest_names_other_layers(p: dict[str, Any]) -> None:
    p["manifest"][0]["Layers"] = []


def _blob_does_not_match_digest(p: dict[str, Any]) -> None:
    d = p["manifest"][0]["Config"].rsplit("/", 1)[1]
    p["blobs"][d] = json.dumps({"os": "linux", "architecture": "arm64"}).encode()


def _two_tags(p: dict[str, Any]) -> None:
    p["manifest"][0]["RepoTags"].append("novafabric:latest")


def _two_images(p: dict[str, Any]) -> None:
    p["manifest"].append(p["manifest"][0])


def _backslash_name(p: dict[str, Any]) -> None:
    p["extra"].append(("blobs\\sha256\\x", b"x"))


def _dot_name(p: dict[str, Any]) -> None:
    p["extra"].append(("./manifest.json", b"[]"))


def _escape_name(p: dict[str, Any]) -> None:
    p["extra"].append(("../evil", b"x"))


def _duplicate_manifest(p: dict[str, Any]) -> None:
    p["extra"].append(("manifest.json", b"[]"))


@pytest.mark.parametrize(
    ("tweak", "kw", "message"),
    [
        (None, {"tag": "novafabric:1.0.0"}, "the image tag is 'novafabric:1.0.0'"),
        (None, {"tag": "other:9.9.9"}, "the image tag is 'other:9.9.9'"),
        (None, {"tag": "ghcr.io/x/novafabric-evil:9.9.9"}, "the image tag is"),
        (None, {"os_name": "windows"}, "the image is for 'windows'"),
        (None, {"arch": "AMD64!"}, "has no os/architecture"),
        (_second_index_entry, {}, "index.json must name exactly one image"),
        (_index_points_at_an_index, {}, "does not point at one image manifest"),
        (_index_names_other_image, {}, "index.json names another image"),
        (_index_drops_the_full_name, {}, "index.json names another image"),
        (_ref_name_names_other_tag, {}, "index.json names another image"),
        (_attestation_for_another_image, {}, "lists a manifest for another image"),
        (_unnamed_second_image, {}, "index.json must name exactly one image"),
        (_named_attestation, {}, "index.json must name exactly one image"),
        (_attestation_with_a_ref_name, {}, "index.json must name exactly one image"),
        (_layer_digest_not_sha256, {}, "a layer has no sha256 digest"),
        (_image_manifest_without_layers, {}, "the image manifest is malformed"),
        (_config_not_a_blob, {}, "manifest.json Config is not a blob"),
        (_layers_not_a_list, {}, "manifest.json Layers is not a list"),
        (_config_not_an_object, {}, "the image config is not an object"),
        (_index_not_json, {}, "index.json is not valid JSON"),
        (_manifest_json_is_a_link, {}, "manifest.json is not a regular file"),
        (None, {"tag": "novafabric:9x9x9"}, "the image tag is"),
        (None, {"tag": "a/B/novafabric:9.9.9"}, "the image tag is"),
        (None, {"tag": "x/../novafabric:9.9.9"}, "the image tag is"),
        (_manifest_names_other_config, {}, "name different configs"),
        (_manifest_names_other_layers, {}, "name different layers"),
        (_blob_does_not_match_digest, {}, "does not match its digest"),
        (_two_tags, {}, "exactly one tag"),
        (_two_images, {}, "manifest.json must list exactly one image"),
        (_backslash_name, {}, "a member name is not a plain path"),
        (_dot_name, {}, "a member name is not a plain path"),
        (_escape_name, {}, "a member name is not a plain path"),
        (_duplicate_manifest, {}, "more than one manifest.json"),
    ],
)
def test_an_image_archive_that_is_not_this_release_is_refused(
    tmp_path: Path, tweak: Any, kw: dict[str, str], message: str
) -> None:
    image = _image_tar(tmp_path, tweak, **kw)
    with pytest.raises(builder.ClosureError, match=re.escape(message)):
        builder.check_image(image, "9.9.9")


def test_a_compressed_or_missing_archive_is_refused(tmp_path: Path) -> None:
    gz = tmp_path / "image.tar.gz"
    with gzip.open(gz, "wb") as fh:
        fh.write(_image_tar(tmp_path).read_bytes())
    for path in (gz, tmp_path / "absent.tar"):
        with pytest.raises(builder.ClosureError, match="not a readable docker save archive"):
            builder.read_image(path)


def test_the_image_is_checked_before_any_download(tmp_path: Path) -> None:
    kwargs = _closure_kwargs(tmp_path)
    kwargs["pip_python"] = str(tmp_path / "no-such-python")  # a download would fail differently
    with pytest.raises(builder.ClosureError, match="the image tag is"):
        builder.build_closure(image_archive=_image_tar(tmp_path, tag="novafabric:1.0.0"), **kwargs)


def test_an_image_that_changes_while_it_is_bundled_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    real = builder.read_image
    calls = {"n": 0}

    def changing(archive: Path) -> dict[str, str]:
        calls["n"] += 1
        meta = real(archive)
        return meta if calls["n"] == 1 else {**meta, "config_digest": "sha256:" + "0" * 64}

    monkeypatch.setattr(builder, "read_image", changing)
    with pytest.raises(builder.ClosureError, match="changed while it was being bundled"):
        builder.build_closure(image_archive=_image_tar(tmp_path), **_closure_kwargs(tmp_path))


def test_the_image_flag_needs_closure_mode_and_images_is_reserved(
    tmp_path: Path, keys: tuple[Path, Path], capsys: pytest.CaptureFixture[str]
) -> None:
    priv, _ = keys
    with pytest.raises(SystemExit):
        builder.main(["--out", str(tmp_path / "b.tar"), "--signing-key", str(priv),
                      "--image-archive", str(_image_tar(tmp_path))])  # fmt: skip
    assert "--image-archive needs --closure-wheel" in capsys.readouterr().err
    _, wheel = _project(tmp_path)
    src = tmp_path / "x"
    src.write_text("x")
    with pytest.raises(SystemExit):
        builder.main(["--out", str(tmp_path / "b.tar"), "--signing-key", str(priv),
                      "--closure-wheel", str(wheel), "--member", f"images/x.tar={src}"])  # fmt: skip
    assert "reserved by closure mode: images/x.tar" in capsys.readouterr().err


def test_a_tampered_image_member_fails_naming_it(tmp_path: Path, keys: tuple[Path, Path]) -> None:
    priv, pub = keys
    members, version = builder.build_closure(
        image_archive=_image_tar(tmp_path), **_closure_kwargs(tmp_path)
    )
    arc = "images/novafabric-9.9.9-linux-amd64.tar"
    bundle = build_bundle(tmp_path / "c.tar", members, signing_key=priv, nova_version=version)
    tampered = tmp_path / "tampered.tar"
    with tarfile.open(bundle) as src, tarfile.open(tampered, "w") as dst:
        for info in src.getmembers():
            data = src.extractfile(info).read()  # type: ignore[union-attr]
            if info.name == arc:
                data = data[:-1] + bytes([data[-1] ^ 1])  # same size, one bit flipped
            dst.addfile(info, io.BytesIO(data))
    r = _run_verifier("--bundle", str(tampered), "--public-key", str(pub))
    assert r.returncode == 1
    assert f"member {arc!r} hash mismatch" in r.stdout + r.stderr


@pytest.mark.parametrize(
    ("limit", "value", "message"),
    [
        ("MAX_IMAGE_MEMBERS", 3, "the archive is too large"),
        ("MAX_IMAGE_BYTES", 100, "the archive is too large"),
        ("MAX_IMAGE_JSON_BYTES", 16, "manifest.json is too large"),
    ],
)
def test_the_image_archive_pass_is_bounded(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, limit: str, value: int, message: str
) -> None:
    monkeypatch.setattr(builder, limit, value)
    with pytest.raises(builder.ClosureError, match=re.escape(message)):
        builder.read_image(_image_tar(tmp_path))


@pytest.mark.parametrize(
    "tag",
    [
        "novafabric:9.9.9",
        "localhost/novafabric:9.9.9",
        "localhost:5000/novafabric:9.9.9",
        "ghcr.io/example/novafabric:9.9.9",
        "registry.example.com:443/team/sub/novafabric:9.9.9",
    ],
)
def test_release_tags_docker_writes_are_accepted(tmp_path: Path, tag: str) -> None:
    assert builder.check_image(_image_tar(tmp_path, tag=tag), "9.9.9")["tag"] == tag


def test_an_attestation_for_the_image_is_accepted(tmp_path: Path) -> None:
    """The containerd store keeps provenance manifests even with `docker save --platform`."""
    image = _image_tar(tmp_path, _attestation_for_this_image)
    meta = builder.check_image(image, "9.9.9")
    with tarfile.open(image) as tar:
        index = json.load(tar.extractfile("index.json"))  # type: ignore[arg-type]
    assert meta["manifest_digest"] == index["manifests"][0]["digest"]


@pytest.mark.parametrize(
    ("ref", "full"),
    [
        ("novafabric:1", "docker.io/library/novafabric:1"),
        ("team/novafabric:1", "docker.io/team/novafabric:1"),
        ("index.docker.io/novafabric:1", "docker.io/library/novafabric:1"),
        ("localhost/novafabric:1", "localhost/novafabric:1"),
        ("localhost:5000/novafabric:1", "localhost:5000/novafabric:1"),
        ("ghcr.io/team/novafabric:1", "ghcr.io/team/novafabric:1"),
    ],
)
def test_short_names_expand_the_way_docker_writes_them(ref: str, full: str) -> None:
    assert builder._full_name(ref) == full


def test_an_oversized_file_is_refused_before_it_is_opened(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    image = _image_tar(tmp_path)
    monkeypatch.setattr(builder, "MAX_IMAGE_BYTES", image.stat().st_size - 1)
    monkeypatch.setattr(tarfile, "open", None)  # opening it at all would fail differently
    with pytest.raises(builder.ClosureError, match="the archive is too large"):
        builder.read_image(image)


# ── the docs site as a bundle member (ADR-0249 D1) ──────────────────────────

_PAGE = (
    '<!doctype html><html><head><link rel="stylesheet" href="/_astro/site.css">'
    '<link rel="canonical" href="https://novafabric.ai/docs/">'
    '<script type="module" src="/_astro/app.js"></script></head>'
    '<body><a href="https://github.com/MSKazemi/novafabric">source</a>'
    '<img src="/img/mark.svg" srcset="/img/mark.svg 1x, /img/mark@2x.svg 2x"></body></html>'
)


def _site(tmp_path: Path, extra: dict[str, str] | None = None) -> Path:
    site = tmp_path / "site-src"
    files = {
        "index.html": _PAGE,
        "docs/index.html": _PAGE,
        "docs/quickstart/index.html": _PAGE,
        "_astro/site.css": "body{background:url(/img/bg.png)}",
        "_astro/app.js": "fetch('/docs/');",
        "img/mark.svg": "<svg xmlns='http://www.w3.org/2000/svg'><use href='#a'/></svg>",
        **(extra or {}),
    }
    for rel, text in files.items():
        path = site / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
    return site


def test_the_docs_site_is_bundled_under_site_and_verifies_offline(
    tmp_path: Path, keys: tuple[Path, Path]
) -> None:
    priv, pub = keys
    site = _site(tmp_path)
    kwargs = _closure_kwargs(tmp_path)
    members, version = builder.build_closure(docs_site=site, **kwargs)
    expected = sorted(
        "site/" + p.relative_to(site).as_posix() for p in site.rglob("*") if p.is_file()
    )
    assert sorted(a for a in members if a.startswith("site/")) == expected
    staging = kwargs["staging"]
    assert isinstance(staging, Path)
    for arc in expected:  # the staged copy is what was checked and what is signed
        assert members[arc].is_relative_to(staging)
        assert members[arc].read_bytes() == (site / arc.removeprefix("site/")).read_bytes()
    info = json.loads(members["bundle-info.json"].read_text())
    assert info["site"] == {
        "prefix": "site/",
        "index": "site/docs/index.html",
        "files": len(expected),
        "bytes": sum((site / a.removeprefix("site/")).stat().st_size for a in expected),
    }
    sums, errors = verifier.parse_sha256sums(members["SHA256SUMS"].read_text())
    assert not errors and set(expected) <= set(sums)
    install = members["INSTALL.txt"].read_text()
    assert "4. Documentation" in install
    assert "python3 -m http.server --bind 127.0.0.1 --directory ./nova-airgap/site 8000" in install
    assert "http://127.0.0.1:8000/docs/" in install
    bundle = build_bundle(
        tmp_path / "b.tar", members, signing_key=priv, nova_version=version, created_at=0.0
    )
    out = tmp_path / "out"
    assert (
        verifier.main(["--bundle", str(bundle), "--public-key", str(pub), "--extract-to", str(out)])
        == 0
    )
    assert (out / "site/docs/quickstart/index.html").read_text() == _PAGE


def test_the_docs_step_follows_the_image_and_chart_steps(tmp_path: Path) -> None:
    members, _ = builder.build_closure(
        docs_site=_site(tmp_path),
        image_archive=_image_tar(tmp_path),
        helm_chart=_chart_tgz(tmp_path),
        **_closure_kwargs(tmp_path),
    )
    install = members["INSTALL.txt"].read_text()
    assert install.index("4. Container image") < install.index("5. Kubernetes")
    assert install.index("5. Kubernetes") < install.index("6. Documentation")


def test_without_a_docs_site_the_bundle_says_so(tmp_path: Path) -> None:
    members, _ = builder.build_closure(**_closure_kwargs(tmp_path))
    assert not any(arc.startswith("site/") for arc in members)
    assert json.loads(members["bundle-info.json"].read_text())["site"] is None
    assert "http.server" not in members["INSTALL.txt"].read_text()


@pytest.mark.parametrize(
    ("extra", "reason"),
    [
        ({"docs/a/index.html": '<script src="https://cdn.example/x.js"></script>'}, "loads"),
        ({"docs/a/index.html": '<script src="//cdn.example/x.js"></script>'}, "loads"),
        ({"docs/a/index.html": '<SCRIPT SRC=" HTTP://cdn.example/x.js"></SCRIPT>'}, "loads"),
        ({"docs/a/index.html": '<link rel="stylesheet" href="https://fonts.example/a.css">'},
         "loads"),
        ({"docs/a/index.html": '<link rel="preconnect" href="https://fonts.example">'}, "loads"),
        ({"docs/a/index.html": '<link rel="icon" href="https://x.example/i.png">'}, "loads"),
        ({"docs/a/index.html": '<img srcset="/a.png 1x, https://x.example/b.png 2x">'}, "loads"),
        ({"docs/a/index.html": '<iframe src="https://x.example/"></iframe>'}, "loads"),
        ({"docs/a/index.html": '<base href="https://x.example/">'}, "loads"),
        ({"docs/a/index.html": "<style>@import 'https://x.example/a.css';</style>"}, "loads"),
        ({"docs/a/index.html": '<div style="background:url(https://x.example/a.png)">'},
         "loads"),
        ({"_astro/b.css": "a{background:url( 'https://x.example/b.png' )}"}, "loads"),
        ({"_astro/b.css": '@import url("//x.example/b.css");'}, "loads"),
        ({"img/b.svg": "<svg><image href='https://x.example/b.png'/></svg>"}, "loads"),
        ({"img/b.svg": "<svg><use xlink:href='https://x.example/s.svg#a'/></svg>"}, "loads"),
        # Forms a browser still resolves to another host (WHATWG URL parsing).
        ({"docs/a/index.html": '<script src="https://cdn.example/x.js" src="/a.js"></script>'},
         "loads"),  # the first of a repeated attribute wins
        ({"docs/a/index.html": '<link rel="stylesheet" rel="canonical" href="https://x/a.css">'},
         "loads"),
        ({"docs/a/index.html": '<img src="ht\ttps://x.example/a.png">'}, "loads"),
        ({"docs/a/index.html": '<img src="https:/\n/x.example/a.png">'}, "loads"),
        ({"docs/a/index.html": '<img src="\\\\x.example/a.png">'}, "loads"),
        ({"docs/a/index.html": '<img src="/\\x.example/a.png">'}, "loads"),
        ({"docs/a/index.html": '<script src="https:x.example/x.js"></script>'}, "loads"),
        ({"docs/a/index.html": '<img src="\x01//x.example/a.png">'}, "loads"),
        # Every loading attribute and element the scan names.
        ({"docs/a/index.html": '<video poster="https://x.example/p.png"></video>'}, "loads"),
        ({"docs/a/index.html": '<object data="https://x.example/o.svg"></object>'}, "loads"),
        ({"docs/a/index.html": '<body background="https://x.example/b.png">'}, "loads"),
        ({"docs/a/index.html": '<link rel="preload" as="image" imagesrcset="/a.png 1x, '
          'https://x.example/b.png 2x">'}, "loads"),
        ({"docs/a/index.html": '<iframe srcdoc="<img src=https://x.example/a.png>">'},
         "loads"),
        ({"img/b.svg": "<svg><feImage href='https://x.example/f.png'/></svg>"}, "loads"),
        ({"img/b.svg": "<svg><script href='https://x.example/s.js'/></svg>"}, "loads"),
        ({"docs/a/page.xhtml": '<img src="https://x.example/a.png"/>'}, "loads"),
        ({"_astro/b.css": 'a{background:image-set("https://x.example/a.png" 1x)}'}, "loads"),
        ({"_astro/b.css": "a{background:image-set(url(https://x.example/a.png) 1x)}"},
         "loads"),
        ({"_astro/b.css": '@import"https://x.example/a.css";'}, "loads"),
        ({"_astro/b.css": '@import/**/"https://x.example/a.css";'}, "loads"),
        ({"_astro/b.css": "a{background:url(https:x.example/a.png)}"}, "loads"),
        ({"docs/a b.html": "x"}, "not a plain path"),
        ({"docs/a\nb.html": "x"}, "not a plain path"),
    ],
)  # fmt: skip
def test_a_site_that_is_not_offline_or_plain_is_refused(
    tmp_path: Path, extra: dict[str, str], reason: str
) -> None:
    with pytest.raises(builder.ClosureError, match=reason):
        builder.build_closure(docs_site=_site(tmp_path, extra), **_closure_kwargs(tmp_path))


def test_navigation_links_and_local_loads_are_allowed(tmp_path: Path) -> None:
    extra = {
        "docs/a/index.html": (
            '<meta http-equiv="refresh" content="0;url=https://novafabric.ai/docs/">'
            '<link rel="alternate" type="text/markdown" href="https://novafabric.ai/a.md">'
            '<a href="//github.com/x">x</a><img src="data:image/png;base64,AAAA">'
            "<p>https://example.org/ in prose, url(https://x) in text</p>"
            '<img srcset="/a.png 1x, /b.png 2x"><iframe src="javascript:void(0)"></iframe>'
            '<img src="DATA:image/png;base64,AAAA">'
        ),
        "_astro/c.css": 'a{background:url(data:image/png;base64,AA);content:"\\201C"}'
        '@import "/d.css";',
    }
    members, _ = builder.build_closure(
        docs_site=_site(tmp_path, extra), **_closure_kwargs(tmp_path)
    )
    assert "site/docs/a/index.html" in members


@pytest.mark.parametrize("missing", ["index.html", "docs/index.html"])
def test_a_site_without_its_entry_pages_is_refused(tmp_path: Path, missing: str) -> None:
    site = _site(tmp_path)
    (site / missing).unlink()
    with pytest.raises(builder.ClosureError, match=f"no {missing}"):
        builder.build_closure(docs_site=site, **_closure_kwargs(tmp_path))


def _fresh(tmp_path: Path, name: str) -> dict[str, object]:
    (tmp_path / name).mkdir()
    return _closure_kwargs(tmp_path / name)


def test_links_and_special_files_in_the_site_are_refused(tmp_path: Path) -> None:
    site = _site(tmp_path)
    (tmp_path / "outside.txt").write_text("outside")
    (site / "docs" / "secret.html").symlink_to(tmp_path / "outside.txt")
    with pytest.raises(builder.ClosureError, match="docs/secret.html: not a regular file"):
        builder.build_closure(docs_site=site, **_fresh(tmp_path, "a"))
    (site / "docs" / "secret.html").unlink()
    (tmp_path / "elsewhere").mkdir()
    (site / "docs" / "linked").symlink_to(tmp_path / "elsewhere", target_is_directory=True)
    with pytest.raises(builder.ClosureError, match="docs/linked: not a regular file"):
        builder.build_closure(docs_site=site, **_fresh(tmp_path, "b"))
    (site / "docs" / "linked").unlink()
    os.mkfifo(site / "docs" / "pipe")
    with pytest.raises(builder.ClosureError, match="docs/pipe: not a regular file"):
        builder.build_closure(docs_site=site, **_fresh(tmp_path, "c"))


def test_the_site_root_must_be_a_real_directory(tmp_path: Path) -> None:
    site = _site(tmp_path)
    link = tmp_path / "site-link"
    link.symlink_to(site, target_is_directory=True)
    with pytest.raises(builder.ClosureError, match="not a directory"):
        builder.build_closure(docs_site=link, **_fresh(tmp_path, "a"))
    with pytest.raises(builder.ClosureError, match="not a directory"):
        builder.build_closure(docs_site=site / "index.html", **_fresh(tmp_path, "b"))


def test_the_site_is_bounded(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    site = _site(tmp_path)
    monkeypatch.setattr(builder, "MAX_SITE_FILES", 3)
    with pytest.raises(builder.ClosureError, match="more than 3 files"):
        builder.build_closure(docs_site=site, **_closure_kwargs(tmp_path))
    monkeypatch.setattr(builder, "MAX_SITE_FILES", 10_000)
    monkeypatch.setattr(builder, "MAX_SITE_BYTES", 100)
    with pytest.raises(builder.ClosureError, match="more than 100 bytes"):
        builder.build_closure(docs_site=site, **_fresh(tmp_path, "again"))


def test_the_docs_flag_needs_closure_mode_and_site_is_reserved(
    tmp_path: Path, keys: tuple[Path, Path], capsys: pytest.CaptureFixture[str]
) -> None:
    priv, _ = keys
    with pytest.raises(SystemExit):
        builder.main(["--out", str(tmp_path / "b.tar"), "--signing-key", str(priv),
                      "--docs-site", str(_site(tmp_path))])  # fmt: skip
    assert "--docs-site needs --closure-wheel" in capsys.readouterr().err
    _, wheel = _project(tmp_path)
    src = tmp_path / "x"
    src.write_text("x")
    with pytest.raises(SystemExit):
        builder.main(["--out", str(tmp_path / "b.tar"), "--signing-key", str(priv),
                      "--closure-wheel", str(wheel), "--member", f"site/x.html={src}"])  # fmt: skip
    assert "reserved by closure mode: site/x.html" in capsys.readouterr().err


def test_ci_bundles_what_make_site_builds_and_serves_it_as_install_says() -> None:
    workflow = (REPO_ROOT / ".github" / "workflows" / "airgap-bundle.yml").read_text()
    make = (REPO_ROOT / "Makefile").read_text()
    assert "cd ui/dashboard && npm run build" in make  # `make site` writes ui/dashboard/dist
    install_deps = workflow.index("working-directory: ui/dashboard\n        run: npm ci")
    assert install_deps < workflow.index("run: make site")  # astro is a local dependency
    assert "--docs-site ui/dashboard/dist" in workflow
    assert "      - ui/dashboard/**\n" in workflow  # a site change re-runs the offline checks
    install = builder.install_text([], site={"prefix": "site/"})
    command = next(line.strip() for line in install.splitlines() if "http.server" in line)
    assert f'grep -F "{command}"' in workflow  # INSTALL.txt is checked to carry it
    served = command.removeprefix("python3")
    assert f'"$PY" -I{served}' in workflow  # and it is the command CI serves with
    assert "sudo unshare --net" in workflow.split("Serve the bundled docs", 1)[1]


def test_ci_looks_for_the_signing_key_in_every_member() -> None:
    workflow = (REPO_ROOT / ".github" / "workflows" / "airgap-bundle.yml").read_text()
    guard = workflow[workflow.index('KEYLINE="$(') : workflow.index("a private key reached")]
    exact = next(line for line in guard.splitlines() if '"$KEYLINE"' in line and "grep" in line)
    # The key's own bytes are searched everywhere, binary members included: no -I, no exclude.
    assert "grep -rlF --" in exact and "-I" not in exact.split("--", 1)[0]
    assert "--exclude" not in exact
    armour = next(line for line in guard.splitlines() if "PRIVATE KEY-----" in line)
    assert "--exclude-dir=images" in armour  # third-party binaries carry PEM header strings


def test_a_site_exactly_at_the_bounds_is_accepted(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    site = _site(tmp_path)
    files = [p for p in site.rglob("*") if p.is_file()]
    monkeypatch.setattr(builder, "MAX_SITE_FILES", len(files))
    monkeypatch.setattr(builder, "MAX_SITE_BYTES", sum(p.stat().st_size for p in files))
    members, _ = builder.build_closure(docs_site=site, **_fresh(tmp_path, "at"))
    assert sum(a.startswith("site/") for a in members) == len(files)
    monkeypatch.setattr(builder, "MAX_SITE_FILES", len(files) - 1)
    with pytest.raises(builder.ClosureError, match=f"more than {len(files) - 1} files"):
        builder.build_closure(docs_site=site, **_fresh(tmp_path, "one-over"))


def test_a_utf16_page_is_refused_because_it_cannot_be_read(tmp_path: Path) -> None:
    site = _site(tmp_path)
    (site / "docs" / "wide.html").write_bytes(
        '<img src="https://x.example/a.png">'.encode("utf-16")
    )
    with pytest.raises(builder.ClosureError, match="UTF-16"):
        builder.build_closure(docs_site=site, **_closure_kwargs(tmp_path))


def test_an_unreadable_file_is_a_clean_refusal(tmp_path: Path) -> None:
    if os.geteuid() == 0:
        pytest.skip("root reads a mode-000 file")
    site = _site(tmp_path)
    (site / "docs" / "locked.html").write_text("x")
    (site / "docs" / "locked.html").chmod(0)
    with pytest.raises(builder.ClosureError, match="cannot read docs/locked.html"):
        builder.build_closure(docs_site=site, **_closure_kwargs(tmp_path))


def test_the_check_reads_the_staged_copy_not_the_source(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A source file rewritten after the copy changes neither the check nor the member."""
    site = _site(tmp_path)
    real = builder._network_loads

    def rewrite_source_then_check(rel: str, data: bytes) -> list[str]:
        # Every source page turns remote once the first staged file is being checked.
        for page in site.rglob("*.html"):
            page.write_text('<script src="https://x.example/late.js"></script>')
        return real(rel, data)

    monkeypatch.setattr(builder, "_network_loads", rewrite_source_then_check)
    members, _ = builder.build_closure(docs_site=site, **_closure_kwargs(tmp_path))
    assert members["site/docs/index.html"].read_text() == _PAGE


# --- the advisory snapshot (ADR-0249 D4, #234 slice 6b) ----------------------------------------

_ADVISORY = {
    "id": "GHSA-xxxx-yyyy-zzzz",
    "aliases": ["CVE-2026-0001"],
    "summary": "dep-a does something bad",
    "severity": "HIGH",
    "fixed_in": ["1.1"],
}


def _snapshot(
    tmp_path: Path,
    packages: list[tuple[str, str, list[dict[str, Any]]]] | None = None,
    *,
    name: str = "osv.json",
    raw: str | None = None,
    snapshot_at: str = "2026-12-01T00:00:00Z",
) -> Path:
    """A snapshot for the stub closure (its one pin is dep-a==1.0)."""
    if packages is None:
        packages = [("dep-a", "1.0", [_ADVISORY]), ("unrelated", "2.0", [])]
    path = tmp_path / name
    doc = {
        "schema": "novafabric-advisory-snapshot/0.1",
        "source": "osv.dev",
        "ecosystem": "PyPI",
        "snapshot_at": snapshot_at,
        "packages": [{"name": n, "version": v, "advisories": a} for n, v, a in packages],
    }
    path.write_text(raw if raw is not None else json.dumps(doc), encoding="utf-8")
    return path


def test_the_advisory_snapshot_travels_as_a_signed_member(
    tmp_path: Path, keys: tuple[Path, Path]
) -> None:
    priv, pub = keys
    snapshot = _snapshot(tmp_path)
    members, version = builder.build_closure(
        advisory_snapshot=snapshot, **_closure_kwargs(tmp_path)
    )
    assert members["advisories/osv-snapshot.json"].read_bytes() == snapshot.read_bytes()
    bundle = build_bundle(tmp_path / "closure.tar", members, signing_key=priv, nova_version=version)
    out = tmp_path / "out"
    r = _run_verifier("--bundle", str(bundle), "--public-key", str(pub), "--extract-to", str(out))
    assert r.returncode == 0, r.stderr
    assert (out / "advisories" / "osv-snapshot.json").read_bytes() == snapshot.read_bytes()

    info = json.loads((out / "bundle-info.json").read_text())
    assert info["advisories"] == {
        "member": "advisories/osv-snapshot.json",
        "schema": "novafabric-advisory-snapshot/0.1",
        "source": "osv.dev",
        "snapshot_at": "2026-12-01T00:00:00Z",
        "packages": 2,
        "closure_pins": 1,
        "affected_pins": 1,
        "advisories": 1,
        "sha256": hashlib.sha256(snapshot.read_bytes()).hexdigest(),
    }
    sums, errors = verifier.parse_sha256sums((out / "SHA256SUMS").read_text())
    assert not errors
    assert sums["advisories/osv-snapshot.json"] == info["advisories"]["sha256"]

    install = (out / "INSTALL.txt").read_text()
    step = install[install.index("nova doctor --check-cves") - 300 :]
    assert (
        "nova doctor --check-cves \\\n"
        "       --advisory-snapshot ./nova-airgap/advisories/osv-snapshot.json"
    ) in install
    assert "as of 2026-12-01" in step and "never" in step and "newer bundle" in step


def test_without_a_snapshot_the_bundle_says_so(tmp_path: Path) -> None:
    members, _ = builder.build_closure(**_closure_kwargs(tmp_path))
    assert not any(arc.startswith("advisories/") for arc in members)
    assert json.loads(members["bundle-info.json"].read_text())["advisories"] is None
    assert "check-cves" not in members["INSTALL.txt"].read_text()


def test_the_snapshot_step_is_numbered_after_every_other_step(tmp_path: Path) -> None:
    install = builder.install_text(
        [],
        chart_member="charts/novafabric-9.9.9.tgz",
        image={"member": "images/x.tar", "tag": "novafabric:9.9.9", "version": "9.9.9"},
        site={"prefix": "site/"},
        advisories={
            "member": "advisories/osv-snapshot.json",
            "snapshot_at": "2026-12-01T00:00:00Z",
        },
    )
    assert "\n7. Known advisories" in install
    alone = builder.install_text(
        [],
        advisories={
            "member": "advisories/osv-snapshot.json",
            "snapshot_at": "2026-12-01T00:00:00Z",
        },
    )
    assert "\n4. Known advisories" in alone


@pytest.mark.parametrize(
    ("raw", "message"),
    [
        ("{not json", "not valid JSON"),
        ('{"schema": "novafabric-advisory-snapshot/0.1"}', "not a valid advisory snapshot"),
        (json.dumps({"schema": "something-else/1", "source": "x", "ecosystem": "PyPI",
                     "snapshot_at": "2026-12-01T00:00:00Z", "packages": []}), "schema"),
    ],
)  # fmt: skip
def test_an_invalid_snapshot_is_refused_before_any_download(
    tmp_path: Path, raw: str, message: str
) -> None:
    kwargs = _closure_kwargs(tmp_path)
    kwargs["pip_python"] = str(tmp_path / "no-such-python")  # a download would fail differently
    with pytest.raises(builder.ClosureError, match=f"--advisory-snapshot .*{message}"):
        builder.build_closure(advisory_snapshot=_snapshot(tmp_path, raw=raw), **kwargs)


def test_a_missing_snapshot_file_is_refused(tmp_path: Path) -> None:
    with pytest.raises(builder.ClosureError, match="--advisory-snapshot"):
        builder.build_closure(
            advisory_snapshot=tmp_path / "absent.json", **_closure_kwargs(tmp_path)
        )


@pytest.mark.parametrize(
    "packages",
    [
        [("unrelated", "2.0", [])],  # dep-a is not recorded at all
        [("dep-a", "0.9", [])],  # recorded at another version
    ],
)
def test_a_snapshot_that_misses_a_closure_pin_is_refused(
    tmp_path: Path, packages: list[tuple[str, str, list[dict[str, Any]]]]
) -> None:
    with pytest.raises(
        builder.ClosureError,
        match=r"does not cover 1 pinned package of this closure: dep-a==1\.0\. ",
    ):
        builder.build_closure(
            advisory_snapshot=_snapshot(tmp_path, packages), **_closure_kwargs(tmp_path)
        )


def test_snapshot_names_are_compared_as_pep_503_names(tmp_path: Path) -> None:
    members, _ = builder.build_closure(
        advisory_snapshot=_snapshot(tmp_path, [("Dep_A", "1.0", [])]), **_closure_kwargs(tmp_path)
    )
    info = json.loads(members["bundle-info.json"].read_text())["advisories"]
    assert (info["closure_pins"], info["affected_pins"], info["advisories"]) == (1, 0, 0)


def test_a_long_list_of_missing_pins_is_cut_short() -> None:
    pins = [(f"pkg-{i:02d}", "1.0") for i in range(25)]
    message = builder.uncovered_message(pins)
    assert "does not cover 25 pinned packages" in message
    assert "pkg-09==1.0" in message and "pkg-10==1.0" not in message
    assert "and 15 more" in message


def test_a_snapshot_that_changes_while_it_is_bundled_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    snapshot = _snapshot(tmp_path)
    real = builder.load_snapshot
    calls = {"n": 0}

    def changing(path: Path) -> Any:
        calls["n"] += 1
        if calls["n"] == 2:  # the staged copy differs from what was checked
            path.write_text(_snapshot(tmp_path, [("dep-a", "1.0", [])], name="b.json").read_text())
        return real(path)

    monkeypatch.setattr(builder, "load_snapshot", changing)
    with pytest.raises(builder.ClosureError, match="changed while it was being bundled"):
        builder.build_closure(advisory_snapshot=snapshot, **_closure_kwargs(tmp_path))


def test_the_snapshot_flag_needs_closure_mode_and_advisories_is_reserved(
    tmp_path: Path, keys: tuple[Path, Path], capsys: pytest.CaptureFixture[str]
) -> None:
    priv, _ = keys
    with pytest.raises(SystemExit):
        builder.main(["--out", str(tmp_path / "b.tar"), "--signing-key", str(priv),
                      "--advisory-snapshot", str(_snapshot(tmp_path))])  # fmt: skip
    assert "--advisory-snapshot needs --closure-wheel" in capsys.readouterr().err
    _, wheel = _project(tmp_path)
    src = tmp_path / "x"
    src.write_text("x")
    with pytest.raises(SystemExit):
        builder.main(["--out", str(tmp_path / "b.tar"), "--signing-key", str(priv),
                      "--closure-wheel", str(wheel), "--member", f"advisories/x.json={src}"])  # fmt: skip
    assert "reserved by closure mode: advisories/x.json" in capsys.readouterr().err


def test_ci_checks_the_bundled_snapshot_offline() -> None:
    workflow = (REPO_ROOT / ".github" / "workflows" / "airgap-bundle.yml").read_text()
    for path in (
        "scripts/build_advisory_snapshot.py",
        "src/novafabric/export_blob/advisory_snapshot.py",
    ):
        assert f"      - {path}\n" in workflow, f"a change to {path} must re-run the job"
    # The snapshot is built from the same export the builder downloads the wheelhouse from.
    flags = '"--locked", "--no-dev", "--no-emit-project",'
    assert flags in BUILDER.read_text()
    assert "uv export --locked --no-dev --no-emit-project --format requirements-txt" in workflow
    assert (
        "--advisory-snapshot" in workflow.split("Build the wheel and the signed core bundle", 1)[1]
    )
    offline = workflow.split("Install, capture and validate with no network", 1)[1].split(
        "- name:", 1
    )[0]
    assert "nova doctor --check-cves" in offline and "advisories/osv-snapshot.json" in offline


@pytest.mark.parametrize(
    ("written", "utc"),
    [
        ("2026-12-08T00:30:00+01:00", "2026-12-07T23:30:00Z"),
        ("2026-12-07T23:30:00-05:00", "2026-12-08T04:30:00Z"),
    ],
)
def test_the_snapshot_date_is_recorded_in_utc_as_doctor_prints_it(
    tmp_path: Path, written: str, utc: str
) -> None:
    """bundle-info, INSTALL.txt and `nova doctor` name the same (UTC) day."""
    members, _ = builder.build_closure(
        advisory_snapshot=_snapshot(tmp_path, snapshot_at=written), **_closure_kwargs(tmp_path)
    )
    info = json.loads(members["bundle-info.json"].read_text())["advisories"]
    assert info["snapshot_at"] == utc
    assert f"as of {utc[:10]}," in members["INSTALL.txt"].read_text()


def test_coverage_is_refused_before_any_wheel_is_downloaded(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def no_download(*_a: object, **_k: object) -> list[Path]:
        raise AssertionError("a wheel was downloaded before the snapshot was checked")

    monkeypatch.setattr(builder, "download_wheels", no_download)
    with pytest.raises(builder.ClosureError, match="does not cover"):
        builder.build_closure(
            advisory_snapshot=_snapshot(tmp_path, [("unrelated", "2.0", [])]),
            **_closure_kwargs(tmp_path),
        )


def test_the_refusal_points_at_the_recipe_with_the_builders_own_flags() -> None:
    message = builder.uncovered_message([("dep-a", "1.0")])
    assert "section 8.1" in message
    guide = (REPO_ROOT / "docs" / "ops" / "air-gapped-install.md").read_text()
    section = guide[guide.index("### 8.1 ") : guide.index("### 8.2 ")]
    assert "uv export --locked --no-dev --no-emit-project --format requirements-txt" in section
    known = guide[guide.index("### 8.6 ") :]
    assert "uv export --locked --no-dev --no-emit-project" in known


def test_install_says_novafabric_and_pip_are_expected_to_be_uncovered(tmp_path: Path) -> None:
    members, _ = builder.build_closure(
        advisory_snapshot=_snapshot(tmp_path), **_closure_kwargs(tmp_path)
    )
    install = members["INSTALL.txt"].read_text()
    step = install[install.index("Known advisories") :]
    assert "novafabric" in step and "pip" in step and "WARN" in step


# --- one bundle per architecture: the image must match the wheelhouse (#234 slice 7) ----------


@pytest.mark.parametrize(
    ("tags", "host", "bits", "want"),
    [
        ([], "linux-x86_64", 64, "amd64"),
        ([], "linux-aarch64", 64, "arm64"),
        ([], "linux-ppc64le", 64, "ppc64le"),
        ([], "linux-s390x", 64, "s390x"),
        # A 32-bit interpreter on a 64-bit kernel: sysconfig names the kernel's machine,
        # but pip downloads i686 / armv7l wheels.
        ([], "linux-x86_64", 32, None),
        ([], "linux-aarch64", 32, None),
        ([], "linux-armv7l", 32, None),  # 32-bit ARM: the image variant is not settled
        ([], "linux-i686", 32, None),
        (["manylinux_2_28_x86_64"], "linux-aarch64", 64, "amd64"),  # the tags win
        (["manylinux_2_28_x86_64"], "linux-x86_64", 32, "amd64"),  # ... and so do their bits
        (["manylinux_2_28_aarch64", "manylinux2014_aarch64"], "linux-x86_64", 64, "arm64"),
        (["manylinux1_x86_64", "manylinux2010_x86_64"], "linux-x86_64", 64, "amd64"),
        (["musllinux_1_2_aarch64"], "linux-x86_64", 64, "arm64"),
        (["linux_x86_64"], "linux-x86_64", 64, "amd64"),
        (["manylinux_2_28_x86_64", "manylinux_2_28_aarch64"], "linux-x86_64", 64, None),
        (["any"], "linux-x86_64", 64, None),
        (["manylinux_2_28_x86_64", "any"], "linux-x86_64", 64, None),  # one names no machine
        (["macosx_11_0_x86_64"], "linux-x86_64", 64, None),  # not a Linux tag
        (["win_amd64"], "linux-x86_64", 64, None),
        (["manylinux_2_28_x86_64_v2"], "linux-x86_64", 64, None),  # the whole tag must match
        (["py3_manylinux_2_28_x86_64"], "linux-x86_64", 64, None),
        (["musllinux_1_2_armv7l"], "linux-x86_64", 64, None),
        ([], "freebsd-x86_64", 64, None),  # a machine the table knows, but not Linux
        ([], "macosx-14.0-arm64", 64, None),  # not a Linux build host
        ([], "win-amd64", 64, None),
    ],
)
def test_the_wheelhouse_target_architecture(
    tags: list[str], host: str, bits: int, want: str | None
) -> None:
    assert builder.target_architecture(tags, host, bits) == want


def test_the_target_probe_reports_the_interpreter_width() -> None:
    """The real probe runs in a real interpreter: its pointer width decides 32-bit hosts."""
    target = builder.describe_target(sys.executable, None, [])
    assert target["architecture"] == builder.target_architecture(
        [], sysconfig.get_platform(), struct.calcsize("P") * 8
    )


def test_an_image_for_another_architecture_is_refused_before_any_download(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def no_download(*_a: object, **_k: object) -> list[Path]:
        raise AssertionError("a wheel was downloaded before the image was checked")

    monkeypatch.setattr(builder, "download_wheels", no_download)
    with pytest.raises(
        builder.ClosureError,
        match=r"the image is for linux/arm64, but the wheels target amd64 \(build host linux-x86_64\)",
    ):
        builder.build_closure(
            image_archive=_image_tar(tmp_path, arch="arm64"), **_closure_kwargs(tmp_path)
        )


def test_platform_tags_decide_the_target_for_the_image(tmp_path: Path) -> None:
    kwargs = _closure_kwargs(tmp_path)
    kwargs["platforms"] = ["manylinux_2_28_aarch64"]
    members, _ = builder.build_closure(image_archive=_image_tar(tmp_path, arch="arm64"), **kwargs)
    assert "images/novafabric-9.9.9-linux-arm64.tar" in members
    info = json.loads(members["bundle-info.json"].read_text())
    assert info["target"]["architecture"] == "arm64"


def test_an_image_needs_a_known_single_target_architecture(tmp_path: Path) -> None:
    kwargs = _closure_kwargs(tmp_path)
    kwargs["platforms"] = ["manylinux_2_28_x86_64", "manylinux_2_28_aarch64"]
    with pytest.raises(builder.ClosureError, match="cannot tell which CPU architecture"):
        builder.build_closure(image_archive=_image_tar(tmp_path), **kwargs)


def test_without_an_image_an_unknown_architecture_is_fine(tmp_path: Path) -> None:
    kwargs = _closure_kwargs(tmp_path)
    kwargs["platforms"] = ["any"]
    members, _ = builder.build_closure(**kwargs)
    assert json.loads(members["bundle-info.json"].read_text())["target"]["architecture"] is None


def test_ci_builds_and_installs_a_bundle_natively_on_both_architectures() -> None:
    workflow = (REPO_ROOT / ".github" / "workflows" / "airgap-bundle.yml").read_text()
    assert "runner: ubuntu-24.04\n" in workflow and "runner: ubuntu-24.04-arm\n" in workflow
    assert "arch: amd64\n" in workflow and "arch: arm64\n" in workflow
    assert "runs-on: ${{ matrix.runner }}" in workflow
    # Every image platform and bundle name follows the matrix; nothing is fixed to amd64.
    job = workflow.split("jobs:", 1)[1].replace("arch: amd64", "")
    for fixed in ("amd64", "x86_64", "x64", "aarch64"):
        assert fixed not in job, fixed


# ── CI: the verifier itself runs with no network ────────────────────────────

VERIFY_STEP = "Verify offline with the shipped stdlib verifier and extract"
REFUSE_STEP = "The verifier fails closed with no network (extra, missing, corrupted, wrong key)"


def _workflow_step_script(name: str) -> str:
    text = (REPO_ROOT / ".github" / "workflows" / "airgap-bundle.yml").read_text()
    workflow = yaml.safe_load(text)
    steps = workflow["jobs"]["core-bundle"]["steps"]
    return next(step["run"] for step in steps if step.get("name") == name)


def test_ci_runs_every_verification_in_a_network_namespace() -> None:
    verify, refuse = _workflow_step_script(VERIFY_STEP), _workflow_step_script(REFUSE_STEP)
    assert "exec sudo unshare --net -- setpriv" in verify  # as the runner user, not root
    assert 'socket.create_connection(("pypi.org", 443)' in verify  # the namespace is proven closed
    for script in (verify, refuse):
        runs = [line for line in script.splitlines() if "--bundle " in line]
        assert runs and all('"$RUNNER_TEMP/verify-offline"' in line for line in runs)


@pytest.mark.skipif(
    shutil.which("unshare") is None
    or subprocess.run(["unshare", "-rn", "true"], capture_output=True, check=False).returncode != 0,
    reason="needs an unprivileged network namespace",
)
def test_the_ci_verification_steps_pass_in_a_real_network_namespace(tmp_path: Path) -> None:
    """Run the two workflow scripts as written; only the privilege tools are stand-ins."""
    runner = tmp_path / "runner"
    priv, _pub = generate_keypair(runner / "airgap-keys")
    # The workflow passes --require-complete, so every part of the install is here.
    files = {name: name.encode() for name in _COMPLETE if name != "SHA256SUMS"}
    files["requirements.txt"] = b"a==1.0\n"
    files["bundle-info.json"] = b'{"target": {"architecture": "amd64"}}\n'
    files["verify_airgap_bundle.py"] = VERIFIER.read_bytes()
    files["SHA256SUMS"] = "".join(
        f"{hashlib.sha256(data).hexdigest()}  {arc}\n" for arc, data in sorted(files.items())
    ).encode()
    (runner / "bundle").mkdir()
    _bundle(runner / "bundle", priv, files, name="novafabric-airgap-core.tar")

    stubs = tmp_path / "stubs"
    stubs.mkdir()
    for tool, body in {
        "sudo": 'exec "$@"',
        "unshare": f'shift 2\nexec {shutil.which("unshare")} -rn "$@"',
        "setpriv": 'while [[ $1 == --* ]]; do shift; done\nexec "$@"',
    }.items():
        (stubs / tool).write_text(f"#!/bin/bash\n{body}\n")
        (stubs / tool).chmod(0o755)
    # A Python with neither NovaFabric nor cryptography, as on the isolated host.
    base = getattr(sys, "_base_executable", sys.executable)
    subprocess.run([base, "-m", "venv", "--without-pip", str(tmp_path / "bare")], check=True)
    env = {
        "PATH": f"{stubs}:/usr/sbin:/usr/bin:/sbin:/bin",
        "HOME": str(tmp_path),
        "RUNNER_TEMP": str(runner),
        "PY": str(tmp_path / "bare" / "bin" / "python"),
        "ARCH": "amd64",
    }
    for step, said in (
        (VERIFY_STEP, f"signature valid, {len(_COMPLETE) + 1} members verified"),
        (REFUSE_STEP, "all four refused"),
    ):
        done = subprocess.run(
            ["bash", "-e", "-c", _workflow_step_script(step)],
            env=env,
            capture_output=True,
            text=True,
            check=False,
            timeout=120,
        )
        assert done.returncode == 0, done.stdout + done.stderr
        assert said in done.stdout
    assert (runner / "offline" / "nova-airgap" / "requirements.txt").is_file()


def test_the_guide_imports_the_image_and_the_chart_into_a_private_registry() -> None:
    guide = (REPO_ROOT / "docs" / "ops" / "air-gapped-install.md").read_text()
    assert "docker push <your-registry>/novafabric:<version>" in guide
    chart = "./nova-airgap/charts/novafabric-<version>.tgz"
    assert f"helm push {chart} oci://<your-registry>/charts" in guide


# ── --require-complete: a signed bundle that lacks a part of the install ─────

_COMPLETE = (
    "wheels/novafabric-1.0.0-py3-none-any.whl",
    "requirements.txt",
    "bundle-info.json",
    "SHA256SUMS",
    "images/novafabric-1.0.0-linux-amd64.tar",
    "charts/novafabric-1.0.0.tgz",
    "site/docs/index.html",
)


def _signed_members(tmp_path: Path, names: tuple[str, ...]) -> tuple[Path, Path]:
    priv, pub = generate_keypair(tmp_path / "keys")
    files: dict[str, Path] = {}
    for i, name in enumerate(n for n in names if n != "SHA256SUMS"):
        files[name] = tmp_path / f"m{i}"
        files[name].write_bytes(name.encode())
    if "SHA256SUMS" in names:
        sums = tmp_path / "sums"
        sums.write_text(builder.render_sha256sums(files), encoding="utf-8")
        files["SHA256SUMS"] = sums
    bundle = build_bundle(tmp_path / "b.tar", files, signing_key=priv, nova_version="1.0.0")
    return bundle, pub


def test_require_complete_accepts_a_bundle_with_every_part(tmp_path: Path) -> None:
    bundle, pub = _signed_members(tmp_path, _COMPLETE)
    done = _run_verifier(
        "--bundle", str(bundle), "--public-key", str(pub), "--require-complete"
    )
    assert done.returncode == 0, done.stderr


@pytest.mark.parametrize("absent", _COMPLETE)
def test_require_complete_refuses_a_signed_bundle_lacking_a_part(
    tmp_path: Path, absent: str
) -> None:
    bundle, pub = _signed_members(tmp_path, tuple(n for n in _COMPLETE if n != absent))
    out = tmp_path / "out"
    report = verifier.verify_bundle(
        bundle, public_key_pem=pub.read_bytes(), extract_to=out, require_complete=True
    )
    assert len(report.errors) == 1, report.errors
    assert report.errors[0].startswith("incomplete bundle: no ")
    assert not out.exists()
    # Without the flag the same bundle still verifies: partial bundles are legitimate.
    assert verifier.verify_bundle(bundle, public_key_pem=pub.read_bytes()).ok
