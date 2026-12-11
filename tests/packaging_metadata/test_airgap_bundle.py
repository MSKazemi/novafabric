"""Air-gap bundle format (ADR-0249 slice 1).

The acceptance criteria this slice owns: round-trip verification with zero
network; **tamper → fails naming the member**; a stowaway member (present
but unsigned) is a finding; the wrong key fails the signature, not the
hashes.
"""

from __future__ import annotations

import io
import json
import tarfile
from pathlib import Path

import pytest

from novafabric.evidence.signing import generate_keypair
from novafabric.export_blob.airgap import (
    AirgapBundleError,
    build_bundle,
    verify_bundle,
)


@pytest.fixture()
def keys(tmp_path: Path) -> tuple[Path, bytes]:
    priv, pub = generate_keypair(tmp_path / "keys")
    return priv, pub.read_bytes()


@pytest.fixture()
def bundle(tmp_path: Path, keys: tuple[Path, bytes]) -> tuple[Path, bytes]:
    priv, pub_pem = keys
    (tmp_path / "a.whl").write_bytes(b"wheel-bytes")
    (tmp_path / "sbom.json").write_bytes(b'{"components": []}')
    out = build_bundle(
        tmp_path / "bundle.tar",
        {"wheels/a.whl": tmp_path / "a.whl", "sbom.json": tmp_path / "sbom.json"},
        signing_key=priv,
        nova_version="0.0.0-test",
    )
    return out, pub_pem


def test_round_trip_verifies(bundle: tuple[Path, bytes]) -> None:
    path, pub = bundle
    result = verify_bundle(path, public_key_pem=pub)
    assert result.ok, result.errors
    assert result.members_verified == 2


def test_tampered_member_fails_by_name(bundle: tuple[Path, bytes], tmp_path: Path) -> None:
    path, pub = bundle
    tampered = tmp_path / "tampered.tar"
    with tarfile.open(path) as src, tarfile.open(tampered, "w") as dst:
        for info in src.getmembers():
            data = src.extractfile(info).read()  # type: ignore[union-attr]
            if info.name == "wheels/a.whl":
                data = b"EVIL" + data[4:]
            info.size = len(data)
            dst.addfile(info, io.BytesIO(data))
    result = verify_bundle(tampered, public_key_pem=pub)
    assert not result.ok
    assert any("wheels/a.whl" in e and "hash mismatch" in e for e in result.errors)


def test_stowaway_member_is_a_finding(bundle: tuple[Path, bytes], tmp_path: Path) -> None:
    path, pub = bundle
    with_extra = tmp_path / "extra.tar"
    with tarfile.open(path) as src, tarfile.open(with_extra, "w") as dst:
        for info in src.getmembers():
            dst.addfile(info, src.extractfile(info))
        stow = tarfile.TarInfo("stowaway.bin")
        stow.size = 4
        dst.addfile(stow, io.BytesIO(b"boo!"))
    result = verify_bundle(with_extra, public_key_pem=pub)
    assert not result.ok
    assert any("stowaway.bin" in e and "not in the signed manifest" in e for e in result.errors)


def test_wrong_key_fails_signature(bundle: tuple[Path, bytes], tmp_path: Path) -> None:
    path, _ = bundle
    _, other_pub = generate_keypair(tmp_path / "other-keys")
    result = verify_bundle(path, public_key_pem=other_pub.read_bytes())
    assert not result.ok
    assert any("signature invalid" in e for e in result.errors)


def test_empty_bundle_refused(tmp_path: Path, keys: tuple[Path, bytes]) -> None:
    priv, _ = keys
    with pytest.raises(AirgapBundleError, match="empty"):
        build_bundle(tmp_path / "x.tar", {}, signing_key=priv, nova_version="0")


def test_reserved_names_refused(tmp_path: Path, keys: tuple[Path, bytes]) -> None:
    priv, _ = keys
    (tmp_path / "f").write_bytes(b"x")
    with pytest.raises(AirgapBundleError, match="reserved"):
        build_bundle(
            tmp_path / "x.tar",
            {"airgap-manifest.json": tmp_path / "f"},
            signing_key=priv,
            nova_version="0",
        )


def test_deterministic_given_created_at(tmp_path: Path, keys: tuple[Path, bytes]) -> None:
    """Same inputs + pinned timestamp → byte-identical manifest inventory
    (signatures over identical bytes; reproducibility is the air-gap ethos)."""
    priv, pub_pem = keys
    (tmp_path / "m.bin").write_bytes(b"data")
    a = build_bundle(
        tmp_path / "a.tar", {"m.bin": tmp_path / "m.bin"},
        signing_key=priv, nova_version="1", created_at=1700000000.0,
    )
    b = build_bundle(
        tmp_path / "b.tar", {"m.bin": tmp_path / "m.bin"},
        signing_key=priv, nova_version="1", created_at=1700000000.0,
    )
    with tarfile.open(a) as ta, tarfile.open(b) as tb:
        ma = ta.extractfile("airgap-manifest.json").read()  # type: ignore[union-attr]
        mb = tb.extractfile("airgap-manifest.json").read()  # type: ignore[union-attr]
    assert ma == mb
    assert verify_bundle(a, public_key_pem=pub_pem).ok


# ── the builder never signs a bundle the offline verifier refuses ──────────


@pytest.mark.parametrize(
    "arcname", ["../escape.txt", "a/../../escape.txt", "/etc/x", "./x", "a//b", "a\\b", ""]
)
def test_unsafe_member_name_refused(
    tmp_path: Path, keys: tuple[Path, bytes], arcname: str
) -> None:
    priv, _ = keys
    (tmp_path / "f").write_bytes(b"x")
    with pytest.raises(AirgapBundleError, match="unsafe"):
        build_bundle(tmp_path / "x.tar", {arcname: tmp_path / "f"}, signing_key=priv, nova_version="0")
    assert not (tmp_path / "x.tar").exists()


def test_symlinked_member_source_refused(tmp_path: Path, keys: tuple[Path, bytes]) -> None:
    priv, _ = keys
    (tmp_path / "real.whl").write_bytes(b"wheel")
    (tmp_path / "link.whl").symlink_to(tmp_path / "real.whl")
    with pytest.raises(AirgapBundleError, match="not a regular file"):
        build_bundle(
            tmp_path / "x.tar",
            {"wheels/link.whl": tmp_path / "link.whl"},
            signing_key=priv,
            nova_version="0",
        )
    assert not (tmp_path / "x.tar").exists()


def test_built_members_are_regular_tar_entries(bundle: tuple[Path, bytes]) -> None:
    path, _ = bundle
    with tarfile.open(path) as tar:
        assert all(info.isfile() for info in tar.getmembers())


# ── the library verifier applies the offline verifier's structural rules ────


def _rewrite(src: Path, dst: Path, add: list[tuple[tarfile.TarInfo, bytes | None]]) -> Path:
    with tarfile.open(src) as s, tarfile.open(dst, "w") as d:
        for info in s.getmembers():
            d.addfile(info, s.extractfile(info))
        for info, data in add:
            d.addfile(info, io.BytesIO(data) if data is not None else None)
    return dst


def test_symlink_entry_is_refused_not_followed(
    bundle: tuple[Path, bytes], tmp_path: Path
) -> None:
    path, pub = bundle
    link = tarfile.TarInfo("wheels/link.whl")
    link.type = tarfile.SYMTYPE
    link.linkname = "/etc/passwd"
    result = verify_bundle(_rewrite(path, tmp_path / "bad.tar", [(link, None)]), public_key_pem=pub)
    assert not result.ok
    assert any("wheels/link.whl" in e and "not a regular file" in e for e in result.errors)


def test_inventoried_member_replaced_by_a_link_is_refused(
    tmp_path: Path, keys: tuple[Path, bytes]
) -> None:
    """A hard link to a same-content member hashes as the original; it is still refused."""
    priv, pub = keys
    (tmp_path / "a").write_bytes(b"same")
    (tmp_path / "b").write_bytes(b"same")
    built = build_bundle(
        tmp_path / "ok.tar", {"a": tmp_path / "a", "b": tmp_path / "b"},
        signing_key=priv, nova_version="0",
    )
    bad = tmp_path / "bad.tar"
    with tarfile.open(built) as s, tarfile.open(bad, "w") as d:
        for info in s.getmembers():
            if info.name == "b":
                hard = tarfile.TarInfo("b")
                hard.type = tarfile.LNKTYPE
                hard.linkname = "a"
                d.addfile(hard)
            else:
                d.addfile(info, s.extractfile(info))
    result = verify_bundle(bad, public_key_pem=pub)
    assert not result.ok
    assert any("'b'" in e and "not a regular file" in e for e in result.errors)


def test_duplicate_entry_is_a_finding(bundle: tuple[Path, bytes], tmp_path: Path) -> None:
    path, pub = bundle
    dup = tarfile.TarInfo("sbom.json")
    data = b'{"components": []}'  # the same bytes: the repeat alone is the finding
    dup.size = len(data)
    result = verify_bundle(_rewrite(path, tmp_path / "dup.tar", [(dup, data)]), public_key_pem=pub)
    assert not result.ok
    assert any("appears more than once" in e for e in result.errors)


def test_size_mismatch_is_named(tmp_path: Path, keys: tuple[Path, bytes]) -> None:
    """A member whose size disagrees with the manifest fails before it is hashed."""
    priv, pub = keys
    (tmp_path / "m.bin").write_bytes(b"data")
    built = build_bundle(
        tmp_path / "ok.tar", {"m.bin": tmp_path / "m.bin"}, signing_key=priv, nova_version="0"
    )
    bad = tmp_path / "bad.tar"
    with tarfile.open(built) as s, tarfile.open(bad, "w") as d:
        for info in s.getmembers():
            body = s.extractfile(info).read()  # type: ignore[union-attr]
            if info.name == "m.bin":
                body = b"data-and-more"
            info.size = len(body)
            d.addfile(info, io.BytesIO(body))
    result = verify_bundle(bad, public_key_pem=pub)
    assert not result.ok
    assert any("m.bin" in e and "size mismatch" in e for e in result.errors)


@pytest.mark.parametrize(
    "envelope",
    [b"not json", b"[]", b'{"signatures": []}', b'{"payload": "%%%", "payloadType": "x"}'],
)
def test_malformed_envelope_is_reported_not_raised(
    bundle: tuple[Path, bytes], tmp_path: Path, envelope: bytes
) -> None:
    path, pub = bundle
    bad = tmp_path / "bad.tar"
    with tarfile.open(path) as s, tarfile.open(bad, "w") as d:
        for info in s.getmembers():
            body = s.extractfile(info).read()  # type: ignore[union-attr]
            if info.name == "airgap-manifest.dsse.json":
                body = envelope
            info.size = len(body)
            d.addfile(info, io.BytesIO(body))
    result = verify_bundle(bad, public_key_pem=pub)
    assert not result.ok
    assert result.members_verified == 0
    assert any("envelope is malformed" in e for e in result.errors)


def test_envelope_of_another_payload_type_is_refused(
    bundle: tuple[Path, bytes], tmp_path: Path
) -> None:
    path, pub = bundle
    bad = tmp_path / "bad.tar"
    with tarfile.open(path) as s, tarfile.open(bad, "w") as d:
        for info in s.getmembers():
            body = s.extractfile(info).read()  # type: ignore[union-attr]
            if info.name == "airgap-manifest.dsse.json":
                env = json.loads(body)
                env["payloadType"] = "application/vnd.in-toto+json"
                body = json.dumps(env).encode()
            info.size = len(body)
            d.addfile(info, io.BytesIO(body))
    result = verify_bundle(bad, public_key_pem=pub)
    assert not result.ok
    assert any("payloadType" in e for e in result.errors)


def test_not_a_tar_is_reported_not_raised(tmp_path: Path, keys: tuple[Path, bytes]) -> None:
    _, pub = keys
    junk = tmp_path / "junk.tar"
    junk.write_bytes(b"\x00not a tar at all" * 3)
    result = verify_bundle(junk, public_key_pem=pub)
    assert not result.ok
    assert result.errors


def test_missing_bundle_is_reported_not_raised(tmp_path: Path, keys: tuple[Path, bytes]) -> None:
    _, pub = keys
    result = verify_bundle(tmp_path / "absent.tar", public_key_pem=pub)
    assert not result.ok
    assert any("not a readable tar" in e for e in result.errors)
