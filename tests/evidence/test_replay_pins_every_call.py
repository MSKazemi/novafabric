"""ADR-0094 B: the determinism certificate reads the pins of EVERY logical call.

``pinned_block_from_capsule`` used to read only the first logical record of
``model-calls.jsonl``. A run whose first call carried a model digest and a seed
certified ``BIT_EXACT`` even when every later call was unpinned, which is the
"over-claimed reproducibility" ADR-0094 says the class prevents. A pin of the
wrong type or shape crashed the certificate (a pydantic error) instead of
downgrading it.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import yaml

from novafabric.evidence.replay_attestation import (
    MeasuredComparison,
    classify_match_verdict,
    pinned_block_from_capsule,
)

_DIGEST = "sha256:" + "2c" * 32

# A measured, executed digest pair: ``BIT_EXACT`` needs one (an exact verdict alone
# is eligibility, not a measurement), so the pin tests below supply it.
_MEASURED = MeasuredComparison(
    original_outcome_digest="ab" * 32, replay_outcome_digest="ab" * 32, executed=True
)
_OTHER_DIGEST = "sha256:" + "3d" * 32


def _pinned_call(**overrides: Any) -> dict[str, Any]:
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


def _capsule(tmp_path: Path, calls: list[dict[str, Any]], env: object = None) -> Path:
    capsule = tmp_path / "run"
    capsule.mkdir()
    (capsule / "model-calls.jsonl").write_text(
        "".join(json.dumps(c) + "\n" for c in calls)
    )
    lock = env if env is not None else {"mode": "deterministic"}
    (capsule / "env.lock").write_text(yaml.dump(lock))
    return capsule


def test_every_call_pinned_keeps_the_pins_and_bit_exact(tmp_path: Path) -> None:
    capsule = _capsule(tmp_path, [_pinned_call(), _pinned_call()])
    pinned = pinned_block_from_capsule(capsule)
    assert pinned.model.model_digest == _DIGEST
    assert pinned.model.seed == 42
    cls, reasons = classify_match_verdict("exact", pinned, _MEASURED)
    assert cls == "BIT_EXACT"
    assert reasons == []


def test_calls_pinned_to_different_digests_are_not_one_pin(tmp_path: Path) -> None:
    # Before: the first call's digest was signed as the run's, although the
    # second call answered from another model.
    capsule = _capsule(tmp_path, [_pinned_call(), _pinned_call(model_digest=_OTHER_DIGEST)])
    pinned = pinned_block_from_capsule(capsule)
    assert pinned.model.model_digest is None
    assert pinned.model.seed == 42
    cls, reasons = classify_match_verdict("exact", pinned)
    assert cls == "NON_DETERMINISTIC"
    assert any("model_digest" in r for r in reasons)


def test_calls_pinned_to_different_seeds_are_not_one_pin(tmp_path: Path) -> None:
    capsule = _capsule(
        tmp_path, [_pinned_call(), _pinned_call(), _pinned_call(**{"gen_ai.request.seed": 7})]
    )
    pinned = pinned_block_from_capsule(capsule)
    assert pinned.model.seed is None
    assert pinned.model.model_digest == _DIGEST
    cls, _ = classify_match_verdict("exact", pinned)
    assert cls == "NON_DETERMINISTIC"


def test_a_single_pinned_call_is_its_own_shared_pin(tmp_path: Path) -> None:
    pinned = pinned_block_from_capsule(_capsule(tmp_path, [_pinned_call()]))
    assert (pinned.model.model_digest, pinned.model.seed) == (_DIGEST, 42)


def test_a_later_call_without_a_seed_unpins_the_run(tmp_path: Path) -> None:
    capsule = _capsule(tmp_path, [_pinned_call(), _pinned_call(**{"gen_ai.request.seed": None})])
    pinned = pinned_block_from_capsule(capsule)
    assert pinned.model.seed is None
    assert pinned.model.model_digest == _DIGEST
    cls, reasons = classify_match_verdict("exact", pinned)
    assert cls == "NON_DETERMINISTIC"
    assert any("seed" in r for r in reasons)


def test_a_later_call_without_a_digest_unpins_the_run(tmp_path: Path) -> None:
    capsule = _capsule(
        tmp_path, [_pinned_call(), _pinned_call(), _pinned_call(model_digest=None)]
    )
    pinned = pinned_block_from_capsule(capsule)
    assert pinned.model.model_digest is None
    cls, reasons = classify_match_verdict("exact", pinned)
    assert cls == "NON_DETERMINISTIC"
    assert any("model_digest" in r for r in reasons)


def test_model_ids_still_describe_the_first_call(tmp_path: Path) -> None:
    capsule = _capsule(
        tmp_path,
        [
            _pinned_call(),
            _pinned_call(**{"gen_ai.request.model": "other", "gen_ai.response.model": "other"}),
        ],
    )
    pinned = pinned_block_from_capsule(capsule)
    assert pinned.model.request_model == "llama-3.1-8b"
    assert pinned.model.response_model == "llama-3.1-8b"


def test_a_digest_that_is_not_a_sha256_is_not_a_pin(tmp_path: Path) -> None:
    for i, bad in enumerate(("", "latest", "sha256:" + "AB" * 32, "sha256:abc", 7)):
        work = tmp_path / f"case-{i}"
        work.mkdir()
        capsule = _capsule(work, [_pinned_call(model_digest=bad)])
        pinned = pinned_block_from_capsule(capsule)
        assert pinned.model.model_digest is None, bad
        assert classify_match_verdict("exact", pinned)[0] == "NON_DETERMINISTIC"


def test_wrong_typed_sampling_values_downgrade_instead_of_crashing(tmp_path: Path) -> None:
    capsule = _capsule(
        tmp_path,
        [
            _pinned_call(
                **{
                    "gen_ai.request.seed": 1.5,
                    "gen_ai.request.temperature": "hot",
                    "gen_ai.request.top_p": [1],
                }
            )
        ],
    )
    pinned = pinned_block_from_capsule(capsule)
    assert pinned.model.seed is None
    assert pinned.model.temperature is None
    assert pinned.model.top_p is None
    assert classify_match_verdict("exact", pinned)[0] == "NON_DETERMINISTIC"


def test_a_boolean_seed_is_not_a_seed(tmp_path: Path) -> None:
    capsule = _capsule(tmp_path, [_pinned_call(**{"gen_ai.request.seed": True})])
    assert pinned_block_from_capsule(capsule).model.seed is None


def test_env_lock_sections_of_the_wrong_shape_do_not_crash(tmp_path: Path) -> None:
    capsule = _capsule(
        tmp_path,
        [_pinned_call()],
        env={
            "mode": "deterministic",
            "container": "docker",
            "python": ["x"],
            "hardware": {"inference": "yes"},
        },
    )
    env = pinned_block_from_capsule(capsule).env
    assert env.lock_mode == "deterministic"
    assert env.container_image_digest is None
    assert env.python_lock_file_hash is None
    assert env.inference_deterministic is None


def test_env_lock_values_of_the_wrong_type_are_dropped(tmp_path: Path) -> None:
    capsule = _capsule(
        tmp_path,
        [_pinned_call()],
        env={
            "mode": "deterministic",
            "container": {"image_digest": 12},
            "python": {"lock_file_hash": "not-a-digest"},
            "hardware": {"inference": {"deterministic": "true"}},
        },
    )
    env = pinned_block_from_capsule(capsule).env
    assert env.container_image_digest is None
    assert env.python_lock_file_hash is None
    assert env.inference_deterministic is None


def test_no_logical_calls_is_unpinned(tmp_path: Path) -> None:
    capsule = _capsule(tmp_path, [])
    pinned = pinned_block_from_capsule(capsule)
    assert pinned.model.request_model == "unknown"
    assert pinned.model.model_digest is None
    assert pinned.model.seed is None
    assert classify_match_verdict("exact", pinned)[0] == "NON_DETERMINISTIC"
