"""Leftover registry defects: stuck approvals, lost drafts, misreported refusals, gate races."""

from __future__ import annotations

from pathlib import Path

import pytest

from novafabric.cli.suggest_register import _register_from_file, _write_single_draft
from novafabric.registry import service
from novafabric.registry.suggestion_engine import RegistrationSuggestion
from novafabric.spec.models import AssetStatus
from novafabric.spec.validator import validate_spec

_TOOL = (
    'novafabric_spec_version: "1"\nasset_type: tool\nname: t\nversion: 0.1.0\n'
    "status: development\nspec:\n  entrypoint: a\n"
)


def _suggestion(yaml: str) -> RegistrationSuggestion:
    return RegistrationSuggestion(
        asset_type="tool",
        detected_name="t",
        detected_version="0.1.0",
        confidence=1.0,
        call_count=1,
        evidence=[],
        draft_spec_yaml=yaml,
    )


def _register(tmp_path: Path) -> Path:
    spec_path = tmp_path / "t.yaml"
    spec_path.write_text(_TOOL)
    db = tmp_path / "r.db"
    service.register_asset(validate_spec(spec_path), spec_path, db_path=db)
    return db


def test_untouched_draft_is_regenerated(tmp_path: Path) -> None:
    path = _write_single_draft(_suggestion(_TOOL), tmp_path)
    _write_single_draft(_suggestion(_TOOL + "# newer\n"), tmp_path)
    assert path.read_text().endswith("# newer\n")


def test_edited_draft_is_kept(tmp_path: Path) -> None:
    path = _write_single_draft(_suggestion(_TOOL), tmp_path)
    path.write_text(path.read_text() + "# mine\n")
    _write_single_draft(_suggestion(_TOOL), tmp_path)
    assert path.read_text().endswith("# mine\n")


def test_refused_version_is_a_failure_not_a_duplicate(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    spec_path = tmp_path / "t.yaml"
    spec_path.write_text(_TOOL)

    def refuse(*args: object, **kwargs: object) -> None:
        raise service.VersionReuseError("protected label 'x' points at this version")

    monkeypatch.setattr(service, "register_asset", refuse)
    assert _register_from_file(spec_path, tmp_path / "r.db") == "failed"


def test_promotion_without_new_evaluations_is_written(tmp_path: Path) -> None:
    db = _register(tmp_path)
    moved = service.promote_asset("t", "0.1.0", AssetStatus.validated, "me", db_path=db)
    assert moved["status"] == "validated"


def test_promotion_is_refused_when_evaluations_change_under_the_gates(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db = _register(tmp_path)
    seen = iter([[], [("new",)]])
    monkeypatch.setattr(service, "_eval_evidence", lambda conn, asset_id: next(seen))
    with pytest.raises(service.InvalidLifecycleTransitionError, match="evaluations"):
        service.promote_asset("t", "0.1.0", AssetStatus.validated, "me", db_path=db)


@pytest.mark.parametrize("moved", [False, True])
def test_reopen_only_when_the_asset_did_not_move(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, moved: bool
) -> None:
    db = _register(tmp_path)
    conn = service.get_connection(db)
    asset_id = conn.execute("SELECT id FROM assets").fetchone()["id"]
    conn.close()
    reverted: list[str] = []
    monkeypatch.setattr(service, "_revert_approval", lambda d, p, a: reverted.append(p))
    service._reopen_unexecuted_approval(
        db,
        "p1",
        asset_id,
        to_status="development" if moved else "validated",
        actor="bob",
        resource_id="t@0.1.0",
        cause=RuntimeError("boom"),
    )
    assert reverted == ([] if moved else ["p1"])


def test_unexpected_promotion_error_reopens_the_approval(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import test_sod_promote as sod

    import novafabric.trust.keyring as kr

    monkeypatch.setattr(kr, "_KEYRING_DIR", tmp_path / "keyring")
    trust = sod._trust({"alice": ["proposer"], "bob": ["approver"]})
    db = tmp_path / "r.db"
    sod._register_model(db)
    sod._promote_to_validated(db)
    sod._propose(db, trust)

    def boom(*args: object, **kwargs: object) -> None:
        raise OSError("disk full")

    with monkeypatch.context() as m:
        m.setattr(service, "promote_asset", boom)
        with pytest.raises(OSError, match="disk full"):
            sod._approve(db, trust)
    assert service.get_open_proposal(sod.NAME, sod.VERSION, db_path=db) is not None
    assert sod._approve(db, trust)["verification"] == "verified"
