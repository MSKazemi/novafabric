"""The determinism certificate treats temperature as a required pin.

``schemas/replay-attestation.schema.json``: an unpinned temperature precludes
``BIT_EXACT``. A temperature is pinned only when every logical call records the
same finite one; anything else falls to the next class.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
import yaml

from novafabric.evidence.replay_attestation import (
    MeasuredComparison,
    classify_determinism,
    classify_match_verdict,
    pinned_block_from_capsule,
)

_DIGEST = "sha256:" + "2c" * 32

# A measured, executed digest pair: ``BIT_EXACT`` needs one (an exact verdict alone
# is eligibility, not a measurement), so the pin tests below supply it.
_MEASURED = MeasuredComparison(
    original_outcome_digest="ab" * 32, replay_outcome_digest="ab" * 32, executed=True
)


def _call(**overrides: Any) -> dict[str, Any]:
    record: dict[str, Any] = {
        "gen_ai.request.model": "llama-3.1-8b",
        "gen_ai.response.model": "llama-3.1-8b",
        "gen_ai.request.seed": 42,
        "gen_ai.request.temperature": 0.0,
        "gen_ai.request.top_p": 1.0,
        "model_digest": _DIGEST,
    }
    record.update(overrides)
    return {k: v for k, v in record.items() if v is not None}


def _capsule(tmp_path: Path, lines: list[str]) -> Path:
    capsule = tmp_path / "run"
    capsule.mkdir(parents=True)
    (capsule / "model-calls.jsonl").write_text("".join(line + "\n" for line in lines))
    (capsule / "env.lock").write_text(yaml.dump({"mode": "deterministic"}))
    return capsule


def _json(*calls: dict[str, Any]) -> list[str]:
    return [json.dumps(c) for c in calls]


def test_the_same_finite_temperature_on_every_call_stays_bit_exact(tmp_path: Path) -> None:
    capsule = _capsule(
        tmp_path,
        _json(
            _call(**{"gen_ai.request.temperature": 0.7}),
            _call(**{"gen_ai.request.temperature": 0.7}),
        ),
    )
    pinned = pinned_block_from_capsule(capsule)
    assert pinned.model.temperature == 0.7
    assert classify_match_verdict("exact", pinned, _MEASURED) == ("BIT_EXACT", [])


def test_no_temperature_is_not_bit_exact(tmp_path: Path) -> None:
    capsule = _capsule(tmp_path, _json(_call(**{"gen_ai.request.temperature": None})))
    pinned = pinned_block_from_capsule(capsule)
    assert pinned.model.temperature is None
    cls, reasons = classify_match_verdict("exact", pinned)
    assert cls == "NON_DETERMINISTIC"
    assert any("temperature" in r for r in reasons)


def test_a_later_call_without_a_temperature_unpins_the_run(tmp_path: Path) -> None:
    capsule = _capsule(
        tmp_path, _json(_call(), _call(**{"gen_ai.request.temperature": None}))
    )
    pinned = pinned_block_from_capsule(capsule)
    assert pinned.model.temperature is None
    cls, reasons = classify_match_verdict("exact", pinned)
    assert cls == "NON_DETERMINISTIC"
    assert any("temperature" in r for r in reasons)


def test_calls_that_disagree_on_temperature_are_not_one_pin(tmp_path: Path) -> None:
    capsule = _capsule(
        tmp_path, _json(_call(), _call(**{"gen_ai.request.temperature": 0.7}))
    )
    pinned = pinned_block_from_capsule(capsule)
    assert pinned.model.temperature is None
    assert pinned.model.seed == 42  # the other pins are untouched
    assert pinned.model.model_digest == _DIGEST
    cls, reasons = classify_match_verdict("exact", pinned)
    assert cls == "NON_DETERMINISTIC"
    assert any("temperature" in r for r in reasons)


def test_an_integer_and_a_float_zero_are_the_same_temperature(tmp_path: Path) -> None:
    capsule = _capsule(
        tmp_path, _json(_call(**{"gen_ai.request.temperature": 0}), _call())
    )
    pinned = pinned_block_from_capsule(capsule)
    assert pinned.model.temperature == 0.0
    assert classify_match_verdict("exact", pinned, _MEASURED)[0] == "BIT_EXACT"


@pytest.mark.parametrize("token", ["NaN", "Infinity", "-Infinity"])
def test_a_non_finite_temperature_on_any_call_is_not_bit_exact(
    tmp_path: Path, token: str
) -> None:
    # Hand-written: json.dumps would not produce the bare token on its own terms.
    bad = json.dumps(_call()).replace(
        '"gen_ai.request.temperature": 0.0', f'"gen_ai.request.temperature": {token}'
    )
    assert token in bad
    capsule = _capsule(tmp_path, [json.dumps(_call()), bad])
    pinned = pinned_block_from_capsule(capsule)
    assert pinned.model.temperature is None
    cls, reasons = classify_match_verdict("exact", pinned)
    assert cls == "NON_DETERMINISTIC"
    assert any("temperature" in r for r in reasons)


def test_an_unpinned_temperature_falls_to_bounded_equivalent(tmp_path: Path) -> None:
    capsule = _capsule(
        tmp_path, _json(_call(), _call(**{"gen_ai.request.temperature": 0.7}))
    )
    pinned = pinned_block_from_capsule(capsule)
    digest = "sha256:" + "ab" * 32
    cls = classify_determinism(
        digest,
        digest,
        pinned,
        bounded_metric="edit_distance",
        distance=0.01,
        threshold=0.05,
    )
    assert cls == "BOUNDED_EQUIVALENT"


def test_top_p_still_describes_the_first_call(tmp_path: Path) -> None:
    capsule = _capsule(
        tmp_path, _json(_call(), _call(**{"gen_ai.request.top_p": 0.5}))
    )
    pinned = pinned_block_from_capsule(capsule)
    assert pinned.model.top_p == 1.0
    assert classify_match_verdict("exact", pinned, _MEASURED)[0] == "BIT_EXACT"
