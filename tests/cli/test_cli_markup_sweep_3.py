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

"""Markup-shaped values print literally (sweep 3 of the CLI markup guard).

Rich parses the text of ``console.print`` as markup. Before the sweep, a path or
argument containing ``[/x]`` made these commands crash with a ``MarkupError``
traceback instead of their documented message, and ``[link=...]`` turned the value
into a hyperlink, so the reader never saw the text they typed.

Each case drives a real error (or plain) path through ``CliRunner`` and checks the
value is printed as given and the exit code is the documented one. Rich wraps at 80
columns under the runner, so output is compared with whitespace removed.
"""

from __future__ import annotations

import json
from pathlib import Path

from click.testing import Result
from typer.testing import CliRunner

from novafabric.cli.main import app

runner = CliRunner()

CLOSE_TAG = "[/x]"
LINK_TAG = "[link=http://e]x"


def _flat(text: str) -> str:
    return "".join(text.split())


def _assert_literal(output: str, value: str) -> None:
    assert _flat(value) in _flat(output), output


def _assert_clean_exit(result: Result, code: int) -> None:
    # A MarkupError surfaces as exit 1 with the exception attached; a clean exit
    # always carries SystemExit.
    assert result.exit_code == code, result.output
    assert isinstance(result.exception, SystemExit), result.exception


def test_replay_equivalence_missing_baseline_path_prints_literally(tmp_path: Path) -> None:
    missing = tmp_path / "[" / "x]"  # str() ends in "[/x]"
    assert str(missing).endswith(CLOSE_TAG)

    result = runner.invoke(
        app,
        ["replay-equivalence", "check", "--baseline", str(missing), "--replay", str(missing)],
    )

    _assert_clean_exit(result, 2)
    _assert_literal(result.output, "Baseline not found:")
    _assert_literal(result.output, CLOSE_TAG)


def test_replay_equivalence_unknown_mode_prints_link_markup_literally(tmp_path: Path) -> None:
    trajectory = tmp_path / "t.json"
    trajectory.write_text(json.dumps([{"name": "search", "arguments": {}}]))

    result = runner.invoke(
        app,
        [
            "replay-equivalence", "check",
            "--baseline", str(trajectory), "--replay", str(trajectory),
            "--mode", LINK_TAG,
        ],
    )

    _assert_clean_exit(result, 2)
    _assert_literal(result.output, "Unknown mode:")
    _assert_literal(result.output, LINK_TAG)


def test_media_list_on_a_markup_shaped_non_capsule_path(tmp_path: Path) -> None:
    missing = tmp_path / "[" / "x]"

    result = runner.invoke(app, ["media", "list", str(missing)])

    _assert_clean_exit(result, 2)
    _assert_literal(result.output, "not a capsule directory")
    _assert_literal(result.output, CLOSE_TAG)


def test_provenance_show_on_a_markup_shaped_missing_capsule(tmp_path: Path) -> None:
    missing = tmp_path / "[" / "x]"

    result = runner.invoke(app, ["provenance", "show", "--capsule", str(missing)])

    _assert_clean_exit(result, 2)
    _assert_literal(result.output, "Capsule directory not found:")
    _assert_literal(result.output, CLOSE_TAG)


def test_memory_trace_prints_a_markup_shaped_key_literally(tmp_path: Path) -> None:
    capsule = tmp_path / "cap"
    capsule.mkdir()
    (capsule / "capsule.yaml").write_text("run_id: cap\n")

    for key in (CLOSE_TAG, LINK_TAG):
        result = runner.invoke(app, ["memory", "trace", str(capsule), "--key", key])

        assert result.exit_code == 0, result.output
        assert result.exception is None, result.exception
        _assert_literal(result.output, f"memory:{key}")
        _assert_literal(result.output, "no recorded operations on this key")
