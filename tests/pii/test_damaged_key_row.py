"""One row of the key store that is not UTF-8 text concerns that subject and nobody else.

SQLite refuses a whole query for one such text, and quotes it in the error: a subject's id, or
the key itself. And a row whose subject cannot be read can be the key of any subject, so a
subject without a readable key is then not known to be erased.
"""

from __future__ import annotations

import json
import logging
import sqlite3
import traceback
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from typer.testing import CliRunner, Result

from novafabric._stored_record import StoredRecordError
from novafabric.audit import AuditLog
from novafabric.cli.main import app
from novafabric.pii import erasure_queue as eq
from novafabric.pii.capture_stage import SubjectEnvelopeStage
from novafabric.pii.dek import DEKStore, dek_rows
from novafabric.pii.envelope import (
    ERASED,
    LOCKED,
    EnvelopeKeyring,
    render_value,
    seal_value,
    subject_ref,
)
from novafabric.pii.status import build_pii_status
from novafabric.retention.actions import SweepExecutor
from novafabric.retention.models import RetentionBinding, SweepItem
from novafabric.retention.sweep import HoldContext, plan_sweep

PEPPER = b"damaged-row-pepper"
COLUMNS = ["subject_id", "dek_hex"]


@pytest.fixture()
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("NOVAFABRIC_HOME", str(home))
    monkeypatch.setenv("NOVAFABRIC_AUDIT_LOG_PATH", str(tmp_path / "audit.jsonl"))
    monkeypatch.setenv("NOVA_PII_PEPPER", PEPPER.decode())
    store = DEKStore(home / "dek.db")
    for subject in ("subj-bad", "subj-good"):
        store.get_or_create_dek(subject)
    store.close()
    return home


def _damage(home: Path, column: str) -> tuple[str, ...]:
    """Put one byte that is not UTF-8 after the text; what no error may show.

    The row as it was stays in the free space of the file, as after any change with a
    SQLite that does not have ``secure_delete`` on by default.
    """
    conn = sqlite3.connect(home / "dek.db")
    conn.execute("PRAGMA secure_delete=OFF")
    [key] = conn.execute("SELECT dek_hex FROM data_subject_deks WHERE subject_id = 'subj-bad'")
    conn.execute(
        f"UPDATE data_subject_deks SET {column} = CAST(CAST({column} AS BLOB) || x'ff' AS TEXT) "
        "WHERE subject_id = 'subj-bad'"
    )
    conn.commit()
    conn.close()
    return ("subj-bad", key[0])


def _rows(home: Path) -> int:
    conn = sqlite3.connect(home / "dek.db")
    try:
        return int(conn.execute("SELECT count(*) FROM data_subject_deks").fetchone()[0])
    finally:
        conn.close()


def test_the_key_of_a_damaged_row_is_refused_without_a_word_of_it(home: Path) -> None:
    secrets = _damage(home, "dek_hex")
    store = DEKStore(home / "dek.db")
    for call in (
        lambda: store.get_dek("subj-bad"),
        lambda: store.get_or_create_dek("subj-bad"),
        lambda: store.erase_subject("subj-bad", ["run"], 0),
    ):
        with pytest.raises(StoredRecordError) as refused:
            call()
        # A server logs the whole chain of the error.
        shown = "".join(traceback.format_exception(refused.value))
        assert secrets[1] not in shown
        assert str(refused.value) == "a stored subject key cannot be read"
    store.close()
    assert _rows(home) == 2


@pytest.mark.parametrize("column", [*COLUMNS, "tenant_id", "created_at"])
def test_the_other_subjects_are_listed(
    home: Path, column: str, caplog: pytest.LogCaptureFixture
) -> None:
    secrets = _damage(home, column)
    store = DEKStore(home / "dek.db")
    with caplog.at_level(logging.DEBUG):
        records, damaged = store.read_subjects()
        listed = [r.subject_id for r in records]
        if damaged:  # nobody may take the rest for all of them
            with pytest.raises(StoredRecordError):
                store.list_subjects()
        else:
            assert store.list_subjects() == records
    store.close()
    # The list holds no key, so it does not look at one.
    assert listed == (["subj-bad", "subj-good"] if column == "dek_hex" else ["subj-good"])
    assert bool(caplog.records) is (column != "dek_hex")
    assert not any(secret in str(vars(r)) for secret in secrets for r in caplog.records)


@pytest.mark.parametrize("column", COLUMNS)
def test_a_reader_opens_the_envelopes_of_the_other_subjects(home: Path, column: str) -> None:
    store = DEKStore(home / "dek.db")
    tokens = {}
    for subject in ("subj-bad", "subj-good", "subj-gone"):
        dek = store.get_or_create_dek(subject)
        tokens[subject] = seal_value(
            "text", dek=dek, subject_ref_value=subject_ref(PEPPER, subject), run_id="run",
            field_path="f", span_index=0, entity_type="EMAIL",
        ).to_token()
    store.erase_subject("subj-gone", ["run"], 0)
    store.close()
    _damage(home, column)

    keyring = EnvelopeKeyring.from_home(home)
    shown = {
        s: render_value(t, keyring=keyring, run_id="run", field_path="f")
        for s, t in tokens.items()
    }
    keyring.close()
    assert shown == {
        "subj-good": "text",
        "subj-bad": LOCKED,
        # Any subject can be the one that cannot be read.
        "subj-gone": LOCKED if column == "subject_id" else ERASED,
    }


@pytest.mark.parametrize("column", COLUMNS)
def test_status_does_not_call_a_subject_erased_that_may_have_the_damaged_key(
    home: Path, column: str
) -> None:
    _damage(home, column)
    capsule = home / "capsules" / "run"
    capsule.mkdir(parents=True)
    entries = [
        {"field_path": "f", "detection_rule_id": "EMAIL", "legal_basis": "b",
         "subject_id_hmac": subject_ref(PEPPER, subject), "redacted_at_utc": "t"}
        for subject in ("subj-bad", "subj-good", "subj-gone")
    ]
    (capsule / "redaction_manifest.json").write_text(
        json.dumps({"capsule_id": "run", "entries": entries})
    )
    report = build_pii_status(str(capsule))
    states = {s.subject_id_hmac: s.dek_state for s in report.subjects}
    named = {s: states[subject_ref(PEPPER, s)] for s in ("subj-bad", "subj-good", "subj-gone")}
    if column == "subject_id":
        assert named == {"subj-bad": "unknown", "subj-good": "active", "subj-gone": "unknown"}
    else:
        assert named == {"subj-bad": "active", "subj-good": "active", "subj-gone": "erased"}


@pytest.mark.parametrize("column", COLUMNS)
def test_erasures_of_the_other_subjects_go_on(home: Path, column: str) -> None:
    secrets = _damage(home, column)
    result = CliRunner().invoke(app, ["pii", "erase", "subj-bad", "--retention-months", "0"])
    assert result.exit_code == 1
    assert secrets[1] not in result.output

    queue = eq.ErasureQueue(home / "erasure.db")
    bad, good = (
        eq.execute_request(
            queue, queue.create_request(subject_id=s, capsule_ids=["run"]),
            home=home, retention_months=0,
        )
        for s in ("subj-bad", "subj-good")
    )
    queue.close()
    assert (bad.state, good.state) == (eq.STATE_FAILED, eq.STATE_COMPLETED)
    assert not any(secret in json.dumps(bad.receipt) for secret in secrets)
    assert _rows(home) == 1  # the damaged row


@pytest.mark.parametrize("column", COLUMNS)
def test_a_crypto_shred_needs_to_know_the_subject_of_every_key(home: Path, column: str) -> None:
    """A damaged key is its subject's trouble. A damaged name may be that of any subject."""
    secrets = _damage(home, column)
    shred = RetentionBinding.model_validate(
        {"id": "all", "match": {"age": "PT0S"}, "window": "PT0S", "action": "crypto-shred"}
    )
    created = datetime.now(timezone.utc) - timedelta(days=1)
    items = [
        SweepItem(item_id=run, created_at=created, pii_subject_refs=[subject_ref(PEPPER, subject)])
        for run, subject in (("run-1", "subj-bad"), ("run-2", "subj-good"))
    ]
    store = DEKStore(home / "dek.db")
    keys = _rows(home)
    records = SweepExecutor(
        registry="reg", principal="test", audit_log=AuditLog(home / "audit.jsonl"), dek_store=store,
        receipt_dir=home / "receipts",
        retention_months=0, hold_check=lambda _: None, pepper=PEPPER,
    ).execute(plan_sweep(items, [shred], HoldContext()), dry_run=False)
    store.close()
    found = {r.item_id: (r.outcome.value, r.reason) for r in records}
    assert found["run-1"][0] == "error"
    assert "a stored subject key cannot be read" in str(found["run-1"][1])
    if column == "subject_id":
        assert found["run-2"] == found["run-1"] and _rows(home) == keys
    else:
        assert found["run-2"] == ("applied", None) and _rows(home) == keys - 1
    assert not any(secret in str(found) for secret in secrets)


def test_a_capture_masks_when_the_key_of_its_subject_is_damaged(
    home: Path, caplog: pytest.LogCaptureFixture
) -> None:
    secrets = _damage(home, "dek_hex")
    stage = SubjectEnvelopeStage(
        "subj-bad", pepper=PEPPER, dek_store_factory=lambda: DEKStore(home / "dek.db")
    )
    with caplog.at_level(logging.DEBUG), pytest.raises(Exception) as masked:
        stage._get_dek()
    assert type(masked.value).__name__ == "_MaskOnly"
    assert not any(secret in str(vars(r)) for secret in secrets for r in caplog.records)


def _shred(home: Path, *, by_id: bool) -> tuple[str, str | None]:
    """A sweep of the one capsule of ``subj-bad``."""
    item = SweepItem(
        item_id="run-1", created_at=datetime.now(timezone.utc) - timedelta(days=1),
        pii_subject_id="subj-bad" if by_id else None,
        pii_subject_refs=[] if by_id else [subject_ref(PEPPER, "subj-bad")],
    )
    shred = RetentionBinding.model_validate(
        {"id": "all", "match": {"age": "PT0S"}, "window": "PT0S", "action": "crypto-shred"}
    )
    store = DEKStore(home / "dek.db")
    [record] = SweepExecutor(
        registry="reg", principal="test", audit_log=AuditLog(home / "audit.jsonl"),
        dek_store=store, receipt_dir=home / "receipts", retention_months=0,
        hold_check=lambda _: None, pepper=PEPPER,
    ).execute(plan_sweep([item], [shred], HoldContext()), dry_run=False)
    store.close()
    return record.outcome.value, record.reason


def _capture_again(home: Path) -> None:
    store = DEKStore(home / "dek.db")
    store.get_or_create_dek("subj-bad")
    store.close()


@pytest.mark.parametrize("by_id", [False, True], ids=["hmac", "id"])
@pytest.mark.parametrize("column", ["subject_id", "created_at", "tenant_id"])
def test_a_capsule_is_not_called_shredded_while_a_damaged_row_may_be_its_key(
    home: Path, column: str, by_id: bool
) -> None:
    """Shredded, captured again, and then the row of the new key is damaged."""
    assert _shred(home, by_id=by_id) == ("applied", None)
    _capture_again(home)
    _damage(home, column)
    outcome, reason = _shred(home, by_id=by_id)
    assert outcome == "error" and "a stored subject key cannot be read" in str(reason)
    assert _rows(home) == 2


@pytest.mark.parametrize("by_id", [False, True], ids=["hmac", "id"])
def test_a_shred_does_not_leave_an_older_key_under_a_damaged_name(
    home: Path, by_id: bool
) -> None:
    """The name is damaged, and a capture makes a second key for the subject."""
    _damage(home, "subject_id")
    _capture_again(home)
    assert _shred(home, by_id=by_id)[0] == "error"
    assert _rows(home) == 3


def test_an_erasure_request_does_not_take_a_damaged_name_for_an_erased_key(home: Path) -> None:
    queue = eq.ErasureQueue(home / "erasure.db")

    def erase(subject: str) -> eq.ErasureRequestRecord:
        request = queue.create_request(subject_id=subject, capsule_ids=["run"])
        return eq.execute_request(queue, request, home=home, retention_months=0)

    assert erase("subj-bad").state == eq.STATE_COMPLETED
    _capture_again(home)
    secrets = _damage(home, "subject_id")
    again = erase("subj-bad")
    assert again.state == eq.STATE_FAILED and "already_erased" not in json.dumps(again.receipt)
    assert erase("subj-good").state == eq.STATE_COMPLETED  # its key was there, and is gone
    queue.close()

    result = CliRunner().invoke(app, ["pii", "erase", "subj-bad", "--retention-months", "0"])
    assert result.exit_code == 1
    assert "a stored subject key cannot be read" in result.output
    assert "already been erased" not in result.output and secrets[1] not in result.output
    assert _rows(home) == 1


def _second_key_of_bad(home: Path) -> tuple[str, ...]:
    """The first key of ``subj-bad`` has a damaged name, and a capture made another."""
    secrets = _damage(home, "subject_id")
    _capture_again(home)
    return secrets


def _last_erasure(home: Path) -> dict[str, object]:
    entries = [json.loads(line) for line in (home.parent / "audit.jsonl").read_text().splitlines()]
    details = [e["details"] for e in entries if e["event_type"] == "erasure.request"][-1]
    assert isinstance(details, dict)
    return details


def test_an_erasure_says_that_a_nameless_key_stays(home: Path) -> None:
    secrets = _second_key_of_bad(home)
    result = CliRunner().invoke(app, ["pii", "erase", "subj-bad", "--retention-months", "0"])

    assert result.exit_code == 0  # the readable key is destroyed
    assert _rows(home) == 2  # the one with the damaged name, and that of subj-good
    receipt = json.loads(result.stdout)
    assert receipt["unreadable_keys"] == 1
    assert "1 other key(s) in dek.db have a subject that cannot be read" in result.stderr
    assert "#a-key-that-cannot-be-read" in result.stderr
    assert secrets[1] not in result.output and "\\xff" not in result.output
    assert _last_erasure(home)["unreadable_keys"] == 1


@pytest.mark.parametrize("damage", [None, "dek_hex", "tenant_id"])
def test_an_erasure_without_a_nameless_key_reads_as_before(
    home: Path, damage: str | None
) -> None:
    """The other row shows whose key it is. The hash of the receipt is in the audit log."""
    if damage:
        _damage(home, damage)
    result = CliRunner().invoke(app, ["pii", "erase", "subj-good", "--retention-months", "0"])

    assert result.exit_code == 0
    assert set(json.loads(result.stdout)) == {
        "subject_id", "erased_at", "capsule_ids_affected", "method", "legal_basis",
        "dek_fingerprint",
    }
    assert "cannot be read" not in result.stderr
    assert "unreadable_keys" not in _last_erasure(home)


@pytest.mark.parametrize("route", ["pii/erase", "erasure/request"])
@pytest.mark.parametrize("nameless", [True, False])
def test_the_routes_say_that_a_nameless_key_stays(
    home: Path, route: str, nameless: bool, monkeypatch: pytest.MonkeyPatch
) -> None:
    from fastapi.testclient import TestClient

    from novafabric.serve.app import create_app

    monkeypatch.setenv("NOVA_AI_ACT_RETENTION_MONTHS", "0")
    secrets = _second_key_of_bad(home) if nameless else ("\\xff",)
    (home / "capsules").mkdir()
    token = "t" + "est-token"
    served = create_app(
        token=token, capsule_dir=home / "capsules", db_path=home / "registry.db", static_dir=None
    )
    answer = TestClient(served, base_url="http://localhost").post(
        f"/api/compliance/{route}", headers={"Authorization": f"Bearer {token}"},
        json={"subject_id": "subj-bad", "capsule_ids": [], "confirmed": True},
    )

    assert answer.status_code == 200 and answer.json()["erased"] is True
    expected = 1 if nameless else None
    assert answer.json().get("unreadable_keys") == expected
    receipt = answer.json().get("receipt") or answer.json()["request"]["receipt"]
    assert receipt.get("unreadable_keys") == expected
    assert _last_erasure(home).get("unreadable_keys") == expected
    assert secrets[-1] not in answer.text
    if route == "pii/erase":
        assert ("cannot be read" in answer.json()["note"]) is nameless


@pytest.fixture()
def due_shred(home: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """One due capsule of ``subj-good``, and a policy that shreds its key."""
    monkeypatch.chdir(home.parent)
    monkeypatch.setenv("NOVAFABRIC_CAPSULE_DIR", str(home / "capsules"))
    registry = home / "registries" / "reg"
    registry.mkdir(parents=True)
    (registry / "retention-policy.yaml").write_text(
        "version: 1\nregistry: reg\nretention_days: 0\ndeletion_mode: defensible\n"
        "include_capture_capsules: true\n"
        "bindings:\n  - {id: all, match: {age: PT0S}, window: PT0S, action: crypto-shred}\n"
    )
    capsule = home / "capsules" / "run-1"
    capsule.mkdir(parents=True)
    (capsule / "capsule.yaml").write_text(
        "run_id: run-1\ncreated_at: '2026-01-01T00:00:00+00:00'\n"
        "metadata: {pii_subject_id: subj-good}\n"
    )
    return home


def _retention(*args: str) -> tuple[int, str, dict[str, object]]:
    done = CliRunner().invoke(
        app, ["retention", args[0], "-r", "reg", "--json", *args[1:]]
    )
    assert done.stdout, done.output + repr(done.exception)
    return done.exit_code, done.stderr, json.loads(done.stdout)


PREVIEWS = [("plan",), ("apply", "--dry-run")]


@pytest.mark.parametrize("command", PREVIEWS)
@pytest.mark.parametrize("column", ["subject_id", "tenant_id", "created_at"])
def test_a_preview_names_the_row_that_stops_apply(
    due_shred: Path, command: tuple[str, ...], column: str
) -> None:
    secrets = _damage(due_shred, column)

    code, stderr, doc = _retention(*command)

    assert code == 0
    assert "1 row(s) of" in stderr and "may be keys of any subject" in stderr
    assert not any(secret in stderr + str(doc) for secret in secrets)
    assert doc["unknown_subjects"]["unreadable_keys"] == 1  # type: ignore[index]
    # And that is what apply does.
    code, stderr, doc = _retention("apply", "--yes", "--retention-months", "0")
    assert code == 1
    assert [r["outcome"] for r in doc["held"]] == ["error"]  # type: ignore[attr-defined]
    assert _rows(due_shred) == 2


@pytest.mark.parametrize("command", PREVIEWS)
def test_a_preview_names_a_damaged_key_that_stops_only_its_subject(
    due_shred: Path, command: tuple[str, ...]
) -> None:
    secrets = _damage(due_shred, "dek_hex")

    code, stderr, doc = _retention(*command)

    assert code == 0
    assert "1 key(s) in" in stderr and "are damaged" in stderr
    assert "keys of any subject" not in stderr
    assert not any(secret in stderr + str(doc) for secret in secrets)
    assert _retention("apply", "--yes", "--retention-months", "0")[0] == 0
    assert _rows(due_shred) == 1  # the key of subj-good is destroyed


@pytest.mark.parametrize("command", PREVIEWS)
def test_a_preview_of_a_whole_store_names_no_row(
    due_shred: Path, command: tuple[str, ...]
) -> None:
    code, stderr, doc = _retention(*command)
    assert code == 0 and "cannot be read" not in stderr and "damaged" not in stderr
    assert "unreadable_keys" not in str(doc)


@pytest.mark.parametrize("others", [True, False], ids=["other-keys", "no-key-left"])
def test_status_before_and_after_the_damaged_row_is_deleted(home: Path, others: bool) -> None:
    """What the operations guide says of it."""
    if not others:
        store = DEKStore(home / "dek.db")
        store.erase_subject("subj-good", [], 0)
        store.close()
    _damage(home, "subject_id")
    capsule = home / "capsules" / "run"
    capsule.mkdir(parents=True)
    entry = {
        "field_path": "f", "detection_rule_id": "EMAIL", "legal_basis": "b",
        "subject_id_hmac": subject_ref(PEPPER, "subj-bad"), "redacted_at_utc": "t",
    }
    (capsule / "redaction_manifest.json").write_text(
        json.dumps({"capsule_id": "run", "entries": [entry]})
    )

    def state() -> str:
        [subject] = build_pii_status(str(capsule)).subjects
        return subject.dek_state

    assert state() == "unknown"
    assert _delete_as_the_guide_says(home).exit_code == 0
    assert _rows(home) == int(others)
    assert state() == ("unknown" if others else "erased")


def _delete_as_the_guide_says(home: Path) -> Result:
    """Run the command of "Delete the row of an erased key" on the damaged row."""
    guide = Path(__file__).resolve().parents[2] / "docs" / "ops" / "backup-restore.md"
    section = guide.read_text(encoding="utf-8").split("#### Delete the row of an erased key\n")[1]
    commands = section.split("```bash\n")[1].split("```")[0]
    assert "nova pii dek-rows remove <row-id> --confirm" in commands
    listed = CliRunner().invoke(app, ["pii", "dek-rows", "list", "--json"])
    [row] = json.loads(listed.stdout)["rows"]
    # What the guide adds for a row that shows no subject and was never inside a window.
    return CliRunner().invoke(
        app,
        ["pii", "dek-rows", "remove", row["row_id"], "--owner-unknown",
         "--no-erasure-record", "--retention-months", "0", "--confirm"],
    )


def _files_with(home: Path, key: str) -> list[str]:
    return [p.name for p in sorted(home.glob("dek.db*")) if key.encode() in p.read_bytes()]


@pytest.mark.parametrize("reading", [False, True])
def test_the_guide_leaves_no_text_of_the_deleted_key(
    home: Path, reading: bool, monkeypatch: pytest.MonkeyPatch
) -> None:
    """With a store open beside it, as a server has. One that reads keeps the key: stop it."""
    _, key = _damage(home, "subject_id")
    monkeypatch.setattr(dek_rows, "BUSY_TIMEOUT_S", 0.1)
    server = DEKStore(home / "dek.db")
    if reading:
        server._conn.execute("BEGIN")
        server._conn.execute("SELECT count(*) FROM data_subject_deks").fetchall()
    assert _files_with(home, key)

    done = _delete_as_the_guide_says(home)

    assert done.exit_code == int(reading), done.output
    assert bool(_files_with(home, key)) is reading
    assert _rows(home) == (2 if reading else 1)
    server.close()
