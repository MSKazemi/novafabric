"""Every replay path says what the capsule's seal is, as ``nova replay`` does (ADR-0332).

A mode that serves recorded responses refuses a seal that does not verify; the others
report it. The captured command writes a marker file, so "not run" is observable.
"""

from __future__ import annotations

import json
import sys
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import _standin_sandbox
import jsonschema
import pytest
import yaml
from _seal_capsule import seal_in_place
from seal._x509_pki import make_pki
from typer.testing import CliRunner

pytest.importorskip("fastapi")
from fastapi.testclient import TestClient

from novafabric.cli.main import app as cli
from novafabric.jobs import JobStore
from novafabric.replay import ReplayEngine, ReplayFlags
from novafabric.safetycase.compiler import SafetyCaseCompiler
from novafabric.safetycase.models import BackingState
from novafabric.serve.app import create_app
from novafabric.server.app import create_app as create_server
from novafabric.server.config import ReplaysConfig, ServerConfig

SCHEMA = Path(__file__).resolve().parents[2] / "schemas" / "replay-result.schema.json"
TOKEN = "replay-seal-state-token-1234"
AUTH = {"host": "127.0.0.1:4321", "Authorization": f"Bearer {TOKEN}"}
RUN_ID = "01JZZZZZZZZZZZZZZZZZZZZZZZ"
STATES = ["verified", "unsealed", "invalid"]


def _capsule(
    store: Path, marker: Path, work: Path, state: str, *, program: str | None = None
) -> Path:
    cap = store / RUN_ID
    cap.mkdir(parents=True)
    manifest = {
        "schema_version": "0.1.0",
        "run_id": RUN_ID,
        "status": "success",
        "exit_code": 0,
        "created_at": "2026-01-01T00:00:00Z",
        "finished_at": "2026-01-01T00:00:01Z",
        "command": [
            sys.executable, "-c", program or f"open({str(marker)!r}, 'w').write('ran')"
        ],
        "capture_mode": "cli-wrapper",
    }
    (cap / "capsule.yaml").write_text(yaml.safe_dump(manifest))
    (cap / "outputs").mkdir()
    (cap / "outputs" / "stdout.txt").write_text("recorded\n")
    if state != "unsealed":
        seal_in_place(cap, work)
    if state == "invalid":
        (cap / "outputs" / "stdout.txt").write_text("edited\n")
    return cap


@pytest.fixture
def marker(tmp_path: Path) -> Path:
    return tmp_path / "ran"


@pytest.fixture
def store(tmp_path: Path) -> Path:
    return tmp_path / "runs"


def _assert_state(seal: dict[str, str] | None, state: str) -> None:
    assert seal is not None and seal["state"] == state, seal
    if state == "invalid":
        assert seal["reason"]


# -- dashboard routes ------------------------------------------------------------------


@pytest.fixture
def dashboard(store: Path) -> Iterator[TestClient]:
    store.mkdir()
    with TestClient(create_app(token=TOKEN, capsule_dir=store, db_path=None, static_dir=None)) as c:
        yield c


@pytest.mark.parametrize("state", STATES)
@pytest.mark.parametrize("route", ["forensic", "dry-run", "semantic", "exact"])
def test_a_dashboard_replay_route_reports_the_seal(
    dashboard: TestClient, store: Path, marker: Path, tmp_path: Path, route: str, state: str
) -> None:
    _capsule(store, marker, tmp_path / "keys", state)

    response = dashboard.post(
        f"/api/runs/{RUN_ID}/replay/{route}", json={"confirmed": True}, headers=AUTH
    )

    assert response.status_code == 200, response.text
    _assert_state(response.json()["result"]["capsule_seal"], state)
    assert not marker.exists()


# -- /v0/replays -----------------------------------------------------------------------


@pytest.fixture
def server(store: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[TestClient]:
    store.mkdir()
    monkeypatch.setenv("NOVAFABRIC_JOBS_DB", str(tmp_path / "jobs.db"))
    monkeypatch.setenv("NOVAFABRIC_CAPSULE_DIR", str(store))
    config = ServerConfig(
        insecure_no_auth=True,
        db_path=str(tmp_path / "registry.db"),
        replays=ReplaysConfig(allow_mocked=True),
    )
    with TestClient(create_server(config)) as c:
        yield c


def _run_job(server: TestClient, jobs_db: Path, mode: str) -> dict[str, Any]:
    response = server.post("/v0/replays", json={"run_id": RUN_ID, "mode": mode})
    assert response.status_code == 202, response.text
    replay_id = response.json()["replay_id"]
    deadline = time.monotonic() + 60
    while time.monotonic() < deadline:
        job = JobStore(jobs_db).get(replay_id)
        if job.state.value not in ("queued", "running"):
            assert job.result is not None, job.error
            return job.result["report"]
        time.sleep(0.05)
    raise AssertionError("the replay job did not finish")


@pytest.mark.parametrize("mode", ["mocked", "dry_run"])
def test_a_v0_replay_of_a_broken_seal_is_refused_and_runs_nothing(
    server: TestClient, store: Path, marker: Path, tmp_path: Path, mode: str
) -> None:
    _capsule(store, marker, tmp_path / "keys", "invalid")

    report = _run_job(server, tmp_path / "jobs.db", mode)

    assert report["error"]["type"] == "CapsuleSealInvalid", report
    _assert_state(report["capsule_seal"], "invalid")
    assert not marker.exists()


@pytest.mark.parametrize("state", ["verified", "unsealed"])
def test_a_v0_dry_run_runs_nothing(
    server: TestClient, store: Path, marker: Path, tmp_path: Path, state: str
) -> None:
    _capsule(store, marker, tmp_path / "keys", state)

    report = _run_job(server, tmp_path / "jobs.db", "dry_run")

    assert report["status"] == "dry_run", report
    _assert_state(report["capsule_seal"], state)
    assert not marker.exists()


def test_a_v0_mocked_replay_of_a_sound_capsule_still_runs(
    server: TestClient,
    store: Path,
    marker: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # The server runs only under bubblewrap; a stand-in shows the wiring.
    _standin_sandbox.install(monkeypatch)
    _capsule(store, marker, tmp_path / "keys", "verified", program="print('ran')")

    report = _run_job(server, tmp_path / "jobs.db", "mocked")

    _assert_state(report["capsule_seal"], "verified")
    assert (store / report["replay_id"] / "outputs" / "stdout.txt").read_text() == "ran\n"


def test_a_v0_forensic_replay_reports_the_seal(
    server: TestClient, store: Path, marker: Path, tmp_path: Path
) -> None:
    _capsule(store, marker, tmp_path / "keys", "invalid")

    report = _run_job(server, tmp_path / "jobs.db", "forensic")

    _assert_state(report["capsule_seal"], "invalid")


# -- CLI -------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "args",
    [["--mode", "forensic"], ["--mode", "semantic"], ["--mode", "exact"],
     ["--mode", "forensic", "--dry-run"]],
    ids=["forensic", "semantic", "exact", "forensic-dry-run"],
)
def test_nova_replay_reports_a_broken_seal_in_a_mode_that_serves_nothing(
    store: Path, marker: Path, tmp_path: Path, args: list[str]
) -> None:
    cap = _capsule(store, marker, tmp_path / "keys", "invalid")
    out = tmp_path / "out"

    result = CliRunner().invoke(cli, ["replay", str(cap), "-o", str(out), *args])

    assert "capsule seal: invalid" in result.output, result.output
    (replay_dir,) = out.iterdir()
    replay = yaml.safe_load((replay_dir / "replay_result.yaml").read_text())
    jsonschema.validate(replay, json.loads(SCHEMA.read_text()))
    _assert_state(replay["capsule_seal"], "invalid")
    assert "error" not in replay or replay["error"]["type"] != "CapsuleSealInvalid"
    assert not marker.exists()


# -- the signer's CA pin ---------------------------------------------------------------


@pytest.fixture
def unpinned(store: Path, marker: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A capsule whose seal is intact, signed by a key the configured CA did not issue."""
    cap = _capsule(store, marker, tmp_path / "keys", "verified")
    pki = make_pki("pinned")
    (tmp_path / "ca.pem").write_bytes(pki.intermediate.cert_pem + pki.root.cert_pem)
    (tmp_path / "seal.key").write_bytes(pki.leaf.key_pem)
    (tmp_path / "seal.crt").write_bytes(pki.leaf.cert_pem)
    config = tmp_path / "novaseal.yaml"
    config.write_text(
        f"profile: local\nkey_path: {tmp_path / 'seal.key'}\n"
        f"cert_path: {tmp_path / 'seal.crt'}\nca_bundle: {tmp_path / 'ca.pem'}\n"
    )
    monkeypatch.setenv("NOVAFABRIC_SEAL_CONFIG", str(config))
    assert CliRunner().invoke(cli, ["verify", str(cap)]).exit_code != 0
    return cap


@pytest.mark.parametrize("mode", ["mocked", "forensic"])
def test_a_signer_the_pinned_ca_did_not_issue_is_not_verified(
    unpinned: Path, marker: Path, tmp_path: Path, mode: str
) -> None:
    result = ReplayEngine(unpinned, ReplayFlags(mode=mode), base_dir=tmp_path / "out").run()  # type: ignore[arg-type]

    _assert_state(result.capsule_seal, "invalid")
    assert not marker.exists()
    if mode == "mocked":
        assert result.status == "aborted"
        assert result.error is not None and result.error["type"] == "CapsuleSealInvalid"


def test_a_safety_case_contests_a_signer_the_pinned_ca_did_not_issue(unpinned: Path) -> None:
    resolved = SafetyCaseCompiler()._resolve_seal(unpinned)

    assert resolved is not None and resolved.state is BackingState.CONTESTED


@pytest.mark.parametrize("state", ["verified", "unsealed"])
def test_a_config_that_cannot_load_is_named_and_only_a_sealed_capsule_is_refused(
    store: Path, marker: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, state: str
) -> None:
    cap = _capsule(store, marker, tmp_path / "keys", state)
    config = tmp_path / "novaseal.yaml"
    config.write_text("profile: [not, a, profile\n")
    monkeypatch.setenv("NOVAFABRIC_SEAL_CONFIG", str(config))

    result = ReplayEngine(cap, ReplayFlags(mode="mocked"), base_dir=tmp_path / "out").run()

    if state == "unsealed":
        _assert_state(result.capsule_seal, "unsealed")
        assert result.error is None or result.error["type"] != "CapsuleSealInvalid"
        assert marker.exists()
        return
    assert result.status == "aborted" and not marker.exists()
    assert result.error is not None and result.error["type"] == "CapsuleSealInvalid"
    assert "NovaSeal configuration could not be loaded" in result.error["message"]
    assert str(config) not in result.error["message"]
