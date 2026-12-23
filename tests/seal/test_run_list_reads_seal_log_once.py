"""A run list reads the seal log once per answer, however many capsules are unsealed."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest

from novafabric.serve.seal_listing import SealListing
from novafabric.trust.novaseal.merkle import MerkleLog

from .test_removed_seal_tampering import (  # noqa: F401 — home is a fixture
    OTHER,
    RUN,
    _seal_into_log,
    home,
)


@pytest.fixture()
def reads(monkeypatch: pytest.MonkeyPatch) -> list[int]:
    """One element per full read of the log's entries."""
    seen: list[int] = []
    real = MerkleLog._entry_jsons

    def counting(self: MerkleLog) -> Iterator[str]:
        seen.append(1)
        yield from real(self)

    monkeypatch.setattr(MerkleLog, "_entry_jsons", counting)
    return seen


def _unsealed(root: Path, run_id: str) -> str:
    capsule = root / run_id
    capsule.mkdir()
    (capsule / "capsule.yaml").write_text(f"run_id: {run_id}\n")
    return str(capsule)


def test_every_answer_reads_the_log_once(
    home: Path,  # noqa: F811
    reads: list[int],
) -> None:
    _seal_into_log(home, RUN)
    removed = _unsealed(home, RUN)
    paths = [removed] + [_unsealed(home, f"never-{i}") for i in range(3)]
    listing = SealListing()

    reads.clear()
    rows = listing.flag([{"capsule_path": p} for p in paths])
    assert [bool(r.get("seal_invalid")) for r in rows] == [True, False, False, False]
    assert len(reads) == 1

    reads.clear()
    assert listing.invalid_among(paths) == ([removed], 0)
    assert len(reads) == 1

    reads.clear()
    assert listing.membership(paths) == {removed: False}
    assert len(reads) == 1


def test_the_next_answer_reads_the_log_again(
    home: Path,  # noqa: F811
) -> None:
    _seal_into_log(home, OTHER)
    capsule = _unsealed(home, RUN)
    listing = SealListing()
    assert listing.membership([capsule]) == {}

    _seal_into_log(home, RUN)

    assert listing.membership([capsule]) == {capsule: False}
