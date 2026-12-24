"""``nova cost estimate`` sums at full precision and rounds only for output.

The running sum used to be rounded to 6 decimals after every call, so a call
priced under 5e-7 added nothing and one between 5e-7 and 1e-6 counted as 1e-6.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from novafabric.cli.main import app


@pytest.fixture(autouse=True)
def _isolated_catalog(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "xdg"))
    monkeypatch.chdir(tmp_path)


def _capsule(tmp_path: Path, records: list[dict[str, Any]]) -> Path:
    capsule = tmp_path / "capsule"
    capsule.mkdir()
    lines = [
        json.dumps({"model_call_id": f"c{i}", **record}) for i, record in enumerate(records)
    ]
    (capsule / "model-calls.jsonl").write_text("".join(line + "\n" for line in lines))
    return capsule


def _recorded(amount: float, model: str = "m") -> dict[str, Any]:
    return {"gen_ai.request.model": model, "nova.cost": {"amount": amount, "currency": "USD"}}


def _estimate(capsule: Path, *args: str) -> dict[str, Any]:
    result = CliRunner().invoke(app, ["cost", "estimate", str(capsule), "--format", "json", *args])
    assert result.exit_code == 0, result.output
    payload: dict[str, Any] = json.loads(result.stdout)
    return payload


def _total(payload: dict[str, Any], basis: str) -> float:
    (amount,) = [t["amount"] for t in payload["totals"] if t["basis"] == basis]
    return float(amount)


def test_many_tiny_recorded_calls_sum_to_their_real_total(tmp_path: Path) -> None:
    payload = _estimate(_capsule(tmp_path, [_recorded(4e-7)] * 10_000))
    assert payload["calls"] == 10_000
    assert _total(payload, "recorded") == pytest.approx(0.004)
    (row,) = payload["rows"]
    assert row["calls"] == 10_000
    assert row["amount"] == pytest.approx(0.004)


def test_calls_between_half_and_one_micro_are_not_rounded_up(tmp_path: Path) -> None:
    # Old behaviour: each 7e-7 call rounded the running sum up to the next 1e-6 -> 3e-6.
    # Now the full-precision sum (2.1e-6) is rounded once, for output, to 6 decimals: 2e-6.
    payload = _estimate(_capsule(tmp_path, [_recorded(7e-7)] * 3))
    assert _total(payload, "recorded") == pytest.approx(2e-6, abs=1e-12)
    assert payload["rows"][0]["amount"] == pytest.approx(2e-6, abs=1e-12)
    assert _total(payload, "recorded") != pytest.approx(3e-6, abs=1e-12)


def test_many_tiny_estimated_calls_sum_to_their_real_total(tmp_path: Path) -> None:
    catalog = tmp_path / "pricing.json"
    catalog.write_text(
        json.dumps(
            {
                "schema_version": "0.1.0",
                "models": [{"model_id": "m", "pricing": {"input": {"amount": 0.0004}}}],
            }
        )
    )
    record = {
        "gen_ai.request.model": "m",
        "gen_ai.usage.input_tokens": 1,
        "gen_ai.usage.output_tokens": 0,
    }
    capsule = _capsule(tmp_path, [record] * 5_000)
    payload = _estimate(capsule, "--pricing-catalog", str(catalog))
    assert _total(payload, "estimated") == pytest.approx(0.002)


def test_output_is_still_rounded_to_six_decimals(tmp_path: Path) -> None:
    payload = _estimate(_capsule(tmp_path, [_recorded(1.23456789)]))
    assert payload["rows"][0]["amount"] == 1.234568
    assert _total(payload, "recorded") == 1.234568


def test_table_total_shows_the_tiny_calls(tmp_path: Path) -> None:
    capsule = _capsule(tmp_path, [_recorded(4e-7)] * 10_000)
    result = CliRunner().invoke(app, ["cost", "estimate", str(capsule)])
    assert result.exit_code == 0, result.output
    assert "recorded total: 0.004 USD" in result.stdout


def test_unpriced_rows_keep_an_empty_amount(tmp_path: Path) -> None:
    payload = _estimate(_capsule(tmp_path, [{"gen_ai.request.model": "no-such-model"}]))
    (row,) = payload["rows"]
    assert row["basis"] == "unpriced"
    assert row["amount"] == ""
    assert payload["totals"] == []
