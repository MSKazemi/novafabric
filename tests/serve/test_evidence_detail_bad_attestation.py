"""``GET /api/evidence/{id}`` answers, and does not 500, for a bad run attestation."""

from __future__ import annotations

import struct
import tracemalloc
import zipfile
from pathlib import Path
from typing import Any

import pytest

from .test_evidence_detail_snapshot import env  # noqa: F401 — fixture
from .test_evidence_list_detail_verdicts import AUTH_HEADERS

MEMBER = "attestations/run.intoto.json"


def _replace_attestation(bundle: Path, data: bytes) -> None:
    with zipfile.ZipFile(bundle) as zf:
        members = {n: zf.read(n) for n in zf.namelist()}
    members[MEMBER] = data
    with zipfile.ZipFile(bundle, "w", zipfile.ZIP_DEFLATED) as zf:
        for name, body in members.items():
            zf.writestr(name, body)


def _corrupt_stream(bundle: Path) -> None:
    """Overwrite the member's compressed bytes with an invalid deflate stream."""
    with zipfile.ZipFile(bundle) as zf:
        info = zf.getinfo(MEMBER)
    raw = bytearray(bundle.read_bytes())
    name_len, extra_len = struct.unpack_from("<HH", raw, info.header_offset + 26)
    start = info.header_offset + 30 + name_len + extra_len
    raw[start : start + info.compress_size] = b"\xff" * info.compress_size
    bundle.write_bytes(bytes(raw))


@pytest.mark.parametrize(
    "data",
    [b"not json", b"[]", b'"text"', b"null", b"\xff\xfe\x00", b"[" * 200_000],
    ids=["not-json", "list", "string", "null", "bad-encoding", "deeply-nested"],
)
def test_a_malformed_attestation_is_shown_as_unverified(
    env: dict[str, Any], data: bytes  # noqa: F811
) -> None:
    _replace_attestation(env["genuine"], data)
    response = env["client"].get("/api/evidence/genuine", headers=AUTH_HEADERS)

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["verified"] is False
    assert body["dsse_envelope"] == {}
    assert body["dsse_statement"] == {}


@pytest.mark.parametrize("payload", ["W10=", "bnVsbA=="], ids=["list", "null"])
def test_a_payload_that_is_not_an_object_is_not_shown_as_a_statement(
    env: dict[str, Any], payload: str  # noqa: F811
) -> None:
    _replace_attestation(env["genuine"], f'{{"payload": "{payload}"}}'.encode())
    response = env["client"].get("/api/evidence/genuine", headers=AUTH_HEADERS)

    assert response.status_code == 200, response.text
    assert response.json()["verified"] is False
    assert response.json()["dsse_statement"] == {}


def test_a_damaged_attestation_member_is_422(env: dict[str, Any]) -> None:  # noqa: F811
    _corrupt_stream(env["genuine"])
    response = env["client"].get("/api/evidence/genuine", headers=AUTH_HEADERS)

    assert response.status_code == 422, response.text


def test_a_bzip2_attestation_is_not_inflated_to_be_shown(
    env: dict[str, Any]  # noqa: F811
) -> None:
    """The verdict refuses the member; the display read must not inflate it either."""
    bundle = env["genuine"]
    with zipfile.ZipFile(bundle) as zf:
        members = {n: zf.read(n) for n in zf.namelist()}
    members[MEMBER] = b" " * (64 * 1024 * 1024)
    with zipfile.ZipFile(bundle, "w", zipfile.ZIP_DEFLATED) as zf:
        for name, body in members.items():
            zf.writestr(name, body, zipfile.ZIP_BZIP2 if name == MEMBER else None)

    tracemalloc.start()
    try:
        response = env["client"].get("/api/evidence/genuine", headers=AUTH_HEADERS)
        peak = tracemalloc.get_traced_memory()[1]
    finally:
        tracemalloc.stop()

    assert response.status_code < 500, response.text
    assert peak < 16 * 1024 * 1024, peak
