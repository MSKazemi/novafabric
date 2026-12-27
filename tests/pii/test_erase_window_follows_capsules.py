"""The Art.17(3)(b) retention window runs from the newest capsule that uses a subject's key.

The day the key was made does not say how old the data under it is: a subject first seen
long ago can have text captured a moment ago. Where the age cannot be established, the key
is kept and the receipt says why.
"""

from __future__ import annotations

import json
from collections.abc import Callable, Iterator
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from typer.testing import CliRunner

from novafabric.cli.main import app
from novafabric.compliance._retention import retention_ends
from novafabric.pii.dek.store import (
    DEKStore,
    ErasureDeferredReceipt,
    ErasureReceipt,
    read_keys_without_writing,
)
from novafabric.pii.envelope import subject_ref

SUBJECT = "s@example.com"
PEPPER = "test-pepper"
NOW = datetime.now(timezone.utc)
OLD = NOW - timedelta(days=400)


@pytest.fixture
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A home whose one key, and the last use of it, are 400 days old."""
    h = tmp_path / "home"
    (h / "capsules").mkdir(parents=True)
    cwd = tmp_path / "cwd"
    cwd.mkdir()
    monkeypatch.chdir(cwd)
    monkeypatch.setenv("NOVAFABRIC_HOME", str(h))
    monkeypatch.setenv("NOVA_PII_PEPPER", PEPPER)
    monkeypatch.setenv("NOVAFABRIC_AUDIT_LOG_PATH", str(tmp_path / "audit.jsonl"))
    for name in ("NOVAFABRIC_CAPSULE_DIR", "NOVA_AI_ACT_RETENTION_MONTHS"):
        monkeypatch.delenv(name, raising=False)
    store = DEKStore(h / "dek.db")
    store.get_or_create_dek(SUBJECT)
    with store._conn:
        store._conn.execute("UPDATE data_subject_deks SET created_at = ?", (OLD.isoformat(),))
        store._conn.execute("UPDATE dek_last_used SET last_used_at = ?", (OLD.isoformat(),))
    store.close()
    return h


@pytest.fixture
def store(home: Path) -> Iterator[DEKStore]:
    deks = DEKStore(home / "dek.db")
    yield deks
    deks.close()


def _capsule(
    home: Path, run_id: str, created: datetime | None, *, subject: str = SUBJECT,
    store: Path | None = None,
) -> Path:
    capsule = (store or home / "capsules") / run_id
    capsule.mkdir(parents=True)
    dated = "" if created is None else f"created_at: '{created.isoformat()}'\n"
    (capsule / "capsule.yaml").write_text(f"run_id: {run_id}\n{dated}")
    entry = {"protection": "envelope", "subject_id_hmac": subject_ref(PEPPER.encode(), subject)}
    (capsule / "redaction_manifest.json").write_text(
        json.dumps({"capsule_id": run_id, "entries": [entry]})
    )
    return capsule


def _without_use_record(store: DEKStore) -> None:
    """A key of a release that recorded no use."""
    with store._conn:
        store._conn.execute("DELETE FROM dek_last_used")


def _deferred(store: DEKStore, *ids: str, months: int = 6) -> ErasureDeferredReceipt:
    receipt = store.erase_subject(SUBJECT, list(ids), months)
    assert isinstance(receipt, ErasureDeferredReceipt), receipt
    assert store.get_dek(SUBJECT) is not None
    return receipt


def test_old_capsules_let_the_key_go_with_the_record_of_its_use(
    home: Path, store: DEKStore
) -> None:
    _capsule(home, "run-old", OLD)
    receipt = store.erase_subject(SUBJECT, ["run-old"], 6)
    assert isinstance(receipt, ErasureReceipt)
    assert store.get_dek(SUBJECT) is None
    assert store._conn.execute("SELECT count(*) FROM dek_last_used").fetchone()[0] == 0


def test_a_new_capsule_keeps_an_old_key_and_the_receipt_names_its_date(
    home: Path, store: DEKStore
) -> None:
    _capsule(home, "run-old", OLD)
    new = NOW - timedelta(days=1)
    _capsule(home, "run-new", new)
    receipt = _deferred(store)
    assert receipt.earliest_erasure_at == retention_ends(new, 6)
    assert f"Capsule run-new was created at {new.isoformat()}" in receipt.reason
    assert OLD.isoformat() not in receipt.reason


def test_the_use_of_the_key_counts_for_a_capsule_stored_elsewhere(
    home: Path, store: DEKStore, tmp_path: Path
) -> None:
    _capsule(home, "run-away", OLD, store=tmp_path / "elsewhere")
    store.get_or_create_dek(SUBJECT)  # what a capture does
    assert "last used to encrypt" in _deferred(store).reason


def test_a_new_capsule_of_another_subject_keeps_nothing(home: Path, store: DEKStore) -> None:
    store.get_or_create_dek("other@example.com")
    _capsule(home, "run-other", NOW, subject="other@example.com")
    assert isinstance(store.erase_subject(SUBJECT, [], 6), ErasureReceipt)


@pytest.mark.parametrize(
    ("damage", "said"),
    [
        (lambda c: (c / "capsule.yaml").write_text("run_id: ["), "cannot be read"),
        (lambda c: (c / "capsule.yaml").write_text("run_id: run-old\n"), "cannot be read"),
        (lambda c: (c / "capsule.yaml").unlink(), "cannot be read"),
    ],
    ids=["unreadable", "no-timestamp", "no-manifest"],
)
def test_a_capsule_of_unknown_age_keeps_the_key(
    home: Path, store: DEKStore, damage: Callable[[Path], object], said: str
) -> None:
    damage(_capsule(home, "run-old", OLD))
    receipt = _deferred(store)
    assert f"capsule run-old {said}" in receipt.reason
    assert receipt.earliest_erasure_at > NOW


def test_a_listed_capsule_that_is_not_there_keeps_the_key(store: DEKStore) -> None:
    assert "capsule gone is not in a capsule store" in _deferred(store, "gone").reason


def test_a_date_in_the_future_keeps_the_key(home: Path, store: DEKStore) -> None:
    ahead = NOW + timedelta(days=900)
    _capsule(home, "run-ahead", ahead)
    receipt = _deferred(store)
    assert "a date in the future" in receipt.reason
    assert receipt.earliest_erasure_at == retention_ends(ahead, 6)


def test_a_record_of_use_that_cannot_be_read_keeps_the_key(store: DEKStore) -> None:
    with store._conn:
        store._conn.execute("UPDATE dek_last_used SET last_used_at = 'unknown'")
    assert "last used cannot be read" in _deferred(store).reason


@pytest.mark.parametrize(("age", "erased"), [(OLD, True), (NOW, False)], ids=["old", "new"])
def test_a_key_without_a_record_of_use_goes_by_its_capsules(
    home: Path, store: DEKStore, age: datetime, erased: bool
) -> None:
    _without_use_record(store)
    _capsule(home, "run-1", age)
    receipt = store.erase_subject(SUBJECT, [], 6)
    assert isinstance(receipt, ErasureReceipt) is erased


def test_a_key_without_a_record_of_use_or_a_capsule_is_kept(store: DEKStore) -> None:
    _without_use_record(store)
    assert "no capsule that uses the key was found" in _deferred(store).reason


def test_without_the_pepper_an_old_key_without_a_record_of_use_is_kept(
    home: Path, store: DEKStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    _without_use_record(store)
    _capsule(home, "run-old", OLD)
    monkeypatch.delenv("NOVA_PII_PEPPER")
    assert "NOVA_PII_PEPPER is not set" in _deferred(store).reason


def test_no_window_asks_nothing(home: Path, store: DEKStore) -> None:
    _capsule(home, "run-new", NOW)
    assert isinstance(store.erase_subject(SUBJECT, ["gone"], 0), ErasureReceipt)


@pytest.mark.parametrize("arrives", ["capsule", "capture"])
def test_what_arrives_after_the_first_check_keeps_the_key(
    home: Path, store: DEKStore, arrives: str
) -> None:
    def meanwhile(_: ErasureReceipt) -> tuple[str, str]:
        if arrives == "capsule":
            _capsule(home, "run-late", datetime.now(timezone.utc))
        else:
            other = DEKStore(home / "dek.db")
            other.get_or_create_dek(SUBJECT)
            other.close()
        return "note-1", "{}"

    receipt = store.erase_subject(SUBJECT, [], 6, before_destroy=meanwhile)
    assert isinstance(receipt, ErasureDeferredReceipt)
    assert store.get_dek(SUBJECT) is not None
    assert store.unrecorded_erasures() == []


def test_the_keys_of_a_preview_carry_their_last_use(home: Path) -> None:
    [key] = read_keys_without_writing(home / "dek.db")
    assert key.last_used_at == OLD


def test_the_command_says_why(home: Path) -> None:
    _capsule(home, "run-new", NOW)
    done = CliRunner().invoke(app, ["pii", "erase", SUBJECT])
    assert done.exit_code == 0, done.output
    receipt = json.loads(done.stdout)
    assert "Capsule run-new was created at" in receipt["reason"]
    assert "Capsule run-new was created at" in done.stderr


@pytest.mark.parametrize("route", ["pii/erase", "erasure/request"])
def test_the_routes_defer_for_the_same_reason(home: Path, tmp_path: Path, route: str) -> None:
    pytest.importorskip("fastapi")
    from fastapi.testclient import TestClient

    from novafabric.serve.app import create_app

    _capsule(home, "run-new", NOW)
    token = "erasure-window-token-0123456789abcdef"
    api = create_app(
        token=token, capsule_dir=home / "capsules", db_path=tmp_path / "r.db", static_dir=None
    )
    body: dict[str, object] = {"subject_id": SUBJECT}
    if route == "erasure/request":
        body["confirmed"] = True
    with TestClient(api) as client:
        answer = client.post(
            f"/api/compliance/{route}",
            json=body,
            headers={"host": "127.0.0.1:4321", "authorization": f"Bearer {token}"},
        )
    assert answer.status_code == 200, answer.text
    assert answer.json()["erased"] is False
    found = answer.json()
    receipt = found["receipt"] if route == "pii/erase" else found["request"]["receipt"]
    assert "Capsule run-new was created at" in receipt["reason"]


@pytest.mark.parametrize(("age", "preview", "applied"), [
    (OLD, "dry-run", "applied"),
    (NOW - timedelta(days=30), "deferred", "deferred"),
], ids=["old", "inside-the-window"])
def test_a_preview_of_a_sweep_agrees_with_apply(
    home: Path, age: datetime, preview: str, applied: str
) -> None:
    policy = home / "registries" / "reg" / "retention-policy.yaml"
    policy.parent.mkdir(parents=True)
    policy.write_text(
        "version: 1\nregistry: reg\nretention_days: 0\ninclude_capture_capsules: true\n"
        "bindings:\n  - id: shred\n    match: {age: PT0S}\n    window: P1D\n"
        "    action: crypto-shred\n"
    )
    _capsule(home, "run-1", age)

    def outcomes(*command: str) -> list[str]:
        done = CliRunner().invoke(app, ["retention", *command, "-r", "reg", "--json"])
        assert done.exit_code == 0, done.output
        result = json.loads(done.stdout)
        return [r["outcome"] for r in [*result["due"], *result["held"]]]

    assert outcomes("plan") == [preview]
    assert outcomes("apply", "--dry-run") == [preview]
    assert outcomes("apply", "--yes") == [applied]
