"""Every route that resolves a run holds that directory until it has answered.

A run page names a run, never a location. Between finding the directory and reading it,
the name can be made to mean something else; nothing read through the new meaning may
reach the caller.
"""

from __future__ import annotations

import base64
import io
import json
import os
import re
import shutil
import sys
import zipfile
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

pytest.importorskip("fastapi")
pytest.importorskip("httpx")

from fastapi.testclient import TestClient  # noqa: E402

from novafabric import _capsule_fs  # noqa: E402
from novafabric._capsule_fs import (  # noqa: E402
    CapsuleRootChangedError,
    capsule_root_pin_scope,
    list_capsule,
    list_capsule_dir_files,
    pin_capsule_root,
    read_capsule_file,
)
from novafabric.capture.orchestrator import CaptureOrchestrator  # noqa: E402
from novafabric.compliance.export import _seal_guard, ro_crate  # noqa: E402
from novafabric.compliance.export.aibom import AIBOMExporter  # noqa: E402
from novafabric.evidence.bundle import EvidenceBundleBuilder  # noqa: E402
from novafabric.kg.spkg import provo_mapping  # noqa: E402
from novafabric.lineage import _importer  # noqa: E402
from novafabric.query import content_index  # noqa: E402
from novafabric.registry import runs_cache  # noqa: E402
from novafabric.serve import app as serve_app  # noqa: E402
from novafabric.serve import capsule_access, capsule_loader, capsule_watcher  # noqa: E402
from novafabric.serve.app import create_app  # noqa: E402
from novafabric.serve.introspect import iter_routes  # noqa: E402
from novafabric.serve.report_registry import REPORTS  # noqa: E402
from novafabric.serve.routers.compliance_exports import EXPORT_KINDS  # noqa: E402
from novafabric.serve.seal_listing import SealListing  # noqa: E402
from novafabric.trust.ledger import _chain, _verify  # noqa: E402

TOKEN = "t" * 32
RUN = "01HZZZZZZZZZZZZZZZZZZZZZZA"
#: Never in an answer: it is only in the directory outside the capsule directory.
SECRET = "outside-9f27c1"
CHANGED = "Not shown: run changed while reading, retry."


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


def _capsule(directory: Path, note: str = "inside", run_id: str = RUN) -> Path:
    (directory / "inputs").mkdir(parents=True)
    (directory / "inputs" / f"{note}.txt").write_text(note, encoding="utf-8")
    (directory / "capsule.yaml").write_text(
        json.dumps({"run_id": run_id, "note": note}), encoding="utf-8"
    )
    (directory / "trace.jsonl").write_text(json.dumps({"note": note}) + "\n", encoding="utf-8")
    return directory


def _client(home: Path) -> TestClient:
    app = create_app(token=TOKEN, capsule_dir=home / "capsules")
    return TestClient(
        app,
        base_url="http://127.0.0.1",
        headers={"Authorization": f"Bearer {TOKEN}"},
        raise_server_exceptions=False,
    )


def _run_and_outside(home: Path, tmp_path: Path) -> tuple[Path, Path]:
    return _capsule(home / "capsules" / RUN), _capsule(tmp_path / "outside", SECRET)


def _swap(run: Path, outside: Path) -> None:
    run.rename(run.with_name("moved"))
    run.symlink_to(outside, target_is_directory=True)


def _swap_after_hold(monkeypatch: pytest.MonkeyPatch, run: Path, outside: Path) -> list[bool]:
    """Swap the directory as soon as a route has resolved it; say whether one did."""
    real = capsule_access.hold_capsule
    swapped: list[bool] = []

    def swapping(cdir: Path) -> Path:
        found = real(cdir)
        if not run.is_symlink():
            _swap(run, outside)
            swapped.append(True)
        return found

    monkeypatch.setattr(capsule_access, "hold_capsule", swapping)
    monkeypatch.setattr(serve_app, "hold_capsule", swapping)
    return swapped


_PARAMETER = re.compile(r"\{([^}:]+)(?::[^}]+)?\}")


def _run_requests(client: TestClient, run_id: str = RUN) -> Iterator[tuple[str, str, str]]:
    """``(label, method, url)`` for every GET and POST API route, asked about one run.

    Router routes too: recent FastAPI does not list them in ``app.routes``.
    """
    choices = {"kind": sorted(EXPORT_KINDS), "report_id": sorted(REPORTS)}
    for info in sorted(iter_routes(client.app), key=lambda i: i.path):
        if not info.path.startswith("/api/") or "stream" in info.path:
            continue
        for method in sorted(info.methods & {"GET", "POST"}):
            urls = [info.path]
            for name in _PARAMETER.findall(info.path):
                values = ["trace.jsonl"] if name == "filepath" else choices.get(name, [run_id])
                urls = [_PARAMETER.sub(value, url, count=1) for url in urls for value in values]
            for url in urls:
                yield f"{method} {info.path}", method, url


def _body_and_query(run_id: str = RUN) -> tuple[dict[str, Any], str]:
    """Every name a route takes a run by, so that no route is passed over for its spelling."""
    names = ("run_id", "capsule_id", "capsule", "capsule_path", "run", "run_a", "run_b")
    item = {"kind": "run", "ref": run_id, "added_at": "2027-01-02T10:00:00Z"}
    body: dict[str, Any] = dict.fromkeys(names, run_id)
    body |= {"run_ids": [run_id], "capsule_ids": [run_id], "items": [item], "confirmed": True}
    return body, "&".join(f"{name}={run_id}" for name in names)


def _fresh_capsules(store: Path, *runs: Path) -> None:
    """Only these capsules, as new: a route before this one may have written to them."""
    for entry in store.iterdir():
        if entry.is_symlink():
            entry.unlink()
        elif entry.is_dir() and not entry.name.startswith("."):
            shutil.rmtree(entry)
    for run in runs:
        _capsule(run, run_id=run.name)


def test_no_route_answers_from_a_directory_swapped_after_it_was_resolved(
    home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    client = _client(home)
    outside = _capsule(tmp_path / "outside", SECRET)
    run = home / "capsules" / RUN
    body, query = _body_and_query()
    reached: list[str] = []
    wrong: list[str] = []
    for label, method, url in _run_requests(client):
        _fresh_capsules(run.parent, run)
        swapped = _swap_after_hold(monkeypatch, run, outside)
        response = client.request(
            method, f"{url}?{query}", json=body if method == "POST" else None
        )
        monkeypatch.setattr(capsule_access, "hold_capsule", _REAL_HOLD)
        monkeypatch.setattr(serve_app, "hold_capsule", _REAL_HOLD)
        if not swapped:
            continue
        reached.append(label)
        if response.status_code != 409 or SECRET in response.text:
            wrong.append(f"{label}: {response.status_code} {response.text[:120]}")
    assert not wrong, "\n".join(wrong)
    # The routes that were proven: a change that stops the sweep from reaching them fails here.
    for expected in (
        "GET /api/runs/{run_id}",
        "GET /api/runs/{run_id}/file/{filepath:path}",
        "GET /api/runs/{run_id}/energy",
        "POST /api/runs/{run_id}/verify",
        "POST /api/runs/{run_id}/replay/forensic",
        "GET /api/runs/{run_id}/children",
        "POST /api/runs/{run_id}/validate-distributed",
        "POST /api/evidence/cart/export",
        "POST /api/ingest-capsule",
        "GET /api/reports/capsule-compare",
        "GET /api/reports/compliance-posture",
    ):
        assert expected in reached, f"{expected} not reached: {reached}"
    assert len(reached) >= 20, reached


_REAL_HOLD = capsule_access.hold_capsule


def test_a_swap_undone_during_a_read_is_still_answered_409(
    home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    client = _client(home)
    run, outside = _run_and_outside(home, tmp_path)
    real = serve_app.open_capsule_file

    def swapped_for_the_read(*args: Any, **kwargs: Any) -> Any:
        _swap(run, outside)
        try:
            return real(*args, **kwargs)
        finally:
            run.unlink()
            run.with_name("moved").rename(run)

    monkeypatch.setattr(serve_app, "open_capsule_file", swapped_for_the_read)
    response = client.get(f"/api/runs/{RUN}/file/trace.jsonl")
    assert response.status_code == 409, response.text
    assert response.json() == {"detail": CHANGED}


def test_an_unchanged_run_is_answered(home: Path) -> None:
    client = _client(home)
    _capsule(home / "capsules" / RUN)
    response = client.get(f"/api/runs/{RUN}")
    assert response.status_code == 200, response.text
    assert [f["name"] for f in response.json()["inputs"]] == ["inside.txt"]


def test_a_subdirectory_is_listed_through_the_pinned_directory(tmp_path: Path) -> None:
    run = _capsule(tmp_path / "run")
    outside = _capsule(tmp_path / "outside", SECRET)
    found = run.lstat()
    with capsule_root_pin_scope() as refusals:
        pin_capsule_root(run, (found.st_dev, found.st_ino))
        assert list_capsule_dir_files(run, "inputs", operation="test") == [("inside.txt", 6)]
        assert list_capsule_dir_files(run, "outputs", operation="test") == []
        assert not refusals
        _swap(run, outside)
        with pytest.raises(CapsuleRootChangedError):
            list_capsule_dir_files(run, "inputs", operation="test")
        assert refusals


def test_a_linked_subdirectory_is_not_listed(tmp_path: Path) -> None:
    run = _capsule(tmp_path / "run")
    outside = _capsule(tmp_path / "outside", SECRET)
    (run / "outputs").symlink_to(outside / "inputs", target_is_directory=True)
    assert list_capsule_dir_files(run, "outputs", operation="test") == []


def test_a_run_outside_a_request_is_not_held(tmp_path: Path) -> None:
    run = _capsule(tmp_path / "run")
    assert capsule_access.hold_capsule(run) == run


def _pin(run: Path) -> None:
    found = run.lstat()
    pin_capsule_root(run, (found.st_dev, found.st_ino))


def _undo(run: Path) -> None:
    run.unlink()
    run.with_name("moved").rename(run)


def test_a_pinned_capsule_is_not_listed_after_a_swap(tmp_path: Path) -> None:
    run = _capsule(tmp_path / "run")
    outside = _capsule(tmp_path / "outside", SECRET)
    with capsule_root_pin_scope() as refusals:
        _pin(run)
        _swap(run, outside)
        with pytest.raises(CapsuleRootChangedError):
            list_capsule(run, operation="test")
        assert refusals


def test_a_listing_of_a_pinned_capsule_stays_under_the_pin(tmp_path: Path) -> None:
    store = tmp_path / "store"
    run = _capsule(store / "run")
    outside = _capsule(tmp_path / "outside", SECRET)
    linked = tmp_path / "linked-store"  # the capsule directory itself may be a link
    linked.symlink_to(store, target_is_directory=True)
    with capsule_root_pin_scope():
        _pin(linked / "run")
        listing = list_capsule(linked / "run", operation="test")
        _swap(run, outside)
        with pytest.raises(CapsuleRootChangedError):
            read_capsule_file(listing.root, "trace.jsonl", operation="test")


def test_a_pinned_listing_names_only_what_the_pinned_directory_holds(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    run = _capsule(tmp_path / "run")
    outside = _capsule(tmp_path / "outside", SECRET)

    def swapping(walk: Any) -> Any:
        def walked(*args: Any, **kwargs: Any) -> Any:
            if not run.is_symlink():
                _swap(run, outside)  # as the walk of the checked directory starts
            yield from walk(*args, **kwargs)

        return walked

    with capsule_root_pin_scope():
        _pin(run)
        for name in ("walk", "fwalk"):
            monkeypatch.setattr(os, name, swapping(getattr(os, name)))
        listing = list_capsule(run, operation="test")
    assert listing.files == ("capsule.yaml", "inputs/inside.txt", "trace.jsonl")


def test_a_sealed_view_copies_nothing_through_a_swapped_run(tmp_path: Path) -> None:
    run = _capsule(tmp_path / "run")
    outside = _capsule(tmp_path / "outside", SECRET)
    with capsule_root_pin_scope():
        _pin(run)
        _swap(run, outside)
        with pytest.raises(CapsuleRootChangedError), _seal_guard._without(run, ["trace.jsonl"]):
            pass


def test_a_ledger_chain_is_not_read_through_a_swapped_run(tmp_path: Path) -> None:
    run = _capsule(tmp_path / "run")
    outside = _capsule(tmp_path / "outside", SECRET)
    _chain.write_chain(run, "trace")
    _chain.write_chain(outside, "trace")
    with capsule_root_pin_scope():
        _pin(run)
        assert _chain.verify_chain(run, "trace").ok
        _swap(run, outside)
        with pytest.raises(CapsuleRootChangedError):
            _chain.verify_chain(run, "trace")
        with pytest.raises(CapsuleRootChangedError):
            _chain.build_chain(run, "trace")


# ---------- routes ----------


def _captured(home: Path, tmp_path: Path) -> tuple[Path, Path]:
    """A captured run, and a copy of it outside that also holds the marker."""
    cap = CaptureOrchestrator(base_dir=home / "capsules").run(
        command=[sys.executable, "-c", "pass"]
    )
    run = Path(cap.capsule_dir)
    outside = tmp_path / "outside"
    shutil.copytree(run, outside)
    (outside / "inputs").mkdir(exist_ok=True)
    (outside / "inputs" / f"{SECRET}.txt").write_text(SECRET, encoding="utf-8")
    (outside / f"{SECRET}.txt").write_text(SECRET, encoding="utf-8")
    return run, outside


def _swapped_while_listed(
    monkeypatch: pytest.MonkeyPatch, run: Path, outside: Path, *, undo: bool
) -> None:
    """Swap just before an export lists the run; with *undo*, put it back at the end."""
    real = _capsule_fs.list_capsule

    def swapping(root: Path, **kwargs: Any) -> Any:
        if Path(root) == run and not run.is_symlink():
            _swap(run, outside)
        return real(root, **kwargs)

    monkeypatch.setattr(_capsule_fs, "list_capsule", swapping)
    if not undo:
        return
    real_rocrate, real_build = ro_crate.export_ro_crate, EvidenceBundleBuilder.build

    def rocrate(*args: Any, **kwargs: Any) -> Any:
        try:
            return real_rocrate(*args, **kwargs)
        finally:
            if run.is_symlink():
                _undo(run)

    def build(self: EvidenceBundleBuilder) -> Path:
        try:
            return real_build(self)
        finally:
            if run.is_symlink():
                _undo(run)

    monkeypatch.setattr(ro_crate, "export_ro_crate", rocrate)
    monkeypatch.setattr(EvidenceBundleBuilder, "build", build)


def _bundle_files(home: Path) -> list[str]:
    folder = home / "nova" / "evidence"
    return sorted(p.name for p in folder.rglob("*") if p.is_file() and ".zip" in p.name)


@pytest.mark.parametrize("undo", [False, True])
def test_an_ro_crate_export_packs_nothing_from_a_swapped_directory(
    home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, undo: bool
) -> None:
    client = _client(home)
    run, outside = _captured(home, tmp_path)
    _swapped_while_listed(monkeypatch, run, outside, undo=undo)
    response = client.post("/api/compliance/export/rocrate", json={"run_id": run.name})
    packed = ""
    if response.status_code == 200:
        with zipfile.ZipFile(io.BytesIO(base64.b64decode(response.json()["zip_base64"]))) as zf:
            packed = " ".join(zf.namelist())
    assert response.status_code == 409, f"{response.status_code} {packed}"


@pytest.mark.parametrize("undo", [False, True])
def test_an_evidence_export_leaves_no_bundle_of_a_swapped_directory(
    home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, undo: bool
) -> None:
    client = _client(home)
    run, outside = _captured(home, tmp_path)
    _swapped_while_listed(monkeypatch, run, outside, undo=undo)
    response = client.post(f"/api/evidence/{run.name}", json={"confirmed": True})
    assert response.status_code == 409, response.text
    assert _bundle_files(home) == []


def test_an_evidence_bundle_is_not_published_after_the_run_was_swapped(
    home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    client = _client(home)
    run, outside = _captured(home, tmp_path)
    real = EvidenceBundleBuilder._stage_schemas  # after the capsule was copied

    def swapping(self: EvidenceBundleBuilder, staging: Path) -> None:
        _swap(run, outside)
        real(self, staging)

    monkeypatch.setattr(EvidenceBundleBuilder, "_stage_schemas", swapping)
    response = client.post(f"/api/evidence/{run.name}", json={"confirmed": True})
    assert response.status_code == 409, response.text
    assert _bundle_files(home) == []


def test_an_unchanged_run_is_still_exported(home: Path, tmp_path: Path) -> None:
    client = _client(home)
    run, _ = _captured(home, tmp_path)
    crate = client.post("/api/compliance/export/rocrate", json={"run_id": run.name})
    assert crate.status_code == 200, crate.text
    bundle = client.post(f"/api/evidence/{run.name}", json={"confirmed": True})
    assert bundle.status_code == 200, bundle.text
    assert _bundle_files(home) == [f"{run.name}.zip"]


def test_a_ledger_verdict_is_not_read_from_a_swapped_directory(
    home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    client = _client(home)
    run, outside = _run_and_outside(home, tmp_path)
    (outside / ".ledger").mkdir()
    head = {"stream": SECRET, "head_link_hash": "x", "record_count": 1}
    (outside / ".ledger" / "checkpoint.json").write_text(
        json.dumps({"streams": [head]}), encoding="utf-8"
    )
    real = _verify.verify_ledger

    def swapped_for_the_read(*args: Any, **kwargs: Any) -> Any:
        _swap(run, outside)
        try:
            return real(*args, **kwargs)
        finally:
            _undo(run)

    monkeypatch.setattr(_verify, "verify_ledger", swapped_for_the_read)
    response = client.get(f"/api/runs/{RUN}/ledger")
    assert response.status_code == 409, response.text
    assert SECRET not in response.text


@pytest.mark.parametrize("body", [{"run_id": RUN}, {"all": True}])
def test_an_aibom_is_not_written_into_a_directory_swapped_in(
    home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, body: dict[str, Any]
) -> None:
    client = _client(home)
    run, outside = _run_and_outside(home, tmp_path)
    real = AIBOMExporter.build_aibom

    def swapping(self: AIBOMExporter, capsule_dir: Path) -> Any:
        document = real(self, capsule_dir)
        _swap(run, outside)  # after the hold checks, before the write
        return document

    monkeypatch.setattr(AIBOMExporter, "build_aibom", swapping)
    response = client.post("/api/aibom/generate", json=body)
    assert response.status_code == 409, response.text
    assert not (outside / "aibom.json").exists()


@pytest.mark.parametrize("body", [{"run_id": RUN}, {"all": True}])
def test_an_aibom_is_written_into_an_unchanged_run(home: Path, body: dict[str, Any]) -> None:
    client = _client(home)
    run = _capsule(home / "capsules" / RUN)
    response = client.post("/api/aibom/generate", json=body)
    assert response.status_code == 200, response.text
    assert response.json()["written"] == 1, response.text
    assert json.loads((run / "aibom.json").read_text(encoding="utf-8"))["bomFormat"]


def test_the_seal_verdict_of_the_run_lineage_is_of_the_held_run(
    home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    client = _client(home)
    run, outside = _run_and_outside(home, tmp_path)
    real = _seal_guard.broken_seal

    def swapping(capsule_dir: Path, **kwargs: Any) -> Any:
        _swap(run, outside)
        return real(capsule_dir, **kwargs)

    monkeypatch.setattr(_seal_guard, "broken_seal", swapping)
    response = client.get(f"/api/runs/{RUN}/run-lineage")
    assert response.status_code == 409, response.text


def test_the_runs_an_edge_came_from_are_held_for_their_seal_verdict(
    home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    client = _client(home)
    _capsule(home / "capsules" / RUN)
    child = _capsule(home / "capsules" / "01HZZZZZZZZZZZZZZZZZZZZZZB")
    outside = _capsule(tmp_path / "outside", SECRET)
    edge = {"source_run_id": RUN, "target_run_id": child.name, "edge_type": "contains"}
    (child / "lineage.jsonl").write_text(json.dumps(edge) + "\n", encoding="utf-8")
    real = SealListing.flag

    def swapping(self: SealListing, rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
        _swap(child, outside)
        return real(self, rows)

    monkeypatch.setattr(SealListing, "flag", swapping)
    response = client.get(f"/api/runs/{RUN}/run-lineage")
    assert response.status_code == 409, response.text


@pytest.mark.parametrize(
    ("url", "body", "module", "name"),
    [
        ("/api/kg/detect", {"capsule_path": "{path}"}, provo_mapping, "read_lineage_edges"),
        ("/api/lineage/import", {"capsule_path": RUN}, _importer, "index_capsule_lineage"),
    ],
)
def test_a_run_named_by_capsule_path_is_held(
    home: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    url: str,
    body: dict[str, str],
    module: Any,
    name: str,
) -> None:
    client = _client(home)
    run, outside = _run_and_outside(home, tmp_path)
    real = getattr(module, name)
    swapped: list[bool] = []

    def swapping(*args: Any, **kwargs: Any) -> Any:
        _swap(run, outside)
        swapped.append(True)
        return real(*args, **kwargs)

    monkeypatch.setattr(module, name, swapping)
    body = {key: value.replace("{path}", str(run)) for key, value in body.items()}
    response = client.post(url, json=body)
    assert swapped, response.text
    assert response.status_code == 409, response.text


# ---------- evidence cart ----------


def _cart(client: TestClient, what: str, run_id: str, **extra: Any) -> Any:
    item = {"kind": "run", "ref": run_id, "added_at": "2027-01-02T10:00:00Z"}
    return client.post(f"/api/evidence/cart/{what}", json={"items": [item], **extra})


def _linked_store(home: Path, tmp_path: Path) -> None:
    """Make the capsule directory the server is given a link to where the runs are."""
    (home / "capsules").rename(tmp_path / "store")
    (home / "capsules").symlink_to(tmp_path / "store", target_is_directory=True)


def test_a_cart_is_exported_from_a_capsule_directory_that_is_a_link(
    home: Path, tmp_path: Path
) -> None:
    _linked_store(home, tmp_path)
    client = _client(home)
    run, _ = _captured(home, tmp_path)
    preview = _cart(client, "preview", run.name)
    assert preview.status_code == 200, preview.text
    assert [c["ref"] for c in preview.json()["capsules"]] == [run.name]
    done = _cart(client, "export", run.name, confirmed=True)
    assert done.status_code == 200, done.text
    assert done.json()["capsule_count"] == 1


def test_a_cart_export_holds_the_digest_it_resolved_through_a_linked_directory(
    home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _linked_store(home, tmp_path)
    client = _client(home)
    run, _ = _captured(home, tmp_path)
    real = EvidenceBundleBuilder._run_policy_gate  # after resolving, before the copy

    def editing(self: EvidenceBundleBuilder, *args: Any) -> None:
        real(self, *args)
        (run / "added-after-resolving.txt").write_text("x", encoding="utf-8")

    monkeypatch.setattr(EvidenceBundleBuilder, "_run_policy_gate", editing)
    done = _cart(client, "export", run.name, confirmed=True)
    assert done.status_code != 200, done.text
    assert _bundle_files(home) == []


@pytest.mark.parametrize("undo", [False, True])
def test_a_cart_export_leaves_no_bundle_of_a_swapped_directory(
    home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, undo: bool
) -> None:
    client = _client(home)
    run, outside = _captured(home, tmp_path)
    real = EvidenceBundleBuilder._run_policy_gate

    def swapping(self: EvidenceBundleBuilder, *args: Any) -> None:
        real(self, *args)
        _swap(run, outside)

    monkeypatch.setattr(EvidenceBundleBuilder, "_run_policy_gate", swapping)
    if undo:
        from novafabric.evidence.bundle import CapsuleSetBundleBuilder

        real_build = CapsuleSetBundleBuilder.build

        def build(self: CapsuleSetBundleBuilder) -> Path:
            try:
                return real_build(self)
            finally:
                if run.is_symlink():
                    _undo(run)

        monkeypatch.setattr(CapsuleSetBundleBuilder, "build", build)
    done = _cart(client, "export", run.name, confirmed=True)
    assert done.status_code == 409, done.text
    assert _bundle_files(home) == []


def test_a_link_inside_a_held_capsule_is_described_from_a_linked_directory(tmp_path: Path) -> None:
    run = _capsule(tmp_path / "store" / "run")
    (run / "inputs" / "again").symlink_to(run / "trace.jsonl")
    linked = tmp_path / "linked-store"
    linked.symlink_to(tmp_path / "store", target_is_directory=True)
    with capsule_root_pin_scope():
        _pin(linked / "run")
        with pytest.raises(_capsule_fs.CapsuleLinkError, match="points inside the capsule"):
            list_capsule(linked / "run", operation="test")


# ---------- ingest ----------


def _indexed(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Everything the request writes to the runs index and the content index."""
    written: list[str] = []
    real_upsert, real_docs = runs_cache.upsert_run, content_index.index_docs

    def upsert(conn: Any, summary: dict[str, Any]) -> None:
        written.append(json.dumps(summary, default=str))
        real_upsert(conn, summary)

    def docs(conn: Any, run_id: str, found: list[Any], **kwargs: Any) -> Any:
        written.append(f"docs {run_id}: " + " ".join(doc.text for doc in found))
        return real_docs(conn, run_id, found, **kwargs)

    monkeypatch.setattr(runs_cache, "upsert_run", upsert)
    monkeypatch.setattr(content_index, "index_docs", docs)
    return written


@pytest.mark.parametrize("undo", [False, True])
@pytest.mark.parametrize(
    ("module", "name"),
    [
        (capsule_loader, "load_manifest_for_index"),
        (content_index, "extract_docs"),
    ],
)
def test_nothing_is_indexed_from_a_directory_swapped_during_an_ingest(
    home: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    module: Any,
    name: str,
    undo: bool,
) -> None:
    client = _client(home)
    run, outside = _run_and_outside(home, tmp_path)
    written = _indexed(monkeypatch)
    real = getattr(module, name)

    def swapping(*args: Any, **kwargs: Any) -> Any:
        _swap(run, outside)
        try:
            return real(*args, **kwargs)
        finally:
            if undo:
                _undo(run)

    monkeypatch.setattr(module, name, swapping)
    response = client.post("/api/ingest-capsule", json={"run_id": RUN})
    assert response.status_code == 409, response.text
    assert SECRET not in "".join(written)
    assert not [entry for entry in written if entry.startswith("docs ")]


@pytest.mark.parametrize("target", ["id", "path"])
def test_an_ingest_does_not_record_where_a_swapped_name_led(
    home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, target: str
) -> None:
    client = _client(home)
    run, outside = _run_and_outside(home, tmp_path)
    written = _indexed(monkeypatch)
    real = capsule_watcher._manifest_to_summary

    def swapped_for_the_summary(path: Path, manifest: dict[str, Any]) -> dict[str, Any]:
        _swap(run, outside)
        try:
            return real(path, manifest)
        finally:
            _undo(run)

    monkeypatch.setattr(capsule_watcher, "_manifest_to_summary", swapped_for_the_summary)
    named = RUN if target == "id" else str(run)
    response = client.post("/api/ingest-capsule", json={"run_id": named})
    assert response.status_code == 409, response.text
    assert str(outside) not in "".join(written)


def test_an_unchanged_run_is_still_ingested(home: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    client = _client(home)
    _capsule(home / "capsules" / RUN)
    written = _indexed(monkeypatch)
    response = client.post("/api/ingest-capsule", json={"run_id": RUN})
    assert response.status_code == 200, response.text
    assert [entry for entry in written if entry.startswith("docs ")], written
    missing = client.post("/api/ingest-capsule", json={"run_id": "01HZZZZZZZZZZZZZZZZZZZZZZC"})
    assert missing.status_code == 404, missing.text


# ---------- every route that reads one run ----------

#: Told the audit hook where to note what a request opens; ``None`` while off.
_opened: list[str] | None = None
_hooked = False


def _note_opens(event: str, args: tuple[Any, ...]) -> None:
    if _opened is not None and event in ("open", "os.scandir", "os.listdir"):
        if args and isinstance(args[0], str | os.PathLike):
            _opened.append(os.fspath(args[0]))


def _below(directory: Path, opened: list[str]) -> bool:
    prefix = str(directory)
    return any(path == prefix or path.startswith(prefix + os.sep) for path in opened)


def test_every_route_that_reads_one_run_holds_it(
    home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A route that opens the run a request names, and not its neighbour, must hold it.

    The swap sweep above sees only the routes that call ``hold_capsule``; this one finds
    a route that resolves a run some other way. Each route is asked about each of two
    runs, and is judged when what it opens follows the one named: a route that reads
    every run is not, whatever a cache let it skip.
    """
    global _opened, _hooked
    if not _hooked:  # an audit hook cannot be removed: one per process, off by default
        sys.addaudithook(_note_opens)
        _hooked = True
    client = _client(home)
    first = home / "capsules" / RUN
    second = home / "capsules" / "01HZZZZZZZZZZZZZZZZZZZZZZB"
    held: list[Path] = []
    real_pin = capsule_access.pin_capsule_root

    def pinning(root: Path, identity: tuple[int, int]) -> None:
        held.append(root)
        real_pin(root, identity)

    monkeypatch.setattr(capsule_access, "pin_capsule_root", pinning)
    followed: list[set[str]] = []
    unheld: set[str] = set()
    for named, neighbour in ((first, second), (second, first)):
        body, query = _body_and_query(named.name)
        followed.append(set())
        for label, method, url in _run_requests(client, named.name):
            _fresh_capsules(first.parent, first, second)
            del held[:]
            _opened = []
            try:
                client.request(method, f"{url}?{query}", json=body if method == "POST" else None)
            finally:
                opened, _opened = _opened, None
            if not _below(named, opened) or _below(neighbour, opened):
                continue
            followed[-1].add(label)
            if named not in held:
                unheld.add(label)
    judged = followed[0] & followed[1]
    assert not unheld & judged, "\n".join(sorted(unheld & judged))
    for expected in (
        "GET /api/runs/{run_id}",
        "POST /api/ingest-capsule",
        "POST /api/evidence/cart/preview",
        "POST /api/evidence/cart/export",
        "POST /api/evidence/{run_id}",
        "POST /api/compliance/export/rocrate",
        "GET /api/reports/capsule-compare",
    ):
        assert expected in judged, f"{expected} not judged: {judged}"
