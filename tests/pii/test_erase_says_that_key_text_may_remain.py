"""An erasure says when the text of the destroyed key can still be in the files of the store.

Another program that reads ``dek.db`` while the key is destroyed keeps the old page in the file.
It has to begin after the store was cleared of older copies: before that, the erasure is refused
(``test_erase_leaves_no_older_key_copy.py``).
"""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from novafabric.audit import AuditLog
from novafabric.cli.main import app
from novafabric.pii import erasure_queue as eq
from novafabric.pii.dek import DEKStore
from novafabric.pii.dek import store as store_module

FIELD = "key_text_may_remain"
SAYS = "the text of the key may still be in dek.db or dek.db-wal"


@pytest.fixture()
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    home = tmp_path / "home"
    (home / "capsules").mkdir(parents=True)
    monkeypatch.setenv("NOVAFABRIC_HOME", str(home))
    monkeypatch.setenv("NOVAFABRIC_AUDIT_LOG_PATH", str(tmp_path / "audit.jsonl"))
    monkeypatch.setenv("NOVA_PII_PEPPER", "key-text-pepper")
    monkeypatch.setenv("NOVA_AI_ACT_RETENTION_MONTHS", "0")
    return home


@pytest.fixture()
def key(home: Path) -> str:
    store = DEKStore(home / "dek.db")
    try:
        return store.get_or_create_dek("subj").dek_hex
    finally:
        store.close()


@pytest.fixture()
def readers(home: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[list[sqlite3.Connection]]:
    """Another program begins to read the store right after it was cleared, and goes on."""
    found: list[sqlite3.Connection] = []
    clear = store_module.drop_old_key_copies

    def clear_then_read(conn: sqlite3.Connection) -> None:
        clear(conn)
        conn.execute("PRAGMA busy_timeout=50")  # 30 s otherwise
        reader = sqlite3.connect(home / "dek.db", check_same_thread=False)
        reader.execute("BEGIN")
        reader.execute("SELECT count(*) FROM data_subject_deks").fetchone()
        found.append(reader)

    monkeypatch.setattr(store_module, "drop_old_key_copies", clear_then_read)
    yield found
    for reader in found:
        reader.close()


def _in_the_files(home: Path, key: str) -> bool:
    return any(key.encode() in p.read_bytes() for p in home.glob("dek.db*"))


def _audited(home: Path) -> dict[str, Any]:
    lines = (home.parent / "audit.jsonl").read_text().splitlines()
    [entry] = [e for e in map(json.loads, lines) if e["event_type"] == "erasure.request"]
    details = entry["details"]
    assert isinstance(details, dict)
    return details


def _post(home: Path, route: str) -> Any:
    from fastapi.testclient import TestClient

    from novafabric.serve.app import create_app

    token = "t" + "est-token"
    served = create_app(
        token=token, capsule_dir=home / "capsules", db_path=home / "registry.db", static_dir=None
    )
    return TestClient(served, base_url="http://localhost").post(
        f"/api/compliance/{route}", headers={"Authorization": f"Bearer {token}"},
        json={"subject_id": "subj", "capsule_ids": [], "confirmed": True},
    )  # fmt: skip


def test_the_command_says_so_and_stopping_the_reader_clears_it(
    home: Path, key: str, readers: list[sqlite3.Connection]
) -> None:
    result = CliRunner().invoke(app, ["pii", "erase", "subj"])

    assert result.exit_code == 0  # the key is destroyed
    remained = _in_the_files(home, key)
    assert remained, "the text is gone, so the test shows nothing"
    assert json.loads(result.stdout)[FIELD] is True
    assert SAYS in result.stderr
    assert _audited(home)[FIELD] is True
    shown = key in result.output or key in json.dumps(_audited(home))
    assert not shown

    [reader] = readers
    reader.close()
    remained = _in_the_files(home, key)
    assert not remained  # as the notice says


def test_an_erasure_that_left_nothing_reads_as_before(home: Path, key: str) -> None:
    """The hash of the receipt is in the audit log."""
    result = CliRunner().invoke(app, ["pii", "erase", "subj"])

    assert result.exit_code == 0
    assert set(json.loads(result.stdout)) == {
        "subject_id", "erased_at", "capsule_ids_affected", "method", "legal_basis",
        "dek_fingerprint",
    }  # fmt: skip
    assert "still be in" not in result.stderr
    assert FIELD not in _audited(home)
    remained = _in_the_files(home, key)
    assert not remained


@pytest.mark.parametrize("route", ["pii/erase", "erasure/request"])
@pytest.mark.parametrize("read", [True, False])
def test_the_routes_say_so(
    home: Path, key: str, route: str, read: bool, request: pytest.FixtureRequest
) -> None:
    if read:
        request.getfixturevalue("readers")
    answer = _post(home, route)

    assert answer.status_code == 200 and answer.json()["erased"] is True
    expected = True if read else None
    assert answer.json().get(FIELD) is expected
    receipt = answer.json().get("receipt") or answer.json()["request"]["receipt"]
    assert receipt.get(FIELD) is expected
    assert _audited(home).get(FIELD) is expected
    if route == "pii/erase":
        assert (SAYS in answer.json()["note"]) is read
    shown = key in answer.text
    assert not shown


def _ask(home: Path) -> eq.ErasureRequestRecord:
    queue = eq.ErasureQueue(home / "erasure.db")
    try:
        request = queue.create_request(subject_id="subj", capsule_ids=[])
        return eq.execute_request(queue, request, home=home, retention_months=0)
    finally:
        queue.close()


def test_the_queue_says_so_of_a_repeated_request_too(
    home: Path, key: str, readers: list[sqlite3.Connection]
) -> None:
    first, again = _ask(home), _ask(home)
    assert (first.state, again.state) == (eq.STATE_COMPLETED, eq.STATE_COMPLETED)
    assert (again.receipt or {})["kind"] == "already_erased"

    listed = CliRunner().invoke(app, ["pii", "erasure-queue", "list", "--json"])
    assert [r[FIELD] for r in json.loads(listed.stdout)["requests"]] == [True, True]
    assert '"subj"' not in listed.stdout  # nor the receipt, which names the subject

    table = CliRunner().invoke(app, ["pii", "erasure-queue", "list"])
    assert "of 2 listed request(s) may still be in dek.db" in " ".join(table.stdout.split())


def test_the_queue_list_reads_as_before_without_it(home: Path, key: str) -> None:
    assert _ask(home).state == eq.STATE_COMPLETED
    listed = CliRunner().invoke(app, ["pii", "erasure-queue", "list", "--json"])
    assert FIELD not in listed.stdout
    table = CliRunner().invoke(app, ["pii", "erasure-queue", "list"])
    assert "may still be in" not in " ".join(table.stdout.split())


@pytest.fixture()
def due_shred(home: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """One capsule of the subject, ``run-1``, and a policy that shreds its key."""
    monkeypatch.chdir(home.parent)
    policy = home / "registries" / "reg" / "retention-policy.yaml"
    policy.parent.mkdir(parents=True)
    policy.write_text(
        "version: 1\nregistry: reg\nretention_days: 0\ninclude_capture_capsules: true\n"
        "bindings:\n  - {id: all, match: {age: PT0S}, window: PT0S, action: crypto-shred}\n"
    )
    capsule = home / "capsules" / "run-1"
    capsule.mkdir()
    (capsule / "capsule.yaml").write_text(
        "run_id: run-1\ncreated_at: '2026-01-01T00:00:00+00:00'\n"
        "metadata: {pii_subject_id: subj}\n"
    )


@pytest.mark.parametrize("more", [[], ["--json"]])
@pytest.mark.parametrize("read", [True, False])
def test_a_sweep_says_so(
    home: Path, key: str, due_shred: None, read: bool, more: list[str],
    request: pytest.FixtureRequest,
) -> None:  # fmt: skip
    if read:
        request.getfixturevalue("readers")
    result = CliRunner().invoke(app, ["retention", "apply", "-r", "reg", "--yes", *more])

    assert result.exit_code == 0, result.output
    [receipt] = (home / "evidence" / "erasure").glob("*.receipt.json")
    assert json.loads(receipt.read_text()).get(FIELD) is (True if read else None)
    assert ("the key of run-1 is destroyed. Another program" in result.stderr) is read
    assert (SAYS in result.stderr) is read
    assert SAYS not in result.stdout
    assert "subj" not in result.stderr.replace("subject", "")  # the id, not the word
    shown = key in result.output
    assert not shown


def test_a_sweep_that_stops_says_so_too(
    home: Path, key: str, due_shred: None, readers: list[sqlite3.Connection],
    monkeypatch: pytest.MonkeyPatch,
) -> None:  # fmt: skip
    """The key is gone, and the audit log does not take the entry."""

    def refuse(*_: object, **__: object) -> None:
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(AuditLog, "append", refuse)
    monkeypatch.setattr(AuditLog, "append_many", refuse, raising=False)
    result = CliRunner().invoke(app, ["retention", "apply", "-r", "reg", "--yes"])
    assert result.exit_code == 1
    assert "the sweep stopped" in result.stderr
    assert SAYS in result.stderr
