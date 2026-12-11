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

"""NF-182: a decision receipt anchored to a human turn must name that turn's author.

Before this check a receipt saying ``human:fp:9f2c…`` decided at ``t0`` — a turn
the thread attributes to ``human:did:example:alice`` — was recorded and
verified ``ok``: the decision was attributed to someone the thread says did
not make it. An agent/system turn names no human, so it is reported as not
checked (``None``), never as a pass.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import yaml
from typer.testing import CliRunner

from novafabric.cli.main import app
from novafabric.hitl import (
    build_decision_context,
    digest_turn,
    record_decision_context,
    shown_item,
    verify_decision_contexts,
)
from novafabric.hitl.conversation import facet_from_capsule, resolve_turn
from novafabric.hitl.decision_context import decider_matches_turn

FIXTURES = Path(__file__).resolve().parents[2] / "tests" / "fixtures" / "conversation"
THREADED = FIXTURES / "threaded-capsule.json"
ACCOUNTABILITY = FIXTURES / "accountability-capsule.json"

ALICE = "human:did:example:alice"  # author of t0 in the fixtures
FP_HUMAN = "human:fp:9f2c4a1b7e0d5638"  # author of t2 in the fixtures
AT = "2026-07-15T10:00:30Z"

runner = CliRunner()


def _load(path: Path) -> dict[str, Any]:
    data: dict[str, Any] = json.loads(path.read_text())
    return data


def _receipt(turn_ref: str, decided_by: str) -> Any:
    items = [shown_item("score", item_digest=digest_turn("risk=0.12"), rendered_at=AT)]
    return build_decision_context(
        turn_ref, items, decision="approve", reason="risk_within_tolerance", decided_by=decided_by
    )


def _turn(turn_id: str) -> Any:
    facet = facet_from_capsule(_load(THREADED))
    assert facet is not None
    return resolve_turn(facet, turn_id)


def _misattributed_capsule() -> dict[str, Any]:
    capsule = _load(ACCOUNTABILITY)
    capsule["facets"]["conversation"]["decision_context"][0]["decided_by"] = ALICE  # t2 is FP_HUMAN
    return capsule


# ── The comparison ────────────────────────────────────────────────────────


def test_author_of_the_human_turn_matches() -> None:
    assert decider_matches_turn(_receipt("t2", FP_HUMAN), _turn("t2")) is True


def test_another_human_does_not_match() -> None:
    assert decider_matches_turn(_receipt("t0", FP_HUMAN), _turn("t0")) is False


def test_case_and_fingerprint_spelling_are_one_party() -> None:
    upper_hex = "human:fp:" + FP_HUMAN.removeprefix("human:fp:").upper()
    assert decider_matches_turn(_receipt("t2", upper_hex), _turn("t2")) is True
    # A longer fingerprint whose prefix is the turn author's is the same key.
    assert decider_matches_turn(_receipt("t2", FP_HUMAN + "00aa"), _turn("t2")) is True


def test_agent_turn_and_unresolved_turn_are_not_checked() -> None:
    assert decider_matches_turn(_receipt("t1", FP_HUMAN), _turn("t1")) is None
    assert decider_matches_turn(_receipt("t9", FP_HUMAN), None) is None


# ── Fail-open recording ───────────────────────────────────────────────────


def test_record_refuses_a_decision_attributed_to_another_human() -> None:
    capsule = _load(THREADED)
    outcome = record_decision_context(capsule, _receipt("t0", FP_HUMAN))
    assert outcome.recorded is False
    assert outcome.capsule is capsule
    assert outcome.reason == "decided_by is not the author of the human turn at turn_ref"


def test_record_accepts_the_turn_author_and_an_agent_turn() -> None:
    assert record_decision_context(_load(THREADED), _receipt("t0", ALICE)).recorded is True
    assert record_decision_context(_load(THREADED), _receipt("t1", FP_HUMAN)).recorded is True


# ── Fail-closed verification ──────────────────────────────────────────────


def test_golden_receipt_names_the_turn_author() -> None:
    verdict = verify_decision_contexts(_load(ACCOUNTABILITY)).verdicts[0]
    assert verdict.decider_is_turn_author is True
    assert verdict.to_dict()["decider_is_turn_author"] is True
    assert verdict.ok is True


def test_verify_flags_a_stored_misattributed_receipt() -> None:
    result = verify_decision_contexts(_misattributed_capsule())
    assert result.status == "defective"
    verdict = result.verdicts[0]
    assert verdict.root_matches is True, "decided_by is outside the root"
    assert verdict.turn_resolves is True
    assert verdict.decider_is_turn_author is False
    assert verdict.ok is False
    assert verdict.to_dict()["decider_is_turn_author"] is False


def test_agent_turn_receipt_is_unchecked_not_failed() -> None:
    capsule = _load(ACCOUNTABILITY)
    capsule["facets"]["conversation"]["decision_context"][0]["turn_ref"] = "t1"
    result = verify_decision_contexts(capsule)
    verdict = result.verdicts[0]
    assert verdict.decider_is_turn_author is None
    assert result.status == "ok"


def test_dangling_receipt_reports_no_author_comparison() -> None:
    capsule = _load(ACCOUNTABILITY)
    capsule["facets"]["conversation"]["decision_context"][0]["turn_ref"] = "t9"
    verdict = verify_decision_contexts(capsule).verdicts[0]
    assert verdict.turn_resolves is False
    assert verdict.decider_is_turn_author is None


# ── CLI ───────────────────────────────────────────────────────────────────


def test_context_verify_exits_1_on_a_misattributed_receipt(tmp_path: Path) -> None:
    cap = tmp_path / "cap"
    cap.mkdir()
    (cap / "capsule.yaml").write_text(yaml.safe_dump(_misattributed_capsule(), sort_keys=False))
    result = runner.invoke(app, ["hitl", "context", "verify", "--capsule", str(cap), "--json"])
    assert isinstance(result.exception, SystemExit)
    assert result.exit_code == 1
    payload = json.loads(result.stdout)
    assert payload["status"] == "defective"
    assert payload["verdicts"][0]["decider_is_turn_author"] is False
