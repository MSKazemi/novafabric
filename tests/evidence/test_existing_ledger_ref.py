"""``attest-replay --certify`` cites only a checkpoint file that reads as one."""

from __future__ import annotations

from pathlib import Path

import pytest

from novafabric.cli.evidence import _existing_ledger_ref
from novafabric.trust.ledger._checkpoint import checkpoint_path


@pytest.mark.parametrize(
    "content",
    ["[1]", '"x"', "{}", '{"checkpoint_id": "c", "capsule_id": 5}', "[" * 200_000],
    ids=["list", "text", "empty", "number-for-text", "nested-too-deeply"],
)
def test_a_checkpoint_of_another_shape_is_not_cited(tmp_path: Path, content: str) -> None:
    path = checkpoint_path(tmp_path)
    path.parent.mkdir(parents=True)
    path.write_text(content)

    assert _existing_ledger_ref(tmp_path) is None


def test_a_merkle_block_of_another_shape_gives_no_root(tmp_path: Path) -> None:
    path = checkpoint_path(tmp_path)
    path.parent.mkdir(parents=True)
    path.write_text('{"checkpoint_id": "c", "merkle": [1]}')

    ref = _existing_ledger_ref(tmp_path)

    assert ref is not None
    assert ref.checkpoint_id == "c"
    assert ref.merkle_root is None
