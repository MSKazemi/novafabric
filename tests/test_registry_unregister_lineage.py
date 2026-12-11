"""`nova unregister` removes only the removed asset's declared lineage edges."""

from __future__ import annotations

from pathlib import Path

import pytest

from novafabric.lineage._store import LineageStore
from novafabric.registry.service import register_asset, unregister_asset
from novafabric.spec.validator import validate_spec


@pytest.mark.parametrize("other", ["my-tool", "My_Tool"])
def test_unregister_keeps_a_similarly_named_assets_edges(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, other: str
) -> None:
    monkeypatch.setenv("NOVAFABRIC_AUDIT_LOG_PATH", str(tmp_path / "audit.log"))
    db = tmp_path / "reg.db"
    for name in ("my_tool", other):
        spec_path = tmp_path / f"{name}.yaml"
        spec_path.write_text(
            f'novafabric_spec_version: "1"\nasset_type: tool\nname: {name}\n'
            "version: 1.0.0\ndependencies: [dep@1.0.0]\nspec:\n  entrypoint: /x\n"
        )
        register_asset(validate_spec(spec_path), spec_path, db_path=db)

    unregister_asset("my_tool", "1.0.0", actor="x", db_path=db)

    rows = LineageStore(db)._conn.execute("SELECT capsule_run_id FROM lineage_edges").fetchall()
    assert [r[0] for r in rows] == [f"reg:{other}@1.0.0"]
