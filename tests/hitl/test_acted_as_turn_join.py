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

"""A56: an acted-as hop is checked against the turn it is bound to.

NF-084's recorded walk says nothing about *when* or *by whom* a grant was
exercised. Before, a binding at a turn later than the hop's ``not_after``, or
at a turn spoken by an agent other than the hop's ``grantee``, resolved as
``established`` and ``nova hitl acted-as`` exited 0.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import yaml
from typer.testing import CliRunner

from novafabric.cli.main import app
from novafabric.hitl import bindings_for_turn, resolve_hop
from novafabric.hitl.conversation import facet_from_capsule, resolve_turn

FIXTURES = Path(__file__).resolve().parents[2] / "tests" / "fixtures" / "conversation"
P3 = FIXTURES / "p3-accountability-capsule.json"
OK_DOC = FIXTURES / "nf084-delegation-established.json"
ALICE = "human:did:example:alice"

runner = CliRunner()


def _load(path: Path) -> dict[str, Any]:
    data: dict[str, Any] = json.loads(path.read_text())
    return data


def _hop_ref() -> str:
    ref: str = _load(OK_DOC)["chain"][1]["grant_ref"]  # grantee: the triager (author of t1)
    return ref


def _turn(capsule: dict[str, Any], turn_id: str = "t1") -> Any:
    facet = facet_from_capsule(capsule)
    assert facet is not None
    return resolve_turn(facet, turn_id)


def _doc(**hop1: Any) -> dict[str, Any]:
    doc = _load(OK_DOC)
    doc["chain"][1].update(hop1)
    return doc


# ── resolve_hop with a turn ───────────────────────────────────────────────


def test_matching_grantee_before_expiry_is_established() -> None:
    res = resolve_hop(_load(OK_DOC), _hop_ref(), principal_ref=ALICE, turn=_turn(_load(P3)))
    assert res.state == "established"
    assert res.grantee_is_turn_author is True
    assert res.expired_at_turn is False
    assert res.to_dict()["grantee_is_turn_author"] is True
    assert res.to_dict()["expired_at_turn"] is False


def test_grant_expired_before_the_turn_is_defective() -> None:
    doc = _doc(not_after="2026-07-15T10:00:00Z")  # t1 is at 10:00:03Z
    res = resolve_hop(doc, _hop_ref(), principal_ref=ALICE, turn=_turn(_load(P3)))
    assert res.state == "expired_at_turn"
    assert res.established is False
    assert res.expired_at_turn is True
    assert res.walk_ok is True, "NF-084's own verdict is still surfaced"
    assert res.detail is not None and "not_after" in res.detail


def test_expiry_at_the_turn_instant_is_not_expired() -> None:
    doc = _doc(not_after="2026-07-15T10:00:03Z")
    res = resolve_hop(doc, _hop_ref(), principal_ref=ALICE, turn=_turn(_load(P3)))
    assert res.expired_at_turn is False
    assert res.state == "established"


def test_grantee_other_than_the_turn_author_is_defective() -> None:
    doc = _doc(grantee="spiffe://acme.example/ns/agents/sa/planner")
    res = resolve_hop(doc, _hop_ref(), principal_ref=ALICE, turn=_turn(_load(P3)))
    assert res.state == "grantee_mismatch"
    assert res.established is False
    assert res.grantee_is_turn_author is False


def test_grantee_with_agent_prefix_matches() -> None:
    doc = _doc(grantee="agent:spiffe://acme.example/ns/agents/sa/triager")
    res = resolve_hop(doc, _hop_ref(), principal_ref=ALICE, turn=_turn(_load(P3)))
    assert res.grantee_is_turn_author is True
    assert res.state == "established"


def test_principal_mismatch_still_wins() -> None:
    doc = _doc(grantee="spiffe://other", not_after="2020-01-01T00:00:00Z")
    res = resolve_hop(doc, _hop_ref(), principal_ref="human:did:example:bob", turn=_turn(_load(P3)))
    assert res.state == "principal_mismatch"
    assert res.grantee_is_turn_author is False
    assert res.expired_at_turn is True


def test_unparsable_not_after_is_malformed() -> None:
    res = resolve_hop(
        _doc(not_after="next tuesday"), _hop_ref(), principal_ref=ALICE, turn=_turn(_load(P3))
    )
    assert res.state == "malformed"
    assert res.detail is not None and "not_after" in res.detail


def test_missing_not_after_is_unchecked_not_a_pass() -> None:
    doc = _load(OK_DOC)
    del doc["chain"][1]["not_after"]
    res = resolve_hop(doc, _hop_ref(), principal_ref=ALICE, turn=_turn(_load(P3)))
    assert res.expired_at_turn is None


def test_without_a_turn_both_checks_are_unchecked() -> None:
    res = resolve_hop(_doc(not_after="2020-01-01T00:00:00Z"), _hop_ref(), principal_ref=ALICE)
    assert res.grantee_is_turn_author is None
    assert res.expired_at_turn is None


# ── bindings_for_turn passes the anchored turn ───────────────────────────


def test_bindings_for_turn_checks_the_anchored_turn() -> None:
    views, _ = bindings_for_turn(_load(P3), "t1", _doc(not_after="2026-07-15T10:00:00Z"))
    assert views[0].resolution.state == "expired_at_turn"
    assert views[0].to_dict()["nf084_hop_state"]["expired_at_turn"] is True


def test_malformed_thread_leaves_the_turn_checks_unchecked() -> None:
    capsule = _load(P3)
    capsule["facets"]["conversation"]["turns"] = [{"turn_id": "t1"}]  # not a valid turn
    views, _ = bindings_for_turn(capsule, "t1", _load(OK_DOC))
    assert views[0].resolution.grantee_is_turn_author is None
    assert views[0].resolution.expired_at_turn is None


# ── CLI ───────────────────────────────────────────────────────────────────


def test_acted_as_exits_1_for_a_grant_expired_at_the_turn(tmp_path: Path) -> None:
    cap = tmp_path / "cap"
    cap.mkdir()
    (cap / "capsule.yaml").write_text(yaml.safe_dump(_load(P3), sort_keys=False))
    doc = tmp_path / "d.json"
    doc.write_text(json.dumps(_doc(not_after="2026-07-15T10:00:00Z")))
    result = runner.invoke(
        app,
        [
            "hitl",
            "acted-as",
            "--capsule",
            str(cap),
            "--turn",
            "t1",
            "--delegation",
            str(doc),
            "--json",
        ],
    )
    assert isinstance(result.exception, SystemExit)
    assert result.exit_code == 1
    state = json.loads(result.stdout)["bindings"][0]["nf084_hop_state"]
    assert state["state"] == "expired_at_turn"
    assert state["expired_at_turn"] is True


def _doc_root_expiry(not_after: Any) -> dict[str, Any]:
    doc = _load(OK_DOC)
    doc["chain"][0]["not_after"] = not_after
    return doc


def test_expired_parent_grant_is_defective_at_the_turn() -> None:
    """A hop cannot carry authority its parent no longer holds."""
    doc = _doc_root_expiry("2026-07-15T10:00:00Z")  # hop 1 is still in date
    res = resolve_hop(doc, _hop_ref(), principal_ref=ALICE, turn=_turn(_load(P3)))
    assert res.state == "expired_at_turn"
    assert res.expired_at_turn is True


def test_parent_grant_live_at_the_turn_is_established() -> None:
    doc = _doc_root_expiry("2026-07-15T10:00:03Z")
    res = resolve_hop(doc, _hop_ref(), principal_ref=ALICE, turn=_turn(_load(P3)))
    assert res.state == "established"


def test_unreadable_parent_expiry_is_malformed() -> None:
    doc = _doc_root_expiry("soon")
    res = resolve_hop(doc, _hop_ref(), principal_ref=ALICE, turn=_turn(_load(P3)))
    assert res.state == "malformed"
