"""An archive's member count around the ZIP end-record limit has one reading.

The end record counts members in 16 bits and uses ``0xFFFF`` to say "the count is in the ZIP64
record". An archive with exactly 65,535 members holds that value without any ZIP64 record, which
``zipfile`` writes, and has to pass the layout check as 65,534 and 65,536 do.
"""

from __future__ import annotations

import io
import zipfile

import pytest

from novafabric.evidence.zip_layout import layout_problems


@pytest.mark.parametrize("members", [65_534, 65_535, 65_536])
def test_the_member_count_at_the_end_record_limit_has_one_reading(members: int) -> None:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_STORED) as zf:
        for index in range(members):
            zf.writestr(f"m{index}", b"")

    with zipfile.ZipFile(io.BytesIO(buffer.getvalue())) as zf:
        assert len(zf.namelist()) == members
        assert layout_problems(zf) == []
