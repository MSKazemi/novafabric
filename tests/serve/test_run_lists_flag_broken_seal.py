"""The run lists never call a capsule sealed when its seal does not verify.

``/api/runs``, ``/api/runs/search`` and ``/api/filter/runs`` report ``sealed``.
For a capsule whose seal is invalid they leave it out and add
``seal_invalid: true``, on the runs-cache path and the filesystem fallback.
"""

from __future__ import annotations

import os
import shutil
import time
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest

pytest.importorskip("fastapi")

from _sealed_capsule import seal_home  # noqa: E402
from assurance_challenge import corpus  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from novafabric.query.content_index import fts5_available, maybe_index_capsule  # noqa: E402
from novafabric.registry.runs_cache import build_runs_index, ensure_runs_cache  # noqa: E402
from novafabric.registry.store import get_connection, init_schema  # noqa: E402
from novafabric.serve import seal_listing  # noqa: E402
from novafabric.serve.app import create_app  # noqa: E402

TOKEN = "test-token-1234567890abcdef"
HEADERS = {"host": "127.0.0.1:4321", "Authorization": f"Bearer {TOKEN}"}
INTACT, EDITED_OUTPUT, EDITED_MANIFEST, PLAIN = (
    "run-intact",
    "run-edited-output",
    "run-edited-manifest",
    "run-plain",
)


def _capsule(base: Path, run_id: str, *, sealed: bool = True) -> Path:
    capsule = base / run_id
    fields = corpus.manifest(run_id=run_id, created_at="2026-12-02T10:00:00+00:00")
    fields["run_id"] = run_id
    prompt = {"gen_ai.request.messages": [{"role": "user", "content": "pay the invoice"}]}
    content = {**corpus.files(), "model-calls.jsonl": corpus.jsonl(prompt, prompt)}
    written = corpus.write(capsule, content, fields)
    if sealed:
        corpus.seal(capsule, written)
    return capsule


def _edit_output(capsule: Path) -> None:
    """Same size, old mtime put back: only the content and ctime differ."""
    target = capsule / "outputs" / "stdout.txt"
    before = target.stat()
    data = target.read_bytes()
    target.write_bytes(data[:-1] + (b"?" if data[-1:] != b"?" else b"!"))
    os.utime(target, ns=(before.st_atime_ns, before.st_mtime_ns))


def _edit_manifest(capsule: Path) -> None:
    manifest = capsule / "capsule.yaml"
    manifest.write_text(manifest.read_text().replace("status: success", "status: failure"))


@pytest.fixture
def store(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    seal_home(tmp_path / "home", monkeypatch)
    base = tmp_path / "capsules"
    base.mkdir()
    _capsule(base, INTACT)
    _edit_output(_capsule(base, EDITED_OUTPUT))
    _edit_manifest(_capsule(base, EDITED_MANIFEST))
    _capsule(base, PLAIN, sealed=False)
    return base


@pytest.fixture(params=["runs-cache", "disk-scan"])
def client(
    request: pytest.FixtureRequest, store: Path, tmp_path: Path
) -> Iterator[TestClient]:
    db = tmp_path / "registry.db"
    if request.param == "runs-cache":
        conn = get_connection(db)
        try:
            init_schema(conn)
            ensure_runs_cache(conn)
            build_runs_index(store, conn)
        finally:
            conn.close()
    yield TestClient(create_app(capsule_dir=store, token=TOKEN, db_path=db))


def _rows(client: TestClient, path: str) -> dict[str, dict[str, Any]]:
    response = client.get(path, headers=HEADERS)
    assert response.status_code == 200, response.text
    body = response.json()
    return {row["run_id"]: row for row in body.get("runs", body.get("items"))}


def _claims(row: dict[str, Any]) -> tuple[object, object]:
    return row.get("sealed"), row.get("seal_invalid")


ROUTES = ["/api/runs", "/api/runs/search", "/api/filter/runs"]


@pytest.mark.parametrize("route", ROUTES)
def test_a_broken_seal_is_flagged_and_never_called_sealed(
    client: TestClient, route: str
) -> None:
    rows = _rows(client, route)
    assert _claims(rows[INTACT]) == (True, None)
    assert _claims(rows[EDITED_OUTPUT]) == (None, True)
    assert _claims(rows[EDITED_MANIFEST]) == (None, True)
    assert _claims(rows[PLAIN]) == (None, None)


@pytest.mark.parametrize("route", ROUTES)
def test_an_edit_after_a_valid_listing_is_seen(
    client: TestClient, store: Path, route: str
) -> None:
    assert _claims(_rows(client, route)[INTACT]) == (True, None)
    _edit_output(store / INTACT)
    assert _claims(_rows(client, route)[INTACT]) == (None, True)


@pytest.mark.parametrize("damage", ["added-seal-file", "removed-file", "linked-seal"])
def test_other_changes_after_a_valid_listing_are_seen(
    client: TestClient, store: Path, tmp_path: Path, damage: str
) -> None:
    assert _claims(_rows(client, "/api/runs")[INTACT]) == (True, None)
    capsule = store / INTACT
    if damage == "added-seal-file":
        (capsule / ".seal" / "manifest.dsse").write_bytes(b"{}")
    elif damage == "removed-file":
        (capsule / "outputs" / "stdout.txt").unlink()
    else:
        shutil.move(str(capsule / ".seal"), str(tmp_path / "moved.seal"))
        (capsule / ".seal").symlink_to(tmp_path / "moved.seal")
    assert _claims(_rows(client, "/api/runs")[INTACT]) == (None, True)


@pytest.mark.skipif(not fts5_available(), reason="SQLite without FTS5")
@pytest.mark.parametrize("scope", ["content", "all"])
def test_content_search_hits_are_flagged(
    store: Path, tmp_path: Path, scope: str
) -> None:
    db = tmp_path / "registry.db"
    conn = get_connection(db)
    try:
        init_schema(conn)
        ensure_runs_cache(conn)
        build_runs_index(store, conn)
        for run_id in (INTACT, EDITED_OUTPUT):
            maybe_index_capsule(conn, store / run_id, run_id)
        conn.commit()
    finally:
        conn.close()
    client = TestClient(create_app(capsule_dir=store, token=TOKEN, db_path=db))
    rows = _rows(client, f"/api/runs/search?scope={scope}&q=invoice")
    assert _claims(rows[EDITED_OUTPUT]) == (None, True)
    assert rows[INTACT].get("seal_invalid") is None


# -- the kept verdict ---------------------------------------------------------


@pytest.fixture
def checks(monkeypatch: pytest.MonkeyPatch) -> list[Path]:
    """Every capsule whose seal was really verified, with no racy window."""
    seen: list[Path] = []
    real = seal_listing.seal_verdict_for_reading

    def counting(capsule_dir: Path, **kwargs: Any) -> Any:
        seen.append(capsule_dir)
        return real(capsule_dir, **kwargs)

    monkeypatch.setattr(seal_listing, "seal_verdict_for_reading", counting)
    monkeypatch.setattr(seal_listing, "RACY_WINDOW_NS", -(10**12))
    return seen


def _flagged(listing: seal_listing.SealListing, capsule: Path) -> bool:
    row = listing.flag([{"capsule_path": str(capsule), "sealed": True}])[0]
    assert row.get("sealed", False) is not row.get("seal_invalid", False)
    return bool(row.get("seal_invalid"))


def _replace(capsule: Path) -> None:
    """Another file of the same size and mtime renamed over the sealed one."""
    target = capsule / "outputs" / "stdout.txt"
    before = target.stat()
    other = target.with_name("other")
    other.write_bytes(b"x" * before.st_size)
    os.utime(other, ns=(before.st_atime_ns, before.st_mtime_ns))
    other.replace(target)


@pytest.mark.parametrize("damage", [_edit_output, _edit_manifest, _replace])
def test_a_kept_valid_verdict_is_dropped_when_the_capsule_changes(
    store: Path, checks: list[Path], damage: Callable[[Path], None]
) -> None:
    listing = seal_listing.SealListing()
    capsule = store / INTACT
    assert not _flagged(listing, capsule)
    assert not _flagged(listing, capsule)
    assert len(checks) == 1  # the second answer came from the kept verdict
    time.sleep(0.05)  # past the coarse step of a file timestamp
    damage(capsule)
    assert _flagged(listing, capsule)
    assert _flagged(listing, capsule)
    assert len(checks) == 2


def test_a_verdict_is_not_kept_for_a_file_written_just_now(
    store: Path, checks: list[Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(seal_listing, "RACY_WINDOW_NS", 10**12)
    listing = seal_listing.SealListing()
    assert not _flagged(listing, store / INTACT)
    assert not _flagged(listing, store / INTACT)
    assert len(checks) == 2


def test_a_kept_verdict_expires(store: Path, checks: list[Path]) -> None:
    now = [0.0]
    listing = seal_listing.SealListing(clock=lambda: now[0])
    _flagged(listing, store / INTACT)
    now[0] = seal_listing.CACHE_TTL_S + 1
    _flagged(listing, store / INTACT)
    assert len(checks) == 2


def test_a_new_merkle_log_entry_or_profile_change_checks_again(
    store: Path, checks: list[Path], tmp_path: Path
) -> None:
    listing = seal_listing.SealListing()
    _flagged(listing, store / INTACT)
    _capsule(store, "run-later")  # appends to the local Merkle log
    _flagged(listing, store / INTACT)
    assert len(checks) == 2
    config = tmp_path / "home" / "novaseal.yaml"
    config.write_text("not: [a, profile")
    assert _flagged(listing, store / INTACT)  # nothing verifies under a broken profile
    assert len(checks) == 3


def test_a_profile_with_time_dependent_checks_keeps_nothing(
    store: Path, checks: list[Path], tmp_path: Path
) -> None:
    config = tmp_path / "home" / "novaseal.yaml"
    config.write_text(config.read_text() + f"\ncrl_dir: {tmp_path}\n")
    listing = seal_listing.SealListing()
    _flagged(listing, store / INTACT)
    _flagged(listing, store / INTACT)
    assert len(checks) == 2
