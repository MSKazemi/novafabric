"""``MerkleLog`` itself refuses to write inside a capsule; reading one still works."""

from __future__ import annotations

import shutil
from pathlib import Path

import pytest

from novafabric.trust.novaseal.log_location import MerkleLocationError
from novafabric.trust.novaseal.merkle import MerkleLog, open_merkle_log


def _tree(root: Path) -> dict[str, bytes | None]:
    return {
        p.relative_to(root).as_posix(): p.read_bytes() if p.is_file() else None
        for p in sorted(root.rglob("*"))
    }


@pytest.fixture(params=["sealed", "not sealed yet", "seal only"])
def capsule(request: pytest.FixtureRequest, tmp_path: Path) -> Path:
    root = tmp_path / "capsule"
    root.mkdir()
    if request.param != "seal only":
        (root / "capsule.yaml").write_text("run_id: x\n")
    if request.param != "not sealed yet":
        (root / ".seal").mkdir()
    return root


@pytest.mark.parametrize("name", ["log.db", "outputs/below/log.db"])
@pytest.mark.parametrize("opener", [MerkleLog, open_merkle_log])
def test_a_log_is_never_created_inside_a_capsule(
    opener: type[MerkleLog], name: str, capsule: Path
) -> None:
    before = _tree(capsule)

    with pytest.raises(MerkleLocationError, match="Nothing was written"):
        opener(capsule / name)

    assert _tree(capsule) == before


def test_a_log_reached_through_a_link_into_a_capsule_is_refused(
    capsule: Path, tmp_path: Path
) -> None:
    (tmp_path / "way-in").symlink_to(capsule, target_is_directory=True)

    with pytest.raises(MerkleLocationError):
        MerkleLog(tmp_path / "way-in" / "log.db")


def test_a_log_inside_a_capsule_is_still_read(capsule: Path, tmp_path: Path) -> None:
    log = MerkleLog(tmp_path / "outside.db")
    log.append({"i": 1})
    log.close()
    shutil.copy(tmp_path / "outside.db", capsule / "log.db")
    before = _tree(capsule)

    reader = MerkleLog(capsule / "log.db", read_only=True)
    result = reader.verify_consistency()
    reader.close()

    assert result.consistent and result.leaf_count == 1
    assert _tree(capsule) == before
