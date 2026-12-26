"""``nova server`` holds the run directory it found, for every route that reads or deletes one.

A request names a run, never a location. Between finding the directory and reading it, the
name can be made to mean something else. Each case swaps it at that point: the route must
refuse, and nothing of the other directory may be answered, written or deleted.
"""

from __future__ import annotations

import errno
import io
import json
import os
import shutil
import threading
import time
import zipfile
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest
import yaml

pytest.importorskip("fastapi")
pytest.importorskip("httpx")

from fastapi.testclient import TestClient  # noqa: E402

from novafabric.eval import score_store, score_submission  # noqa: E402
from novafabric.evidence.bundle import EvidenceBundleBuilder  # noqa: E402
from novafabric.replay._engine import ReplayEngine  # noqa: E402
from novafabric.serve import capsule_loader  # noqa: E402
from novafabric.server import capsule_delete, deps  # noqa: E402
from novafabric.server.app import create_app  # noqa: E402
from novafabric.server.config import ServerConfig  # noqa: E402
from novafabric.server.pagination import encode_cursor  # noqa: E402
from novafabric.server.routes import capsules, evidence, seal, suggestions  # noqa: E402
from server.test_evidence_path_confinement import _SPAN, _write_capsule  # noqa: E402

RUN = "01HELD0000000000000000000A"
OTHER = "01HELD0000000000000000000B"
#: Only in the directory outside the capsule directory: never in an answer.
SECRET = "outside-9f27c1"
CHANGED = "Not shown: run changed while reading, retry."
_CARD = "sha256:" + "60303ae22b998861bce3b28f33eec1be758a213c86c93c076dbe9f558c11c752"
_SCORE = {
    "name": "answer_correct",
    "value": True,
    "value_type": "boolean",
    "source": "judge",
    "evaluator_id": "ci://acme/repo#judge@v3",
    "subject": _SPAN,
    "eval_card_digest": _CARD,
}


@pytest.fixture
def layout(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> dict[str, Path]:
    """A store with one run, and a directory outside it that looks like the same run."""
    store = tmp_path / "store"
    store.mkdir()
    _write_capsule(store, RUN)
    outside = _write_capsule(tmp_path / "outside", "run", RUN)
    manifest = yaml.safe_load((outside / "capsule.yaml").read_text())
    manifest["command"] = [SECRET]
    (outside / "capsule.yaml").write_text(yaml.safe_dump(manifest))
    (outside / "model-calls.jsonl").write_text(
        json.dumps({"gen_ai.system": "openai", "gen_ai.request.model": SECRET}) + "\n"
    )
    monkeypatch.setenv("NOVAFABRIC_HOME", str(tmp_path / "nova"))
    monkeypatch.setenv("NOVAFABRIC_CAPSULE_DIR", str(store))
    monkeypatch.setenv("NOVAFABRIC_EVIDENCE_DIR", str(tmp_path / "evidence"))
    monkeypatch.setenv(
        "NOVAFABRIC_DASHBOARD_AUDIT_FILE", str(tmp_path / "nova" / "audit.jsonl")
    )
    return {
        "root": tmp_path,
        "store": store,
        "run": store / RUN,
        "outside": outside,
        "moved": tmp_path / "moved",
        "evidence": tmp_path / "evidence",
    }


@pytest.fixture
def client(layout: dict[str, Path]) -> Iterator[TestClient]:
    app = create_app(
        ServerConfig(db_path=str(layout["root"] / "server.db"), insecure_no_auth=True)
    )
    app.dependency_overrides[deps.get_capsule_dir] = lambda: layout["store"]
    yield TestClient(app, raise_server_exceptions=False)


def _tree(directory: Path) -> dict[str, bytes]:
    return {
        p.relative_to(directory).as_posix(): p.read_bytes()
        for p in sorted(directory.rglob("*"))
        if p.is_file()
    }


def _swap(layout: dict[str, Path], run: Path | None = None) -> None:
    run = run or layout["run"]
    run.rename(layout["moved"])
    run.symlink_to(layout["outside"], target_is_directory=True)


def _undo(layout: dict[str, Path]) -> None:
    layout["run"].unlink()
    layout["moved"].rename(layout["run"])


def _swapping(
    monkeypatch: pytest.MonkeyPatch,
    target: Any,
    name: str,
    swap: Callable[[], None],
    undo: Callable[[], None] | None = None,
) -> list[bool]:
    """Run *swap* once, just before ``target.name``; say whether it ran."""
    real = getattr(target, name)
    reached: list[bool] = []

    def swapped(*args: Any, **kwargs: Any) -> Any:
        if reached:
            return real(*args, **kwargs)
        reached.append(True)
        swap()
        try:
            return real(*args, **kwargs)
        finally:
            if undo is not None:
                undo()

    monkeypatch.setattr(target, name, swapped)
    return reached


def _assert_refused(response: Any, reached: list[bool]) -> None:
    assert reached, f"the swap was not reached: {response.status_code} {response.text}"
    assert response.status_code == 409, f"{response.status_code} {response.text}"
    assert response.json()["error"] == {"code": "run_changed", "message": CHANGED, "details": {}}
    assert SECRET not in response.text


# ---------- GET /v0/capsules/{run_id} ----------


def test_get_refuses_a_run_swapped_after_it_was_found(
    client: TestClient, layout: dict[str, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    reached = _swapping(monkeypatch, capsules, "_capsule_detail", lambda: _swap(layout))
    _assert_refused(client.get(f"/v0/capsules/{RUN}"), reached)


def test_get_refuses_a_swap_undone_during_the_read(
    client: TestClient, layout: dict[str, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    reached = _swapping(
        monkeypatch,
        capsules,
        "read_required_capsule_member",
        lambda: _swap(layout),
        lambda: _undo(layout),
    )
    _assert_refused(client.get(f"/v0/capsules/{RUN}"), reached)


def test_get_of_an_unchanged_run_is_answered(client: TestClient, layout: dict[str, Path]) -> None:
    response = client.get(f"/v0/capsules/{RUN}")
    assert response.status_code == 200, response.text
    assert response.json()["run_id"] == RUN


# ---------- GET /v0/capsules?cursor=<offset> ----------


def test_the_offset_listing_refuses_a_run_swapped_while_it_was_read(
    client: TestClient, layout: dict[str, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    reached = _swapping(
        monkeypatch, capsule_loader, "load_manifest_for_index", lambda: _swap(layout)
    )
    _assert_refused(client.get("/v0/capsules", params={"cursor": encode_cursor(0)}), reached)


# ---------- POST /v0/capsules ----------


def test_upload_refuses_a_run_swapped_before_its_seal_was_read(
    client: TestClient, layout: dict[str, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    source = _write_capsule(layout["root"] / "upload", OTHER)
    body = io.BytesIO()
    with zipfile.ZipFile(body, "w") as archive:
        for path in sorted(source.rglob("*")):
            if path.is_file():
                archive.write(path, path.relative_to(source).as_posix())
    reached = _swapping(
        monkeypatch,
        score_store,
        "broken_seal_message",
        lambda: _swap(layout, layout["store"] / OTHER),
    )
    response = client.post(
        "/v0/capsules", files={"capsule": ("c.zip", body.getvalue(), "application/zip")}
    )
    _assert_refused(response, reached)


# ---------- POST /v0/capsules/{run_id}/scores ----------


@pytest.mark.parametrize("undo", [False, True])
def test_a_score_is_not_written_through_a_swapped_run(
    client: TestClient, layout: dict[str, Path], monkeypatch: pytest.MonkeyPatch, undo: bool
) -> None:
    before = _tree(layout["outside"])
    reached = _swapping(
        monkeypatch,
        score_submission,
        "submit_request",
        lambda: _swap(layout),
        (lambda: _undo(layout)) if undo else None,
    )
    _assert_refused(client.post(f"/v0/capsules/{RUN}/scores", json=_SCORE), reached)
    assert _tree(layout["outside"]) == before


def test_a_score_is_written_to_an_unchanged_run(
    client: TestClient, layout: dict[str, Path]
) -> None:
    response = client.post(f"/v0/capsules/{RUN}/scores", json=_SCORE)
    assert response.status_code == 201, response.text
    assert (layout["run"] / "scores.jsonl").is_file()


# ---------- POST /v0/evidence ----------


@pytest.mark.parametrize("undo", [False, True])
def test_no_evidence_bundle_is_built_from_a_swapped_run(
    client: TestClient, layout: dict[str, Path], monkeypatch: pytest.MonkeyPatch, undo: bool
) -> None:
    if undo:  # for the whole build, then put back
        reached = _swapping(
            monkeypatch,
            EvidenceBundleBuilder,
            "build",
            lambda: _swap(layout),
            lambda: _undo(layout),
        )
    else:
        reached = _swapping(monkeypatch, evidence, "hold_run", lambda: _swap(layout))
    _assert_refused(client.post("/v0/evidence", json={"run_id": RUN}), reached)
    assert not list(layout["evidence"].glob("*.zip"))


# ---------- POST /v0/seal/{capsule_id}/verify ----------


def test_an_approval_check_is_not_run_on_a_swapped_run(
    client: TestClient, layout: dict[str, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    reached = _swapping(monkeypatch, seal, "_verify_chain", lambda: _swap(layout))
    _assert_refused(client.post(f"/v0/seal/{RUN}/verify"), reached)


# ---------- POST /v0/replays ----------


def _finished(client: TestClient, replay_id: str) -> dict[str, Any]:
    for _ in range(600):
        job: dict[str, Any] = client.get(f"/v0/replays/{replay_id}").json()
        if job["status"] in ("completed", "failed", "cancelled"):
            return job
        time.sleep(0.05)
    raise AssertionError("the replay did not end")


@pytest.mark.parametrize("swap", [True, False])
def test_a_replay_job_reads_only_the_run_it_was_scheduled_for(
    client: TestClient, layout: dict[str, Path], monkeypatch: pytest.MonkeyPatch, swap: bool
) -> None:
    """The job runs after the request has answered: it holds the run itself."""
    gate = threading.Event()
    real = ReplayEngine.run

    def later(engine: ReplayEngine) -> Any:
        assert gate.wait(30)
        return real(engine)

    monkeypatch.setattr(ReplayEngine, "run", later)
    response = client.post("/v0/replays", json={"run_id": RUN, "mode": "forensic"})
    assert response.status_code == 202, response.text
    before = _tree(layout["outside"])
    if swap:
        _swap(layout)
    gate.set()
    job = _finished(client, response.json()["replay_id"])
    if not swap:
        assert job["status"] == "completed", job
        return
    assert job["status"] == "failed", job
    assert job["error"] == CHANGED, job
    assert SECRET not in json.dumps(job)
    assert _tree(layout["outside"]) == before


# ---------- GET /v0/runs/suggest-register ----------


def test_suggestions_are_not_made_from_a_swapped_run(
    client: TestClient, layout: dict[str, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    reached = _swapping(monkeypatch, suggestions, "hold_files", lambda: _swap(layout))
    _assert_refused(client.get("/v0/runs/suggest-register"), reached)


# ---------- DELETE /v0/capsules/{run_id} ----------


def _assert_nothing_deleted(layout: dict[str, Path], inside: dict[str, bytes]) -> None:
    assert layout["run"].is_symlink(), "what is at the name was taken away"
    assert _tree(layout["moved"]) == inside
    tombstones = layout["root"] / ".deleting"
    assert not tombstones.exists() or not [p for p in tombstones.iterdir() if p.is_dir()]


def test_delete_refuses_a_linked_entry(client: TestClient, layout: dict[str, Path]) -> None:
    (layout["store"] / "linked").symlink_to(layout["outside"], target_is_directory=True)
    response = client.delete("/v0/capsules/linked")
    assert response.status_code == 400, response.text
    assert response.json()["error"]["message"].startswith("run_id refused:")
    assert (layout["store"] / "linked").is_symlink()


@pytest.mark.parametrize(
    ("target", "name"),
    [
        (capsule_delete, "check_deletable"),
        (capsules, "graph_entry"),
        (capsule_delete, "execute_delete"),
    ],
    ids=["during-the-checks", "before-the-graph-entry", "before-the-move"],
)
def test_delete_refuses_a_run_swapped_under_it(
    client: TestClient,
    layout: dict[str, Path],
    monkeypatch: pytest.MonkeyPatch,
    target: Any,
    name: str,
) -> None:
    inside = _tree(layout["run"])
    reached = _swapping(monkeypatch, target, name, lambda: _swap(layout))
    _assert_refused(client.delete(f"/v0/capsules/{RUN}"), reached)
    _assert_nothing_deleted(layout, inside)


def test_delete_refuses_another_directory_put_at_the_name(
    client: TestClient, layout: dict[str, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Not a link: a directory the checks were never run on."""
    inside = _tree(layout["run"])

    def replace() -> None:
        layout["run"].rename(layout["moved"])
        shutil.copytree(layout["outside"], layout["run"])

    reached = _swapping(monkeypatch, capsule_delete, "execute_delete", replace)
    _assert_refused(client.delete(f"/v0/capsules/{RUN}"), reached)
    assert _tree(layout["run"]) == _tree(layout["outside"])
    assert _tree(layout["moved"]) == inside


@pytest.mark.parametrize("bulk", [False, True], ids=["delete", "bulk-delete"])
def test_a_move_that_cannot_be_undone_keeps_the_bytes_and_names_no_path(
    client: TestClient, layout: dict[str, Path], monkeypatch: pytest.MonkeyPatch, bulk: bool
) -> None:
    """The directory moved aside was not the one checked, and it does not go back."""

    def replace() -> None:
        layout["run"].rename(layout["moved"])
        shutil.copytree(layout["outside"], layout["run"])

    real = os.rename

    def stuck(src: Any, dst: Any) -> None:
        if Path(dst) == layout["run"] and Path(src).name.startswith(f"{RUN}."):
            raise OSError(errno.EBUSY, "busy")
        real(src, dst)

    reached = _swapping(monkeypatch, capsule_delete, "execute_delete", replace)
    monkeypatch.setattr(os, "rename", stuck)
    if bulk:
        response = client.post("/v0/capsules/bulk-delete", json={"run_ids": [RUN]})
        assert response.status_code == 200, response.text
        (answer,) = response.json()["results"]
    else:
        response = client.delete(f"/v0/capsules/{RUN}")
        assert response.status_code == 500, response.text
        answer = response.json()["error"]
    assert reached
    assert answer["code"] == "delete_inconsistent", response.text
    assert str(layout["root"]) not in response.text, response.text
    (kept,) = (layout["root"] / ".deleting").glob(f"*{capsule_delete.INCONSISTENT_SUFFIX}")
    assert _tree(kept) == _tree(layout["outside"])


def test_delete_of_an_unchanged_run_is_answered(
    client: TestClient, layout: dict[str, Path]
) -> None:
    response = client.delete(f"/v0/capsules/{RUN}")
    assert response.status_code == 200, response.text
    assert not layout["run"].exists()


# ---------- POST /v0/capsules/bulk-delete ----------


@pytest.mark.parametrize(
    ("name", "call"),
    # The batch is checked once before its graph purge, then run by run.
    [("check_deletable", 2), ("execute_delete", 1)],
)
def test_bulk_delete_keeps_the_swapped_run_and_reports_it(
    client: TestClient,
    layout: dict[str, Path],
    monkeypatch: pytest.MonkeyPatch,
    name: str,
    call: int,
) -> None:
    """The other runs of the batch are still deleted, and the answer says which."""
    _write_capsule(layout["store"], OTHER)
    inside = _tree(layout["run"])
    real = getattr(capsule_delete, name)
    calls: list[str] = []

    def swapped(capsule_dir: Path, run_id: str, *args: Any, **kwargs: Any) -> Any:
        calls.append(run_id)
        if run_id == RUN and calls.count(RUN) == call:
            _swap(layout)
        return real(capsule_dir, run_id, *args, **kwargs)

    monkeypatch.setattr(capsule_delete, name, swapped)
    response = client.post("/v0/capsules/bulk-delete", json={"run_ids": [RUN, OTHER]})
    assert calls.count(RUN) >= call
    assert response.status_code == 200, response.text
    first, second = response.json()["results"]
    assert (first["outcome"], first["code"], first["message"]) == ("error", "run_changed", CHANGED)
    assert second == {"run_id": OTHER, "outcome": "deleted"}
    assert response.json()["summary"]["deleted"] == 1
    _assert_nothing_deleted(layout, inside)


def test_bulk_delete_refuses_a_linked_entry(
    client: TestClient, layout: dict[str, Path]
) -> None:
    (layout["store"] / "linked").symlink_to(layout["outside"], target_is_directory=True)
    response = client.post("/v0/capsules/bulk-delete", json={"run_ids": ["linked"]})
    assert response.status_code == 200, response.text
    (only,) = response.json()["results"]
    assert (only["outcome"], only["code"]) == ("error", "bad_request"), only
    assert (layout["store"] / "linked").is_symlink()
