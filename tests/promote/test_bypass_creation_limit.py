"""``nova seal bypass`` refuses a window the latest policy would not honour."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from click.testing import Result
from typer.testing import CliRunner

from novafabric.cli.seal_propose import seal_app
from novafabric.promote.bundle_store import PromoteBundleStore
from novafabric.promote.policy_store import PolicyStore
from novafabric.promote.predicates import (
    POLICY_PAYLOAD_TYPE,
    build_policy_predicate,
    sign_promote_envelope,
    stored_bypass_limit_hours,
)

_CAPSULE = "cap-bypass-limit"
_REASON = "Emergency bypass for a production incident that cannot wait for a checker."


def _policy(hours: int) -> str:
    return json.dumps(build_policy_predicate(["proposer"], ["approver"], hours))


def _bypass(tmp_path: Path, db: Path, duration: str, key: Path, cert: Path) -> Result:
    from _promote_capsule import make_capsule

    make_capsule(_CAPSULE)
    return CliRunner().invoke(
        seal_app,
        [
            "bypass", _CAPSULE,
            "--reason", _REASON,
            "--duration", duration,
            "--key", str(key),
            "--cert", str(cert),
            "--db", str(db),
            "--data-dir", str(tmp_path),
        ],
    )


def test_a_window_over_the_policy_limit_is_refused(
    tmp_path: Path, approver_key_path: Path, approver_cert_path: Path
) -> None:
    db = tmp_path / "m.db"
    PolicyStore(db).put(_policy(1))

    result = _bypass(tmp_path, db, "2h", approver_key_path, approver_cert_path)

    assert result.exit_code == 1
    assert isinstance(result.exception, SystemExit)
    assert PromoteBundleStore(tmp_path).list_bypasses(_CAPSULE) == []


def test_a_window_at_the_policy_limit_is_created(
    tmp_path: Path, approver_key_path: Path, approver_cert_path: Path
) -> None:
    db = tmp_path / "m.db"
    PolicyStore(db).put(_policy(2))

    result = _bypass(tmp_path, db, "2h", approver_key_path, approver_cert_path)

    assert result.exit_code == 0
    assert len(PromoteBundleStore(tmp_path).list_bypasses(_CAPSULE)) == 1


def test_a_signed_policy_limits_the_window(
    tmp_path: Path,
    approver_key_path: Path,
    approver_cert_path: Path,
    admin_key_path: Path,
    admin_cert_path: Path,
) -> None:
    db = tmp_path / "m.db"
    envelope = sign_promote_envelope(
        _policy(1).encode(), POLICY_PAYLOAD_TYPE, admin_key_path, admin_cert_path
    )
    PolicyStore(db).put(envelope.decode("utf-8"))

    result = _bypass(tmp_path, db, "2h", approver_key_path, approver_cert_path)

    assert result.exit_code == 1
    assert PromoteBundleStore(tmp_path).list_bypasses(_CAPSULE) == []


def test_without_a_policy_store_the_bypass_is_created_and_none_is_made(
    tmp_path: Path, approver_key_path: Path, approver_cert_path: Path
) -> None:
    db = tmp_path / "absent.db"

    result = _bypass(tmp_path, db, "48h", approver_key_path, approver_cert_path)

    assert result.exit_code == 0
    assert not db.exists()
    assert len(PromoteBundleStore(tmp_path).list_bypasses(_CAPSULE)) == 1


def test_a_policy_store_that_is_not_a_database_does_not_stop_a_bypass(
    tmp_path: Path, approver_key_path: Path, approver_cert_path: Path
) -> None:
    db = tmp_path / "m.db"
    db.write_bytes(b"not a database, just some text that is long enough" * 4)

    result = _bypass(tmp_path, db, "2h", approver_key_path, approver_cert_path)

    assert result.exit_code == 0


@pytest.mark.parametrize(
    "stored",
    [
        "not json",
        "[]",
        "{}",
        '{"bypass_valid_duration_hours": "24"}',
        '{"bypass_valid_duration_hours": true}',
        '{"payloadType": "other", "payload": "e30="}',
        '{"payloadType": 1, "payload": 1}',
    ],
)
def test_no_limit_is_read_from_an_unusable_policy(stored: str) -> None:
    assert stored_bypass_limit_hours(stored) is None
