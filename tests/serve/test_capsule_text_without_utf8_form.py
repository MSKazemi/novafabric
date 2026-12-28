"""A capsule whose values decode to half a surrogate pair is still listed and shown."""

from __future__ import annotations

import os
from pathlib import Path

import pytest

pytest.importorskip("fastapi")
pytest.importorskip("httpx")

from fastapi.testclient import TestClient  # noqa: E402

from novafabric.serve.app import create_app  # noqa: E402
from novafabric.serve.capsule_loader import run_summaries_for  # noqa: E402

#: As a double-quoted YAML scalar and a JSON string write it.
_HALF = '"\\uD800"'
_FIELDS = {
    "run_id": "r1",
    "status": "success",
    "created_at": "2026-12-01T00:00:00Z",
    "command": "[python]",
    "exit_code": "0",
    "novafabric_version": "1.0.0",
}


def _capsule(tmp_path: Path, name: str = "r1", *, record: str = "", **fields: str) -> None:
    capsule = tmp_path / "runs" / name
    capsule.mkdir(parents=True)
    manifest = {**_FIELDS, "run_id": name, **fields}
    (capsule / "capsule.yaml").write_text("".join(f"{k}: {v}\n" for k, v in manifest.items()))
    if record:
        for stream in ("trace", "model-calls", "tool-calls", "lineage", "assets"):
            (capsule / f"{stream}.jsonl").write_text(record + "\n")


@pytest.fixture
def client(tmp_path: Path) -> TestClient:
    app = create_app(token="t", capsule_dir=tmp_path / "runs", db_path=tmp_path / "i.db")
    return TestClient(
        app,
        base_url="http://127.0.0.1",
        headers={"Authorization": "Bearer t"},
        raise_server_exceptions=False,
    )


@pytest.mark.parametrize("url", ["/api/runs", "/api/runs/search"])
@pytest.mark.parametrize(
    "field", ["run_id", "status", "created_at", "command", "exit_code", "novafabric_version"]
)
def test_a_run_list_without_an_index_shows_the_capsule(
    tmp_path: Path, client: TestClient, url: str, field: str
) -> None:
    _capsule(tmp_path, **{field: f"[{_HALF}]" if field == "command" else _HALF})

    resp = client.get(url)

    assert resp.status_code == 200, resp.text
    body = resp.json()
    [row] = body["runs" if url == "/api/runs" else "items"]
    assert row[field] == (["\ufffd"] if field == "command" else "\ufffd")


@pytest.mark.parametrize(
    "fields",
    [
        {"status": _HALF},
        {"metadata": f"{{? {_HALF} : 1}}"},
        {"status": f"!!pairs [a: {_HALF}]"},
        {"record": f'{{"name": {_HALF}}}'},
    ],
    ids=["value", "key", "pairs", "record"],
)
def test_a_run_is_shown(tmp_path: Path, client: TestClient, fields: dict[str, str]) -> None:
    _capsule(tmp_path, **fields)

    resp = client.get("/api/runs/r1")

    assert resp.status_code == 200, resp.text
    assert "\ufffd" in resp.text


@pytest.mark.parametrize(
    "url",
    [
        "/api/runs/r1/children",
        "/api/runs/r1/diagnose",
        "/api/runs/suggest-register",
        "/api/assure/r1",
        "/api/reports/run-history",
        "/api/reports/throughput",
        "/api/reports/capsule-compare?run_a=r1&run_b=r2",
    ],
)
def test_other_answers_from_the_same_capsule(
    tmp_path: Path, client: TestClient, url: str
) -> None:
    record = f'{{"name": {_HALF}, "model": {_HALF}, "provider": {_HALF}}}'
    for name in ("r1", "r2"):
        _capsule(
            tmp_path,
            name,
            record=record,
            run_id=_HALF,
            status=_HALF,
            created_at=_HALF,
            command=f"[{_HALF}]",
            exit_code=_HALF,
            novafabric_version=_HALF,
        )

    resp = client.get(url)

    assert resp.status_code == 200, resp.text


@pytest.mark.parametrize(
    ("url", "fields"),
    [
        ("/api/lineage/r1/emit-openlineage", {"created_at": _HALF}),
        ("/api/evidence/completeness/r1", {"record": f'{{"timestamp": {_HALF}}}'}),
    ],
    ids=["openlineage", "completeness"],
)
def test_a_time_with_no_utf8_form_is_answered(
    tmp_path: Path, client: TestClient, url: str, fields: dict[str, str]
) -> None:
    _capsule(tmp_path, **fields)

    resp = client.get(url)

    assert resp.status_code == 200, resp.text
    assert resp.json()["ok"] is True and "\ufffd" in resp.text


@pytest.mark.parametrize("page", ["", "&limit=1"], ids=["whole", "page"])
def test_a_comparison_is_shown(tmp_path: Path, client: TestClient, page: str) -> None:
    _capsule(tmp_path, record=f'{{"tool_name": {_HALF}}}')
    _capsule(tmp_path, "r2")

    resp = client.get(f"/api/diff?run_a=r1&run_b=r2{page}")

    assert resp.status_code == 200, resp.text
    assert "\ufffd" in resp.text


_ASSET = f"{{domain: {_HALF}, description: {_HALF}, name: {_HALF}, version: {_HALF}}}"
_ANNEX = "/api/compliance/annex-iv?run_id=r1&deployment_id=d"
_NIS2 = "/api/compliance/nis2?run_id=r1&incident_id=i"


@pytest.mark.parametrize(
    ("url", "fields"),
    [
        (_ANNEX, {"status": _HALF}),
        (_ANNEX, {"exit_code": _HALF}),
        (_ANNEX, {"novafabric_version": _HALF}),
        (_ANNEX, {"created_at": _HALF}),
        ("/api/governance/classify?run_id=r1", {"asset": _ASSET}),
    ],
)
def test_a_compliance_view_is_answered(
    tmp_path: Path, client: TestClient, url: str, fields: dict[str, str]
) -> None:
    _capsule(tmp_path, **fields)

    resp = client.get(url)

    assert resp.status_code == 200, resp.text
    assert "\ufffd" in resp.text


@pytest.mark.parametrize(
    ("url", "fields"),
    [
        ("/api/compliance/euaiact/export", {"status": _HALF}),
        ("/api/compliance/export/c2pa", {"status": _HALF}),
        ("/api/compliance/export/ropa", {"run_id": _HALF}),
        ("/api/compliance/export/aibom", {"model": _HALF, "run_id": _HALF}),
    ],
    ids=["euaiact", "c2pa", "ropa", "aibom"],
)
def test_a_compliance_export_is_answered(
    tmp_path: Path, client: TestClient, url: str, fields: dict[str, str]
) -> None:
    _capsule(tmp_path, **fields)

    resp = client.post(url, json={"run_id": "r1"})

    assert resp.status_code == 200, resp.text
    assert "\ufffd" in resp.text


@pytest.mark.parametrize(
    ("method", "url", "fields"),
    [
        ("GET", _NIS2, {"created_at": _HALF}),
        ("POST", "/api/compliance/export/nist-rmf", {"status": _HALF}),
    ],
    ids=["nis2", "nist-rmf"],
)
def test_a_report_that_carries_none_of_the_text_is_answered(
    tmp_path: Path, client: TestClient, method: str, url: str, fields: dict[str, str]
) -> None:
    """NIS2 does not take the detection time from the capsule, and no NIST AI RMF
    score reads the run status, so neither answer has the text to show."""
    _capsule(tmp_path, **fields)

    resp = client.request(method, url, json=None if method == "GET" else {"run_id": "r1"})

    assert resp.status_code == 200, resp.text


def _unnamable_capsule(tmp_path: Path) -> None:
    """A capsule whose directory name is not UTF-8, as a copy from an old system can be."""
    capsule = os.fsencode(tmp_path / "runs") + b"/run-\xff"
    try:
        os.mkdir(capsule)
    except OSError:
        pytest.skip("this file system takes only UTF-8 names")
    with open(capsule + b"/capsule.yaml", "wb") as manifest:
        manifest.write(b"run_id: other\nstatus: success\n")


@pytest.mark.parametrize("url", ["/api/runs", "/api/runs/search"])
def test_a_directory_name_that_is_not_utf8_does_not_hide_the_other_runs(
    tmp_path: Path, client: TestClient, url: str, caplog: pytest.LogCaptureFixture
) -> None:
    _capsule(tmp_path)
    _unnamable_capsule(tmp_path)

    resp = client.get(url)

    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert [r["run_id"] for r in body["runs" if url == "/api/runs" else "items"]] == ["r1"]
    assert "directory name is not UTF-8" in caplog.text


def test_selected_runs_leave_out_a_directory_name_that_is_not_utf8(tmp_path: Path) -> None:
    _capsule(tmp_path)
    _unnamable_capsule(tmp_path)

    rows = run_summaries_for(tmp_path / "runs", ["other", "r1"])

    assert [r["run_id"] for r in rows] == ["r1"]
