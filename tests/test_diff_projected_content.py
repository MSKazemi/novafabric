"""``nova diff`` and records projected by a run's content policy (internal, experimental).

The commitment comparison applies only to records that carry the projection block
with their content withheld and actually absent. Every other record diffs exactly
as before: the ``nova diff --output-format json`` bytes of old fixture capsules
are pinned in ``tests/fixtures/diff-legacy-pin/`` (written by the tree before the
projection existed). Two withheld records are compared only when every
commitment on both sides exists under one key and one block version, the
commitment over the other withheld fields included; otherwise the pair is
reported as not comparable, never as unchanged.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from novafabric.capture._content_policy import resolve_run_content_policy
from novafabric.capture._content_projection import apply_content_policy
from novafabric.capture.content_digest import load_or_create_digest_key
from novafabric.cli.main import app
from novafabric.diff import DiffEngine
from novafabric.diff._engine import (
    NOT_COMPARABLE_ONE_SIDE,
    NOT_COMPARABLE_OTHER_KEY,
    NOT_COMPARABLE_UNAVAILABLE,
    compare_content_digests,
)

FIXTURES = Path(__file__).resolve().parent / "fixtures"
GOLDEN = FIXTURES / "golden-capsule" / "v0.109.0-evidence-lab"
PINS = FIXTURES / "diff-legacy-pin"
EXT = "io.novafabric.content"
KEY = "0123456789ABCDEF"
DIGEST_A, DIGEST_B = "A" * 64, "B" * 64


@pytest.mark.parametrize(
    ("a", "b", "pin", "gate_exit"),
    [
        ("corrected", "unsafe", "corrected-unsafe.json", 1),
        ("unsafe", "corrected", "unsafe-corrected.json", 1),
        ("corrected", "corrected", "corrected-corrected.json", 0),
    ],
)
def test_old_capsules_diff_byte_for_byte_as_before(
    a: str, b: str, pin: str, gate_exit: int
) -> None:
    for name in {a, b}:
        text = (GOLDEN / name / "model-calls.jsonl").read_text()
        assert text.strip() and EXT not in text, "an old capsule carries no projection block"
    runner = CliRunner()
    shown = runner.invoke(app, ["diff", str(GOLDEN / a), str(GOLDEN / b), "--output-format", "json"])
    assert shown.exit_code == 0, shown.output
    assert shown.stdout.encode() == (PINS / pin).read_bytes()
    gated = runner.invoke(app, ["diff", str(GOLDEN / a), str(GOLDEN / b), "--assert-no-regressions"])
    assert gated.exit_code == gate_exit


def _record(block: dict[str, Any] | None = None, **fields: Any) -> dict[str, Any]:
    record: dict[str, Any] = {
        "gen_ai.request.messages": [], "gen_ai.response.choices": [], "extensions": {},
        **fields,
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
        "choices": [], "withheld_digest": DIGEST_A, **extra,
    }


def test_equal_commitments_under_one_key_are_unchanged() -> None:
    assert compare_content_digests(_record(_block(DIGEST_A)), _record(_block(DIGEST_A))) == (
        False, None)


@pytest.mark.parametrize(
    "b", [_block(DIGEST_B), _block(DIGEST_A, withheld_digest=DIGEST_B)],
    ids=["message", "other-withheld-fields"],
)
def test_different_commitments_under_one_key_are_changed(b: dict[str, Any]) -> None:
    assert compare_content_digests(_record(_block(DIGEST_A)), _record(b)) == (True, None)


@pytest.mark.parametrize(
    ("a", "b", "reason"),
    [
        (_block(DIGEST_A), _block(DIGEST_A, key_id="FEDCBA9876543210"), NOT_COMPARABLE_OTHER_KEY),
        (_block(DIGEST_A), _block(DIGEST_A, version=2), NOT_COMPARABLE_OTHER_KEY),
        (_block(DIGEST_A), _block(None), NOT_COMPARABLE_UNAVAILABLE),
        (_block(DIGEST_A), _block(DIGEST_A, withheld_digest=None), NOT_COMPARABLE_UNAVAILABLE),
        (_block(DIGEST_A), _block(key_id=None, omitted="content-digest key revoked"),
         NOT_COMPARABLE_UNAVAILABLE),
        (_block(DIGEST_A), _block(DIGEST_A, key_id=None), NOT_COMPARABLE_UNAVAILABLE),
        (_block(DIGEST_A), _block(DIGEST_A, messages_total=300), NOT_COMPARABLE_UNAVAILABLE),
        (_block(DIGEST_A), None, NOT_COMPARABLE_ONE_SIDE),
        (_block(DIGEST_A), _block(DIGEST_A, stored=True), NOT_COMPARABLE_ONE_SIDE),
    ],
    ids=["other-key", "other-version", "missing-commitment", "missing-withheld-commitment",
         "omitted", "no-key-id", "truncated", "legacy-other-side", "stored-other-side"],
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


# ── a block that says "withheld" over a record that still holds content ─────


def _call(reply: str, block: dict[str, Any]) -> dict[str, Any]:
    return _record(
        block,
        **{
            "model_call_id": "01M8Z7DN91GXQWBEYJTPBEJ794",
            "started_at": "2026-01-01T00:00:00Z",
            "status": "success",
            "gen_ai.system": "openai",
            "gen_ai.request.model": "gpt-4o",
            "gen_ai.request.messages": [{"role": "user", "content": "same prompt"}],
            "gen_ai.response.choices": [
                {"index": 0, "message": {"role": "assistant", "content": reply}},
            ],
        },
    )


def _capsule(directory: Path, *records: dict[str, Any]) -> Path:
    directory.mkdir()
    (directory / "model-calls.jsonl").write_text(
        "".join(json.dumps(r) + "\n" for r in records)
    )
    return directory


def test_a_withheld_flag_over_present_content_is_not_trusted() -> None:
    a, b = _call("first reply", _block(DIGEST_A)), _call("second reply", _block(DIGEST_A))
    assert compare_content_digests(a, b) is None, "the stored content is compared instead"


def test_a_withheld_flag_over_present_content_still_diffs_the_content(tmp_path: Path) -> None:
    a = _capsule(tmp_path / "a", _call("first reply", _block(DIGEST_A)))
    b = _capsule(tmp_path / "b", _call("second reply", _block(DIGEST_A)))
    (pair,) = DiffEngine().compare(a, b).model_call_pairs
    assert pair["changed"] is True and pair["response_changed"] is True
    assert "content_not_comparable" not in pair


def test_a_withheld_flag_over_present_content_is_not_comparable_with_a_withheld_record(
    tmp_path: Path,
) -> None:
    a = _capsule(tmp_path / "a", _call("first reply", _block(DIGEST_A)))
    withheld = _call("", _block(DIGEST_A))
    withheld["gen_ai.request.messages"] = withheld["gen_ai.response.choices"] = []
    b = _capsule(tmp_path / "b", withheld)
    report = DiffEngine().compare(a, b)
    (pair,) = report.model_call_pairs
    assert pair["content_not_comparable"] == NOT_COMPARABLE_ONE_SIDE, pair
    assert pair["changed"] is False and pair["content_changed"] is False
    assert report.content_not_comparable_count == 1 and not report.has_changes


def test_a_withheld_field_that_varies_per_run_reads_as_changed(tmp_path: Path) -> None:
    """Intended: the commitment covers raw values, so a field that differs on every
    run (a clock reading, a request id) makes otherwise equal calls diff as changed.
    Never the reverse: a difference in a withheld field is never read as unchanged."""
    key_dir = tmp_path / "keyhome"
    load_or_create_digest_key(key_dir)
    policy = resolve_run_content_policy(preview=True, level="standard", key_dir=key_dir)

    def projected(created: int) -> dict[str, Any]:
        record = _call("same reply", {})
        del record["extensions"][EXT]
        record["extensions"]["io.novafabric.bedrock.response_headers"] = {"created": created}
        out, omitted = apply_content_policy(record, policy)
        assert omitted is None
        return out

    first, again, later = projected(1), projected(1), projected(2)
    block = later["extensions"][EXT]
    assert "extensions.io.novafabric.bedrock.response_headers" in block["withheld"]
    assert compare_content_digests(first, again) == (False, None)
    assert compare_content_digests(first, later) == (True, None)
