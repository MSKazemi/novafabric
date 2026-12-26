"""The console read operations that take a run id: which capsule they can reach.

A request names a run, never a location. These are the ways a name could be made to
reach something else, and what a caller below ``admin`` is told when it is refused.
"""

from __future__ import annotations

import json
import os
import shutil
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

pytest.importorskip("fastapi")
pytest.importorskip("httpx")

from fastapi.testclient import TestClient  # noqa: E402

from novafabric.cli import hitl as cli_hitl  # noqa: E402
from novafabric.serve import app as serve_app  # noqa: E402
from novafabric.serve import capsule_access, console_read, token_store  # noqa: E402
from novafabric.serve.app import create_app  # noqa: E402

TOKEN = "t" * 32
RUN = "01HZZZZZZZZZZZZZZZZZZZZZZA"
ROUTES = (
    "/api/console/read/consent-verify",
    "/api/console/read/hitl-context-verify",
    "/api/console/read/model-chain-verify",
    "/api/console/read/safety-tripwire-list",
    "/api/console/read/safety-signal-list",
    "/api/console/read/safety-control-show",
    "/api/console/read/embodied-timing-show",
    "/api/console/read/embodied-teleop-list",
    "/api/console/read/embodied-sim2real-verify",
    "/api/console/read/embodied-sim2real-show",
    "/api/console/read/embodied-odd-show",
    "/api/console/read/science-lab-show",
    "/api/console/read/science-instrument-show",
    "/api/console/read/embodied-trajectory-verify",
    "/api/console/read/science-lab-verify",
    "/api/console/read/science-receipt-verify",
    "/api/console/read/energy-verify",
    "/api/console/read/ledger-verify",
)
#: Never in an answer: it is only in capsules outside the capsule directory.
SECRET = "outside-9f27c1"


@pytest.fixture
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Path]:
    home = tmp_path / "home"
    (home / "capsules").mkdir(parents=True)
    for name in ("NOVAFABRIC_CAPSULE_DIR", "NOVAFABRIC_SERVE_TENANCY", "NOVAFABRIC_DB_PATH"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.delenv("NOVAFABRIC_SERVE_PATH_ROOTS", raising=False)
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(home / "config"))
    monkeypatch.setenv("NOVAFABRIC_HOME", str(home / "nova"))
    monkeypatch.setenv("NOVAFABRIC_DASHBOARD_AUDIT_FILE", str(home / "nova" / "audit.jsonl"))
    yield home

#: What each route answers for a run that recorded none of its records.
NOTHING_RECORDED: dict[str, dict[str, Any]] = {
    "consent-verify": {"status": "empty"},
    "safety-tripwire-list": {"tripwire_triggers": []},
    "safety-signal-list": {"autonomy_attempts": [], "total_attempt_count": 0},
    "safety-control-show": {"control_decisions": []},
    "embodied-timing-show": {"recorded": False},
    "embodied-teleop-list": {"recorded": False},
    "embodied-sim2real-verify": {"recorded": False, "ok": False},
    "embodied-sim2real-show": {"recorded": False},
    "embodied-odd-show": {"recorded": False},
    "science-lab-show": {"lab_experiment": None, "instrument_provenance": []},
    "science-instrument-show": {"instrument_provenance": []},
    "embodied-trajectory-verify": {"recorded": False, "ok": False},
    "hitl-context-verify": {"status": "empty"},
    "model-chain-verify": {"status": "absent"},
    "science-lab-verify": {"lab_experiment": None, "verdict": None},
    "science-receipt-verify": {"reproducibility_receipt": None},
    "energy-verify": {"verdict": "no_receipts"},
    "ledger-verify": {"verdict": "no_checkpoint"},
}


def _manifest(directory: Path, run_id: str = RUN, **fields: Any) -> Path:
    directory.mkdir(parents=True, exist_ok=True)
    (directory / "capsule.yaml").write_text(
        json.dumps({"run_id": run_id, **fields}), encoding="utf-8"
    )
    return directory


def _reader(home: Path, **options: Any) -> TestClient:
    """A caller with the ``read`` scope only."""
    app = create_app(
        token=TOKEN, capsule_dir=home / "capsules", console_read_enabled=True, **options
    )
    secret = "issued-read-" + "k" * 20
    token_store.issue("test-read", secret, "read")
    return TestClient(
        app,
        base_url="http://127.0.0.1",
        headers={"Authorization": f"Bearer {secret}"},
        raise_server_exceptions=False,
    )


def _refused(client: TestClient, run_id: str, status: int, tmp_path: Path) -> None:
    for route in ROUTES:
        response = client.post(route, json={"run_id": run_id})
        assert response.status_code == status, f"{route}: {response.text}"
        assert str(tmp_path) not in response.text
        assert SECRET not in response.text


def test_a_run_is_read_by_its_directory_name_and_by_its_run_id(home: Path) -> None:
    _manifest(home / "capsules" / "named-run")
    client = _reader(home)

    for run_id in ("named-run", RUN):
        for route in ROUTES:
            response = client.post(route, json={"run_id": run_id})
            assert response.status_code == 200, response.text
            # A run that recorded nothing reads as the command words it.
            result = response.json()["result"]
            assert result.items() >= NOTHING_RECORDED[route.rpartition("/")[2]].items(), route


def test_a_caller_below_admin_gets_no_whole_path(home: Path, tmp_path: Path) -> None:
    _manifest(home / "capsules" / RUN)

    response = _reader(home).post(ROUTES[0], json={"run_id": RUN})

    assert response.status_code == 200, response.text
    assert response.json()["result"]["capsule_path"]
    assert str(tmp_path) not in response.text


@pytest.mark.parametrize(("run_id", "status"), [("a/b", 400), ("no-such-run", 404)])
def test_a_refused_name_says_no_path(
    home: Path, tmp_path: Path, run_id: str, status: int
) -> None:
    _refused(_reader(home), run_id, status, tmp_path)


def test_a_symlinked_manifest_is_never_followed(home: Path, tmp_path: Path) -> None:
    outside = _manifest(tmp_path / "outside", note=SECRET)
    run = home / "capsules" / RUN
    run.mkdir()
    (run / "capsule.yaml").symlink_to(outside / "capsule.yaml")

    _refused(_reader(home), RUN, 403, tmp_path)


def test_a_fifo_as_the_manifest_is_refused_without_reading_it(
    home: Path, tmp_path: Path
) -> None:
    run = home / "capsules" / RUN
    run.mkdir()
    os.mkfifo(run / "capsule.yaml")

    _refused(_reader(home), RUN, 403, tmp_path)


def test_a_linked_run_directory_outside_the_roots_is_refused(
    home: Path, tmp_path: Path
) -> None:
    outside = _manifest(tmp_path / "outside", note=SECRET)
    (home / "capsules" / "linked").symlink_to(outside, target_is_directory=True)

    _refused(_reader(home), "linked", 403, tmp_path)


def test_an_index_hit_that_now_points_outside_the_roots_is_refused(
    home: Path, tmp_path: Path
) -> None:
    store = home / "capsules"
    outside = _manifest(tmp_path / "outside", note=SECRET)
    run = _manifest(store / "named-run")
    client = _reader(home)
    assert client.post(ROUTES[0], json={"run_id": RUN}).status_code == 200  # indexed

    before = store.stat()
    shutil.rmtree(run)
    run.symlink_to(outside, target_is_directory=True)
    os.utime(store, ns=(before.st_atime_ns, before.st_mtime_ns))  # the index stays

    _refused(client, RUN, 403, tmp_path)


def test_a_manifest_that_cannot_be_used_is_not_repeated(home: Path, tmp_path: Path) -> None:
    run = home / "capsules" / RUN
    run.mkdir()
    (run / "capsule.yaml").write_text(f"- {SECRET}\n", encoding="utf-8")

    _refused(_reader(home), RUN, 422, tmp_path)


def test_a_manifest_over_the_request_limit_is_413(home: Path, tmp_path: Path) -> None:
    run = _manifest(home / "capsules" / RUN, note="x" * 500)
    size = (run / "capsule.yaml").stat().st_size

    client = _reader(home, max_diff_manifest_bytes=size - 1)
    _refused(client, RUN, 413, tmp_path)
    at = _reader(home, max_diff_manifest_bytes=size)
    assert at.post(ROUTES[0], json={"run_id": RUN}).status_code == 200


def test_a_failure_says_no_path(
    home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _manifest(home / "capsules" / RUN)

    def fails(*args: object) -> None:
        raise OSError(13, "denied", str(tmp_path / SECRET))

    monkeypatch.setattr(console_read, "_run_manifest", fails)

    _refused(_reader(home), RUN, 500, tmp_path)


# ---------------------------------------------------------------------------
# The directory changes after it was resolved
# ---------------------------------------------------------------------------


def _swap(run: Path, outside: Path) -> None:
    """Put a link to *outside* where the run directory was."""
    run.rename(run.with_name("moved"))
    run.symlink_to(outside, target_is_directory=True)


def _run_and_outside(home: Path, tmp_path: Path) -> tuple[Path, Path]:
    run = _manifest(home / "capsules" / RUN)
    outside = _manifest(tmp_path / "outside", note=SECRET)
    (outside / "trace.jsonl").write_text(json.dumps({"note": SECRET}) + "\n", encoding="utf-8")
    return run, outside


def _swap_when_called(
    monkeypatch: pytest.MonkeyPatch, where: Any, name: str, run: Path, outside: Path, after: bool
) -> None:
    """Swap the directory just before, or just after, ``where.name`` runs."""
    real = getattr(where, name)

    def swapping(*args: Any, **kwargs: Any) -> Any:
        if not after and not run.is_symlink():
            _swap(run, outside)
        found = real(*args, **kwargs)
        if after and not run.is_symlink():
            _swap(run, outside)
        return found

    monkeypatch.setattr(where, name, swapping)


@pytest.mark.parametrize(
    ("where", "name", "after"),
    [(capsule_access, "resolve_capsule", True), (cli_hitl, "read_manifest_dir", False)],
    ids=["after-resolve", "before-read"],
)
def test_a_console_read_never_reads_a_swapped_directory(
    home: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    where: Any,
    name: str,
    after: bool,
) -> None:
    run, outside = _run_and_outside(home, tmp_path)
    client = _reader(home)
    for route in ROUTES:
        with monkeypatch.context() as patch:
            _swap_when_called(patch, where, name, run, outside, after)
            response = client.post(route, json={"run_id": RUN})
        assert response.status_code == 409, f"{route}: {response.text}"
        assert SECRET not in response.text
        assert str(tmp_path) not in response.text
        run.unlink()
        run.with_name("moved").rename(run)


@pytest.mark.parametrize(
    ("name", "after", "query"),
    [
        ("_resolve_run_or_replay", True, ""),
        ("load_full_capsule", False, ""),
        ("load_full_capsule", False, "?limit=5"),  # read on another thread
    ],
    ids=["after-resolve", "before-read", "paged"],
)
def test_the_run_route_never_reads_a_swapped_directory(
    home: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    name: str,
    after: bool,
    query: str,
) -> None:
    run, outside = _run_and_outside(home, tmp_path)
    client = _reader(home)
    _swap_when_called(monkeypatch, serve_app, name, run, outside, after)

    response = client.get(f"/api/runs/{RUN}{query}")

    assert response.status_code == 409, response.text
    assert SECRET not in response.text


def test_the_file_route_never_opens_in_a_swapped_directory(
    home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    run, outside = _run_and_outside(home, tmp_path)
    client = _reader(home)
    _swap_when_called(monkeypatch, serve_app, "open_capsule_file", run, outside, after=False)

    response = client.get(f"/api/runs/{RUN}/file/capsule.yaml")

    assert response.status_code == 409, response.text
    assert SECRET not in response.text


def test_a_malformed_model_record_is_not_repeated(home: Path, tmp_path: Path) -> None:
    record = {"model_id": SECRET, "checkpoint_chain": SECRET}
    _manifest(home / "capsules" / RUN, facets={"model_provenance": record})

    response = _reader(home).post("/api/console/read/model-chain-verify", json={"run_id": RUN})

    assert response.status_code == 422, response.text
    assert SECRET not in response.text
    assert str(tmp_path) not in response.text


def test_a_reader_is_not_shown_where_a_hop_attestation_is_on_the_server(tmp_path: Path) -> None:
    from novafabric.serve.console_read import OPERATIONS
    from novafabric.serve.routers.console_read import _shown

    answer = {"chain": [{"attestation_ref": f"file://{tmp_path}/attestations/a.json"}]}

    shown = _shown(OPERATIONS["model.chain.verify"], answer, full=False)

    assert str(tmp_path) not in shown["chain"][0]["attestation_ref"]
    assert _shown(OPERATIONS["model.chain.verify"], answer, full=True) == answer


@pytest.mark.parametrize("route", ["science-lab-verify", "science-receipt-verify"])
def test_a_malformed_science_record_is_not_repeated(
    home: Path, tmp_path: Path, route: str
) -> None:
    science = {"lab_experiment": SECRET, "reproducibility_receipt": SECRET}
    _manifest(home / "capsules" / RUN, facets={"science_provenance": science})

    response = _reader(home).post(f"/api/console/read/{route}", json={"run_id": RUN})

    assert response.status_code == 422, response.text
    assert SECRET not in response.text
    assert str(tmp_path) not in response.text


@pytest.mark.parametrize("embodied", [SECRET, {"trajectory": SECRET}, {"trajectory": [SECRET]}])
def test_a_malformed_trajectory_is_not_repeated(
    home: Path, tmp_path: Path, embodied: object
) -> None:
    _manifest(home / "capsules" / RUN, facets={"embodied": embodied})

    route = "/api/console/read/embodied-trajectory-verify"
    response = _reader(home).post(route, json={"run_id": RUN})

    assert response.status_code == 422, response.text
    assert SECRET not in response.text
    assert str(tmp_path) not in response.text
