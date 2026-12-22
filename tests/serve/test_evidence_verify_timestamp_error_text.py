"""The ``errors`` of an Evidence Bundle verdict never carry raw exception text.

A timestamp check that raises (a hostile token, or the TSA chain check failing on a configured file)
is reported with the exception's type only, as every neighbouring timestamp message is; the text,
which can name a file on the server, is not part of the answer.
"""

from __future__ import annotations

import io
import zipfile

import pytest

from novafabric.serve import evidence_verify
from novafabric.serve.evidence_verify import _check_timestamp

SERVER_FILE = "/srv/novafabric/tsa-ca.pem"


def _archive() -> zipfile.ZipFile:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as zf:
        zf.writestr(evidence_verify._TOKEN, b"token")
        zf.writestr(evidence_verify._RUN_ENVELOPE, b"{}")
    return zipfile.ZipFile(io.BytesIO(buffer.getvalue()))


def test_a_chain_check_that_raises_names_no_file_or_message(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("novafabric.trust.novaseal.timestamp.verify_timestamp", lambda t, e: True)

    def _chain(token: bytes, signed: bytes) -> bool | None:
        raise FileNotFoundError(2, "No such file or directory", SERVER_FILE)

    ok, chain, errors = _check_timestamp(_archive(), {}, _chain)

    assert (ok, chain) == (False, None)
    assert errors == ["RFC 3161 token could not be checked: FileNotFoundError"]
    assert SERVER_FILE not in " ".join(errors)


def test_a_token_that_cannot_be_parsed_names_no_message(monkeypatch: pytest.MonkeyPatch) -> None:
    def _boom(token: bytes, envelope: bytes) -> bool:
        raise ValueError("bad DER at /home/ops/.cache/x.der offset 12")

    monkeypatch.setattr("novafabric.trust.novaseal.timestamp.verify_timestamp", _boom)

    _, _, errors = _check_timestamp(_archive(), {}, lambda t, s: None)

    assert errors == ["RFC 3161 token could not be checked: ValueError"]
