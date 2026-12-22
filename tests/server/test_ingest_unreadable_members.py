"""An upload with an unreadable member is a 400, whichever member and however it is damaged.

The damage is the set ``nova verify`` is tested with: an encrypted member, or one whose
compression method does not match its bytes.
"""

from __future__ import annotations

import io
import zipfile
from pathlib import Path

import pytest
from seal.test_verify_unreadable_members import DAMAGE

from novafabric.server.errors import BadRequestError
from server.test_ingest_unreadable_zip import MANIFEST, _unpack

MEMBERS = ["capsule.yaml", "model-calls.jsonl"]


def _capsule_zip() -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("capsule.yaml", MANIFEST * 20)
        zf.writestr("model-calls.jsonl", b'{"model_call_id": "c1"}\n' * 20)
    return buf.getvalue()


@pytest.mark.parametrize("damage", sorted(DAMAGE))
@pytest.mark.parametrize("member", MEMBERS)
def test_an_unreadable_member_is_a_bad_request(
    tmp_path: Path, member: str, damage: str
) -> None:
    payload = DAMAGE[damage](_capsule_zip(), member)

    with pytest.raises(BadRequestError):
        _unpack(payload, tmp_path)
