"""``NOVA_KG_INGEST_INTERVAL``: a bad value must not end the KG auto-ingest task."""

from __future__ import annotations

import pytest

pytest.importorskip("fastapi")

from novafabric.serve.app import _kg_ingest_interval  # noqa: E402


@pytest.mark.parametrize("value", ["60s", "", "nan", "inf", "0", "-5"])
def test_an_unusable_interval_is_the_default_and_is_logged(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, value: str
) -> None:
    monkeypatch.setenv("NOVA_KG_INGEST_INTERVAL", value)
    assert _kg_ingest_interval() == 60.0
    assert "NOVA_KG_INGEST_INTERVAL" in caplog.text


@pytest.mark.parametrize(("value", "seconds"), [("0.05", 0.05), ("3600", 3600.0)])
def test_a_positive_interval_is_used(
    monkeypatch: pytest.MonkeyPatch, value: str, seconds: float
) -> None:
    monkeypatch.setenv("NOVA_KG_INGEST_INTERVAL", value)
    assert _kg_ingest_interval() == seconds
