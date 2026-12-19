"""Checking a seal writes nothing into the capsule or the Merkle log.

A test that snapshots a tree around an export is only meaningful if nothing else
changes that tree meanwhile. A ``sqlite3`` connection sits in a reference cycle
(its statement cache), so an unclosed one is closed whenever the cycle collector
happens to run, which checkpoints the log and removes ``-wal`` and ``-shm``.
The helper that seals a test capsule therefore closes its log itself.
"""

from __future__ import annotations

import gc
import hashlib
from collections.abc import Iterator
from pathlib import Path

import pytest
from _adverse_action_capsule import call, make_capsule, valid_facet

from novafabric.compliance.export.finance._sealed_read import CorruptCapsuleError
from novafabric.compliance.export.finance.adverse_action_collect import (
    collect_capsule_facts,
)
from novafabric.trust.novaseal.capsule_verify import verify_capsule
from novafabric.trust.novaseal.config import load_signing_profile
from novafabric.trust.novaseal.merkle import MerkleLog


def _capsule(tmp_path: Path) -> Path:
    return make_capsule(
        tmp_path,
        calls=[call("mc-001")],
        inputs={"application.json": b'{"applicant_ref": "sha256:abc"}'},
        facet=valid_facet(),
    )


def _tree(root: Path) -> dict[str, str]:
    """Every entry under *root*: its name, and the digest of a file's bytes."""
    return {
        p.relative_to(root).as_posix(): (
            hashlib.sha256(p.read_bytes()).hexdigest() if p.is_file() else "directory"
        )
        for p in sorted(root.rglob("*"))
    }


def test_sealing_a_test_capsule_leaves_no_open_log(tmp_path: Path) -> None:
    gc.disable()  # only an explicit close may tidy the log
    try:
        _capsule(tmp_path)
        left = sorted(p.name for p in (tmp_path / ".seal-work").glob("merkle.db*"))
    finally:
        gc.enable()

    assert left == ["merkle.db"]


@pytest.fixture(params=["log closed", "leftover WAL"])
def sealed(
    request: pytest.FixtureRequest, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> Iterator[tuple[Path, Path]]:
    """A sealed capsule and its Merkle log, which the seal check is configured to read."""
    cap = _capsule(tmp_path)
    work = tmp_path / ".seal-work"
    log = work / "merkle.db"
    home = tmp_path / "home"
    home.mkdir()
    (home / "novaseal.yaml").write_text(
        f"profile: local\nkey_path: {work / 'seal.key'}\ncert_path: {work / 'seal.crt'}\n"
        f"merkle_db: {log}\ntsa_url: ''\n"
    )
    monkeypatch.setenv("NOVAFABRIC_HOME", str(home))
    assert load_signing_profile() is not None  # the log below is really consulted

    writer = None
    if request.param == "leftover WAL":
        writer = MerkleLog(log)
        writer.append({"note": "committed to the WAL only"})
        assert Path(f"{log}-wal").stat().st_size > 0
    try:
        yield cap, log
    finally:
        if writer is not None:
            writer.close()


def _log_bytes(log: Path) -> list[bytes | None]:
    # Not -shm: it is SQLite's shared index of the WAL and holds no log data.
    return [p.read_bytes() if p.exists() else None for p in (log, Path(f"{log}-wal"))]


@pytest.mark.parametrize("edited", [False, True], ids=["valid seal", "refused"])
def test_verify_and_export_write_nothing(sealed: tuple[Path, Path], edited: bool) -> None:
    cap, log = sealed
    if edited:
        (cap / "inputs" / "application.json").write_bytes(b"{}")
    before, log_before = _tree(cap), _log_bytes(log)

    assert verify_capsule(cap, load_signing_profile()).valid is not edited
    if edited:
        with pytest.raises(CorruptCapsuleError, match="does not match"):
            collect_capsule_facts(cap)
    else:
        assert collect_capsule_facts(cap).seal_ref is not None

    assert _tree(cap) == before
    assert _log_bytes(log) == log_before
