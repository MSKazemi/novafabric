"""With ``NOVAFABRIC_HOME`` unset, bundles kept where earlier releases put them stay visible.

One directory is written (``seal_data_dir()``). Two older ones are read and never written:
``~/.novafabric`` (the server and the dashboard) and ``~/.local/share/novafabric`` (the command
line, which ignored ``XDG_DATA_HOME``). The expected paths are spelled out here, not taken
from the code under test.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from click.testing import Result
from typer.testing import CliRunner

from novafabric import _paths
from novafabric.cli.main import app
from novafabric.promote.bundle_store import PromoteBundleStore
from novafabric.promote.exceptions import BundleNotFoundError, DamagedBundleError

KEYS = Path(__file__).resolve().parents[1] / "fixtures" / "promote" / "keys"
CAPSULE = "cap-old-location"


@pytest.fixture
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    user = tmp_path / "user"
    user.mkdir()
    monkeypatch.setenv("HOME", str(user))
    monkeypatch.delenv("NOVAFABRIC_HOME", raising=False)
    monkeypatch.delenv("XDG_DATA_HOME", raising=False)
    return user


def _write_root(home: Path) -> Path:
    return home / ".local" / "share" / "novafabric"


def _old_server_root(home: Path) -> Path:
    return home / ".novafabric"


def _files(root: Path) -> dict[str, bytes]:
    return {
        str(p.relative_to(root)): p.read_bytes()
        for p in sorted((root / "promote").rglob("*"))
        if p.is_file()
    }


# -- which directories are read ----------------------------------------------


def test_the_old_server_directory_is_read_when_nothing_is_set(home: Path) -> None:
    assert _paths.seal_fallback_data_dirs(_write_root(home)) == (_old_server_root(home),)


def test_with_xdg_data_home_both_old_directories_are_read(
    home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "xdg"))

    assert _paths.seal_fallback_data_dirs(tmp_path / "xdg" / "novafabric") == (
        _old_server_root(home),
        _write_root(home),
    )


def test_with_novafabric_home_set_nothing_else_is_read(
    home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("NOVAFABRIC_HOME", str(tmp_path / "nova"))

    assert _paths.seal_fallback_data_dirs(tmp_path / "nova") == ()


def test_a_directory_that_is_not_the_default_reads_nothing_else(
    home: Path, tmp_path: Path
) -> None:
    assert _paths.seal_fallback_data_dirs(tmp_path / "named") == ()


# -- the store ----------------------------------------------------------------


def _store(tmp_path: Path) -> tuple[PromoteBundleStore, Path, Path]:
    new, old = tmp_path / "new", tmp_path / "old"
    return PromoteBundleStore(new, fallback_dirs=(old,)), new, old


def test_bundles_in_a_fallback_directory_are_listed_and_read(tmp_path: Path) -> None:
    store, _new, old = _store(tmp_path)
    before = PromoteBundleStore(old)
    proposal = before.put_proposal(CAPSULE, b"proposal")
    before.put_approval(CAPSULE, b"approval", proposal)
    bypass_dir = old / "promote" / CAPSULE / "bypass"
    bypass_dir.mkdir(parents=True)
    (bypass_dir / "b-1.json").write_text(
        json.dumps({"envelope": "bypass", "valid_until": "2030-01-01T00:00:00+00:00"})
    )

    assert store.list_proposals(CAPSULE) == [proposal]
    assert store.get_proposal(CAPSULE, proposal) == b"proposal"
    assert store.get_approval(CAPSULE, proposal) == b"approval"
    assert store.list_bypasses(CAPSULE) == ["b-1"]
    assert store.get_bypass(CAPSULE, "b-1") == b"bypass"
    assert store.get_bypass_valid_until(CAPSULE, "b-1") == "2030-01-01T00:00:00+00:00"


def test_both_directories_are_listed_and_a_bundle_in_both_is_listed_once(
    tmp_path: Path,
) -> None:
    store, new, old = _store(tmp_path)
    for root, names in ((new, ("a", "b")), (old, ("b", "c"))):
        folder = root / "promote" / CAPSULE / "proposal"
        folder.mkdir(parents=True)
        for name in names:
            (folder / f"{name}.json").write_text(json.dumps({"envelope": f"{root.name}-{name}"}))

    assert store.list_proposals(CAPSULE) == ["a", "b", "c"]
    assert store.get_proposal(CAPSULE, "b") == b"new-b"  # the written directory wins


def test_a_damaged_bundle_is_not_replaced_by_the_fallback_copy(tmp_path: Path) -> None:
    store, new, old = _store(tmp_path)
    for root, text in ((new, "not json"), (old, json.dumps({"envelope": "older"}))):
        folder = root / "promote" / CAPSULE / "proposal"
        folder.mkdir(parents=True)
        (folder / "p.json").write_text(text)

    with pytest.raises(DamagedBundleError):
        store.get_proposal(CAPSULE, "p")


def test_writes_go_to_one_directory_and_leave_the_fallback_alone(tmp_path: Path) -> None:
    store, new, old = _store(tmp_path)
    proposal = PromoteBundleStore(old).put_proposal(CAPSULE, b"proposal")
    before = _files(old)

    store.put_approval(CAPSULE, b"approval", proposal)
    added = store.put_proposal(CAPSULE, b"second")

    assert _files(old) == before
    assert store.approval_path(CAPSULE, proposal).is_file()
    assert (new / "promote" / CAPSULE / "proposal" / f"{added}.json").is_file()


def test_an_unsafe_id_finds_nothing_in_a_fallback(tmp_path: Path) -> None:
    store, _new, old = _store(tmp_path)
    (old / "promote").mkdir(parents=True)
    (old / "outside.json").write_text(json.dumps({"envelope": "x"}))

    assert store.list_proposals("..") == []
    with pytest.raises(BundleNotFoundError):
        store.get_proposal(CAPSULE, "../../../outside")


# -- every surface ------------------------------------------------------------


def _nova(*args: str) -> Result:
    return CliRunner().invoke(app, list(args))


def _signer(name: str) -> list[str]:
    return ["--key", str(KEYS / f"{name}.pem"), "--cert", str(KEYS / f"{name}_cert.pem")]


@pytest.fixture
def policy_db(home: Path, tmp_path: Path) -> Path:
    from _promote_capsule import make_capsule

    make_capsule(CAPSULE)
    db = tmp_path / "policy.db"
    result = _nova(
        "policy", "sign", *_signer("admin"), "--proposer-subjects", "proposer",
        "--approver-subjects", "approver", "--bypass-valid-hours", "24", "--db", str(db),
    )
    assert result.exit_code == 0, result.output
    return db


def _propose(data_dir: Path, db: Path) -> str:
    """A proposal stored in *data_dir*, as an earlier release left it."""
    result = _nova(
        "seal", "propose", CAPSULE, "--target-env", "production",
        "--justification", "Model passed evaluation and is ready for production use.",
        *_signer("proposer"), "--db", str(db), "--data-dir", str(data_dir),
    )
    assert result.exit_code == 0, result.output
    (name,) = PromoteBundleStore(data_dir).list_proposals(CAPSULE)
    return name


def _approve(proposal: str, *extra: str) -> Result:
    return CliRunner().invoke(
        app,
        [
            "seal", "approve", proposal, "--capsule-id", CAPSULE, *_signer("approver"),
            "--insecure-self-signed", *extra,
        ],
        input="y\n",
    )


def _verify(db: Path, *extra: str) -> Result:
    return _nova("seal", "verify", CAPSULE, "--db", str(db), "--insecure-self-signed", *extra)


def test_a_proposal_left_by_the_server_is_approved_and_verified_without_data_dir(
    home: Path, policy_db: Path
) -> None:
    old = _old_server_root(home)
    proposal = _propose(old, policy_db)
    before = _files(old)

    approved = _approve(proposal)
    verified = _verify(policy_db)

    assert approved.exit_code == 0, approved.output
    assert verified.exit_code == 0, verified.output
    assert _files(old) == before
    assert PromoteBundleStore(_write_root(home)).approval_path(CAPSULE, proposal).is_file()


def test_a_named_data_dir_reads_only_that_directory(
    home: Path, tmp_path: Path, policy_db: Path
) -> None:
    proposal = _propose(_old_server_root(home), policy_db)

    assert _approve(proposal, "--data-dir", str(tmp_path / "named")).exit_code == 1
    assert _verify(policy_db, "--data-dir", str(tmp_path / "named")).exit_code == 9


def test_a_bypass_left_by_the_dashboard_is_seen_by_seal_verify(
    home: Path, policy_db: Path
) -> None:
    created = _nova(
        "seal", "bypass", CAPSULE, "--reason",
        "Emergency bypass for a production incident that cannot wait for a checker.",
        *_signer("approver"), "--db", str(policy_db), "--data-dir",
        str(_old_server_root(home)),
    )
    assert created.exit_code == 0, created.output

    result = _verify(policy_db)

    assert result.exit_code == 0, result.output
    assert "bypass active" in result.output


def test_the_model_independence_export_sees_an_old_proposal(
    home: Path, policy_db: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The test signers are self-signed; without trust the export names no identity.
    monkeypatch.setenv("NOVAFABRIC_PROMOTE_INSECURE_SELF_SIGNED", "1")
    _propose(_old_server_root(home), policy_db)

    result = _nova(
        "export-model-independence", "--model", "m", "--capsule-id", CAPSULE,
        "--policy-db", str(policy_db), "--json",
    )

    assert result.exit_code == 0, result.output
    assert '"maker": "proposer"' in result.output


def test_the_server_and_the_dashboard_list_an_old_proposal(
    home: Path, tmp_path: Path, policy_db: Path
) -> None:
    pytest.importorskip("fastapi")
    pytest.importorskip("httpx")
    from fastapi.testclient import TestClient

    from novafabric.serve.app import create_app as create_dashboard
    from novafabric.server.app import create_app as create_server
    from novafabric.server.config import ServerConfig

    proposal = _propose(_old_server_root(home), policy_db)
    server = TestClient(
        create_server(ServerConfig(db_path=str(tmp_path / "server.db"), insecure_no_auth=True))
    )
    (tmp_path / "runs").mkdir()
    dashboard = TestClient(
        create_dashboard(token="t", capsule_dir=tmp_path / "runs", db_path=tmp_path / "r.db")
    )

    served = server.get(f"/v0/seal/{CAPSULE}/proposals")
    shown = dashboard.get(
        f"/api/seal/{CAPSULE}/proposals",
        headers={"host": "localhost", "Authorization": "Bearer t"},
    )

    assert [p["uuid"] for p in served.json()] == [proposal]
    assert [p["uuid"] for p in shown.json()] == [proposal]


# -- revocation across fallback directories (review F1) -----------------------
#
# Reading an older directory must not weaken any check: a bypass is still withdrawn by
# an audit abort, an approval still needs an approver the current policy names, and
# the newest proposal still governs even when it sits in the older directory.


def test_an_audit_abort_withdraws_a_bypass_left_in_the_old_directory(
    home: Path, policy_db: Path
) -> None:
    from novafabric.audit import AuditEventType, AuditLog, resolve_audit_log_path

    old = _old_server_root(home)
    created = _nova(
        "seal", "bypass", CAPSULE, "--reason",
        "Emergency bypass for a production incident that cannot wait for a checker.",
        *_signer("approver"), "--db", str(policy_db), "--data-dir", str(old),
    )
    assert created.exit_code == 0, created.output
    (bypass_uuid,) = PromoteBundleStore(old).list_bypasses(CAPSULE)
    assert "bypass active" in _verify(policy_db).output

    AuditLog(resolve_audit_log_path()).append(
        AuditEventType.SEAL_BYPASS_ABORT, "approver", CAPSULE, {"bypass_uuid": bypass_uuid}
    )

    result = _verify(policy_db)
    assert "bypass active" not in result.output, result.output


def test_an_approver_removed_from_the_policy_cannot_approve_an_old_proposal(
    home: Path, policy_db: Path
) -> None:
    proposal = _propose(_old_server_root(home), policy_db)
    assert _approve(proposal).exit_code == 0
    assert _verify(policy_db).exit_code == 0

    # A newer policy that no longer names the approver revokes the approval's authority.
    result = _nova(
        "policy", "sign", *_signer("admin"), "--proposer-subjects", "proposer",
        "--approver-subjects", "someone-else", "--bypass-valid-hours", "24",
        "--db", str(policy_db),
    )
    assert result.exit_code == 0, result.output

    verified = _verify(policy_db)
    assert verified.exit_code != 0
    output = " ".join(verified.output.split())  # the reason wraps under itself
    assert "revoked since the proposal was made" in output, verified.output


def test_a_newer_proposal_in_the_old_directory_governs(home: Path, policy_db: Path) -> None:
    import time

    old = _old_server_root(home)
    first = _propose(old, policy_db)
    assert _approve(first).exit_code == 0
    assert _verify(policy_db).exit_code == 0

    time.sleep(1.1)  # the signed timestamps are whole seconds
    second_run = _nova(
        "seal", "propose", CAPSULE, "--target-env", "production",
        "--justification", "A newer proposal that nobody has approved yet.",
        *_signer("proposer"), "--db", str(policy_db), "--data-dir", str(old),
    )
    assert second_run.exit_code == 0, second_run.output
    assert len(PromoteBundleStore(old).list_proposals(CAPSULE)) == 2

    verified = _verify(policy_db)
    assert verified.exit_code != 0, verified.output
