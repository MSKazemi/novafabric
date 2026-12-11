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

"""CLI tests for the input check on ``nova promote direct --scores-file``."""

from __future__ import annotations

from pathlib import Path

import pytest
from typer.testing import CliRunner, Result

from novafabric.cli.main import app
from novafabric.eval.scores import Score, ScoreSource, ScoreValueType, write_scores
from novafabric.registry.service import get_asset

runner = CliRunner()

_DIGEST = "sha256:" + "a" * 64


@pytest.fixture
def agent_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, fixtures_dir: Path) -> Path:
    monkeypatch.setenv("NOVAFABRIC_DB_PATH", str(tmp_path / "reg.db"))
    monkeypatch.setenv("HOME", str(tmp_path))
    result = runner.invoke(app, ["register", str(fixtures_dir / "valid_agent.yaml")])
    assert result.exit_code == 0, result.output
    _record_eval(passed=True)
    return tmp_path


def _record_eval(*, passed: bool) -> None:
    from novafabric.registry.store import get_connection, init_schema

    asset = get_asset("kube-rca-agent", "v1.0.0")
    conn = get_connection()
    init_schema(conn)
    conn.execute(
        "INSERT INTO eval_results (id, asset_id, suite_name, passed, score_json, run_at) "
        "VALUES (?, ?, ?, ?, ?, ?)",
        ("eval-1", asset["id"], "basic", int(passed), "{}", "2026-10-24T00:00:00+00:00"),
    )
    conn.commit()
    conn.close()


def _scores(path: Path, metric: str = "task_pass") -> Path:
    score = Score(
        subject=_DIGEST,
        name=metric,
        value=True,
        value_type=ScoreValueType.BOOLEAN,
        source=ScoreSource.CODE,
        evaluator_id="ev",
        eval_card_digest=_DIGEST,
    )
    write_scores(path, [score])
    return path


def _promote(scores_file: Path) -> Result:
    return runner.invoke(
        app,
        [
            "promote", "direct", "kube-rca-agent@v1.0.0", "--to", "staging",
            "--significance-gate", "--scores-file", str(scores_file),
        ],
    )


def _status() -> str:
    return str(get_asset("kube-rca-agent", "v1.0.0")["status"])


def test_missing_scores_file_is_a_usage_error(agent_env: Path) -> None:
    before = _status()
    result = _promote(agent_env / "absent.jsonl")
    assert result.exit_code == 2, result.output
    assert _status() == before


@pytest.mark.parametrize("content", ["", "not json\n"])
def test_unusable_scores_file_does_not_promote(agent_env: Path, content: str) -> None:
    before = _status()
    path = agent_env / "scores.jsonl"
    path.write_text(content, encoding="utf-8")
    result = _promote(path)
    assert result.exit_code == 1, result.output
    assert isinstance(result.exception, SystemExit)
    assert _status() == before


def test_scores_file_without_the_metric_does_not_promote(agent_env: Path) -> None:
    before = _status()
    result = _promote(_scores(agent_env / "scores.jsonl", metric="other"))
    assert result.exit_code == 1, result.output
    assert "No score records" in result.output
    assert _status() == before


def test_scores_file_with_records_promotes(agent_env: Path) -> None:
    result = _promote(_scores(agent_env / "scores.jsonl"))
    assert result.exit_code == 0, result.output
    assert "did not run" not in result.output
    assert _status() == "staging"


@pytest.mark.parametrize(
    "args",
    [
        ["promote", "direct", "no[/such]@v1", "--to", "staging"],
        ["promote", "direct", "[link=x]no[/such]@v1", "--to", "staging"],
        ["promote", "approve", "no[/such]@v1", "--identity", "bob"],
    ],
)
def test_markup_in_an_asset_name_is_printed_as_text(agent_env: Path, args: list[str]) -> None:
    if args[1] == "approve":
        keygen = runner.invoke(app, ["promote", "keygen", "--identity", "bob"])
        assert keygen.exit_code == 0, keygen.output

    result = runner.invoke(app, args)

    assert result.exit_code == 1, result.output
    assert isinstance(result.exception, SystemExit)
    assert args[2].split("@")[0] in "".join(result.output.split())
