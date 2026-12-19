"""Tests for DD-2: /api/infra/collector endpoint."""

from __future__ import annotations

import io
import json
import logging
import os
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from novafabric.serve.app import create_app

TOKEN = "testtoken"
LOCALHOST_HEADERS = {"host": "127.0.0.1:4321"}
AUTH_HEADERS = {**LOCALHOST_HEADERS, "Authorization": f"Bearer {TOKEN}"}


@pytest.fixture()
def client(tmp_path: Path) -> TestClient:
    capsule_dir = tmp_path / "runs"
    capsule_dir.mkdir()
    db_path = tmp_path / "registry.db"
    app = create_app(token=TOKEN, capsule_dir=capsule_dir, db_path=db_path)
    return TestClient(app)


# ---------- /api/infra/collector ----------


def test_collector_not_detected_by_default(
    client: TestClient, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Returns {detected: false} when no health file exists and collector is not running."""
    monkeypatch.setenv("NOVA_COLLECTOR_HEALTH_FILE", str(tmp_path / "no-such-file.json"))
    resp = client.get("/api/infra/collector", headers=AUTH_HEADERS)
    assert resp.status_code == 200
    data = resp.json()
    assert data["detected"] is False


def test_collector_requires_token(client: TestClient) -> None:
    resp = client.get("/api/infra/collector", headers=LOCALHOST_HEADERS)
    assert resp.status_code == 401


def test_collector_detected_from_health_file(
    client: TestClient, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Returns {detected: true} when a valid health file is present."""
    health_file = tmp_path / "collector-health.json"
    health_file.write_text(
        json.dumps({
            "spool_lag": 42,
            "signing_p99_ms": 15.3,
            "events_per_sec": 1234.5,
            "last_heartbeat": "2026-05-14T10:00:00Z",
            "version": "0.1.0",
        })
    )
    monkeypatch.setenv("NOVA_COLLECTOR_HEALTH_FILE", str(health_file))
    resp = client.get("/api/infra/collector", headers=AUTH_HEADERS)
    assert resp.status_code == 200
    data = resp.json()
    assert data["detected"] is True
    assert data["spool_lag"] == 42
    assert data["signing_p99_ms"] == pytest.approx(15.3)
    assert data["events_per_sec"] == pytest.approx(1234.5)
    assert data["last_heartbeat"] == "2026-05-14T10:00:00Z"
    assert data["collector_version"] == "0.1.0"
    assert data["source"] == str(health_file)


def test_collector_health_file_missing_fields(
    client: TestClient, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Partial health file still returns detected=true with None for missing fields."""
    health_file = tmp_path / "collector-health.json"
    health_file.write_text(json.dumps({"spool_lag": 0}))
    monkeypatch.setenv("NOVA_COLLECTOR_HEALTH_FILE", str(health_file))
    resp = client.get("/api/infra/collector", headers=AUTH_HEADERS)
    assert resp.status_code == 200
    data = resp.json()
    assert data["detected"] is True
    assert data["spool_lag"] == 0
    assert data["signing_p99_ms"] is None
    assert data["events_per_sec"] is None
    assert data["collector_version"] == "unknown"


def test_collector_health_file_corrupt_json(
    client: TestClient, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Corrupt health file is silently skipped, falls through to detected=false."""
    health_file = tmp_path / "collector-health.json"
    health_file.write_text("not valid json {{{")
    monkeypatch.setenv("NOVA_COLLECTOR_HEALTH_FILE", str(health_file))
    resp = client.get("/api/infra/collector", headers=AUTH_HEADERS)
    assert resp.status_code == 200
    data = resp.json()
    assert data["detected"] is False


# ---------- health file freshness ----------


def _health_file(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, payload: dict[str, object], age_s: float = 0.0
) -> None:
    health_file = tmp_path / "collector-health.json"
    health_file.write_text(json.dumps(payload))
    written = time.time() - age_s
    os.utime(health_file, (written, written))
    monkeypatch.setenv("NOVA_COLLECTOR_HEALTH_FILE", str(health_file))


def test_collector_old_health_file_is_stale(
    client: TestClient, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """A file nobody has rewritten for an hour is not evidence of a running collector."""
    _health_file(monkeypatch, tmp_path, {"spool_lag": 3}, age_s=3600)
    data = client.get("/api/infra/collector", headers=AUTH_HEADERS).json()
    assert data["stale"] is True
    assert data["age_seconds"] == pytest.approx(3600, abs=60)


def test_collector_old_heartbeat_in_a_new_file_is_stale(
    client: TestClient, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    beat = (datetime.now(UTC) - timedelta(hours=2)).isoformat().replace("+00:00", "Z")
    _health_file(monkeypatch, tmp_path, {"last_heartbeat": beat})
    data = client.get("/api/infra/collector", headers=AUTH_HEADERS).json()
    assert data["stale"] is True
    assert data["age_seconds"] == pytest.approx(7200, abs=60)


@pytest.mark.parametrize("payload", [{}, {"last_heartbeat": None}])
def test_collector_file_without_a_heartbeat_is_judged_by_its_write_time(
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    payload: dict[str, object],
) -> None:
    _health_file(monkeypatch, tmp_path, payload)
    data = client.get("/api/infra/collector", headers=AUTH_HEADERS).json()
    assert data["stale"] is False
    assert data["age_seconds"] < 60


@pytest.mark.parametrize("beat", ["yesterday", "", 12, "2020-01-01T00:00:00"])
def test_collector_unreadable_heartbeat_is_unknown(
    client: TestClient, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, beat: object
) -> None:
    """A heartbeat that is there but has no readable zoned time proves nothing."""
    _health_file(monkeypatch, tmp_path, {"last_heartbeat": beat})
    data = client.get("/api/infra/collector", headers=AUTH_HEADERS).json()
    assert data["detected"] is True
    assert data["stale"] is None
    assert data["age_seconds"] is None


def test_collector_file_dated_ahead_is_not_fresh(
    client: TestClient, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _health_file(monkeypatch, tmp_path, {}, age_s=-3600)
    data = client.get("/api/infra/collector", headers=AUTH_HEADERS).json()
    assert data["stale"] is None
    assert data["age_seconds"] is None


def test_collector_heartbeat_dated_ahead_is_not_fresh(
    client: TestClient, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    beat = (datetime.now(UTC) + timedelta(hours=1)).isoformat()
    _health_file(monkeypatch, tmp_path, {"last_heartbeat": beat})
    data = client.get("/api/infra/collector", headers=AUTH_HEADERS).json()
    assert data["stale"] is None


def test_collector_small_clock_difference_is_still_fresh(
    client: TestClient, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    beat = (datetime.now(UTC) + timedelta(seconds=3)).isoformat()
    _health_file(monkeypatch, tmp_path, {"last_heartbeat": beat}, age_s=-3)
    data = client.get("/api/infra/collector", headers=AUTH_HEADERS).json()
    assert data["stale"] is False


def _metrics_must_not_be_read(monkeypatch: pytest.MonkeyPatch, body: bytes) -> list[str]:
    """An endpoint that would answer with the old fallback's names; records any read."""
    reads: list[str] = []

    def fake(url: object, *_a: object, **_k: object) -> io.BytesIO:
        reads.append(str(url))
        return io.BytesIO(body)

    monkeypatch.setattr("urllib.request.urlopen", fake)
    return reads


def test_a_stale_file_is_not_replaced_by_a_metrics_endpoint(
    client: TestClient, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """The dashboard reads the health file only: the collector exports no metrics endpoint."""
    _health_file(monkeypatch, tmp_path, {"spool_lag": 3}, age_s=3600)
    reads = _metrics_must_not_be_read(monkeypatch, b"nova_spool_queue_depth 9\n")
    data = client.get("/api/infra/collector", headers=AUTH_HEADERS).json()
    assert reads == []
    assert data["stale"] is True
    assert data["spool_lag"] == 3


def test_a_metrics_endpoint_alone_does_not_make_a_collector_detected(
    client: TestClient, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("NOVA_COLLECTOR_HEALTH_FILE", str(tmp_path / "no-such-file.json"))
    monkeypatch.setenv("NOVA_COLLECTOR_METRICS_URL", "http://127.0.0.1:9464/metrics")
    monkeypatch.setattr("novafabric.serve.app._collector_health_paths", lambda: [])
    reads = _metrics_must_not_be_read(
        monkeypatch, b"nova_spool_queue_depth 9\nnova_events_processed_total 99000\n"
    )
    data = client.get("/api/infra/collector", headers=AUTH_HEADERS).json()
    assert reads == []
    assert data == {"detected": False, "events_processed_total": None}


def test_the_metric_names_the_old_fallback_read_are_not_exported_by_the_collector() -> None:
    """The fallback read two names no Go source defines; keep it that way until one does."""
    repo = Path(__file__).resolve().parents[2]
    defined = "\n".join(
        p.read_text() for p in (repo / "collector").rglob("*.go") if not p.name.endswith("_test.go")
    )
    assert "nova_spool_queue_depth" not in defined
    assert "nova_events_processed_total" not in defined
    assert "collector-health" not in defined  # nothing in the collector writes the health file


# ---------- values that were not reported ----------


# ---------- the deprecated events_processed_total field ----------

_DEPRECATION_TEXT = (
    "removed in a future minor release; it never returned real data because the collector "
    "exports no such metric"
)


def test_events_processed_total_is_always_null_and_never_read(
    client: TestClient, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Kept so a consumer of the field does not break; it was never real data."""
    missing = client.get("/api/infra/collector", headers=AUTH_HEADERS).json()
    assert "events_processed_total" in missing and missing["events_processed_total"] is None
    _health_file(monkeypatch, tmp_path, {"events_processed_total": 99000, "spool_lag": 1})
    fresh = client.get("/api/infra/collector", headers=AUTH_HEADERS).json()
    assert fresh["detected"] is True
    assert fresh["events_processed_total"] is None  # not taken from the file either
    _health_file(monkeypatch, tmp_path, {"events_processed_total": 5}, age_s=3600)
    stale = client.get("/api/infra/collector", headers=AUTH_HEADERS).json()
    assert stale["stale"] is True
    assert stale["events_processed_total"] is None


def _collector_response_schema(spec: dict[str, object]) -> dict[str, object]:
    ref = spec["paths"]["/api/infra/collector"]["get"]["responses"]["200"]["content"][  # type: ignore[index]
        "application/json"
    ]["schema"]["$ref"]
    return spec["components"]["schemas"][ref.rsplit("/", 1)[1]]  # type: ignore[index,no-any-return]


def test_the_field_is_marked_deprecated_in_the_generated_spec(client: TestClient) -> None:
    schema = _collector_response_schema(client.app.openapi())  # type: ignore[attr-defined]
    prop = schema["properties"]["events_processed_total"]  # type: ignore[index]
    assert prop["deprecated"] is True
    assert prop["description"] == _DEPRECATION_TEXT
    others = [n for n, p in schema["properties"].items() if p.get("deprecated")]  # type: ignore[attr-defined]
    assert others == ["events_processed_total"]


def test_the_committed_spec_marks_the_field_deprecated() -> None:
    import yaml

    repo = Path(__file__).resolve().parents[2]
    spec = yaml.safe_load((repo / "api" / "openapi-dashboard.yaml").read_text())
    prop = _collector_response_schema(spec)["properties"]["events_processed_total"]  # type: ignore[index]
    assert prop["deprecated"] is True
    assert prop["description"] == _DEPRECATION_TEXT


# ---------- the ignored NOVA_COLLECTOR_METRICS_URL ----------

_URL = "http://metrics.example.invalid:9464/secret-path"


@pytest.fixture()
def fresh_warning_state(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("novafabric.serve.app._metrics_url_warned", False)


def _ignored_warnings(caplog: pytest.LogCaptureFixture) -> list[logging.LogRecord]:
    return [
        r for r in caplog.records
        if r.levelno == logging.WARNING and "NOVA_COLLECTOR_METRICS_URL" in r.getMessage()
    ]


def test_a_set_metrics_url_is_ignored_with_one_warning_per_process(
    client: TestClient, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture,
    fresh_warning_state: None,
) -> None:
    monkeypatch.setenv("NOVA_COLLECTOR_METRICS_URL", _URL)
    reads = _metrics_must_not_be_read(monkeypatch, b"nova_spool_queue_depth 9\n")
    with caplog.at_level(logging.WARNING):
        client.get("/api/infra/collector", headers=AUTH_HEADERS)
        client.get("/api/infra/collector", headers=AUTH_HEADERS)
    (warning,) = _ignored_warnings(caplog)
    assert "ignored" in warning.getMessage()
    assert "metrics.example.invalid" not in warning.getMessage()  # no value in the message
    assert "secret-path" not in warning.getMessage()
    assert reads == []  # still no scrape


def test_no_warning_when_the_metrics_url_is_not_set(
    client: TestClient, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture,
    fresh_warning_state: None,
) -> None:
    monkeypatch.delenv("NOVA_COLLECTOR_METRICS_URL", raising=False)
    with caplog.at_level(logging.WARNING):
        client.get("/api/infra/collector", headers=AUTH_HEADERS)
    assert _ignored_warnings(caplog) == []


def test_collector_missing_spool_lag_is_not_zero(
    client: TestClient, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _health_file(monkeypatch, tmp_path, {"version": "0.1.0"})
    data = client.get("/api/infra/collector", headers=AUTH_HEADERS).json()
    assert data["spool_lag"] is None
