"""A seal recorded only in a retired log (``previous_merkle_dbs``) cannot be removed unseen.

``docs/novaseal-configuration.md`` 3.3a tells a host to start a new log and to list the old
one. Its capsules verify against the old log, so the search for a removed seal reads it too.
"""

from __future__ import annotations

import json
import shutil
import sqlite3
from contextlib import closing
from pathlib import Path

import pytest
import yaml

from novafabric.assure.integrity import check_integrity
from novafabric.compliance.export._seal_guard import (
    CapsuleSealInvalidError,
    seal_is_valid_or_refuse,
)
from novafabric.serve.seal_listing import SealListing
from novafabric.trust.novaseal.merkle import MerkleLog
from novafabric.trust.novaseal.removed_seal import (
    CONFIG_NOT_USABLE,
    LOG_NOT_CHECKED,
    LOG_NOT_READ,
    ConfiguredLog,
    removed_seal_finding_here,
    removed_seal_not_checked,
)

from .test_unusable_seal_config import (  # noqa: F401 — host is a fixture
    MARK,
    Host,
    _never_sealed,
    _nova,
    host,
)


def _retire(host: Host, *previous: str, current: Path | None = None) -> Path:  # noqa: F811
    """Move *host* to a new log and list the old one, or *previous*."""
    marker, _, body = host.config.read_text().partition("\n")
    new = current or host.log.with_name("v2.db")
    raw = yaml.safe_load(body) | {
        "merkle_db": str(new),
        "previous_merkle_dbs": list(previous) or [str(host.log)],
    }
    host.config.write_text(f"{marker}\n{yaml.safe_dump(raw)}")
    return new


def _damage(log: Path) -> None:
    with sqlite3.connect(log) as conn:
        conn.execute("DROP TRIGGER reject_leaf_update")
        conn.execute("UPDATE leaves SET entry_json = '{'")
    conn.close()


@pytest.mark.parametrize("current", ["not there yet", "holds another run"])
def test_a_removed_seal_is_found_in_a_previous_log(host: Host, current: str) -> None:  # noqa: F811
    never = _never_sealed(host)
    new = _retire(host)
    if current == "holds another run":
        with closing(MerkleLog(new)) as log:
            log.append({"run_id": "other", "capsule_id": "c", "keyid": "ab" * 32})
    assert _nova("verify", str(host.signed)).exit_code == 0

    for shared in (None, ConfiguredLog()):
        found = removed_seal_finding_here(host.stripped, shared)
        assert found is not None and "still matches what was sealed" in found
        assert removed_seal_finding_here(never, shared) is None
        assert removed_seal_not_checked(never, shared) is None
    with pytest.raises(CapsuleSealInvalidError) as caught:
        seal_is_valid_or_refuse(host.stripped)
    assert caught.value.reason == "seal_removed"
    assert seal_is_valid_or_refuse(never) is False
    assert check_integrity(host.stripped).state == "seal_invalid"
    assert check_integrity(never).state == "unsealed"
    done = _nova("assure", str(host.stripped), "--format", "json")
    assert (done.exit_code, json.loads(done.stdout)["integrity"]) == (1, "seal_invalid")
    rows = SealListing().flag([{"capsule_path": str(p)} for p in (host.stripped, never)])
    assert [bool(row.get("seal_invalid")) for row in rows] == [True, False]


def test_the_search_creates_and_changes_no_log(host: Host) -> None:  # noqa: F811
    new = _retire(host)
    before = host.log.read_bytes()
    assert removed_seal_finding_here(host.stripped)
    assert not new.exists() and host.log.read_bytes() == before


def test_a_run_sealed_again_is_compared_with_both_logs(host: Host) -> None:  # noqa: F811
    run_id = yaml.safe_load((host.stripped / "capsule.yaml").read_text())["run_id"]
    with closing(MerkleLog(_retire(host))) as log:
        entry = {"run_id": run_id, "capsule_id": "c", "keyid": "ab" * 32}
        log.append(entry | {"evidence_sha256": ["sha256:" + "0" * 64]})
    found = removed_seal_finding_here(host.stripped)
    assert found is not None and "still matches what was sealed" in found


def _says(capsule: Path, reason: str) -> None:
    for shared in (None, ConfiguredLog()):
        assert removed_seal_finding_here(capsule, shared) is None
        assert removed_seal_not_checked(capsule, shared) == reason
    done = _nova("verify", str(capsule), "--json")
    assert json.loads(done.stdout)["removed_seal_not_checked"] == reason
    assert done.exit_code == 1


def test_a_previous_log_that_cannot_be_read_is_not_checked(host: Host) -> None:  # noqa: F811
    never = _never_sealed(host)
    _retire(host)
    _damage(host.log)
    _says(never, LOG_NOT_READ)


def test_a_previous_log_in_postgres_is_not_checked(host: Host) -> None:  # noqa: F811
    never = _never_sealed(host)
    dsn = f"postgresql://nova:{MARK}@db.invalid/seals"
    _retire(host, dsn, current=host.log)
    _says(never, LOG_NOT_CHECKED)
    # The other log still answers for the runs it holds.
    assert removed_seal_finding_here(host.stripped)


def test_a_damaged_current_log_does_not_hide_the_finding(host: Host) -> None:  # noqa: F811
    never = _never_sealed(host)
    new = _retire(host)
    shutil.copy(host.log, new)
    _damage(new)
    for shared in (None, ConfiguredLog()):
        assert removed_seal_finding_here(host.stripped, shared)
    _says(never, LOG_NOT_READ)


@pytest.mark.parametrize("place", ["merkle_db", "environment"])
def test_a_listed_log_that_is_gone_is_not_checked(
    host: Host, monkeypatch: pytest.MonkeyPatch, place: str  # noqa: F811
) -> None:
    never = _never_sealed(host)
    _retire(host, str(host.log.with_name("gone.db")), current=host.log)
    if place == "environment":
        monkeypatch.setenv("NOVAFABRIC_SEAL_DB_PATH", str(host.log))
    assert removed_seal_finding_here(host.stripped)
    _says(never, CONFIG_NOT_USABLE)
    assert check_integrity(never).state == "unverifiable"


def test_a_list_reads_each_log_once(
    host: Host, monkeypatch: pytest.MonkeyPatch  # noqa: F811
) -> None:
    never = _never_sealed(host)
    with closing(MerkleLog(_retire(host))) as log:
        log.append({"run_id": "other", "capsule_id": "c", "keyid": "ab" * 32})
    reads: list[int] = []
    real = MerkleLog._entry_jsons
    monkeypatch.setattr(
        MerkleLog, "_entry_jsons", lambda self: (reads.append(1), real(self))[1]
    )
    rows = SealListing().flag([{"capsule_path": str(p)} for p in (host.stripped, never, never)])
    assert [bool(row.get("seal_invalid")) for row in rows] == [True, False, False]
    assert len(reads) == 2
