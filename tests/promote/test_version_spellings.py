"""One version under two spellings (``1.0.0``, ``v1.0.0``, ``1.0``).

A production version is never reused, and ``name@1.0`` finds ``1.0.0``. Versions
were compared as text, so another spelling got round the first rule and could
take over the reference. Versions stored that way before stay reachable.
"""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

from novafabric.registry._version_text import other_spelling, version_identity
from novafabric.registry.prompts import register_prompt_version
from novafabric.registry.service import (
    DuplicateAssetError,
    VersionReuseError,
    get_asset,
    promote_asset,
    register_asset,
    unregister_asset,
)
from novafabric.spec.models import AssetStatus
from novafabric.spec.validator import validate_spec

NAME = "t"


@pytest.fixture
def db(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("NOVAFABRIC_AUDIT_LOG_PATH", str(tmp_path / "audit.log"))
    return tmp_path / "reg.db"


def _register(db: Path, version: str, entrypoint: str = "/a") -> None:
    spec_path = db.parent / "tool.yaml"
    spec_path.write_text(
        f'novafabric_spec_version: "1"\nasset_type: tool\nname: {NAME}\n'
        f'version: "{version}"\nspec:\n  entrypoint: {entrypoint}\n'
    )
    register_asset(validate_spec(spec_path), spec_path, db_path=db)


@pytest.mark.parametrize(
    ("first", "second"),
    [
        ("1.0.0", "v1.0.0"),
        ("1.0.0", "1.0"),
        ("v1.0", "1.0.0"),
        ("1.0.0", "01.0.0"),
        ("1.0.0-rc.1", "1.0-rc.01"),
        ("1.0.0+b1", "v1.0+b1"),
    ],
)
def test_the_same_version(first: str, second: str) -> None:
    assert version_identity(first) == version_identity(second) is not None


@pytest.mark.parametrize(
    ("first", "second"),
    [
        ("1.0.0", "1.0.1"),
        ("1.0.0", "1.0.0-rc.1"),
        ("1.0.0", "1.0.0+b1"),
        ("1.0.0+b1", "1.0.0+b2"),
        ("1.0.0-RC", "1.0.0-rc"),
        ("10.0.0", "1.0.0"),
    ],
)
def test_different_versions(first: str, second: str) -> None:
    assert version_identity(first) != version_identity(second)


def test_text_that_is_no_version_is_alike_to_nothing() -> None:
    assert version_identity("latest") is None
    assert other_spelling("latest", ["latest", "1.0.0"]) is None
    assert other_spelling("1.0.0", ["1.0.0"]) is None


@pytest.mark.parametrize("spelling", ["v1.0.0", "1.0"])
def test_another_spelling_of_a_registered_version_is_refused(db: Path, spelling: str) -> None:
    _register(db, "1.0.0")

    with pytest.raises(DuplicateAssetError, match="another spelling of 't@1.0.0'"):
        _register(db, spelling, "/new")

    assert get_asset(NAME, "1.0", db_path=db)["version"] == "1.0.0"


@pytest.mark.parametrize("spelling", ["1.0.0", "v1.0.0", "1.0"])
def test_a_once_production_version_is_not_reused_under_any_spelling(
    db: Path, spelling: str
) -> None:
    _register(db, "1.0.0")
    promote_asset(NAME, "1.0.0", AssetStatus.production, "ci", db_path=db)
    unregister_asset(NAME, "1.0.0", "ci", force=True, db_path=db)

    with pytest.raises(VersionReuseError, match="in production before"):
        _register(db, spelling, "/new")


def test_a_version_never_in_production_can_be_spelled_anew(db: Path) -> None:
    _register(db, "1.0.0")
    unregister_asset(NAME, "1.0.0", "ci", db_path=db)

    _register(db, "v1.0.0", "/new")

    assert get_asset(NAME, "v1.0.0", db_path=db)["status"] == "development"


def test_two_spellings_stored_before_stay_reachable(db: Path) -> None:
    _register(db, "1.0.0")
    with sqlite3.connect(db) as conn:  # as an older release stored it
        conn.execute(
            "INSERT INTO assets (id, name, asset_type, version, status, spec_json, "
            "created_at, forced_promotion) SELECT 'old', name, asset_type, '1.0', "
            "status, spec_json, created_at, 0 FROM assets"
        )
    conn.close()

    assert get_asset(NAME, "1.0", db_path=db)["version"] == "1.0"
    assert get_asset(NAME, "1.0.0", db_path=db)["version"] == "1.0.0"
    with pytest.raises(DuplicateAssetError, match="already registered"):
        _register(db, "1.0")
    unregister_asset(NAME, "1.0", "ci", db_path=db)
    assert get_asset(NAME, "1.0", db_path=db)["version"] == "1.0.0"


def test_a_short_prerelease_finds_the_full_one(db: Path) -> None:
    _register(db, "1.0.0-rc1")

    assert get_asset(NAME, "1.0-rc1", db_path=db)["version"] == "1.0.0-rc1"


def test_a_short_prerelease_keeps_the_version_it_found_before(db: Path) -> None:
    _register(db, "1.0.0-rc1")
    _register(db, "1.0-rc1.0")

    assert get_asset(NAME, "1.0-rc1", db_path=db)["version"] == "1.0-rc1.0"


def test_a_short_prerelease_still_finds_the_padded_suffix(db: Path) -> None:
    _register(db, "1.0-rc1.0")

    assert get_asset(NAME, "1.0-rc1", db_path=db)["version"] == "1.0-rc1.0"


def test_a_prompt_number_skips_a_version_spelled_another_way(db: Path) -> None:
    _register(db, "1.0.0")  # `t@1` finds this one

    record, created = register_prompt_version(prompt_id=NAME, template="hello", db_path=db)

    assert created
    assert str(record["version"]) == "2"
    assert get_asset(NAME, "1", db_path=db)["version"] == "1.0.0"
