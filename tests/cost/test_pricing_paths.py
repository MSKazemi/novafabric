"""Recorded cost, cache tokens and unpriced models on each pricing path.

Three paths price a model call: the capture-time estimate
(``CostInterceptor``), the offline ``nova cost estimate`` core
(``cost_for_model_call_record``) and the optional ClickHouse ingest. The
ClickHouse client is a fake; no server is contacted.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock, patch

import pytest

from novafabric.cost import clickhouse_store, pricing_catalog
from novafabric.cost.interceptor import CostInterceptor

#: Built-in table: gpt-4o is 0.0025 / 0.01 USD per 1k input / output tokens.
_GPT4O_1000_1000 = 0.0025 + 0.01


@pytest.fixture(autouse=True)
def _isolated_catalog(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "xdg"))
    monkeypatch.chdir(tmp_path)


def _record(model: str = "gpt-4o", **extra: Any) -> dict[str, Any]:
    return {
        "model_call_id": "c1",
        "gen_ai.system": "openai",
        "gen_ai.request.model": model,
        "gen_ai.usage.input_tokens": 1000,
        "gen_ai.usage.output_tokens": 1000,
        **extra,
    }


def _ingest(tmp_path: Path, record: dict[str, Any]) -> tuple[float, int]:
    """Ingest one record; return the ``(cost_usd, priced)`` that would be stored."""
    capsule = tmp_path / "capsule"
    capsule.mkdir(exist_ok=True)
    (capsule / "model-calls.jsonl").write_text(json.dumps(record) + "\n")
    client = MagicMock()
    client.query.return_value.result_rows = []
    with patch.object(clickhouse_store, "_get_client", return_value=client):
        assert clickhouse_store.ingest_capsule("run1", capsule) == 1
    row = client.insert.call_args.args[1][0]
    columns = client.insert.call_args.kwargs["column_names"]
    values = dict(zip(columns, row, strict=True))
    return values["cost_usd"], values["priced"]


def _offline(record: dict[str, Any]) -> dict[str, Any] | None:
    return pricing_catalog.cost_for_model_call_record(
        record, pricing_catalog.load_merged_catalog()
    )


# -- recorded amount against estimate ----------------------------------------


@pytest.mark.parametrize(
    ("model", "amount"),
    [("gpt-4o", 0.42), ("gpt-4o", 0.0), ("my-local-model", 0.0), ("my-local-model", 3)],
)
def test_a_recorded_usd_amount_wins_on_both_offline_and_ingest(
    tmp_path: Path, model: str, amount: float
) -> None:
    record = _record(model, **{"nova.cost": {"currency": "USD", "amount": amount}})

    offline = _offline(record)
    assert offline is not None
    assert (offline["amount"], offline["basis"]) == (amount, "recorded")
    assert _ingest(tmp_path, record) == (amount, 1)


def test_a_recorded_amount_without_a_currency_is_read_as_usd(tmp_path: Path) -> None:
    record = _record(**{"nova.cost": {"amount": 0.42}})
    assert _ingest(tmp_path, record) == (0.42, 1)


@pytest.mark.parametrize(
    "block",
    [
        {"currency": "EUR", "amount": 0.42},
        {"currency": "USD", "amount": float("nan")},
        {"currency": "USD", "amount": float("inf")},
        {"currency": "USD", "amount": -1.0},
        {"currency": "USD", "amount": 10**400},
    ],
    ids=["non-usd", "nan", "inf", "negative", "too-large"],
)
def test_a_recorded_amount_with_no_usd_figure_is_unpriced_not_estimated(
    tmp_path: Path, block: dict[str, Any]
) -> None:
    # gpt-4o has a built-in price; it must not replace what was recorded.
    assert _ingest(tmp_path, _record(**{"nova.cost": block})) == (0.0, 0)


@pytest.mark.parametrize(
    "block", [{"currency": "USD", "amount": None}, {"currency": "USD"}, "0.42"]
)
def test_a_block_without_an_amount_falls_back_to_the_estimate(
    tmp_path: Path, block: object
) -> None:
    record = _record(**{"nova.cost": block})

    offline = _offline(record)
    assert offline is not None
    assert offline["basis"] == "estimated"
    cost, priced = _ingest(tmp_path, record)
    assert (cost, priced) == (pytest.approx(_GPT4O_1000_1000), 1)


# -- unknown model ------------------------------------------------------------


def test_an_unknown_model_is_unpriced_on_every_path(tmp_path: Path) -> None:
    record = _record("my-local-model")

    assert CostInterceptor._estimate_cost("my-local-model", 1000, 1000) == 0.0
    assert CostInterceptor.is_priced("my-local-model") is False
    assert _offline(record) is None
    assert _ingest(tmp_path, record) == (0.0, 0)


# -- cache tokens (current behaviour, recorded here, not endorsed) ------------


def _cached_catalog(tmp_path: Path) -> None:
    project = tmp_path / ".novafabric"
    project.mkdir()
    (project / "pricing.json").write_text(
        json.dumps(
            {
                "schema_version": "0.1.0",
                "models": [
                    {
                        "model_id": "m",
                        "pricing": {
                            "input": {"amount": 1.0},
                            "output": {"amount": 2.0},
                            "cached": {"amount": 0.1},
                        },
                    }
                ],
            }
        )
    )


def test_a_cached_price_is_added_on_top_of_the_input_charge(tmp_path: Path) -> None:
    _cached_catalog(tmp_path)
    record = _record("m", **{"nova.usage": {
        "input_tokens": 1000, "output_tokens": 1000, "cached_tokens": 1000,
    }})

    # No subtraction: input is charged in full even where cached is part of it.
    offline = _offline(record)
    assert offline is not None
    assert offline["amount"] == pytest.approx(1.0 + 2.0 + 0.1)
    assert CostInterceptor._estimate_cost("m", 1000, 1000, 1000) == pytest.approx(3.1)
    # Ingest prices the record the same way, cache reads included.
    assert _ingest(tmp_path, record) == (pytest.approx(3.1), 1)


def test_the_built_in_table_has_no_cached_price(tmp_path: Path) -> None:
    record = _record(**{"nova.usage": {
        "input_tokens": 1000, "output_tokens": 1000, "cached_tokens": 1000,
    }})

    offline = _offline(record)
    assert offline is not None
    assert offline["amount"] == pytest.approx(_GPT4O_1000_1000)
    assert _ingest(tmp_path, record)[0] == pytest.approx(_GPT4O_1000_1000)


def test_unpriced_response_model_is_priced_as_the_requested_one(tmp_path: Path) -> None:
    """A provider reports a dated snapshot id the catalog has no entry for."""
    record = _record(**{"gen_ai.response.model": "gpt-4o-2099-01-01"})
    cost = _offline(record)
    assert cost is not None
    assert cost["amount"] == pytest.approx(_GPT4O_1000_1000)
    assert cost["model_id"] == "gpt-4o"
    usd, priced = _ingest(tmp_path, record)
    assert (usd, priced) == (pytest.approx(_GPT4O_1000_1000), 1)


def test_priced_response_model_wins_over_the_requested_one() -> None:
    record = _record("no-such-alias", **{"gen_ai.response.model": "gpt-4o"})
    cost = _offline(record)
    assert cost is not None and cost["model_id"] == "gpt-4o"
