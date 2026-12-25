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

"""An identity ref with any form of the ``@`` is refused when written, and still read when stored.

``human:alice＠example.com`` (full-width) passed a check for the ASCII ``@`` only.
"""

from __future__ import annotations

import copy
import json
from pathlib import Path
from typing import Any

import pytest

from novafabric.hitl import (
    IdentityRefError,
    Turn,
    build_consent_receipt,
    build_decision_context,
    digest_turn,
    facet_from_capsule,
    load_handoffs,
    load_overrides,
    shown_item,
    withdraw_consent,
    withdraw_recorded_consent,
)
from novafabric.hitl._records import check_human_ref
from novafabric.hitl.acted_as import ActedOnBehalfRecord, load_acted_on_behalf
from novafabric.hitl.consent import compute_receipt_digest, load_consents
from novafabric.hitl.handoff import HandoffRecord
from novafabric.hitl.override import OverrideRecord

FIXTURE = Path(__file__).resolve().parents[1] / "fixtures/conversation/p3-accountability-capsule.json"
FORMS = ["@", "\uff20", "\ufe6b"]
WIDE = "human:alice\uff20example.com"
AT = "2026-07-15T10:00:00Z"


def _capsule() -> dict[str, Any]:
    data: dict[str, Any] = json.loads(FIXTURE.read_text())
    return data


@pytest.mark.parametrize("form", FORMS)
def test_a_new_ref_with_any_form_of_the_at_sign_is_refused(form: str) -> None:
    ref = f"human:alice{form}example.com"
    with pytest.raises(IdentityRefError) as caught:
        Turn(turn_id="t1", author=ref, role="human", content_digest=digest_turn("x"), at=AT)
    assert "alice" not in str(caught.value)
    with pytest.raises(IdentityRefError):
        check_human_ref(ref, field_name="decided_by")
    item = shown_item("warning", content="x", rendered_at=AT)
    with pytest.raises(IdentityRefError):
        build_decision_context("t1", [item], decision="approve", reason="ok", decided_by=ref)


def test_every_record_model_refuses_it_when_new_and_reads_it_when_stored() -> None:
    capsule = _capsule()
    block = capsule["facets"]["conversation"]
    cases = [
        ("handoff", "from_party", HandoffRecord, load_handoffs),
        ("handoff", "to_party", HandoffRecord, load_handoffs),
        ("acted_on_behalf", "principal_ref", ActedOnBehalfRecord, load_acted_on_behalf),
    ]
    for key, field, model, load in cases:
        changed = copy.deepcopy(capsule)
        entry = changed["facets"]["conversation"][key][0]
        if entry.get("signer") == entry[field]:
            entry["signer"] = WIDE  # a signer is one of the two parties
        entry[field] = WIDE
        with pytest.raises(IdentityRefError):
            model.model_validate(entry)
        loaded = load(changed)
        assert loaded.defects == [], (key, field)
        assert getattr(loaded.records[0][1], field) == WIDE
    assert block == _capsule()["facets"]["conversation"]

    override = {
        "turn_ref": "t1", "overridden_action_digest": digest_turn("a"),
        "override_action_digest": digest_turn("b"), "overrider": WIDE, "reason": "wrong", "at": AT,
    }
    with pytest.raises(IdentityRefError):
        OverrideRecord.model_validate(override)
    stored = load_overrides({"facets": {"conversation": {"override": [override]}}})
    assert stored.defects == [] and stored.records[0][1].overrider == WIDE


def test_a_stored_thread_and_consent_with_such_a_ref_stay_usable() -> None:
    capsule = _capsule()
    block = capsule["facets"]["conversation"]
    human = next(t for t in block["turns"] if t["role"] == "human")
    human["author"] = WIDE
    facet = facet_from_capsule(capsule)
    assert facet is not None and WIDE in [t.author for t in facet.turns]

    entry = next(c for c in block["consent"] if c.get("withdrawable") and not c.get("withdrawn_at"))
    entry["subject_ref"] = WIDE
    entry["receipt_digest"] = compute_receipt_digest(entry)
    loaded = load_consents(capsule)
    receipt = next(r for _, r in loaded.records if r.consent_id == entry["consent_id"])
    assert receipt.subject_ref == WIDE
    later = "2026-08-15T10:00:00Z"
    assert withdraw_consent(receipt, withdrawn_at=later).withdrawn_at == later
    done = withdraw_recorded_consent(capsule, entry["consent_id"], withdrawn_at=later)
    assert done.receipt.subject_ref == WIDE


def test_the_ascii_form_is_refused_when_stored_too() -> None:
    capsule = _capsule()
    capsule["facets"]["conversation"]["turns"][0]["author"] = "human:alice@example.com"
    with pytest.raises(IdentityRefError):
        facet_from_capsule(capsule)


def test_a_new_consent_receipt_refuses_it() -> None:
    with pytest.raises(IdentityRefError):
        build_consent_receipt(
            consent_id="c1", subject_ref=WIDE, purpose="p", action=["use"], given_at=AT
        )
