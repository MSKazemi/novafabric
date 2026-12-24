"""The delete routes name the configured stores a delete leaves as they are."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

pytest.importorskip("fastapi")

from novafabric.retention.derived import not_erased  # noqa: E402
from novafabric.server import capsule_delete  # noqa: E402
from retention.test_delete_routes_clear_rows import RUN, _delete, _seed  # noqa: E402

_STORE = "janusgraph-lineage"
_ROUTES = ["dashboard", "v0", "bulk"]


@pytest.mark.parametrize("route", _ROUTES)
def test_a_delete_names_the_stores_it_does_not_clear(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, route: str
) -> None:
    capsules = _seed(tmp_path, monkeypatch)
    monkeypatch.setenv("NOVA_JANUSGRAPH_URL", "ws://graph.invalid:8182/gremlin")

    res = _delete(tmp_path, capsules, route)

    assert res.status_code == 200, res.text
    assert _STORE in res.json()["not_erased"]
    assert _STORE in (tmp_path / "home" / "dashboard-audit.jsonl").read_text()


@pytest.mark.parametrize("route", _ROUTES)
def test_a_delete_with_nothing_left_has_no_field(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, route: str
) -> None:
    capsules = _seed(tmp_path, monkeypatch)
    for name in ("NOVA_JANUSGRAPH_URL", "NOVA_LINEAGE_BACKEND", "NOVA_KUZU_DB_PATH"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.chdir(tmp_path)  # the KuzuDB default path is relative

    res = _delete(tmp_path, capsules, route)

    assert res.status_code == 200, res.text
    assert "not_erased" not in res.json()
    assert "residue" not in res.text


@pytest.mark.parametrize(
    ("route", "manifest"),
    [(route, 'run_id: run1\ncommand: "C:\\q"\n') for route in _ROUTES] + [("dashboard", None)],
)
def test_a_delete_whose_own_manifest_is_unclear_names_the_stores_with_rows(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, route: str, manifest: str | None
) -> None:
    """The other run's rows may be this one's. The /v0 routes answer 404 without a manifest."""
    capsules = _seed(tmp_path, monkeypatch)
    path = capsules / RUN / "capsule.yaml"
    if manifest is None:
        path.unlink()
    else:
        path.write_text(manifest)

    res = _delete(tmp_path, capsules, route)

    assert res.status_code == 200, res.text
    assert not (capsules / RUN).exists()
    assert res.json()["not_erased"][:2] == ["local-lineage", "local-metadata-store"]
    assert "local-lineage" in (tmp_path / "home" / "dashboard-audit.jsonl").read_text()


def test_a_postgres_metadata_store_the_delete_cleared_is_not_named(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("NOVAFABRIC_METADATA_BACKEND", "postgres")

    assert "postgresql-metadata-store" in not_erased()
    assert "postgresql-metadata-store" not in not_erased(metadata_rows_removed=1)


@pytest.mark.parametrize("route", _ROUTES)
def test_a_delete_that_leaves_bytes_on_disk_says_so(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, route: str
) -> None:
    capsules = _seed(tmp_path, monkeypatch)

    real = capsule_delete.shutil.rmtree

    def _refuse(path: Path, *args: Any, **kwargs: Any) -> None:
        if capsule_delete.TOMBSTONE_DIRNAME in str(path):
            raise OSError("simulated: cannot remove")
        real(path, *args, **kwargs)

    monkeypatch.setattr(capsule_delete.shutil, "rmtree", _refuse)

    res = _delete(tmp_path, capsules, route)

    assert res.status_code == 200, res.text
    body = res.json()
    named = body["results"][0] if route == "bulk" else body
    assert named["residue"]
    assert str(tmp_path) not in named["residue"]
