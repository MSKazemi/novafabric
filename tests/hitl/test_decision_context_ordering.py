# Copyright 2024 NovaFabric Contributors
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.

"""NF-182: a shown item rendered after ``decided_at`` was not shown at the decision.

A decision-context receipt records what the human saw *when deciding*. Before
this check a receipt whose items were rendered after ``decided_at`` was built,
recorded, and verified ``ok`` — the receipt contradicted itself and nothing
said so. ``context_root`` covers the items but not ``decided_at``, so moving
``decided_at`` earlier never broke the root either.
"""

from __future__ import annotations

import copy
import json
from pathlib import Path
from typing import Any

import pytest
import yaml
from typer.testing import CliRunner

from novafabric.cli.main import app
from novafabric.hitl import (
    AccountabilityRecordError,
    RenderedAfterDecisionError,
    build_decision_context,
    digest_turn,
    record_decision_context,
    shown_item,
    verify_decision_contexts,
)

FIXTURES = Path(__file__).resolve().parents[2] / "tests" / "fixtures" / "conversation"
THREADED = FIXTURES / "threaded-capsule.json"
ACCOUNTABILITY = FIXTURES / "accountability-capsule.json"

DECIDER = "human:fp:9f2c4a1b7e0d5638"
RENDERED = "2026-07-15T10:00:30Z"

runner = CliRunner()


def _load(path: Path) -> dict[str, Any]:
    data: dict[str, Any] = json.loads(path.read_text())
    return data


def _build(*, decided_at: str | None, rendered_at: str = RENDERED) -> Any:
    items = [
        shown_item("tool_output", content="db error rate 4.1%", rendered_at="2026-07-15T10:00:29Z"),
        shown_item("score", item_digest=digest_turn("risk=0.12"), rendered_at=rendered_at),
    ]
    return build_decision_context(
        "t2",
        items,
        decision="approve",
        reason="risk_within_tolerance",
        decided_by=DECIDER,
        decided_at=decided_at,
    )


def _late_capsule() -> dict[str, Any]:
    """The golden capsule with ``decided_at`` moved before its shown items.

    The root is untouched (it does not cover ``decided_at``), so only the new
    ordering check can catch this edit.
    """
    capsule = _load(ACCOUNTABILITY)
    receipt = capsule["facets"]["conversation"]["decision_context"][0]
    receipt["decided_at"] = "2026-07-15T10:00:29Z"  # items are 10:00:29, :29, :30
    return capsule


# ── Strict builder ────────────────────────────────────────────────────────


def test_build_refuses_an_item_rendered_after_the_decision() -> None:
    with pytest.raises(RenderedAfterDecisionError, match=r"\[1\]"):
        _build(decided_at="2026-07-15T10:00:29Z")


def test_rendered_after_decision_error_is_a_named_record_error() -> None:
    assert issubclass(RenderedAfterDecisionError, AccountabilityRecordError)


def test_build_accepts_an_item_rendered_at_the_decision_instant() -> None:
    receipt = _build(decided_at=RENDERED)
    assert receipt.rendered_after_decision() == []


def test_build_without_decided_at_has_nothing_to_compare() -> None:
    receipt = _build(decided_at=None)
    assert receipt.rendered_after_decision() == []


def test_offsets_are_compared_as_instants() -> None:
    # 12:00:30+02:00 is 10:00:30Z — before a 10:00:31Z decision, not after it.
    receipt = _build(decided_at="2026-07-15T10:00:31Z", rendered_at="2026-07-15T12:00:30+02:00")
    assert receipt.rendered_after_decision() == []
    with pytest.raises(RenderedAfterDecisionError):
        _build(decided_at="2026-07-15T10:00:29Z", rendered_at="2026-07-15T12:00:30+02:00")


def test_naive_rendered_at_is_read_as_utc() -> None:
    with pytest.raises(RenderedAfterDecisionError):
        _build(decided_at="2026-07-15T10:00:29Z", rendered_at="2026-07-15T10:00:30")


# ── Fail-open recording ───────────────────────────────────────────────────


def test_record_refuses_a_late_item_without_raising() -> None:
    capsule = _load(THREADED)
    data = _build(decided_at=RENDERED).model_dump()
    data["decided_at"] = "2026-07-15T10:00:29Z"
    outcome = record_decision_context(capsule, data)
    assert outcome.recorded is False
    assert outcome.capsule is capsule
    assert outcome.reason == "shown_context item rendered after decided_at"


def test_record_still_accepts_a_consistent_receipt() -> None:
    outcome = record_decision_context(_load(THREADED), _build(decided_at="2026-07-15T10:00:31Z"))
    assert outcome.recorded is True


# ── Fail-closed verification ──────────────────────────────────────────────


def test_golden_receipt_was_shown_before_the_decision() -> None:
    verdict = verify_decision_contexts(_load(ACCOUNTABILITY)).verdicts[0]
    assert verdict.shown_before_decision is True
    assert verdict.to_dict()["rendered_after_decision"] == []
    assert verdict.ok is True


def test_verify_flags_a_stored_receipt_with_late_items() -> None:
    result = verify_decision_contexts(_late_capsule())
    assert result.status == "defective"
    verdict = result.verdicts[0]
    assert verdict.root_matches is True, "the root does not cover decided_at"
    assert verdict.shown_before_decision is False
    assert verdict.rendered_after_decision == (2,)
    assert verdict.ok is False
    as_dict = verdict.to_dict()
    assert as_dict["shown_before_decision"] is False
    assert as_dict["rendered_after_decision"] == [2]
    assert as_dict["ok"] is False


def test_missing_decided_at_is_unknown_not_a_pass_or_a_failure() -> None:
    capsule = _load(ACCOUNTABILITY)
    del capsule["facets"]["conversation"]["decision_context"][0]["decided_at"]
    result = verify_decision_contexts(capsule)
    verdict = result.verdicts[0]
    assert verdict.shown_before_decision is None
    assert verdict.to_dict()["shown_before_decision"] is None
    assert result.status == "ok"


def test_verify_does_not_mutate_the_capsule() -> None:
    capsule = _late_capsule()
    before = copy.deepcopy(capsule)
    verify_decision_contexts(capsule)
    assert capsule == before


# ── CLI ───────────────────────────────────────────────────────────────────


def test_context_verify_exits_1_on_late_items(tmp_path: Path) -> None:
    cap = tmp_path / "cap"
    cap.mkdir()
    (cap / "capsule.yaml").write_text(yaml.safe_dump(_late_capsule(), sort_keys=False))
    result = runner.invoke(app, ["hitl", "context", "verify", "--capsule", str(cap), "--json"])
    assert isinstance(result.exception, SystemExit)
    assert result.exit_code == 1
    payload = json.loads(result.stdout)
    assert payload["verdicts"][0]["shown_before_decision"] is False
    assert payload["verdicts"][0]["rendered_after_decision"] == [2]
