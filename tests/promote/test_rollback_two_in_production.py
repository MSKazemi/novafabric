"""`nova rollback` when an earlier production version was never archived.

`nova promote` does not archive the version already in production, so two
versions can be in production at once. Rollback must then withdraw the one that
entered production last, not whichever row the database returns first.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from novafabric.registry.service import (
    get_asset,
    promote_asset,
    register_asset,
    rollback_asset,
)
from novafabric.spec.models import AssetStatus
from novafabric.spec.validator import validate_spec


def _register_and_release(tmp_path: Path, db: Path, version: str) -> None:
    spec_path = tmp_path / f"{version}.yaml"
    spec_path.write_text(
        'novafabric_spec_version: "1"\nasset_type: tool\nname: t\n'
        f"version: {version}\nspec:\n  entrypoint: /{version}\n"
    )
    register_asset(validate_spec(spec_path), spec_path, db_path=db)
    promote_asset("t", version, AssetStatus.production, "ci", db_path=db)


@pytest.mark.parametrize("release_order", [("1.0.0", "2.0.0"), ("2.0.0", "1.0.0")])
def test_rollback_withdraws_the_latest_release(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, release_order: tuple[str, str]
) -> None:
    monkeypatch.setenv("NOVAFABRIC_AUDIT_LOG_PATH", str(tmp_path / "audit.log"))
    db = tmp_path / "reg.db"
    old, new = release_order
    _register_and_release(tmp_path, db, old)
    _register_and_release(tmp_path, db, new)

    result = rollback_asset("t", None, actor="sre", db_path=db)

    assert (result["archived_version"], result["restored_version"]) == (new, old)
    assert get_asset("t", new, db_path=db)["status"] == "archived"
    assert get_asset("t", old, db_path=db)["status"] == "production"
