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

"""``nova hitl`` prints capsule values literally, never as Rich markup.

A ``turn_id``/``turn_ref`` may be any non-whitespace string and an identity ref
any ``<scheme>:\\S{3,}``, so both can hold ``[...]``. Unescaped, a ``[/]`` made
the read-only views crash with ``rich.errors.MarkupError`` (a traceback instead
of a report), and a tag such as ``[conceal]`` restyled the rest of the line.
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

T1 = "t1[/x]"
T2 = "t2[/]"
ALICE = "human:[/]alice"


@pytest.fixture(autouse=True)
def _wide_console(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(hitl_cli, "console", Console(width=250))


def _markup_capsule(tmp_path: Path) -> Path:
    """The accountability fixture with markup-shaped turn ids and author."""
    data = json.loads((FIXTURES / "accountability-capsule.json").read_text())
    conv = data["facets"]["conversation"]
    turns = conv["turns"]
    turns[0]["author"] = ALICE
    turns[1]["turn_id"] = T1
    turns[2]["turn_id"] = T2
    turns[2]["parent_turn_id"] = T1
    for receipt in conv["decision_context"]:
        receipt["turn_ref"] = T2
    for override in conv["override"]:
        override["turn_ref"] = T2
    for rationale in conv["rationale"]:
        rationale["turn_ref"] = T1
    capsule = tmp_path / "cap"
    capsule.mkdir()
    (capsule / "capsule.yaml").write_text(yaml.safe_dump(data, sort_keys=False))
    return capsule


def _run(*args: str) -> Any:
    return runner.invoke(app, ["hitl", *args])


def _clean_exit(result: Any) -> bool:
    """True when the command ended through typer.Exit, not an exception."""
    return result.exception is None or isinstance(result.exception, SystemExit)


def test_thread_show_prints_markup_shaped_ids_literally(tmp_path: Path) -> None:
    cap = _markup_capsule(tmp_path)
    result = _run("thread", "show", "--capsule", str(cap))
    assert _clean_exit(result), repr(result.exception)
    assert result.exit_code == 0, result.output
    assert T1 in result.stdout and T2 in result.stdout
    assert f"{T2} <- {T1}" in result.stdout
    assert ALICE in result.stdout


def test_context_show_and_verify_print_turn_ref_literally(tmp_path: Path) -> None:
    cap = _markup_capsule(tmp_path)
    shown = _run("context", "show", "--capsule", str(cap), "--turn", T2)
    assert _clean_exit(shown), repr(shown.exception)
    assert shown.exit_code == 0, shown.output
    assert f"Turn {T2}:" in shown.stdout and "MATCH" in shown.stdout

    verified = _run("context", "verify", "--capsule", str(cap))
    assert _clean_exit(verified), repr(verified.exception)
    assert verified.exit_code == 0, verified.output
    assert f"turn={T2}" in verified.stdout


def test_override_list_and_rationale_show_print_refs_literally(tmp_path: Path) -> None:
    cap = _markup_capsule(tmp_path)
    overrides = _run("override", "list", "--capsule", str(cap))
    assert _clean_exit(overrides), repr(overrides.exception)
    assert overrides.exit_code == 0, overrides.output
    assert f"turn={T2}" in overrides.stdout

    rationale = _run("rationale", "show", "--capsule", str(cap), "--turn", T1)
    assert _clean_exit(rationale), repr(rationale.exception)
    assert rationale.exit_code == 0, rationale.output
    assert "acme/triager-v3" in rationale.stdout


def test_markup_shaped_turn_argument_is_a_dangling_ref_not_a_crash(tmp_path: Path) -> None:
    cap = _markup_capsule(tmp_path)
    for command in (("context", "show"), ("rationale", "show"), ("acted-as",)):
        result = _run(*command, "--capsule", str(cap), "--turn", "[/nope]")
        assert _clean_exit(result), f"{command}: {result.exception!r}"
        assert result.exit_code == 1
        assert "Dangling turn_ref: [/nope]" in " ".join(result.stdout.split())


def test_style_tag_in_turn_ref_cannot_hide_the_dangling_flag(tmp_path: Path) -> None:
    """``[conceal]`` in a dangling turn_ref used to restyle the DANGLING flag after it."""
    cap = _markup_capsule(tmp_path)
    data = yaml.safe_load((cap / "capsule.yaml").read_text())
    data["facets"]["conversation"]["override"][0]["turn_ref"] = "t9[conceal]"
    (cap / "capsule.yaml").write_text(yaml.safe_dump(data, sort_keys=False))
    result = _run("override", "list", "--capsule", str(cap))
    assert _clean_exit(result), repr(result.exception)
    assert result.exit_code == 1
    assert "turn=t9[conceal]" in result.stdout
    assert "DANGLING turn_ref" in result.stdout


def test_load_error_naming_a_markup_shaped_path_is_reported(tmp_path: Path) -> None:
    missing = str(tmp_path / "no[/]such")
    result = _run("thread", "show", "--capsule", missing)
    assert _clean_exit(result), repr(result.exception)
    assert result.exit_code == 1
