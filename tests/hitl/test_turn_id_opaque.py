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

"""A new turn id is an opaque identifier; a stored one always stays readable.

``nova hitl thread show`` prints turn ids as stored, so an e-mail address used
as a turn id was printed back. Writing refuses it. Reading must not: a sealed
capsule cannot be rewritten.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
import yaml
from typer.testing import CliRunner

from novafabric.cli.main import app
from novafabric.hitl import (
    ConversationError,
    ConversationFacet,
    Turn,
    TurnIdError,
    attach_facet,
    build_facet,
    digest_turn,
    facet_from_capsule,
    record_rationale,
    turn,
)

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures" / "conversation"
MAIL = "alice@example.com"
HUMAN = "human:fp:9f2c4a1b7e0d5638"

REFUSED = [
    MAIL,
    "alice\uff20example.com",  # full-width '@'
    "alice\ufe6bexample.com",  # small '@'
    "Alice Smith",
    "t1\n",
    "t" * 257,
]
ACCEPTED = ["t0", "t" * 256, "t1[/x]", "01KZ8Q2W3E4R5T6Y7U8I9O0PAS", "session:7/turn:3", "$a-b_c.d"]


def _raw(**kw: Any) -> dict[str, Any]:
    base = {
        "turn_id": "t0",
        "author": HUMAN,
        "role": "human",
        "content_digest": digest_turn("x"),
        "at": "2026-07-15T10:00:00Z",
    }
    return {**base, **kw}


def _stored_capsule(turn_id: str) -> dict[str, Any]:
    """The accountability fixture as an older version could have written it."""
    data: dict[str, Any] = json.loads((FIXTURES / "accountability-capsule.json").read_text())
    conv = data["facets"]["conversation"]
    conv["turns"][1]["turn_id"] = turn_id
    conv["turns"][2]["parent_turn_id"] = turn_id
    for rationale in conv["rationale"]:
        rationale["turn_ref"] = turn_id
    return data


@pytest.mark.parametrize("field", ["turn_id", "parent_turn_id"])
@pytest.mark.parametrize("value", REFUSED)
def test_a_new_turn_refuses_an_id_that_is_not_opaque(field: str, value: str) -> None:
    with pytest.raises(TurnIdError) as caught:
        Turn(**_raw(**{field: value}))
    assert isinstance(caught.value, ConversationError)
    assert str(caught.value).startswith(field)
    assert value not in str(caught.value)


@pytest.mark.parametrize("value", ACCEPTED)
def test_an_opaque_id_is_accepted(value: str) -> None:
    built = Turn(**_raw(turn_id=value, parent_turn_id=value))
    assert (built.turn_id, built.parent_turn_id) == (value, value)


def test_every_way_to_build_a_turn_refuses_an_email() -> None:
    with pytest.raises(TurnIdError):
        turn(MAIL, HUMAN, "human", content="x", at="2026-07-15T10:00:00Z")
    with pytest.raises(TurnIdError):
        Turn.model_validate(_raw(turn_id=MAIL))
    with pytest.raises(TurnIdError):
        ConversationFacet.model_validate({"turns": [_raw(turn_id=MAIL)]})


@pytest.mark.parametrize("value", REFUSED)
def test_a_stored_thread_reads_back_unchanged(value: str) -> None:
    capsule = _stored_capsule(value)
    facet = facet_from_capsule(capsule)
    assert facet is not None
    assert facet.turns[1].turn_id == value
    assert facet.turns[2].parent_turn_id == value
    # Rebuilding and attaching what was read keeps the stored turns too.
    again = attach_facet({"run_id": "r"}, build_facet(facet.turns))
    assert [t["turn_id"] for t in again["facets"]["conversation"]["turns"]] == [
        t["turn_id"] for t in capsule["facets"]["conversation"]["turns"]
    ]


def test_a_stored_empty_id_is_still_refused() -> None:
    with pytest.raises(TurnIdError):
        facet_from_capsule(_stored_capsule("  "))


def test_a_record_still_attaches_to_a_stored_turn() -> None:
    capsule = _stored_capsule(MAIL)
    stored = capsule["facets"]["conversation"]["rationale"]
    outcome = record_rationale(capsule, stored[0])
    assert outcome.recorded, outcome.reason
    assert len(outcome.capsule["facets"]["conversation"]["rationale"]) == len(stored) + 1


def test_the_read_commands_still_open_a_stored_thread(tmp_path: Path) -> None:
    (tmp_path / "capsule.yaml").write_text(yaml.safe_dump(_stored_capsule(MAIL)))
    runner = CliRunner()
    shown = runner.invoke(app, ["hitl", "thread", "show", "--capsule", str(tmp_path), "--json"])
    assert shown.exit_code == 0, shown.output
    assert [t["turn_id"] for t in json.loads(shown.stdout)["turns"]] == ["t0", MAIL, "t2"]
    rationale = runner.invoke(
        app, ["hitl", "rationale", "show", "--capsule", str(tmp_path), "--turn", MAIL, "--json"]
    )
    assert rationale.exit_code == 0, rationale.output
