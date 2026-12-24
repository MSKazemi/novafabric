"""Both air-gap verifiers bound the headers of a bundle before ``tarfile`` reads them.

The bundle is opened before its signature can be checked, so its headers come from whoever
sent the file. ``tarfile`` reads an extended header whole into memory and parses a chain of
them recursively: a 65 kB file took 256 MiB, or ended in a ``RecursionError``.
"""

from __future__ import annotations

import gzip
import io
import tarfile
from pathlib import Path

import pytest

from novafabric import _bounded_tar
from novafabric.evidence.signing import generate_keypair
from novafabric.export_blob import airgap
from packaging_metadata.test_airgap_closure import FILES, _bundle, _run_verifier, verifier

END = b"\0" * (2 * tarfile.BLOCKSIZE)
LIMITS = (
    "MAX_EXTENDED_HEADER_BYTES",
    "MAX_TOTAL_EXTENDED_HEADER_BYTES",
    "MAX_TOTAL_GLOBAL_HEADER_BYTES",
    "MAX_HEADER_CHAIN",
)


@pytest.fixture()
def keys(tmp_path: Path) -> tuple[Path, Path]:
    return generate_keypair(tmp_path / "keys")


def _header(kind: bytes, size: int) -> bytes:
    """One header block that announces *size* bytes. The bytes themselves are not there."""
    info = tarfile.TarInfo("x")
    info.type = kind
    info.size = size
    return info.tobuf(format=tarfile.GNU_FORMAT)


def _pax(name: str, headers: dict[str, str]) -> bytes:
    info = tarfile.TarInfo(name)
    info.pax_headers = headers
    return info.tobuf(format=tarfile.PAX_FORMAT)


OVER = _bounded_tar.MAX_EXTENDED_HEADER_BYTES + 1
#: What stands in the archive, and what the refusal says.
HOSTILE = {
    "pax header": (_header(tarfile.XHDTYPE, OVER), "extended tar header"),
    "GNU long name": (_header(tarfile.GNUTYPE_LONGNAME, OVER), "extended tar header"),
    "old GNU sparse": (_header(tarfile.GNUTYPE_SPARSE, 0), "sparse"),
    "pax sparse 0.0": (_pax("x", {"GNU.sparse.size": "0"}), "sparse"),
    "pax sparse 0.1": (_pax("x", {"GNU.sparse.map": "0,0"}), "sparse"),
    "pax sparse 1.0": (_pax("x", {"GNU.sparse.major": "1", "GNU.sparse.minor": "0"}), "sparse"),
    # Each one alone, without the entry it describes.
    "chain": (
        _pax("x", {"comment": "c"})[: -tarfile.BLOCKSIZE] * 3000 + _pax("x", {"comment": "c"}),
        "too many",
    ),
}


@pytest.mark.parametrize("behind_an_entry", [False, True])
@pytest.mark.parametrize("form", sorted(HOSTILE))
def test_both_verifiers_refuse_the_header(
    tmp_path: Path, keys: tuple[Path, Path], form: str, behind_an_entry: bool
) -> None:
    raw, reason = HOSTILE[form]
    first = tarfile.TarInfo("first").tobuf() if behind_an_entry else b""
    bad = tmp_path / "bad.tar"
    public = keys[1].read_bytes()
    for data in (first + raw + END, gzip.compress(first + raw + END)):
        bad.write_bytes(data)
        out = tmp_path / "out"
        offline = verifier.verify_bundle(bad, public_key_pem=public, extract_to=out)
        library = airgap.verify_bundle(bad, public_key_pem=public)
        for ok, errors in ((offline.ok, offline.errors), (library.ok, library.errors)):
            assert not ok
            assert len(errors) == 1 and reason in errors[0], errors
        assert not out.exists()


def test_the_headers_of_one_bundle_are_bounded_together(
    tmp_path: Path, keys: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(_bounded_tar, "MAX_TOTAL_EXTENDED_HEADER_BYTES", 10_000)
    monkeypatch.setattr(verifier, "MAX_TOTAL_EXTENDED_HEADER_BYTES", 10_000)
    bad = tmp_path / "bad.tar"
    bad.write_bytes(b"".join(_pax(f"f{i}", {"comment": "c" * 900}) for i in range(20)) + END)
    public = keys[1].read_bytes()
    for errors in (
        verifier.verify_bundle(bad, public_key_pem=public).errors,
        airgap.verify_bundle(bad, public_key_pem=public).errors,
    ):
        assert len(errors) == 1 and "together exceed" in errors[0], errors


def test_global_headers_have_a_smaller_total(tmp_path: Path, keys: tuple[Path, Path]) -> None:
    one = tarfile.TarInfo.create_pax_global_header({"a": "c" * 600_000})
    two = tarfile.TarInfo.create_pax_global_header({"b": "c" * 600_000})
    bad = tmp_path / "bad.tar"
    bad.write_bytes(one + two + tarfile.TarInfo("x").tobuf() + END)
    public = keys[1].read_bytes()
    for errors in (
        verifier.verify_bundle(bad, public_key_pem=public).errors,
        airgap.verify_bundle(bad, public_key_pem=public).errors,
    ):
        assert len(errors) == 1 and "global" in errors[0], errors


def test_a_truncated_compressed_bundle_is_a_finding(
    tmp_path: Path, keys: tuple[Path, Path]
) -> None:
    """It raised ``EOFError`` out of both verifiers."""
    priv, pub = keys
    whole = gzip.compress(_bundle(tmp_path, priv, FILES).read_bytes())
    bad = tmp_path / "cut.tar.gz"
    bad.write_bytes(whole[: len(whole) // 2])
    assert not verifier.verify_bundle(bad, public_key_pem=pub.read_bytes()).ok
    assert not airgap.verify_bundle(bad, public_key_pem=pub.read_bytes()).ok


def test_a_bundle_with_long_names_still_verifies(tmp_path: Path, keys: tuple[Path, Path]) -> None:
    priv, pub = keys
    files = {f"site/{'d' * 120}/é-{i}.html": b"x" for i in range(50)}
    good = _bundle(tmp_path, priv, files)
    result = airgap.verify_bundle(good, public_key_pem=pub.read_bytes())
    assert result.ok, result.errors
    assert result.members_verified == 50
    done = _run_verifier("--bundle", str(good), "--public-key", str(pub))
    assert done.returncode == 0, done.stdout + done.stderr


def test_a_chain_as_long_as_real_tools_write_is_read(tmp_path: Path) -> None:
    """A global header, a pax header and the two GNU long names, in front of one entry."""
    parts = [tarfile.TarInfo.create_pax_global_header({"a": "b"})]
    parts.append(_pax("x", {"comment": "c"})[: -tarfile.BLOCKSIZE])
    for kind in (tarfile.GNUTYPE_LONGLINK, tarfile.GNUTYPE_LONGNAME):
        parts.append(_header(kind, 2) + b"n\0".ljust(tarfile.BLOCKSIZE, b"\0"))
    raw = b"".join(parts) + tarfile.TarInfo("x").tobuf() + END
    for bounded in (_bounded_tar.bounded_tarinfo(), verifier.bounded_tarinfo()):
        with tarfile.open(fileobj=io.BytesIO(raw), tarinfo=bounded) as tar:
            assert len(tar.getmembers()) == 1


def test_the_script_has_the_limits_of_the_library() -> None:
    for name in LIMITS:
        assert getattr(verifier, name) == getattr(_bounded_tar, name), name
