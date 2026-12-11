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

"""A ``turn_ref`` naming a duplicated turn id does not resolve (NF-181 spec §3.5).

``build_facet`` refuses duplicate turn ids, but a facet read back from a
capsule is validated, not rebuilt. ``resolve_turn`` used to return the first
match, so an override, rationale, acted-on-behalf binding or consent anchored
to an ambiguous turn read as resolved — only the decision-context verifier
checked for duplicates.
"""

from __future__ import annotations

import copy
import json
from pathlib import Path
from typing import Any

import pytest
import yaml
from rich.console import Console
from typer.testing import CliRunner

from novafabric.cli import hitl as hitl_cli
from novafabric.cli.main import app
from novafabric.hitl import (
    ConversationFacet,
    dangling_turn_refs,
    digest_turn,
    resolve_turn,
)
from novafabric.hitl.override import record_override

FIXTURES = Path(__file__).resolve().parents[2] / "tests" / "fixtures" / "conversation"
runner = CliRunner()


@pytest.fixture(autouse=True)
def _wide_console(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(hitl_cli, "console", Console(width=250))


def _turn(turn_id: str, at: str) -> dict[str, Any]:
    return {
        "turn_id": turn_id,
        "author": "human:did:example:alice",
        "role": "human",
        "content_digest": digest_turn(turn_id),
        "at": at,
    }


def _facet(*turns: dict[str, Any]) -> ConversationFacet:
    # model_validate, not build_facet: this is the read-back path, which does
    # not refuse duplicates.
    return ConversationFacet.model_validate({"turns": list(turns)})


def _accountability(duplicate_t2: bool) -> dict[str, Any]:
    data: dict[str, Any] = json.loads((FIXTURES / "accountability-capsule.json").read_text())
    if duplicate_t2:
        turns = data["facets"]["conversation"]["turns"]
        turns.append({**turns[2], "at": "2026-07-15T10:00:40Z"})
    return data


# ── library ───────────────────────────────────────────────────────────────


def test_unique_turn_id_still_resolves() -> None:
    facet = _facet(_turn("t0", "2026-07-15T10:00:00Z"), _turn("t1", "2026-07-15T10:00:01Z"))
    resolved = resolve_turn(facet, "t1")
    assert resolved is not None and resolved.turn_id == "t1"


def test_duplicated_turn_id_does_not_resolve() -> None:
    facet = _facet(
        _turn("t0", "2026-07-15T10:00:00Z"),
        _turn("t1", "2026-07-15T10:00:01Z"),
        _turn("t1", "2026-07-15T10:00:02Z"),
    )
    assert resolve_turn(facet, "t1") is None
    assert resolve_turn(facet, "t0") is not None


def test_dangling_turn_refs_includes_ambiguous_refs() -> None:
    facet = _facet(
        _turn("t0", "2026-07-15T10:00:00Z"),
        _turn("t1", "2026-07-15T10:00:01Z"),
        _turn("t1", "2026-07-15T10:00:02Z"),
    )
    assert dangling_turn_refs(facet, ["t0", "t1", "t9", "t1"]) == ["t1", "t9", "t1"]


def test_record_override_refuses_an_ambiguous_turn() -> None:
    clean = _accountability(duplicate_t2=False)
    record = copy.deepcopy(clean["facets"]["conversation"]["override"][0])
    record["reason"] = "second_correction"

    outcome = record_override(clean, record)
    assert outcome.recorded is True

    dup = _accountability(duplicate_t2=True)
    outcome = record_override(dup, record)
    assert outcome.recorded is False
    assert outcome.reason == "turn_ref does not resolve"
    assert outcome.capsule is dup


# ── CLI ───────────────────────────────────────────────────────────────────


def _capsule_dir(tmp_path: Path, data: dict[str, Any]) -> Path:
    capsule = tmp_path / "cap"
    capsule.mkdir()
    (capsule / "capsule.yaml").write_text(yaml.safe_dump(data, sort_keys=False))
    return capsule


def test_override_list_flags_an_override_on_a_duplicated_turn(tmp_path: Path) -> None:
    cap = _capsule_dir(tmp_path, _accountability(duplicate_t2=True))
    result = runner.invoke(app, ["hitl", "override", "list", "--capsule", str(cap), "--json"])
    assert result.exit_code == 1, result.output
    rows = json.loads(result.stdout)["overrides"]
    assert rows[0]["turn_ref"] == "t2"
    assert rows[0]["turn_resolves"] is False


def test_override_list_on_the_unmodified_fixture_still_passes(tmp_path: Path) -> None:
    cap = _capsule_dir(tmp_path, _accountability(duplicate_t2=False))
    result = runner.invoke(app, ["hitl", "override", "list", "--capsule", str(cap), "--json"])
    assert result.exit_code == 0, result.output
    assert json.loads(result.stdout)["overrides"][0]["turn_resolves"] is True


def test_context_show_on_a_duplicated_turn_is_not_ok(tmp_path: Path) -> None:
    cap = _capsule_dir(tmp_path, _accountability(duplicate_t2=True))
    result = runner.invoke(
        app, ["hitl", "context", "show", "--capsule", str(cap), "--turn", "t2", "--json"]
    )
    assert result.exit_code == 1, result.output
    data = json.loads(result.stdout)
    assert data["turn_resolves"] is False
    assert data["ok"] is False
