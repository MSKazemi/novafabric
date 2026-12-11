"""A signer trust list that is not UTF-8 is refused as unreadable, never a traceback.

``load_signer_trust_list`` caught ``OSError`` and ``yaml.YAMLError`` only. A
non-UTF-8 byte makes ``read_text`` raise ``UnicodeDecodeError`` — a
``ValueError`` — which escaped every caller's ``except SignerVerificationError``
(``nova promote``, protected labels, the annotation store's checker step) as a
traceback. The docs already promised "a missing, unreadable or malformed list
refuses maker-checker promotion".
"""
from __future__ import annotations

from pathlib import Path

import pytest

from novafabric.registry.signers import (
    SignerTrustListError,
    SignerVerificationError,
    load_signer_trust_list,
)


@pytest.mark.parametrize(
    "payload",
    [
        b"signers:\n  - identity: caf\xe9\n",  # Latin-1 e-acute
        b"\xff\xfe" + "signers: []\n".encode("utf-16-le"),  # UTF-16 with BOM
        b"\x80",
    ],
)
def test_non_utf8_trust_list_is_a_trust_list_error(tmp_path: Path, payload: bytes) -> None:
    path = tmp_path / "promote-signers.yaml"
    path.write_bytes(payload)
    with pytest.raises(SignerTrustListError) as info:
        load_signer_trust_list(path)
    assert isinstance(info.value, SignerVerificationError)
    assert "not UTF-8" in str(info.value)
    assert isinstance(info.value.__cause__, UnicodeDecodeError)


def test_utf8_trust_list_still_loads(tmp_path: Path) -> None:
    path = tmp_path / "promote-signers.yaml"
    path.write_text("signers: []\n", encoding="utf-8")
    trust = load_signer_trust_list(path)
    assert trust.by_fingerprint == {}
    assert trust.source == str(path)
