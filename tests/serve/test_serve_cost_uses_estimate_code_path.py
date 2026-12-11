"""``nova serve`` prices a call the same way ``nova cost estimate`` does."""

from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import pytest

from novafabric.cost.pricing_catalog import cost_for_model_call_record, load_merged_catalog
from novafabric.serve.app import _cost_report_from_capsules

_MODEL = "claude-sonnet-4-6"


@pytest.fixture(autouse=True)
def _isolated_catalog(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "xdg"))
    monkeypatch.chdir(tmp_path)


def _record(model: str = _MODEL, **extra: Any) -> dict[str, Any]:
    return {
        "gen_ai.request.model": model,
        "gen_ai.usage.input_tokens": 1000,
        "gen_ai.usage.output_tokens": 1000,
        "nova.usage": {"input_tokens": 1000, "output_tokens": 1000, "cached_tokens": 100_000},
        "started_at": datetime.now(timezone.utc).isoformat(),
        **extra,
    }


def _report(tmp_path: Path, *records: dict[str, Any]) -> dict[str, Any]:
    cdir = tmp_path / "capsules" / "run-a"
    cdir.mkdir(parents=True)
    (cdir / "model-calls.jsonl").write_text(
        "".join(json.dumps(r) + "\n" for r in records), encoding="utf-8"
    )
    return _cost_report_from_capsules(tmp_path / "capsules", days=7)


def _user_catalog(tmp_path: Path, currency: str = "USD") -> None:
    directory = tmp_path / "xdg" / "novafabric"
    directory.mkdir(parents=True)
    (directory / "pricing.json").write_text(
        json.dumps(
            {
                "schema_version": "0.1.0",
                "models": [
                    {
                        "model_id": _MODEL,
                        "currency": currency,
                        "pricing": {"input": {"amount": 1.0}, "output": {"amount": 2.0}},
                    }
                ],
            }
        ),
        encoding="utf-8",
    )


def test_cache_reads_are_charged_as_cost_estimate_charges_them(tmp_path: Path) -> None:
    record = _record()
    estimate = cost_for_model_call_record(record, load_merged_catalog())
    assert estimate is not None

    entry = _report(tmp_path, record)[_MODEL]

    assert entry["cost_usd"] == round(estimate["amount"], 6)
    assert entry["cost_usd"] == pytest.approx(0.003 + 0.015 + 0.03)


def test_the_user_price_catalog_applies(tmp_path: Path) -> None:
    _user_catalog(tmp_path)

    entry = _report(tmp_path, _record())[_MODEL]

    assert entry["priced"] is True
    assert entry["cost_usd"] == pytest.approx(3.0)


def test_a_non_usd_price_is_unpriced_not_relabelled(tmp_path: Path) -> None:
    _user_catalog(tmp_path, currency="EUR")

    entry = _report(tmp_path, _record())[_MODEL]

    assert entry["priced"] is False
    assert entry["cost_usd"] == 0.0
    assert entry["unpriced_calls"] == 1


def test_a_recorded_cost_wins(tmp_path: Path) -> None:
    record = _record(**{"nova.cost": {"amount": 9.5, "currency": "USD"}})

    assert _report(tmp_path, record)[_MODEL]["cost_usd"] == 9.5


def test_a_call_without_usage_counts_as_unpriced(tmp_path: Path) -> None:
    bare = {"gen_ai.request.model": _MODEL}

    entry = _report(tmp_path, _record(), bare)[_MODEL]

    assert (entry["calls"], entry["unpriced_calls"], entry["priced"]) == (2, 1, False)
    assert entry["cost_usd"] > 0
