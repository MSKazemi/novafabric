"""Readers of model-call records take a field an imported record leaves out as unknown,
never as a value of their own making (ADR-0428)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import _adverse_action_capsule
import _cat_capsule

from novafabric.compliance.export.finance.adverse_action import build_adverse_action_pack
from novafabric.compliance.export.finance.adverse_action_collect import collect_capsule_facts
from novafabric.compliance.export.finance.cat_collect import collect_trail_facts
from novafabric.compliance.export.finance.cat_trail import build_cat_trail
from novafabric.evidence.replay_attestation import pinned_block_from_capsule
from novafabric.replay._request_compare import compare_request


def _capsule(root: Path, **over: Any) -> Path:
    record = {
        "model_call_id": "m1", "parent_span_id": "s1", "status": "success",
        "novafabric.mapping_version": "1", **over,
    }
    root.mkdir(exist_ok=True)
    (root / "capsule.yaml").write_text("run_id: r\n")
    (root / "model-calls.jsonl").write_text(json.dumps(record) + "\n")
    return root


def test_attestation_does_not_name_the_requested_model_as_the_one_that_answered(
    tmp_path: Path,
) -> None:
    model = pinned_block_from_capsule(
        _capsule(tmp_path / "c", **{"gen_ai.request.model": "gpt-4o"})
    ).model

    assert (model.request_model, model.response_model) == ("gpt-4o", "unknown")


def test_replay_does_not_say_a_model_differs_from_one_nothing_named() -> None:
    record = {
        "novafabric.mapping_version": "1", "gen_ai.system": "openai",
        "gen_ai.request.messages": [{"role": "user", "content": "hi"}],
    }
    same = {"model": "gpt-4o", "messages": [{"role": "user", "content": "hi"}]}

    assert compare_request(record, same) is None  # not checked, neither way
    other = {**same, "messages": [{"role": "user", "content": "bye"}]}
    assert compare_request(record, other) == ["messages"]


#: A call as imported from a source that reported neither model nor content.
_BARE = {
    "model_call_id": "mc-1", "status": "success", "novafabric.mapping_version": "1",
    "gen_ai.system": "openai", "started_at": "2026-09-01T10:00:00Z",
}


def test_adverse_action_does_not_call_a_record_with_no_model_complete(tmp_path: Path) -> None:
    capsule = _adverse_action_capsule.make_capsule(tmp_path, calls=[_BARE])

    pack = build_adverse_action_pack(collect_capsule_facts(capsule))

    row = next(r for r in pack.rows if r.key == "model_call")
    assert row.status == "partial"
    assert row.reasons == [
        "1 recorded model call(s) lack the model, the request or the reply"
    ]


def test_cat_does_not_call_a_decision_by_an_unnamed_model_complete(tmp_path: Path) -> None:
    streams = dict(_cat_capsule.valid_fixture())
    streams = {name: streams[name] for name in _cat_capsule.STREAMS}
    streams["model-calls.jsonl"] = [_BARE]

    trail = build_cat_trail(
        collect_trail_facts(_cat_capsule.make_capsule(tmp_path, streams=streams))
    )

    row = next(r for r in trail.rows if r.key == "decision")
    assert row.status == "partial"
    assert row.reasons == ["1 model call(s) name no model"]
