"""``GET /api/cost/pricing`` shows the prices the reports charge."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from novafabric.serve.app import create_app

TOKEN = "t" * 32


def _pricing(tmp_path: Path) -> dict[str, Any]:
    app = create_app(
        token=TOKEN,
        capsule_dir=tmp_path / "capsules",
        db_path=tmp_path / "registry.db",
        static_dir=None,
    )
    with TestClient(app) as client:
        res = client.get(
            "/api/cost/pricing",
            headers={"host": "127.0.0.1:4321", "Authorization": f"Bearer {TOKEN}"},
        )
    assert res.status_code == 200
    body: dict[str, Any] = res.json()
    return body


def test_rows_carry_cache_read_price_and_user_catalog(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "xdg"))
    monkeypatch.chdir(tmp_path)
    cfg = tmp_path / "xdg" / "novafabric"
    cfg.mkdir(parents=True)
    (cfg / "pricing.yaml").write_text(
        'schema_version: "0.1.0"\n'
        "models:\n"
        "  - model_id: house-model\n"
        "    pricing:\n"
        "      input: {amount: 2.0, unit: per_1m}\n"
        "  - model_id: gpt-4o\n"
        "    currency: EUR\n"
        "    pricing:\n"
        "      input: {amount: 1.0}\n"
    )
    body = _pricing(tmp_path)
    rows = {row["model"]: row for row in body["pricing"]}

    claude = rows["claude-opus-4-8"]
    assert claude["input_price_per_1k_usd"] == pytest.approx(0.005)
    assert claude["cached_price_per_1k_usd"] == pytest.approx(0.0005)
    assert claude["layer"] == "builtin"
    assert rows["o1"]["cached_price_per_1k_usd"] is None

    house = rows["house-model"]
    assert house["input_price_per_1k_usd"] == pytest.approx(0.002)
    assert house["output_price_per_1k_usd"] == 0.0
    assert house["layer"] == "user"

    # Not priced in USD by any report, so no USD price is shown for it.
    assert "gpt-4o" not in rows
    assert body["non_usd_models"] == ["gpt-4o"]
