"""An answer about a failure names no file of the server and quotes no library error.

The detail goes to the server log.
"""

from __future__ import annotations

import logging
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
import yaml

pytest.importorskip("fastapi")

from fastapi.testclient import TestClient  # noqa: E402

from novafabric.serve.app import create_app  # noqa: E402

TOKEN = "neutral-answer-token-0123456789"
HEADERS = {"host": "127.0.0.1:4321", "authorization": f"Bearer {TOKEN}"}
RUN = "01NEUTRALANSWER00000000001"
SECRET = "/srv/secret/store.db is locked"


@pytest.fixture()
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("NOVAFABRIC_HOME", str(home))
    monkeypatch.setenv("NOVAFABRIC_DASHBOARD_AUDIT_FILE", str(tmp_path / "audit.jsonl"))
    monkeypatch.delenv("NOVA_KG_PATH", raising=False)
    return home


@pytest.fixture()
def capsule(tmp_path: Path) -> Path:
    capsule = tmp_path / "runs" / RUN
    capsule.mkdir(parents=True)
    (capsule / "capsule.yaml").write_text(yaml.safe_dump({"run_id": RUN}))
    return capsule


@pytest.fixture()
def client(tmp_path: Path, home: Path, capsule: Path) -> Iterator[TestClient]:
    app = create_app(
        token=TOKEN,
        capsule_dir=capsule.parent,
        db_path=tmp_path / "registry.db",
        static_dir=None,
        topology_enabled=True,
    )
    with TestClient(app, raise_server_exceptions=False) as client:
        yield client


def _raise(*_args: Any, **_kwargs: Any) -> Any:
    raise OSError(SECRET)


def _assert_neutral(text: str, tmp_path: Path) -> None:
    assert "/srv/secret" not in text
    assert str(tmp_path) not in text


def test_eval_compare_failure(
    client: TestClient,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    monkeypatch.setattr("novafabric.evals.result.EvalResult.model_validate_json", _raise)

    resp = client.post(
        "/api/eval/compare",
        headers=HEADERS,
        json={"baseline_json": "{}", "candidate_json": "{}"},
    )

    assert resp.status_code == 200
    assert resp.json()["ok"] is False
    assert "eval comparison failed" in resp.json()["summary"]
    _assert_neutral(resp.text, tmp_path)
    assert SECRET in caplog.text


def test_eval_compare_names_an_input_that_is_not_a_result(client: TestClient) -> None:
    resp = client.post(
        "/api/eval/compare",
        headers=HEADERS,
        json={"baseline_json": "{}", "candidate_json": "{}"},
    )

    assert "not a valid EvalResult" in resp.json()["summary"]


def test_doctor_rows(
    client: TestClient,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    from novafabric.trust.novaseal.config import SealConfigError

    def bad_config(*_a: Any, **_k: Any) -> str:
        raise SealConfigError(f"{SECRET}: not a mapping")

    monkeypatch.setattr("novafabric.lineage._store.LineageStore.__init__", _raise)
    monkeypatch.setattr("novafabric.trust.novaseal.config.resolve_merkle_db_uri", bad_config)

    resp = client.get("/api/doctor", headers=HEADERS)

    rows = {row["name"]: row for row in resp.json()["checks"]}
    for name in ("lineage_store", "novaseal_db", "kg_store"):
        assert rows[name]["ok"] is False, name
        assert "/" not in rows[name]["detail"], (name, rows[name]["detail"])
    assert SECRET in caplog.text


def test_capsule_validation_of_an_unreadable_file(
    client: TestClient, capsule: Path, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    (capsule / "env.lock").mkdir()
    (capsule / "redaction-proof.json").write_text("{")

    with caplog.at_level(logging.WARNING):
        resp = client.post(f"/api/runs/{RUN}/validate", headers=HEADERS)

    assert resp.status_code == 200, resp.text
    errors = resp.json()["errors"]
    assert any(e.startswith("env.lock: cannot be read") for e in errors), errors
    # What is wrong inside the caller's own file is still said.
    assert any(e.startswith("redaction-proof.json: Expecting") for e in errors), errors
    _assert_neutral(resp.text, tmp_path)


def test_topology_seed_snapshot_failure(
    client: TestClient, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    class Pipe:
        async def compute_snapshot(self, *_args: Any) -> None:
            raise OSError(SECRET)

    client.app.state.tv5_layout_pipe = Pipe()  # type: ignore[attr-defined]

    resp = client.post("/api/topology/seed", headers=HEADERS)

    assert resp.status_code == 200, resp.text
    assert any("tv5 snapshot failed" in e for e in resp.json()["errors"]), resp.text
    _assert_neutral(resp.text, tmp_path)
    assert SECRET in caplog.text


def test_spec_parse_error_names_no_temporary_path(client: TestClient) -> None:
    import tempfile

    resp = client.post("/api/validate-spec", headers=HEADERS, json={"spec_yaml": "a: ["})

    assert resp.json()["valid"] is False, resp.text
    assert "YAML parse error" in resp.json()["errors"][0]
    assert tempfile.gettempdir() + "/" not in resp.text


@pytest.mark.parametrize("damage", ["not-json", "a-directory"])
def test_a_bad_dashboard_file_is_named_without_its_directory(
    client: TestClient, home: Path, tmp_path: Path, damage: str
) -> None:
    root = home / "dashboards"
    root.mkdir()
    bad = root / "broken.widget.json"
    if damage == "not-json":
        bad.write_text("{")
    else:
        bad.mkdir()

    listed = client.get("/api/dashboards", headers=HEADERS)
    one = client.get("/api/dashboards/widgets/broken/data", headers=HEADERS)

    assert listed.status_code == 200, listed.text
    assert "broken.widget.json" in listed.json()["invalid_files"][0]["error"]
    _assert_neutral(listed.text, tmp_path)
    _assert_neutral(one.text, tmp_path)
