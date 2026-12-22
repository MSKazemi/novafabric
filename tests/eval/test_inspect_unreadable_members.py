"""``import_eval_archive`` refuses an archive with an unreadable member, with its own error.

The same damage ``nova verify`` is tested with (``tests/seal/test_verify_unreadable_members.py``):
an encrypted member, or one whose compression method does not match its bytes.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from seal.test_verify_unreadable_members import DAMAGE

from eval.test_inspect_eval_log import _members, _write
from novafabric.eval.inspect_eval_log import import_eval_archive
from novafabric.eval.inspect_interop import InspectLogError

MEMBERS = ["header.json", "samples/q1_epoch_1.json", "reductions.json"]


@pytest.mark.parametrize("damage", sorted(DAMAGE))
@pytest.mark.parametrize("member", MEMBERS)
def test_an_unreadable_member_is_refused_by_the_importer(
    tmp_path: Path, member: str, damage: str
) -> None:
    src = _write(tmp_path / "a.eval", _members())
    src.write_bytes(DAMAGE[damage](src.read_bytes(), member))

    with pytest.raises(InspectLogError):
        import_eval_archive(src, tmp_path / "cap")
