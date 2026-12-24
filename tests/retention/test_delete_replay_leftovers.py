"""A delete removes the run's replay jobs and names the records it must keep."""

from __future__ import annotations

import json
import zipfile
from pathlib import Path

import pytest

pytest.importorskip("fastapi")

from novafabric.jobs.store import JobStore  # noqa: E402
from retention.test_delete_routes_clear_rows import RUN, _delete, _seed  # noqa: E402

_ROUTES = ["dashboard", "v0", "bulk"]


def _replay_job(store: Path, job_id: str, replay_id: str, *files: str) -> Path:
    """A finished replay job of the run in *store*, with the directory it wrote."""
    out = store / replay_id
    out.mkdir(parents=True)
    for name in ("replay_result.yaml", *files):
        (out / name).write_text(f"replay_id: {replay_id}\nreplay_of_run_id: {RUN}\n")
    jobs = JobStore()
    payload = {"run_id": RUN, "mode": "forensic", "capsule_dir": str(store.resolve() / RUN)}
    jobs.enqueue("replay", payload, job_id=job_id)
    jobs.claim_job(job_id, "w")
    jobs.finish(job_id, "w", {"report": {"replay_id": replay_id}})
    return out


def _job_ids() -> set[str]:
    return {job.job_id for job in JobStore().list_jobs()}


@pytest.mark.parametrize("route", _ROUTES)
def test_a_delete_removes_the_runs_replay_jobs_and_their_reports(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, route: str
) -> None:
    capsules = _seed(tmp_path, monkeypatch)
    report = _replay_job(capsules, "mine", "01REPORT")
    elsewhere = _replay_job(tmp_path / "other-store", "other-store-job", "01ELSEWHERE")

    res = _delete(tmp_path, capsules, route)

    assert res.status_code == 200, res.text
    assert not report.exists()
    assert elsewhere.is_dir()
    assert _job_ids() == {"other-store-job"}
    assert "replay-outputs" not in res.json().get("not_erased", [])


@pytest.mark.parametrize("route", _ROUTES)
def test_a_delete_keeps_and_names_replay_capsules_bundles_and_proposals(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, route: str
) -> None:
    capsules = _seed(tmp_path, monkeypatch)
    home = tmp_path / "home"
    replay_capsule = _replay_job(capsules, "mocked", "01CAPSULE", "capsule.yaml")
    cart = home / "evidence" / "cart-c1-now.zip"
    cart.parent.mkdir()
    with zipfile.ZipFile(cart, "w") as bundle:
        bundle.writestr(f"run-capsule/{RUN}/capsule.yaml", "")
    proposal = home / "promote" / RUN / "proposal" / "p.json"
    proposal.parent.mkdir(parents=True)
    proposal.write_text(json.dumps({}))

    res = _delete(tmp_path, capsules, route)

    assert res.status_code == 200, res.text
    left = res.json()["not_erased"]
    assert {"replay-outputs", "evidence-bundles", "seal-proposals"} <= set(left)
    assert replay_capsule.is_dir() and cart.is_file() and proposal.is_file()
    assert _job_ids() == set()


@pytest.mark.parametrize(
    ("staged", "manifest", "named"),
    [
        ("run-capsule", f"run_id: {RUN}\n", True),  # a single-run export
        (f"run-capsule/{RUN}", f"run_id: {RUN}\n", True),  # a cart export
        ("run-capsule/other", None, True),  # the copy had not reached the manifest
        ("run-capsule", "run_id: other\n", False),
        ("run-capsule/other", "run_id: other\n", False),
    ],
)
def test_a_delete_names_a_staged_export_that_may_hold_the_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, staged: str, manifest: str | None, named: bool
) -> None:
    capsules = _seed(tmp_path, monkeypatch)
    copy = tmp_path / "home" / "evidence" / ".export-staging" / "01X" / "tmpa" / "bundle" / staged
    copy.mkdir(parents=True)
    (copy / "trace.jsonl").write_text("")
    if manifest is not None:
        (copy / "capsule.yaml").write_text(manifest)

    res = _delete(tmp_path, capsules, "dashboard")

    assert res.status_code == 200, res.text
    assert ("evidence-export-staging" in res.json().get("not_erased", [])) is named
    assert (copy / "trace.jsonl").exists()


@pytest.mark.parametrize("route", _ROUTES)
def test_a_held_run_keeps_its_replay_jobs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, route: str
) -> None:
    capsules = _seed(tmp_path, monkeypatch)
    report = _replay_job(capsules, "mine", "01REPORT")
    holds = tmp_path / "home" / "registries" / "r" / "holds.jsonl"
    holds.parent.mkdir(parents=True)
    hold = {"hold_id": "h1", "reason": "audit", "placed_by": "t", "placed_at": "2026-01-01"}
    holds.write_text(json.dumps(hold) + "\n")

    _delete(tmp_path, capsules, route)

    assert (capsules / RUN).is_dir()
    assert report.is_dir()
    assert _job_ids() == {"mine"}


@pytest.mark.parametrize("route", _ROUTES)
def test_a_report_that_cannot_be_removed_keeps_the_capsule_and_the_job(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, route: str
) -> None:
    capsules = _seed(tmp_path, monkeypatch)
    _replay_job(capsules, "mine", "01REPORT")

    def _refuse(path: object, *args: object, **kwargs: object) -> None:
        raise PermissionError("cannot remove")

    monkeypatch.setattr("novafabric.retention.derived.shutil.rmtree", _refuse)

    res = _delete(tmp_path, capsules, route)

    if route == "bulk":
        assert res.json()["results"][0]["outcome"] == "error", res.text
    else:
        assert res.status_code == 500, res.text
    assert (capsules / RUN).is_dir()
    assert _job_ids() == {"mine"}


def test_a_job_removed_while_it_ran_is_stale_to_its_worker(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from novafabric.jobs.store import StaleWorkerError

    monkeypatch.setenv("NOVAFABRIC_HOME", str(tmp_path))
    with pytest.raises(StaleWorkerError):
        JobStore().finish("gone", "w", {})
