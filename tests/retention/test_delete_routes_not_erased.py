"""The delete routes name the configured stores a delete leaves as they are."""

from __future__ import annotations

from pathlib import Path

import pytest

pytest.importorskip("fastapi")

from novafabric.retention.derived import not_erased  # noqa: E402
from retention.test_delete_routes_clear_rows import _delete, _seed  # noqa: E402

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
    assert _STORE in (tmp_path / "audit.jsonl").read_text()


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


def test_a_postgres_metadata_store_the_delete_cleared_is_not_named(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("NOVAFABRIC_METADATA_BACKEND", "postgres")

    assert "postgresql-metadata-store" in not_erased()
    assert "postgresql-metadata-store" not in not_erased(metadata_rows_removed=1)
