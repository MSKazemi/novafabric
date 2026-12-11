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

"""A57: a signed handoff is bound to the run it was recorded in.

The signing payload used to cover the turn and the parties but nothing that
named the capsule, so a signed handoff copied into another run's capsule with a
turn of the same id verified exactly as in the original.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from novafabric.hitl import (
    AccountabilityRecordError,
    HandoffRecord,
    check_handoff_run,
    check_handoff_signature,
    load_handoffs,
    record_handoff,
    sign_handoff,
)

FIXTURES = Path(__file__).resolve().parents[2] / "tests" / "fixtures" / "conversation"
THREADED = FIXTURES / "threaded-capsule.json"  # run_id …2WX
P3 = FIXTURES / "p3-accountability-capsule.json"  # run_id …2WY, handoffs carry no run_id

KEY = Ed25519PrivateKey.from_private_bytes(bytes(range(32)))
HUMAN = "human:fp:" + hashlib.sha256(KEY.public_key().public_bytes_raw()).hexdigest()[:16]
AGENT = "agent:spiffe://acme.example/ns/agents/sa/triager"


def _load(path: Path) -> dict[str, Any]:
    data: dict[str, Any] = json.loads(path.read_text())
    return data


def _signed(run_id: str) -> HandoffRecord:
    return sign_handoff(
        KEY,
        signer=HUMAN,
        run_id=run_id,
        turn_ref="t2",
        from_party=AGENT,
        to_party=HUMAN,
        at="2026-07-15T10:00:31Z",
        scope=["refund_decision"],
        reason="above_agent_limit",
    )


def test_sign_handoff_requires_a_run_id() -> None:
    with pytest.raises(TypeError):
        sign_handoff(  # type: ignore[call-arg]
            KEY,
            signer=HUMAN,
            turn_ref="t2",
            from_party=AGENT,
            to_party=HUMAN,
            at="2026-07-15T10:00:31Z",
            scope=["refund_decision"],
            reason="above_agent_limit",
        )


def test_run_id_is_inside_the_signature() -> None:
    capsule = _load(THREADED)
    rec = _signed(capsule["run_id"])
    assert check_handoff_signature(rec).signature == "valid"
    body = rec.model_dump(exclude_none=True)
    body["run_id"] = _load(P3)["run_id"]  # re-label it for another run
    assert check_handoff_signature(HandoffRecord.model_validate(body)).signature == "invalid"


def test_same_run_is_bound() -> None:
    capsule = _load(THREADED)
    assert check_handoff_run(_signed(capsule["run_id"]), capsule["run_id"]) == "bound"


def test_replayed_into_another_run_is_a_mismatch() -> None:
    original = _load(THREADED)
    replayed_into = _load(P3)
    rec = _signed(original["run_id"])
    assert check_handoff_signature(rec).ok, "the signature itself still verifies"
    assert check_handoff_run(rec, replayed_into["run_id"]) == "mismatch"


def test_record_refuses_a_replayed_handoff() -> None:
    target = _load(P3)
    out = record_handoff(target, _signed(_load(THREADED)["run_id"]))
    assert out.recorded is False
    assert out.capsule is target
    assert out.reason == "handoff run_id does not match the capsule run_id"


def test_record_accepts_a_handoff_for_its_own_run() -> None:
    capsule = _load(THREADED)
    assert record_handoff(capsule, _signed(capsule["run_id"])).recorded is True


def test_old_handoff_without_run_id_is_unbound_never_bound() -> None:
    capsule = _load(P3)
    loaded = load_handoffs(capsule)
    assert not loaded.defects
    assert [check_handoff_run(r, capsule["run_id"]) for _, r in loaded.records] == [
        "unbound",
        "unbound",
    ]


def test_capsule_without_run_id_is_unchecked() -> None:
    rec = _signed("01HXAY7M5JZ8R7K4P9DPBYK2WX")
    assert check_handoff_run(rec, None) == "unchecked"
    assert check_handoff_run(rec, "") == "unchecked"
    assert check_handoff_run(rec, 42) == "unchecked"


@pytest.mark.parametrize("bad", ["", "has space", "x" * 200, 7])
def test_malformed_run_id_is_refused(bad: object) -> None:
    body = _signed("01HXAY7M5JZ8R7K4P9DPBYK2WX").model_dump(exclude_none=True)
    body["run_id"] = bad
    with pytest.raises((AccountabilityRecordError, ValueError)):
        HandoffRecord.model_validate(body)
