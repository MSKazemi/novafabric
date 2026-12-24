"""What was not searched for a removed seal is said: by ``nova verify``, ``nova assure`` and the
exports, also when a misspelt key may name a log that nobody reads."""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path

import pytest
import yaml

from novafabric._export_refusal import collect_export_notes
from novafabric.assure.integrity import check_integrity
from novafabric.compliance.export._seal_guard import seal_is_valid_or_refuse
from novafabric.trust.novaseal.config import _warn_unknown_keys
from novafabric.trust.novaseal.merkle import MerkleLog
from novafabric.trust.novaseal.removed_seal import (
    CONFIG_NOT_USABLE,
    LOG_NOT_CHECKED,
    LOG_NOT_READ,
    ConfiguredLog,
    removed_seal_not_checked,
)

from .test_unusable_seal_config import (  # noqa: F401 — host is a fixture
    MARK,
    Host,
    _misspell,
    _never_sealed,
    _nova,
    host,
)


def _add(host: Host, **keys: object) -> None:  # noqa: F811
    marker, _, body = host.config.read_text().partition("\n")
    host.config.write_text(f"{marker}\n{yaml.safe_dump(yaml.safe_load(body) | keys)}")


def _not_checked(capsule: Path) -> None:
    for shared in (None, ConfiguredLog()):
        assert removed_seal_not_checked(capsule, shared) == CONFIG_NOT_USABLE
    done = _nova("verify", str(capsule), "--json")
    assert json.loads(done.stdout)["removed_seal_not_checked"] == CONFIG_NOT_USABLE
    done = _nova("assure", str(capsule), "--format", "json")
    assert (done.exit_code, json.loads(done.stdout)["integrity"]) == (1, "unverifiable")


@pytest.mark.parametrize(
    "key",
    [
        "previous_merkle_db", "previous_merkel_dbs", "old_seal_logs", "merkle_path", "db_path",
        "merkel_path", "merklepath", "sqlite_path", "tree_path", "ledger_path", "catalog_path",
    ],
)
def test_a_misspelt_list_of_previous_logs_is_not_checked(host: Host, key: str) -> None:  # noqa: F811
    never = _never_sealed(host)
    _add(host, merkle_db=str(host.log.with_name("v2.db")), **{key: [str(host.log)]})
    for capsule in (host.stripped, never):
        _not_checked(capsule)


def test_a_misspelt_log_beside_the_variable_is_not_checked(
    host: Host, monkeypatch: pytest.MonkeyPatch  # noqa: F811
) -> None:
    never = _never_sealed(host)
    _misspell(host)
    monkeypatch.setenv("NOVAFABRIC_SEAL_DB_PATH", str(host.log.with_name("other.db")))
    for capsule in (host.stripped, never):
        _not_checked(capsule)
    # What the named log does hold is still a finding.
    monkeypatch.setenv("NOVAFABRIC_SEAL_DB_PATH", str(host.log))
    assert check_integrity(host.stripped).state == "seal_invalid"


@pytest.mark.parametrize("place", ["merkle_db", "environment"])
def test_any_other_unknown_key_is_not_checked_too(
    host: Host, monkeypatch: pytest.MonkeyPatch, place: str  # noqa: F811
) -> None:
    """Which key was meant is a guess, and the exports refuse for every one of them."""
    never = _never_sealed(host)
    _add(host, crl_strct=True, tsa_ulr="")
    if place == "environment":
        monkeypatch.setenv("NOVAFABRIC_SEAL_DB_PATH", str(host.log))
    _not_checked(never)
    assert check_integrity(host.stripped).state == "seal_invalid"  # the named log is searched
    assert "Not checked" not in _nova("verify", str(host.signed)).output


def _notes(*capsules: Path) -> list[str]:
    with collect_export_notes() as notes:
        for capsule in capsules:
            assert seal_is_valid_or_refuse(capsule) is False
    return notes


@pytest.mark.parametrize("variable", [False, True], ids=["default-log", "log-in-the-variable"])
@pytest.mark.parametrize(
    "command", [["verify"], ["verify", "--json"], ["assure", "--format", "json"]], ids=" ".join
)
def test_the_unknown_key_is_named_once(
    host: Host, monkeypatch: pytest.MonkeyPatch, command: list[str], variable: bool  # noqa: F811
) -> None:
    never = _never_sealed(host)
    if variable:
        monkeypatch.setenv("NOVAFABRIC_SEAL_DB_PATH", str(host.log))
    name, *options = command
    _warn_unknown_keys.cache_clear()
    assert "unknown key" not in _nova(name, str(never), *options).stderr
    _add(host, note="hello")
    done = _nova(name, str(never), *options)
    assert done.exit_code == 1
    assert done.stderr.count(f"unknown key in {host.config}: 'note'") == 1
    assert "hello" not in done.output
    if options:
        json.loads(done.stdout)  # the warning is not in the answer


def test_an_export_says_that_a_postgres_log_was_not_checked(
    host: Host, tmp_path: Path  # noqa: F811
) -> None:
    never = _never_sealed(host)
    assert _notes(never) == []
    _add(host, merkle_db=f"postgresql://nova:{MARK}@db.invalid/seals")
    # Once for all of them: the reason is the host's, not the capsule's.
    [note] = _notes(host.stripped, never)
    assert LOG_NOT_CHECKED in note
    done = _nova("export", str(never), "--html", "--output", str(tmp_path / "run.html"))
    assert done.exit_code == 0, done.output
    assert " ".join(done.stderr.split()).count(LOG_NOT_CHECKED) == 1


def test_an_export_says_that_a_log_could_not_be_read(host: Host) -> None:  # noqa: F811
    never = _never_sealed(host)
    with sqlite3.connect(host.log) as conn:
        conn.execute("DROP TRIGGER reject_leaf_update")
        conn.execute("UPDATE leaves SET entry_json = '{'")
    conn.close()
    [note] = _notes(never)
    assert LOG_NOT_READ in note


def test_no_note_for_a_sealed_capsule_a_host_without_a_log_or_a_folder(
    host: Host, tmp_path: Path  # noqa: F811
) -> None:
    assert _notes(tmp_path / "runs") == []  # holds capsules, is none
    with collect_export_notes() as notes:
        assert seal_is_valid_or_refuse(host.signed) is True
    assert notes == []
    host.config.unlink()
    assert _notes(host.stripped) == []


def test_the_note_reads_the_log_no_second_time(
    host: Host, monkeypatch: pytest.MonkeyPatch  # noqa: F811
) -> None:
    never = _never_sealed(host)
    reads: list[int] = []
    real = MerkleLog._entry_jsons
    monkeypatch.setattr(
        MerkleLog, "_entry_jsons", lambda self: (reads.append(1), real(self))[1]
    )
    assert _notes(never) == []
    assert len(reads) == 1
