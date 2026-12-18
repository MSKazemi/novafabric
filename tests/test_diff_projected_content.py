"""``nova diff`` and records projected by a run's content policy (internal, experimental).

The commitment comparison applies only to records that carry the projection block
with their content withheld. Every other record diffs exactly as before: the old
fixtures below produce the same report with that code path switched off. Two
withheld records are compared only when every commitment on both sides exists
under one key and one block version; otherwise the pair is reported as not
comparable, never as unchanged.
"""

from __future__ import annotations

import dataclasses
import json
from pathlib import Path
from typing import Any

import pytest

from novafabric.diff import DiffEngine, _engine
from novafabric.diff._engine import (
    NOT_COMPARABLE_ONE_SIDE,
    NOT_COMPARABLE_OTHER_KEY,
    NOT_COMPARABLE_UNAVAILABLE,
    compare_content_digests,
)

FIXTURES = Path(__file__).resolve().parent / "fixtures"
GOLDEN = FIXTURES / "golden-capsule" / "v0.109.0-evidence-lab"
OLD_PAIRS = [
    (GOLDEN / "corrected", GOLDEN / "unsafe"),
    (GOLDEN / "unsafe", GOLDEN / "corrected"),
    (GOLDEN / "corrected", GOLDEN / "corrected"),
    (FIXTURES / "pre-adr0305-double-record", FIXTURES / "pre-adr0305-double-record"),
]
EXT = "io.novafabric.content"
KEY = "0123456789ABCDEF"
DIGEST_A, DIGEST_B = "A" * 64, "B" * 64


def _report(a: Path, b: Path) -> str:
    report = DiffEngine().compare(a, b)
    return json.dumps(dataclasses.asdict(report), sort_keys=True, default=str)


@pytest.mark.parametrize(("a", "b"), OLD_PAIRS, ids=["c-u", "u-c", "c-c", "pre-0305"])
def test_old_capsules_diff_exactly_as_before(
    a: Path, b: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    for capsule in {a, b}:
        text = (capsule / "model-calls.jsonl").read_text()
        assert text.strip(), capsule
        assert EXT not in text, "an old fixture carries no projection block"
    with_projection_support = _report(a, b)
    monkeypatch.setattr(_engine, "_native_withheld_block", lambda record: None)
    assert _report(a, b) == with_projection_support


def _record(block: dict[str, Any] | None = None) -> dict[str, Any]:
    record: dict[str, Any] = {
        "gen_ai.request.messages": [], "gen_ai.response.choices": [], "extensions": {},
    }
    if block is not None:
        record["extensions"][EXT] = block
    return record


def _block(*digests: str | None, key_id: str | None = KEY, version: int = 1,
           stored: bool = False, **extra: Any) -> dict[str, Any]:
    return {
        "version": version, "retention": "full" if stored else "minimized",
        "content_stored": stored, "alg": "hmac-sha256", "key_id": key_id,
        "messages": [{"role": "user", "chars": 1, "digest": d} for d in digests],
        "choices": [], **extra,
    }


def test_equal_commitments_under_one_key_are_unchanged() -> None:
    assert compare_content_digests(_record(_block(DIGEST_A)), _record(_block(DIGEST_A))) == (
        False, None)


def test_different_commitments_under_one_key_are_changed() -> None:
    assert compare_content_digests(_record(_block(DIGEST_A)), _record(_block(DIGEST_B))) == (
        True, None)


@pytest.mark.parametrize(
    ("a", "b", "reason"),
    [
        (_block(DIGEST_A), _block(DIGEST_A, key_id="FEDCBA9876543210"), NOT_COMPARABLE_OTHER_KEY),
        (_block(DIGEST_A), _block(DIGEST_A, version=2), NOT_COMPARABLE_OTHER_KEY),
        (_block(DIGEST_A), _block(None), NOT_COMPARABLE_UNAVAILABLE),
        (_block(DIGEST_A), _block(key_id=None, omitted="content-digest key revoked"),
         NOT_COMPARABLE_UNAVAILABLE),
        (_block(DIGEST_A), _block(DIGEST_A, key_id=None), NOT_COMPARABLE_UNAVAILABLE),
        (_block(DIGEST_A), _block(DIGEST_A, messages_total=300), NOT_COMPARABLE_UNAVAILABLE),
        (_block(DIGEST_A), None, NOT_COMPARABLE_ONE_SIDE),
        (_block(DIGEST_A), _block(DIGEST_A, stored=True), NOT_COMPARABLE_ONE_SIDE),
    ],
    ids=["other-key", "other-version", "missing-commitment", "omitted", "no-key-id",
         "truncated", "legacy-other-side", "stored-other-side"],
)
def test_anything_but_one_key_and_version_is_not_comparable(
    a: dict[str, Any], b: dict[str, Any] | None, reason: str
) -> None:
    for left, right in ((_record(a), _record(b)), (_record(b), _record(a))):
        assert compare_content_digests(left, right) == (None, reason)


@pytest.mark.parametrize("block", [None, _block(DIGEST_A, stored=True)], ids=["legacy", "stored"])
def test_records_with_their_content_are_not_compared_by_commitment(
    block: dict[str, Any] | None,
) -> None:
    assert compare_content_digests(_record(block), _record(block)) is None
