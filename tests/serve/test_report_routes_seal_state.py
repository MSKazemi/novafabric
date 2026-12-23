"""The run reports and the analytics summary say when a capsule's seal does not verify.

Run history and capsule compare flag the run; the executive summary and
``/api/analytics/summary`` state how many runs in their totals have an invalid
seal. No total changes. The run tree takes a sealed run's status from the signed
manifest, not from an on-disk ``capsule.json``.
"""

from __future__ import annotations

import csv
import io
import json
from pathlib import Path
from typing import Any

import pytest

pytest.importorskip("fastapi")

from _sealed_capsule import seal_home  # noqa: E402
from assurance_challenge import corpus  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402
from typer.testing import CliRunner  # noqa: E402

from novafabric.cli.main import app as cli_app  # noqa: E402
from novafabric.registry.runs_cache import build_runs_index, ensure_runs_cache  # noqa: E402
from novafabric.registry.store import get_connection, init_schema  # noqa: E402
from novafabric.serve import seal_listing  # noqa: E402
from novafabric.serve.app import create_app  # noqa: E402

TOKEN = "test-token-1234567890abcdef"
HEADERS = {"host": "127.0.0.1:4321", "Authorization": f"Bearer {TOKEN}"}
OK, BAD, PLAIN = "run-ok", "run-bad", "run-plain"


def _capsule(
    base: Path, run_id: str, *, day: int = 1, sealed: bool = True, **extra: Any
) -> Path:
    capsule = base / run_id
    fields = corpus.manifest(created_at=f"2026-12-0{day}T10:00:00+00:00", **extra)
    fields.update(run_id=run_id, command=["python", "agent.py"])
    written = corpus.write(capsule, corpus.files(), fields)
    if sealed:
        corpus.seal(capsule, written)
    return capsule


def _tamper(capsule: Path) -> None:
    (capsule / "outputs" / "stdout.txt").write_text("edited after sealing\n")


def _index(base: Path, db: Path) -> None:
    conn = get_connection(db)
    try:
        init_schema(conn)
        ensure_runs_cache(conn)
        build_runs_index(base, conn)
    finally:
        conn.close()


@pytest.fixture
def base(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    seal_home(tmp_path / "home", monkeypatch)
    base = tmp_path / "capsules"
    base.mkdir()
    return base


@pytest.fixture
def store(base: Path) -> Path:
    """An intact sealed run, a newer edited sealed run and an unsealed one."""
    _capsule(base, OK, day=1)
    _tamper(_capsule(base, BAD, day=3))
    _capsule(base, PLAIN, day=2, sealed=False)
    return base


@pytest.fixture(params=["index", "scan"])
def client(request: pytest.FixtureRequest, store: Path, tmp_path: Path) -> TestClient:
    """Reports read the runs index, or the capsules when there is none."""
    db = tmp_path / "registry.db"
    app = create_app(token=TOKEN, capsule_dir=store, db_path=db)
    if request.param == "index":
        _index(store, db)
    return TestClient(app)


def _app(base: Path, tmp_path: Path, *, indexed: bool = True) -> TestClient:
    db = tmp_path / "registry.db"
    app = create_app(token=TOKEN, capsule_dir=base, db_path=db)
    if indexed:
        _index(base, db)
    return TestClient(app)


def _get(client: TestClient, url: str) -> dict[str, Any]:
    response = client.get(url, headers=HEADERS)
    assert response.status_code == 200, response.text
    body: dict[str, Any] = response.json()
    return body


def _csv(client: TestClient, url: str) -> list[dict[str, str]]:
    response = client.get(url, headers=HEADERS)
    assert response.status_code == 200, response.text
    return list(csv.DictReader(io.StringIO(response.text)))


# -- run history --------------------------------------------------------------


def test_run_history_flags_only_the_broken_run(client: TestClient) -> None:
    body = _get(client, "/api/reports/run-history")
    flags = {row["run_id"]: row.get("seal_invalid") for row in body["rows"]}
    assert flags == {OK: None, BAD: True, PLAIN: None}
    assert body["columns"][-1] == "seal_invalid"
    assert body["seal_invalid_count"] == 1


def test_run_history_csv_flags_the_broken_run(client: TestClient) -> None:
    rows = _csv(client, "/api/reports/run-history?format=csv")
    assert {r["run_id"]: r["seal_invalid"] for r in rows} == {OK: "", BAD: "True", PLAIN: ""}


def test_run_history_export_carries_the_flag(client: TestClient) -> None:
    response = client.get("/api/reports/run-history/export?format=html", headers=HEADERS)
    assert response.status_code == 200, response.text
    assert "seal_invalid" in response.text


# -- executive summary --------------------------------------------------------


def test_executive_summary_states_the_runs_with_an_invalid_seal(client: TestClient) -> None:
    body = _get(client, "/api/reports/executive-summary")
    assert body["seal_invalid_count"] == 1
    assert "seal_unchecked_count" not in body
    row = body["rows"][0]
    assert row["total_runs"] == 3  # stated, not dropped from the total
    assert row["seal_invalid_runs"] == 1
    assert body["columns"][-1] == "seal_invalid_runs"


def test_executive_summary_csv_states_the_count(client: TestClient) -> None:
    rows = _csv(client, "/api/reports/executive-summary?format=csv")
    assert rows[0]["seal_invalid_runs"] == "1"


def test_executive_summary_counts_only_the_window(client: TestClient) -> None:
    body = _get(client, "/api/reports/executive-summary?to=2026-12-02T23:59:59")
    assert body["rows"][0]["total_runs"] == 2
    assert "seal_invalid_count" not in body


def test_executive_summary_states_what_it_did_not_check(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(seal_listing, "MAX_AGGREGATE_SEAL_CHECKS", 1)
    body = _get(client, "/api/reports/executive-summary")
    assert body["seal_invalid_count"] == 1  # the newest run is checked first
    assert body["seal_unchecked_count"] == 1
    assert body["rows"][0]["seal_unchecked_runs"] == 1


# -- cost burn and throughput -------------------------------------------------

SUMMED = ["/api/reports/cost-burn", "/api/reports/throughput"]


def _per_row(body: dict[str, Any], column: str) -> dict[str, Any]:
    key = body["columns"][0]  # agent, or window
    return {str(row[key]): row[column] for row in body["rows"]}


def test_cost_burn_states_the_runs_with_an_invalid_seal(client: TestClient) -> None:
    body = _get(client, "/api/reports/cost-burn")
    assert body["seal_invalid_count"] == 1
    assert "seal_unchecked_count" not in body
    assert body["rows"][0]["runs"] == 3  # stated, not dropped from the total
    assert _per_row(body, "seal_invalid_runs") == {"python": 1}
    assert body["columns"][-1] == "seal_invalid_runs"


def test_throughput_says_which_window_holds_the_invalid_seal(client: TestClient) -> None:
    body = _get(client, "/api/reports/throughput")
    assert body["seal_invalid_count"] == 1
    assert _per_row(body, "seal_invalid_runs") == {
        "2026-12-01": 0, "2026-12-02": 0, "2026-12-03": 1,
    }
    assert [row["runs"] for row in body["rows"]] == [1, 1, 1]


@pytest.mark.parametrize("url", SUMMED)
def test_summed_report_csv_and_export_state_the_count(client: TestClient, url: str) -> None:
    rows = _csv(client, f"{url}?format=csv")
    assert sum(int(row["seal_invalid_runs"]) for row in rows) == 1
    response = client.get(f"{url}/export?format=html", headers=HEADERS)
    assert response.status_code == 200, response.text
    assert "seal_invalid_runs" in response.text


@pytest.mark.parametrize("url", SUMMED)
def test_summed_report_counts_only_the_window(client: TestClient, url: str) -> None:
    body = _get(client, f"{url}?to=2026-12-02T23:59:59")
    assert sum(row["runs"] for row in body["rows"]) == 2
    assert "seal_" not in json.dumps(body)


@pytest.mark.parametrize("url", SUMMED)
def test_summed_report_states_what_it_did_not_check(
    client: TestClient, monkeypatch: pytest.MonkeyPatch, url: str
) -> None:
    monkeypatch.setattr(seal_listing, "MAX_AGGREGATE_SEAL_CHECKS", 1)
    body = _get(client, url)
    assert (body["seal_invalid_count"], body["seal_unchecked_count"]) == (1, 1)
    assert sum(row["seal_unchecked_runs"] for row in body["rows"]) == 1


# -- capsule compare ----------------------------------------------------------


@pytest.mark.parametrize(
    ("run_a", "run_b", "values", "count"),
    [(OK, BAD, (False, True), 1), (BAD, BAD, (True, True), 2)],
)
def test_compare_flags_the_broken_side(
    client: TestClient, run_a: str, run_b: str, values: tuple[Any, Any], count: int
) -> None:
    body = _get(client, f"/api/reports/capsule-compare?run_a={run_a}&run_b={run_b}")
    row = {r["field"]: r for r in body["rows"]}["seal_invalid"]
    assert (row["value_a"], row["value_b"]) == values
    assert body["seal_invalid_count"] == count


def test_compare_with_an_unknown_run_is_not_found(client: TestClient) -> None:
    url = f"/api/reports/capsule-compare?run_a={BAD}&run_b=nope"
    response = client.get(url, headers=HEADERS)
    assert response.status_code == 404


def test_compare_of_intact_runs_adds_nothing(client: TestClient) -> None:
    body = _get(client, f"/api/reports/capsule-compare?run_a={OK}&run_b={PLAIN}")
    assert "seal_invalid_count" not in body
    assert "seal_invalid" not in [r["field"] for r in body["rows"]]


# -- analytics summary --------------------------------------------------------


def test_analytics_summary_states_the_runs_with_an_invalid_seal(
    store: Path, tmp_path: Path
) -> None:
    body = _get(_app(store, tmp_path), "/api/analytics/summary")
    assert body["totals"]["run_count"] == 3
    assert body["seal_invalid_count"] == 1
    assert "seal_unchecked_count" not in body


def test_analytics_summary_sees_a_seal_broken_between_two_polls(
    base: Path, tmp_path: Path
) -> None:
    capsule = _capsule(base, OK)
    client = _app(base, tmp_path)
    assert "seal_invalid_count" not in _get(client, "/api/analytics/summary")
    _tamper(capsule)  # the index rows do not change
    assert _get(client, "/api/analytics/summary")["seal_invalid_count"] == 1


def test_analytics_summary_counts_only_the_window(store: Path, tmp_path: Path) -> None:
    body = _get(_app(store, tmp_path), "/api/analytics/summary?until=2026-12-02")
    assert body["totals"]["run_count"] == 2
    assert "seal_invalid_count" not in body


def test_analytics_summary_states_what_it_did_not_check(
    store: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(seal_listing, "MAX_AGGREGATE_SEAL_CHECKS", 1)
    body = _get(_app(store, tmp_path), "/api/analytics/summary")
    assert (body["seal_invalid_count"], body["seal_unchecked_count"]) == (1, 1)


@pytest.mark.parametrize(
    "url",
    [
        "/api/reports/run-history",
        "/api/reports/executive-summary",
        "/api/analytics/summary",
        *SUMMED,
    ],
)
def test_an_intact_store_adds_no_field(base: Path, tmp_path: Path, url: str) -> None:
    _capsule(base, OK)
    _capsule(base, PLAIN, sealed=False)
    body = _get(_app(base, tmp_path), url)
    assert "seal_" not in json.dumps(body)


# -- run tree status ----------------------------------------------------------


def _tree_status(base: Path, tmp_path: Path) -> dict[str, Any]:
    client = _app(base, tmp_path, indexed=False)
    root: dict[str, Any] = _get(client, f"/api/runs/{OK}/tree")["root"]
    return root


def _node(status: str) -> str:
    return json.dumps({"run_id": OK, "status": status})


def test_tree_status_ignores_a_capsule_json_added_after_sealing(
    base: Path, tmp_path: Path
) -> None:
    (_capsule(base, OK, status="failed") / "capsule.json").write_text(_node("success"))
    root = _tree_status(base, tmp_path)
    assert (root["status"], root["seal_invalid"]) == ("failed", True)


def test_tree_status_is_the_signed_one_when_the_seal_is_valid(
    base: Path, tmp_path: Path
) -> None:
    capsule = base / OK
    fields = corpus.manifest(run_id=OK, status="failed")
    fields["run_id"] = OK
    content = {**corpus.files(), "capsule.json": _node("success")}
    corpus.seal(capsule, corpus.write(capsule, content, fields))
    root = _tree_status(base, tmp_path)
    assert root["status"] == "failed"
    assert "seal_invalid" not in root


def test_tree_status_of_an_unsealed_run_is_still_capsule_json(
    base: Path, tmp_path: Path
) -> None:
    capsule = _capsule(base, OK, sealed=False, status="failed")
    (capsule / "capsule.json").write_text(_node("success"))
    assert _tree_status(base, tmp_path)["status"] == "success"


def test_tree_status_of_an_unsealed_run_does_not_depend_on_capsule_yaml(
    base: Path, tmp_path: Path
) -> None:
    capsule = _capsule(base, OK, sealed=False)
    (capsule / "capsule.json").write_text(_node("success"))
    client = _app(base, tmp_path, indexed=False)
    (capsule / "capsule.yaml").write_text("- not a mapping\n")
    assert _get(client, f"/api/runs/{OK}/tree")["root"]["status"] == "success"


# -- nova run show without --with-children ------------------------------------


def _child(base: Path, *, sealed: bool = True) -> Path:
    """A child of the OK run; its capsule.json, added after sealing, says success."""
    capsule = _capsule(base, BAD, sealed=sealed, status="failed", parent_run_id=OK)
    (capsule / "capsule.json").write_text(
        json.dumps({"run_id": BAD, "parent_run_id": OK, "status": "success"})
    )
    return capsule


def _run_show(base: Path, *args: str) -> str:
    done = CliRunner().invoke(cli_app, ["run", "show", str(base), "--run-id", OK, *args])
    assert done.exit_code == 0, done.output
    return done.output


def _shown_status(base: Path) -> tuple[str, str]:
    """The child's status as the text and the JSON output give it."""
    line = next(line for line in _run_show(base).splitlines() if BAD in line)
    children = json.loads(_run_show(base, "--output", "json"))
    # The sealed child's capsule.json is added after sealing, so the line may end with
    # the "(unverified)" mark; the status is the last word before it.
    words = [word for word in line.split() if word != "(unverified)"]
    return words[-1], children[0]["status"]


def test_run_show_takes_a_sealed_status_from_the_signed_manifest(base: Path) -> None:
    _child(base)
    assert _shown_status(base) == ("failed", "failed")


def test_run_show_says_unknown_when_the_signed_manifest_cannot_be_read(base: Path) -> None:
    (_child(base) / ".seal" / "manifest.dsse").write_text("not an envelope")
    assert _shown_status(base) == ("unknown", "unknown")


def test_run_show_of_an_unsealed_run_is_still_capsule_json(base: Path) -> None:
    _child(base, sealed=False)
    assert _shown_status(base) == ("success", "success")
