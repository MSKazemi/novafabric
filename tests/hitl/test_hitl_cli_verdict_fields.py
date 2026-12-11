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

"""``nova hitl context verify`` table output names why a receipt is defective.

The JSON already carried ``shown_before_decision`` and ``decider_is_turn_author``;
the table printed only ``DEFECTIVE``, so a reader could not tell which check failed.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
import yaml
from rich.console import Console
from typer.testing import CliRunner

from novafabric.cli import hitl as hitl_cli
from novafabric.cli.main import app

FIXTURES = Path(__file__).resolve().parents[2] / "tests" / "fixtures" / "conversation"
runner = CliRunner()


@pytest.fixture(autouse=True)
def _wide_console(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(hitl_cli, "console", Console(width=300))


def _capsule(tmp_path: Path, **receipt: Any) -> Path:
    data = json.loads((FIXTURES / "accountability-capsule.json").read_text())
    stored = data["facets"]["conversation"]["decision_context"][0]
    for key, value in receipt.items():
        if value is None:
            stored.pop(key, None)
        else:
            stored[key] = value
    cap = tmp_path / "cap"
    cap.mkdir()
    (cap / "capsule.yaml").write_text(yaml.safe_dump(data, sort_keys=False))
    return cap


def _verify(cap: Path) -> Any:
    return runner.invoke(app, ["hitl", "context", "verify", "--capsule", str(cap)])


def _line(result: Any) -> str:
    return " ".join(result.stdout.split())


def test_ok_receipt_prints_both_checks_true(tmp_path: Path) -> None:
    result = _verify(_capsule(tmp_path))
    assert result.exception is None, result.output
    assert result.exit_code == 0
    out = _line(result)
    assert "shown_before_decision=True" in out
    assert "decider_is_turn_author=True" in out


def test_late_item_prints_shown_before_decision_false(tmp_path: Path) -> None:
    result = _verify(_capsule(tmp_path, decided_at="2026-07-15T10:00:29Z"))
    assert isinstance(result.exception, SystemExit)
    assert result.exit_code == 1
    out = _line(result)
    assert "DEFECTIVE" in out
    assert "shown_before_decision=False" in out


def test_wrong_decider_prints_decider_is_turn_author_false(tmp_path: Path) -> None:
    result = _verify(_capsule(tmp_path, decided_by="human:did:example:alice"))
    assert isinstance(result.exception, SystemExit)
    assert result.exit_code == 1
    assert "decider_is_turn_author=False" in _line(result)


def test_unchecked_values_print_as_unchecked(tmp_path: Path) -> None:
    result = _verify(_capsule(tmp_path, decided_at=None, turn_ref="t1"))
    assert result.exception is None, result.output
    assert result.exit_code == 0
    out = _line(result)
    assert "shown_before_decision=unchecked" in out
    assert "decider_is_turn_author=unchecked" in out


def test_tristate_helper() -> None:
    assert hitl_cli._tristate(True) == "True"
    assert hitl_cli._tristate(False) == "False"
    assert hitl_cli._tristate(None) == "unchecked"
