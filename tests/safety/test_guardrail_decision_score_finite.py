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

"""A guardrail decision's ``score`` is a finite number or absent.

NaN and infinity were accepted, and the attached facet then serialised as the
bare tokens ``NaN`` / ``Infinity`` — not JSON, so a strict reader of the
capsule failed on the whole document.
"""

from __future__ import annotations

import json
import math

import pytest
from pydantic import ValidationError

from novafabric.capture.events import GuardrailEvent
from novafabric.safety import (
    GuardrailDecision,
    attach_facet,
    build_facet,
    decision_from_event,
)


def _decision(**kw: object) -> GuardrailDecision:
    base: dict[str, object] = {
        "decision_id": "d1",
        "phase": "input",
        "disposition": "block",
        "decided_at": "2026-07-20T10:00:00Z",
    }
    base.update(kw)
    return GuardrailDecision(**base)  # type: ignore[arg-type]


@pytest.mark.parametrize("bad", [math.nan, math.inf, -math.inf])
def test_non_finite_score_is_refused(bad: float) -> None:
    with pytest.raises(ValidationError):
        _decision(score=bad)


@pytest.mark.parametrize("bad", [math.nan, math.inf])
def test_decision_from_event_refuses_a_non_finite_score(bad: float) -> None:
    event = GuardrailEvent(
        run_id="run-a",
        capsule_id="cap-a",
        timestamp_utc="2026-07-20T10:00:00Z",
        guardrail_name="prompt-shield",
        outcome="blocked",
        score=bad,
    )
    with pytest.raises(ValidationError):
        decision_from_event(event)


@pytest.mark.parametrize("good", [0.0, 0.97, -1.5, None])
def test_finite_or_absent_score_is_kept(good: float | None) -> None:
    assert _decision(score=good).score == good


def test_attached_facet_with_a_score_is_strict_json() -> None:
    capsule = attach_facet({"run_id": "run-a"}, build_facet([_decision(score=0.5)]))
    text = json.dumps(capsule, allow_nan=False)
    assert json.loads(text)["facets"]["safety"]["decisions"][0]["score"] == 0.5
