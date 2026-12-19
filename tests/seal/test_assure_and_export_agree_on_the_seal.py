"""``nova assure`` and ``nova export-evidence`` reach the same verdict on one seal.

Both load the signing profile through ``load_signing_profile()``, so a pinned CA applies
to each and an unusable profile stops each. They differ in one documented way: a seal made
before per-file digests is accepted by an export (and said to predate them) but is not a
pass in ``nova assure``.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from novafabric.cli.main import app

from ._x509_pki import make_pki
from .test_uncovered_evidence import (  # noqa: F401 — _isolated is an autouse fixture
    _captured,
    _isolated,
    _key,
    _seal,
    runner,
)


def _pin(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *, to: str) -> None:
    """Point ``NOVAFABRIC_SEAL_CONFIG`` at a profile pinning the CA that sealed, or another."""
    config = tmp_path / "novaseal.yaml"
    if to == "other":
        other = make_pki("other")
        (tmp_path / "other-ca.pem").write_bytes(other.root.cert_pem + other.intermediate.cert_pem)
        config = tmp_path / "other.yaml"
        config.write_text(
            f"profile: local\nkey_path: {tmp_path / 'seal.key'}\n"
            f"cert_path: {tmp_path / 'seal.crt'}\ntsa_url:\n"
            f"merkle_db: {tmp_path / 'merkle.db'}\nca_bundle: {tmp_path / 'other-ca.pem'}\n"
        )
    elif to == "unreadable":
        config = tmp_path / "unreadable.yaml"
        config.write_text("profile: [")
    elif to == "missing":
        config = tmp_path / "does-not-exist.yaml"
    monkeypatch.setenv("NOVAFABRIC_SEAL_CONFIG", str(config))


def _assure(capsule: Path) -> str:
    result = runner.invoke(app, ["assure", str(capsule), "--format", "json"])
    report = json.loads(result.stdout)
    return str(report["integrity"])


def _assure_accepts(capsule: Path, *extra: str) -> bool:
    result = runner.invoke(app, ["assure", str(capsule), "--format", "json", *extra])
    return result.exit_code == 0


def _exported(capsule: Path, tmp_path: Path, *extra: str) -> bool:
    out = tmp_path / "bundle.zip"
    argv = ["export-evidence", str(capsule), "--key", str(_key(tmp_path)), "-o", str(out), *extra]
    result = runner.invoke(app, argv)
    assert (result.exit_code == 0) == out.exists(), result.output
    return result.exit_code == 0


#: What the pinned profile does to a seal made with the CA-issued key.
#: ``pin`` None is no profile: nothing is pinned, a genuine seal is accepted.
SCENARIOS = [
    pytest.param(None, "digests_match", True, id="no-profile"),
    pytest.param("sealer", "digests_match", True, id="pinned-to-the-signing-ca"),
    pytest.param("other", "seal_invalid", False, id="pinned-to-another-ca"),
    pytest.param("unreadable", "unverifiable", False, id="profile-unreadable"),
    pytest.param("missing", "unverifiable", False, id="profile-names-a-missing-file"),
]


@pytest.mark.parametrize(("pin", "integrity", "accepted"), SCENARIOS)
def test_both_reach_the_same_verdict_with_and_without_a_pinned_ca(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    pin: str | None,
    integrity: str,
    accepted: bool,
) -> None:
    capsule = _captured(tmp_path)
    _seal(capsule, tmp_path)
    if pin is not None:
        _pin(tmp_path, monkeypatch, to=pin)
    assert _assure(capsule) == integrity
    assert _exported(capsule, tmp_path) is accepted


def test_both_refuse_a_file_edited_after_sealing(tmp_path: Path) -> None:
    capsule = _captured(tmp_path)
    _seal(capsule, tmp_path)
    with (capsule / "trace.jsonl").open("a") as handle:
        handle.write('{"span_id": "added"}\n')
    assert _assure(capsule) == "digest_mismatch"
    assert _exported(capsule, tmp_path) is False


def test_a_seal_made_before_per_file_digests_is_accepted_by_an_export_not_by_assure(
    tmp_path: Path,
) -> None:
    capsule = _captured(tmp_path)
    _seal(capsule, tmp_path, with_digests=False)
    assert _assure(capsule) == "unbound_evidence"
    assert _exported(capsule, tmp_path) is True


@pytest.mark.parametrize("strict", [False, True], ids=["plain", "strict"])
def test_both_treat_a_file_added_after_sealing_alike(tmp_path: Path, strict: bool) -> None:
    """Plain: both accept it (assure skips what it would feed; the export leaves it out).
    ``--strict``: both refuse, as ``nova verify --strict`` does."""
    capsule = _captured(tmp_path)
    _seal(capsule, tmp_path)
    (capsule / "added-after-sealing.txt").write_text("not sealed")
    flag = ("--strict",) if strict else ()
    assert _assure_accepts(capsule, *flag) is (not strict)
    assert _exported(capsule, tmp_path, *flag) is (not strict)
