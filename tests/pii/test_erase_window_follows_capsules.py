"""The Art.17(3)(b) retention window runs from the newest capsule that uses a subject's key.

The day the key was made does not say how old the data under it is: a subject first seen
long ago can have text captured a moment ago. Where the age cannot be established, the key
is kept and the receipt says why.
"""

from __future__ import annotations

import json
import os
import sqlite3
from collections.abc import Callable, Iterator
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from typer.testing import CliRunner

from novafabric.cli.main import app
from novafabric.compliance._retention import retention_ends
from novafabric.pii.dek import store as store_module
from novafabric.pii.dek import window
from novafabric.pii.dek.store import (
    DEKStore,
    ErasureDeferredReceipt,
    ErasureHeldReceipt,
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


def _after_the_first_check(
    monkeypatch: pytest.MonkeyPatch, meanwhile: Callable[[], object]
) -> None:
    """Run *meanwhile* once, when the key store is cleared: after the first look."""
    clear = store_module.drop_old_key_copies

    def clear_then(conn: sqlite3.Connection) -> None:
        clear(conn)
        monkeypatch.setattr(store_module, "drop_old_key_copies", clear)
        meanwhile()

    monkeypatch.setattr(store_module, "drop_old_key_copies", clear_then)


def _never(_: ErasureReceipt) -> None:
    raise AssertionError("asked for a key that stays")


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
    assert f"capsule run-old in {home / 'capsules'} {said}" in receipt.reason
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


@pytest.mark.parametrize(
    "folders",
    [["renamed"], ["group/run-old"], ["run-a", "run-a/sub/run-old"]],
    ids=["renamed", "grouped", "nested"],
)
def test_old_capsules_are_found_under_any_name_and_at_any_depth(
    home: Path, folders: list[str]
) -> None:
    for folder in folders:
        capsule = _capsule(home, folder, OLD)
        said = json.loads((capsule / "redaction_manifest.json").read_text())
        said["capsule_id"] = "run-old" if folder != "run-a" else "run-a"
        (capsule / "redaction_manifest.json").write_text(json.dumps(said))
    done = CliRunner().invoke(app, ["pii", "erase", SUBJECT])
    assert done.exit_code == 0, done.output
    assert "run-old" in json.loads(done.stdout)["capsule_ids_affected"]


def test_a_new_capsule_below_another_keeps_the_key(home: Path, store: DEKStore) -> None:
    _capsule(home, "run-a", OLD)
    child = _capsule(home, "run-a/sub/child", NOW)
    assert f"Capsule {child} was created at" in _deferred(store).reason


def test_a_capsule_that_arrives_deeper_down_keeps_the_key(
    home: Path, store: DEKStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    _capsule(home, "group/run-old", OLD)
    _after_the_first_check(
        monkeypatch,
        lambda: _capsule(home, "group/run-late", datetime.now(timezone.utc)),
    )
    receipt = store.erase_subject(SUBJECT, [], 6, before_destroy=_never)
    assert isinstance(receipt, ErasureDeferredReceipt)


def _bare(capsule: Path) -> Path:
    """Leave only the redaction manifest of *capsule*."""
    (capsule / "capsule.yaml").unlink()
    return capsule


@pytest.mark.parametrize(("age", "erased"), [(OLD, True), (NOW, False)], ids=["old", "new"])
@pytest.mark.parametrize("recorded", [True, False], ids=["recorded", "unrecorded"])
def test_a_manifest_among_a_capsules_own_files_is_as_old_as_the_capsule(
    home: Path, store: DEKStore, recorded: bool, age: datetime, erased: bool
) -> None:
    if not recorded:
        _without_use_record(store)
    _capsule(home, "run-a", age)
    _bare(_capsule(home, "run-a/outputs/copy", OLD))
    receipt = store.erase_subject(SUBJECT, ["run-a"], 6)
    assert isinstance(receipt, ErasureReceipt) is erased
    if isinstance(receipt, ErasureDeferredReceipt):
        assert f"Capsule run-a was created at {age.isoformat()}" in receipt.reason


def test_a_manifest_that_is_in_no_capsule_keeps_the_key(home: Path, store: DEKStore) -> None:
    _capsule(home, "run-old", OLD)
    bare = _bare(_capsule(home, "group/unfinished", OLD))
    assert f"{bare} has a redaction_manifest.json and no capsule" in _deferred(store).reason
    (bare / "redaction_manifest.json").unlink()
    assert isinstance(store.erase_subject(SUBJECT, ["run-old"], 6), ErasureReceipt)


def test_the_lost_and_found_of_a_file_system_keeps_nothing(
    home: Path, store: DEKStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    from novafabric.retention import sweep

    _capsule(home, "run-old", OLD)
    made_by_mkfs = home / "capsules" / "lost+found"
    made_by_mkfs.mkdir(mode=0)
    monkeypatch.setattr(sweep, "_ROOT_UID", os.getuid())
    monkeypatch.setattr(os.path, "ismount", lambda _: True)
    try:
        assert isinstance(store.erase_subject(SUBJECT, [], 6), ErasureReceipt)
    finally:
        made_by_mkfs.chmod(0o700)


def test_the_record_of_use_of_a_shared_key_stays_with_the_other_subject(
    home: Path, store: DEKStore
) -> None:
    store.get_or_create_dek("other@example.com")
    with store._conn:
        store._conn.execute(
            "DELETE FROM dek_last_used WHERE rowid = (SELECT max(rowid) FROM dek_last_used)"
        )
        store._conn.execute(
            "UPDATE data_subject_deks SET dek_hex = "
            "(SELECT dek_hex FROM data_subject_deks WHERE subject_id = ?)",
            (SUBJECT,),
        )
    _capsule(home, "run-old", OLD)
    assert isinstance(store.erase_subject(SUBJECT, [], 6), ErasureReceipt)
    assert store._conn.execute("SELECT count(*) FROM dek_last_used").fetchone()[0] == 1


@pytest.mark.parametrize(("age", "erased"), [(OLD, True), (NOW, False)], ids=["old", "new"])
def test_a_link_out_of_the_store_keeps_a_key_without_a_record_of_use(
    home: Path, store: DEKStore, tmp_path: Path, age: datetime, erased: bool
) -> None:
    _without_use_record(store)
    _capsule(home, "run-old", OLD)
    away = tmp_path / "other-disk"
    _capsule(home, "run-away", age, store=away)
    (home / "capsules" / "group").symlink_to(away)
    assert "is a link out of the capsule store" in _deferred(store).reason
    # Named as a store, the folder is searched.
    receipt = store.erase_subject(SUBJECT, [], 6, capsule_dirs=[home / "capsules", away])
    assert isinstance(receipt, ErasureReceipt) is erased


def test_a_link_out_of_the_store_keeps_no_key_whose_use_is_on_record(
    home: Path, store: DEKStore, tmp_path: Path
) -> None:
    _capsule(home, "run-old", OLD)
    (tmp_path / "other-disk").mkdir()
    (home / "capsules" / "group").symlink_to(tmp_path / "other-disk")
    assert isinstance(store.erase_subject(SUBJECT, [], 6), ErasureReceipt)


@pytest.mark.parametrize("damaged", [b"\x00", "unknown"], ids=["blob", "text"])
def test_the_next_use_replaces_a_damaged_record(store: DEKStore, damaged: object) -> None:
    with store._conn:
        store._conn.execute("UPDATE dek_last_used SET last_used_at = ?", (damaged,))
    store.get_or_create_dek(SUBJECT)
    used = store._conn.execute("SELECT last_used_at FROM dek_last_used").fetchone()[0]
    assert datetime.fromisoformat(used) >= NOW


def test_a_row_is_not_removed_while_its_capsule_is_new(home: Path, store: DEKStore) -> None:
    _capsule(home, "run-new", NOW)
    with store._conn:
        store._conn.execute("UPDATE data_subject_deks SET tenant_id = x'ff'")
    runner = CliRunner()
    listed = runner.invoke(app, ["pii", "dek-rows", "list", "--json"])
    [row] = json.loads(listed.stdout)["rows"]
    done = runner.invoke(
        app,
        ["pii", "dek-rows", "remove", row["row_id"], "--no-erasure-record", "--confirm"],
    )
    assert done.exit_code == 1, done.output
    assert "Capsule run-new was created at" in done.output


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
    home: Path, store: DEKStore, monkeypatch: pytest.MonkeyPatch, arrives: str
) -> None:
    def meanwhile() -> None:
        if arrives == "capsule":
            _capsule(home, "run-late", datetime.now(timezone.utc))
        else:
            other = DEKStore(home / "dek.db")
            other.get_or_create_dek(SUBJECT)
            other.close()

    _after_the_first_check(monkeypatch, meanwhile)
    receipt = store.erase_subject(SUBJECT, [], 6, before_destroy=_never)
    assert isinstance(receipt, ErasureDeferredReceipt)
    assert store.get_dek(SUBJECT) is not None
    assert store.unrecorded_erasures() == []


def _place_hold() -> None:
    from novafabric.retention.holds import place_hold

    place_hold("reg", "litigation", actor="counsel")


def test_a_hold_placed_while_the_stores_are_walked_wins(
    home: Path, store: DEKStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    _capsule(home, "run-old", OLD)
    walk = window.look_again

    def held_meanwhile(seen: window.Looked) -> window.Looked:
        _place_hold()
        return walk(seen)

    monkeypatch.setattr(window, "look_again", held_meanwhile)
    receipt = store.erase_subject(SUBJECT, [], 6, before_destroy=_never)
    assert isinstance(receipt, ErasureHeldReceipt)
    assert store.get_dek(SUBJECT) is not None


@pytest.mark.parametrize(
    ("arrives", "kept_as"),
    [("hold", ErasureHeldReceipt), ("capture", ErasureDeferredReceipt)],
)
def test_what_arrives_after_the_last_reading_of_the_holds_keeps_the_key(
    home: Path,
    store: DEKStore,
    monkeypatch: pytest.MonkeyPatch,
    arrives: str,
    kept_as: type,
) -> None:
    """While the write lock is waited for, say."""
    _capsule(home, "run-old", OLD)
    walk, read = window.look_again, store_module.active_erasure_holds
    walked: list[bool] = []

    def walk_and_note(seen: window.Looked) -> window.Looked:
        walked.append(True)
        return walk(seen)

    def read_then_arrive(*args: object, **kwargs: object) -> object:
        found = read(*args, **kwargs)  # type: ignore[arg-type]
        if walked:
            walked.clear()
            if arrives == "hold":
                _place_hold()
            else:
                other = DEKStore(home / "dek.db")
                other.get_or_create_dek(SUBJECT)
                other.close()
        return found

    monkeypatch.setattr(window, "look_again", walk_and_note)
    monkeypatch.setattr(store_module, "active_erasure_holds", read_then_arrive)
    receipt = store.erase_subject(SUBJECT, [], 6, before_destroy=lambda _: ("r1", "{}"))
    assert isinstance(receipt, kept_as)
    assert store.get_dek(SUBJECT) is not None
    assert store.unrecorded_erasures() == []


def test_the_last_checks_of_a_caller_come_after_the_walk_and_hold_up_no_capture(
    home: Path, store: DEKStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    _capsule(home, "run-old", OLD)
    walk = window.look_again
    done: list[str] = []

    def walk_and_note(seen: window.Looked) -> window.Looked:
        done.append("walk")
        return walk(seen)

    def check(_: ErasureReceipt) -> None:
        done.append("check")
        other = sqlite3.connect(home / "dek.db", timeout=0)
        try:
            other.execute("BEGIN IMMEDIATE")  # raises while the write lock is held
            other.rollback()
        finally:
            other.close()

    monkeypatch.setattr(window, "look_again", walk_and_note)
    receipt = store.erase_subject(SUBJECT, [], 6, before_destroy=check)
    assert isinstance(receipt, ErasureReceipt)
    assert done == ["walk", "check"]


@pytest.mark.parametrize("arrives", ["capsule", "capture", "hold"])
def test_what_arrives_during_the_last_checks_of_a_caller_keeps_the_key(
    home: Path, store: DEKStore, arrives: str
) -> None:
    _capsule(home, "run-old", OLD)

    def meanwhile(_: ErasureReceipt) -> tuple[str, str]:
        if arrives == "capsule":  # copied or imported: no capture asked for the key
            _capsule(home, "run-imported", datetime.now(timezone.utc))
        elif arrives == "hold":
            _place_hold()
        else:
            other = DEKStore(home / "dek.db")
            other.get_or_create_dek(SUBJECT)
            other.close()
        return "r1", "{}"

    receipt = store.erase_subject(SUBJECT, [], 6, before_destroy=meanwhile)
    kept_as = ErasureHeldReceipt if arrives == "hold" else ErasureDeferredReceipt
    assert isinstance(receipt, kept_as)
    assert store.get_dek(SUBJECT) is not None
    assert store.unrecorded_erasures() == []


def test_a_capture_after_the_last_judgement_is_seen_under_the_write_lock(
    home: Path, store: DEKStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    _capsule(home, "run-old", OLD)
    judge = window.judge

    def judge_then_capture(*args: object, **kwargs: object) -> object:
        found = judge(*args, **kwargs)  # type: ignore[arg-type]
        monkeypatch.setattr(window, "judge", judge)
        other = DEKStore(home / "dek.db")
        other.get_or_create_dek(SUBJECT)
        other.close()
        return found

    def check(_: ErasureReceipt) -> tuple[str, str]:
        monkeypatch.setattr(window, "judge", judge_then_capture)
        return "r1", "{}"

    receipt = store.erase_subject(SUBJECT, [], 6, before_destroy=check)
    assert isinstance(receipt, ErasureDeferredReceipt)
    assert store.get_dek(SUBJECT) is not None
    assert store.unrecorded_erasures() == []


@pytest.mark.parametrize(
    "damage",
    [
        lambda path: path.write_text("not json"),
        lambda path: os.mkfifo(path),
        lambda path: path.symlink_to(path.parent / "nowhere"),
    ],
    ids=["corrupt", "fifo", "link"],
)
def test_a_damaged_manifest_that_is_in_no_capsule_keeps_the_key(
    home: Path, store: DEKStore, damage: Callable[[Path], object]
) -> None:
    capsule = _capsule(home, "run-old", OLD)
    (capsule / "outputs").mkdir()
    damage(capsule / "outputs" / "redaction_manifest.json")  # the capsule's own data
    unfinished = home / "capsules" / "group" / "unfinished"
    unfinished.mkdir(parents=True)
    damage(unfinished / "redaction_manifest.json")
    said = f"the redaction_manifest.json of {unfinished} cannot be read"
    assert said in _deferred(store).reason
    (unfinished / "redaction_manifest.json").unlink()
    assert isinstance(store.erase_subject(SUBJECT, ["run-old"], 6), ErasureReceipt)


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


def _shred_policy(home: Path) -> None:
    policy = home / "registries" / "reg" / "retention-policy.yaml"
    policy.parent.mkdir(parents=True)
    policy.write_text(
        "version: 1\nregistry: reg\nretention_days: 0\ninclude_capture_capsules: true\n"
        "bindings:\n  - id: shred\n    match: {age: PT0S}\n    window: P1D\n"
        "    action: crypto-shred\n"
    )


@pytest.mark.parametrize(("age", "preview", "applied"), [
    (OLD, "dry-run", "applied"),
    (NOW - timedelta(days=30), "deferred", "deferred"),
], ids=["old", "inside-the-window"])
def test_a_preview_of_a_sweep_agrees_with_apply(
    home: Path, age: datetime, preview: str, applied: str
) -> None:
    _shred_policy(home)
    _capsule(home, "run-1", age)

    def outcomes(*command: str) -> list[str]:
        done = CliRunner().invoke(app, ["retention", *command, "-r", "reg", "--json"])
        assert done.exit_code == 0, done.output
        result = json.loads(done.stdout)
        return [r["outcome"] for r in [*result["due"], *result["held"]]]

    assert outcomes("plan") == [preview]
    assert outcomes("apply", "--dry-run") == [preview]
    assert outcomes("apply", "--yes") == [applied]


def test_status_counts_a_deferred_shred_as_one_apply_would_not_do(home: Path) -> None:
    _shred_policy(home)
    _capsule(home, "run-1", NOW - timedelta(days=30))
    done = CliRunner().invoke(app, ["retention", "status", "-r", "reg", "--json"])
    assert done.exit_code == 0, done.output
    [row] = json.loads(done.stdout)["bindings"]
    assert (row["due_now"], row["due_now_refused"]) == (1, 1)


def test_a_sweep_reads_the_stores_once_for_all_its_capsules(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from novafabric.pii.dek import window

    _shred_policy(home)
    for run_id in ("run-1", "run-2", "run-3"):
        _capsule(home, run_id, NOW - timedelta(days=30))
    reads: list[int] = []
    real = window.look

    def look(*stores: list[Path]) -> window.Looked:
        reads.append(1)
        return real(*stores)

    monkeypatch.setattr(window, "look", look)
    done = CliRunner().invoke(app, ["retention", "apply", "-r", "reg", "--yes", "--json"])
    assert done.exit_code == 0, done.output
    assert [r["outcome"] for r in json.loads(done.stdout)["held"]] == ["deferred"] * 3
    assert len(reads) == 2  # the preview before the confirmation, then the pass


def test_the_queue_shows_no_server_path_below_admin(home: Path, tmp_path: Path) -> None:
    pytest.importorskip("fastapi")
    from fastapi.testclient import TestClient

    from novafabric.serve import token_store
    from novafabric.serve.app import create_app

    capsules = tmp_path / "srv data" / "capsules"
    (_capsule(home, "run-1", OLD, store=capsules) / "capsule.yaml").write_text("run_id: [")
    admin, read = "erasure-admin-token-0123456789abcdef", "erasure-read-token-0123456789abcdef"
    api = create_app(
        token=admin, capsule_dir=capsules, db_path=tmp_path / "r.db", static_dir=None
    )
    token_store.issue("erasure-reader", read, "read")

    def headers(token: str) -> dict[str, str]:
        return {"host": "127.0.0.1:4321", "authorization": f"Bearer {token}"}

    with TestClient(api) as client:
        client.post(
            "/api/compliance/erasure/request",
            json={"subject_id": SUBJECT, "confirmed": True},
            headers=headers(admin),
        )
        full = client.get("/api/compliance/erasure/status", headers=headers(admin))
        short = client.get("/api/compliance/erasure/status", headers=headers(read))
    assert str(capsules) in full.text
    assert short.status_code == 200, short.text
    assert "capsule run-1 in capsules cannot be read" in short.text
    assert str(tmp_path) not in short.text
