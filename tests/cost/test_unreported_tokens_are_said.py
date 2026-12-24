"""Readers say "not reported" from ``nova.usage``, and a token total says when it is partial."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
import typer
from typer.testing import CliRunner

from novafabric.assure.checks import LLM04Check
from novafabric.assure.models import CheckStatus
from novafabric.cli.query import query_cmd
from novafabric.compliance.export.aibom import AIBOMExporter
from novafabric.cost.pricing_catalog import measured_tokens, usage_incomplete
from novafabric.drift.collect import collect_runs
from novafabric.query.executor import run_query
from novafabric.query.parser import plan_from_query_object
from novafabric.session.view import _calls_without_total

IN, OUT = "gen_ai.usage.input_tokens", "gen_ai.usage.output_tokens"

_CALL: dict[str, Any] = {
    "gen_ai.system": "openai",
    "gen_ai.request.model": "gpt-4o",
    "status": "success",
    "duration_ms": 1,
}


def _call(tokens_in: int, tokens_out: int, usage: dict[str, int] | None) -> dict[str, Any]:
    record = {**_CALL, IN: tokens_in, OUT: tokens_out}
    return record if usage is None else {**record, "nova.usage": usage}


WHOLE = _call(10, 5, {"input_tokens": 10, "output_tokens": 5, "total_tokens": 15})
NO_OUTPUT = _call(20, 0, {"input_tokens": 20})
NOTHING = _call(0, 0, {})


@pytest.mark.parametrize(
    ("record", "expected", "incomplete"),
    [
        (NOTHING, (None, None), True),
        (NO_OUTPUT, (20, None), True),
        (_call(10, 0, {}), (10, None), True),  # the 0 beside an empty block is filler
        (_call(10, 0, {"input_tokens": 10, "output_tokens": 0}), (10, 0), False),
        (_call(10, 0, {"input_tokens": 10, "total_tokens": 10}), (10, 0), False),
        # No block: a record of an older version reads as it did.
        (_call(10, 0, None), (10, 0), False),
        (_call(0, 0, None), (None, None), True),
    ],
)
def test_the_block_decides_what_a_zero_means(
    record: dict[str, Any], expected: tuple[int | None, int | None], incomplete: bool
) -> None:
    assert measured_tokens(record) == expected
    assert usage_incomplete(record) is incomplete


def _capsule(root: Path, *records: dict[str, Any]) -> Path:
    capsule = root / "r0"
    capsule.mkdir(parents=True)
    (capsule / "capsule.yaml").write_text(
        "run_id: r0\ncreated_at: '2026-12-01T00:00:00Z'\n", encoding="utf-8"
    )
    lines = [json.dumps({"model_call_id": f"c{i}", **r}) + "\n" for i, r in enumerate(records)]
    (capsule / "model-calls.jsonl").write_text("".join(lines), encoding="utf-8")
    return capsule


def test_a_query_sum_says_which_calls_it_leaves_out(tmp_path: Path) -> None:
    _capsule(tmp_path, WHOLE, NO_OUTPUT, NOTHING)
    plan = plan_from_query_object(
        {}, select="sum(prompt_tokens) AS p, sum(completion_tokens) AS c, sum(total_tokens) AS t"
    )
    result = run_query(plan, tmp_path, use_cache=False)
    assert result["rows"] == [{"p": 30.0, "c": 5.0, "t": 15.0}]
    left_out = {e["alias"]: e["calls_without_tokens"] for e in result["partial_token_aggregates"]}
    assert left_out == {"p": 1, "c": 2, "t": 2}


def test_a_complete_query_sum_says_nothing(tmp_path: Path) -> None:
    _capsule(tmp_path, WHOLE, WHOLE)
    plan = plan_from_query_object({}, select="sum(total_tokens) AS t")
    result = run_query(plan, tmp_path, use_cache=False)
    assert result["rows"] == [{"t": 30.0}]
    assert "partial_token_aggregates" not in result


def test_the_query_command_warns(tmp_path: Path) -> None:
    _capsule(tmp_path, WHOLE, NOTHING)
    app = typer.Typer()
    app.command()(query_cmd)
    result = CliRunner().invoke(
        app, ["--capsule-dir", str(tmp_path), "--select", "sum(total_tokens) AS t"]
    )
    assert result.exit_code == 0, result.output
    assert "t leaves out model calls that did not report that count" in result.stderr


def test_a_run_says_how_many_calls_its_tokens_come_from(tmp_path: Path) -> None:
    _capsule(tmp_path, WHOLE, NO_OUTPUT)
    (run,) = collect_runs(tmp_path)
    assert (run.total_tokens, run.token_calls, run.model_calls) == (15, 1, 2)


def test_the_aibom_counts_the_calls_its_sums_leave_out(tmp_path: Path) -> None:
    capsule = _capsule(tmp_path, WHOLE, NO_OUTPUT, NOTHING)
    (model,) = AIBOMExporter()._model_specs({}, capsule)
    assert (model["input_tokens"], model["output_tokens"]) == (30, 5)
    assert model["calls_without_tokens"] == 2


def test_the_token_bound_check_does_not_pass_on_an_unreported_count(tmp_path: Path) -> None:
    check = LLM04Check()
    assert check.run(_capsule(tmp_path / "a", WHOLE)).status is CheckStatus.PASS
    assert check.run(_capsule(tmp_path / "b", WHOLE, NOTHING)).status is not CheckStatus.PASS


def test_a_session_member_counts_the_calls_without_a_total(tmp_path: Path) -> None:
    assert _calls_without_total(_capsule(tmp_path, WHOLE, NO_OUTPUT, NOTHING)) == 2
