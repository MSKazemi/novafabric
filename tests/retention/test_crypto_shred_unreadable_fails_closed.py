"""Crypto-shred fails closed when a capsule's bookkeeping cannot be read.

Two fail-open paths in ``nova retention apply``'s crypto-shred, fixed together:

A. A ``--pii-subject`` capsule whose ``redaction_manifest.json`` is present but
   unusable (torn JSON, a planted link, over-size) was read as "names no subject":
   the item was recorded ``applied`` / ``no_dek`` while the subject's DEK stayed
   live — evidence of an erasure that never happened. It is now ``skipped`` with
   reason ``redaction_manifest_unreadable``; nothing is destroyed or claimed.

B. A capsule whose manifest could not be read was dropped from the inventory, and a
   sibling with unreadable bookkeeping showed no subject, so the retained-sibling
   check (review compliance-privacy-08) could not see them: a key shared with a
   WORM-locked or held capsule could be destroyed. A crypto-shred is now refused
   (``skipped``, ``inventory_incomplete: <capsules>``) while the inventory holds a
   capsule whose subjects are unknown.

A truly absent ``redaction_manifest.json`` and a healthy inventory behave as before.
"""

from __future__ import annotations

import json
import os
from collections.abc import Callable
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
import yaml
from typer.testing import CliRunner

from novafabric.audit import AuditLog
from novafabric.cli.main import app
from novafabric.pii.capture_stage import SubjectEnvelopeStage
from novafabric.pii.dek import DEKStore
from novafabric.pii.envelope import subject_ref
from novafabric.retention import sweep as sweep_mod
from novafabric.retention.actions import SweepExecutor
from novafabric.retention.models import RetentionBinding, SweepOutcome
from novafabric.retention.sweep import (
    CapsuleInventory,
    HoldContext,
    enumerate_capsules,
    plan_sweep,
    scan_capsules,
)

NOW = datetime(2026, 7, 1, tzinfo=timezone.utc)
OLD = NOW - timedelta(days=400)
PEPPER = b"retention-test-pepper"
SUBJECT = "alice"
UNREADABLE = "redaction_manifest_unreadable"

_ALL = RetentionBinding.model_validate(
    {"id": "all", "match": {"age": "P30D"}, "window": "P90D", "action": "crypto-shred"}
)
_DEV_ONLY = RetentionBinding.model_validate({
    "id": "dev", "match": {"age": "P30D", "deployment_environment": "dev"},
    "window": "P90D", "action": "crypto-shred",
})
runner = CliRunner()


def _manifest_text(run_id: str, refs: list[str]) -> str:
    entries = [
        {"field_path": "outputs/stdout.txt", "detection_rule_id": "EMAIL",
         "legal_basis": "operator_declared_compliance", "subject_id_hmac": ref,
         "redacted_at_utc": OLD.isoformat(), "protection": "envelope"}
        for ref in refs
    ]
    return json.dumps({"capsule_id": run_id, "entries": entries})


def capture_shaped(capsules: Path, run_id: str, refs: list[str] | None, env: str = "dev") -> Path:
    """A capsule as ``nova capture --pii-subject`` leaves it; ``refs=None`` writes no
    ``redaction_manifest.json`` at all."""
    d = capsules / run_id
    d.mkdir(parents=True)
    (d / "capsule.yaml").write_text(yaml.dump({
        "run_id": run_id, "created_at": OLD.isoformat(), "deployment_environment": env,
    }))
    if refs is not None:
        (d / "redaction_manifest.json").write_text(_manifest_text(run_id, refs))
    return d


def _store(tmp_path: Path) -> DEKStore:
    store = DEKStore(tmp_path / "dek.db")
    store.get_or_create_dek(SUBJECT)
    return store


def _executor(tmp_path: Path, store: DEKStore) -> SweepExecutor:
    return SweepExecutor(
        registry="reg", principal="test", audit_log=AuditLog(tmp_path / "audit.jsonl"),
        dek_store=store, receipt_dir=tmp_path / "receipts", retention_months=0,
        hold_check=lambda _: None, pepper=PEPPER,
    )


def _sweep(
    tmp_path: Path, store: DEKStore, binding: RetentionBinding = _ALL
) -> dict[str, tuple[SweepOutcome, str | None]]:
    """Plan + apply exactly as ``nova retention apply`` wires it (full inventory)."""
    inventory = scan_capsules(tmp_path / "capsules")
    plan = plan_sweep(inventory.items, [binding], HoldContext(), now=NOW)
    records = _executor(tmp_path, store).execute(
        plan,
        dry_run=False,
        inventory=inventory.items,
        unreadable=[u.name for u in inventory.unreadable],
    )
    return {r.item_id: (r.outcome, r.reason) for r in records}


def _audit_reasons(tmp_path: Path) -> list[tuple[str, str | None]]:
    lines = (tmp_path / "audit.jsonl").read_text().splitlines()
    details = [json.loads(line)["details"] for line in lines if line.strip()]
    return [(d["outcome"], d.get("reason")) for d in details]


# ---------------------------------------------------------------------------
# A. The capsule's own redaction_manifest.json is present but unusable
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "content",
    [
        b'{"capsule_id": "01RUN", "entries": [{"subject_id_hmac": ',  # torn write
        b"not json at all",
        b"[]",  # JSON, but not an object
        b'{"entries": "sha256:abc"}',  # entries not a list
        b"\xff\xfe\x00garbage",  # not UTF-8
        b"{}",  # no entries at all: the capture writes the file only with some
        b'{"entries": null}',
        b'{"entries": ["sha256:abc"]}',  # an entry that is not an object
        b'{"entries": [{"protection": "envelope"}]}',  # a key was used; whose?
        b'{"entries": [{"protection": "envelope", "subject_id_hmac": ""}]}',
        b'{"entries": [{"protection": "envelope", "subject_id_hmac": 7}]}',
        b'{"entries": [{}]}',  # nothing says that no key was used
        b'{"entries": [{"protection": "mask"}, {}]}',
        b'{"entries": [{"protection": null}]}',
        b'{"entries": [{"protection": ""}]}',
        b'{"entries": [{"protection": "envelope-v2"}]}',
    ],
    ids=["torn", "not-json", "not-object", "entries-not-list", "not-utf8", "no-entries",
         "null-entries", "entry-not-object", "no-hmac", "empty-hmac", "hmac-not-text",
         "empty-entry", "empty-entry-after-mask", "null-protection", "empty-protection",
         "unknown-protection"],
)
def test_a_corrupt_redaction_manifest_is_skipped_and_the_dek_survives(
    tmp_path: Path, content: bytes
) -> None:
    store = _store(tmp_path)
    d = capture_shaped(tmp_path / "capsules", "01RUN", [subject_ref(PEPPER, SUBJECT)])
    (d / "redaction_manifest.json").write_bytes(content)

    [item] = enumerate_capsules(tmp_path / "capsules")
    assert item.redaction_manifest_error is not None
    assert item.pii_subject_refs == []

    records = _sweep(tmp_path, store)
    assert records == {"01RUN": (SweepOutcome.SKIPPED, UNREADABLE)}
    assert store.get_dek(SUBJECT) is not None, "the subject's DEK was destroyed"
    assert not (tmp_path / "receipts").exists(), "an erasure receipt was written"
    assert _audit_reasons(tmp_path) == [("skipped", UNREADABLE)]


def test_a_linked_redaction_manifest_is_skipped_and_the_dek_survives(tmp_path: Path) -> None:
    """A link is never followed — and never read as 'this capsule names no subject'."""
    store = _store(tmp_path)
    d = capture_shaped(tmp_path / "capsules", "01RUN", None)
    planted = tmp_path / "elsewhere.json"
    planted.write_text(_manifest_text("01RUN", [subject_ref(PEPPER, SUBJECT)]))
    (d / "redaction_manifest.json").symlink_to(planted)

    records = _sweep(tmp_path, store)
    assert records == {"01RUN": (SweepOutcome.SKIPPED, UNREADABLE)}
    assert store.get_dek(SUBJECT) is not None


def test_a_dangling_linked_redaction_manifest_is_not_absent(tmp_path: Path) -> None:
    store = _store(tmp_path)
    d = capture_shaped(tmp_path / "capsules", "01RUN", None)
    (d / "redaction_manifest.json").symlink_to(tmp_path / "does-not-exist.json")

    records = _sweep(tmp_path, store)
    assert records == {"01RUN": (SweepOutcome.SKIPPED, UNREADABLE)}
    assert store.get_dek(SUBJECT) is not None


def test_an_oversize_redaction_manifest_is_skipped_and_the_dek_survives(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    store = _store(tmp_path)
    d = capture_shaped(tmp_path / "capsules", "01RUN", [subject_ref(PEPPER, SUBJECT)])
    # Valid JSON padded past the bound; capsule.yaml (~100 bytes) stays under it.
    limit = 4096
    assert (d / "capsule.yaml").stat().st_size < limit
    manifest = d / "redaction_manifest.json"
    manifest.write_text(manifest.read_text() + " " * (2 * limit))
    monkeypatch.setattr(sweep_mod, "MAX_SWEEP_FILE_BYTES", limit)

    records = _sweep(tmp_path, store)
    assert records == {"01RUN": (SweepOutcome.SKIPPED, UNREADABLE)}
    assert store.get_dek(SUBJECT) is not None


def test_an_unreadable_redaction_manifest_wins_over_a_named_subject(tmp_path: Path) -> None:
    """``metadata.pii_subject_id`` names one subject; the torn bookkeeping may name more."""
    store = _store(tmp_path)
    run = tmp_path / "capsules" / "01RUN"
    run.mkdir(parents=True)
    (run / "capsule.json").write_text(json.dumps({
        "run_id": "01RUN", "created_at": OLD.isoformat(),
        "metadata": {"pii_subject_id": SUBJECT},
    }))
    (run / "redaction_manifest.json").write_text("{torn")

    records = _sweep(tmp_path, store)
    assert records == {"01RUN": (SweepOutcome.SKIPPED, UNREADABLE)}
    assert store.get_dek(SUBJECT) is not None


def test_a_truly_absent_redaction_manifest_is_unchanged(tmp_path: Path) -> None:
    """No bookkeeping at all = no subject: ``applied`` / ``no_dek``, no key touched."""
    store = _store(tmp_path)
    capture_shaped(tmp_path / "capsules", "01RUN", None)

    [item] = enumerate_capsules(tmp_path / "capsules")
    assert (item.pii_subject_refs, item.redaction_manifest_error) == ([], None)

    records = _sweep(tmp_path, store)
    assert records == {"01RUN": (SweepOutcome.APPLIED, "no_dek")}
    assert store.get_dek(SUBJECT) is not None
    assert not (tmp_path / "receipts").exists()


def test_a_readable_redaction_manifest_with_no_entries_is_unchanged(tmp_path: Path) -> None:
    store = _store(tmp_path)
    capture_shaped(tmp_path / "capsules", "01RUN", [])

    [item] = enumerate_capsules(tmp_path / "capsules")
    assert item.redaction_manifest_error is None
    assert _sweep(tmp_path, store) == {"01RUN": (SweepOutcome.APPLIED, "no_dek")}
    assert store.get_dek(SUBJECT) is not None


# ---------------------------------------------------------------------------
# B. The inventory holds a capsule whose subjects are unknown
# ---------------------------------------------------------------------------


def test_a_sibling_with_a_corrupt_capsule_manifest_blocks_the_shred(tmp_path: Path) -> None:
    store = _store(tmp_path)
    ref = subject_ref(PEPPER, SUBJECT)
    capture_shaped(tmp_path / "capsules", "run-dev", [ref])
    prod = capture_shaped(tmp_path / "capsules", "run-prod", [ref], env="production")
    (prod / "capsule.yaml").write_text("run_id: run-prod\ncreated_at: [unterminated\n")

    inventory = scan_capsules(tmp_path / "capsules")
    assert [i.item_id for i in inventory.items] == ["run-dev"]
    assert [u.name for u in inventory.unreadable] == ["run-prod"]
    # enumerate_capsules keeps its contract: readable capsules only.
    assert [i.item_id for i in enumerate_capsules(tmp_path / "capsules")] == ["run-dev"]

    records = _sweep(tmp_path, store)
    outcome, reason = records["run-dev"]
    assert outcome is SweepOutcome.SKIPPED
    assert reason is not None and reason.startswith("inventory_incomplete")
    assert "run-prod" in reason, "the refusal does not name the unreadable capsule"
    assert "run-prod" not in records, "an unreadable capsule was acted on"
    assert store.get_dek(SUBJECT) is not None, "a key shared with an unreadable capsule died"


def test_a_sibling_with_a_corrupt_capsule_json_blocks_the_shred(tmp_path: Path) -> None:
    store = _store(tmp_path)
    ref = subject_ref(PEPPER, SUBJECT)
    capture_shaped(tmp_path / "capsules", "run-dev", [ref])
    other = tmp_path / "capsules" / "run-legacy"
    other.mkdir()
    (other / "capsule.json").write_text('{"run_id": "run-legacy", "created_at": ')

    records = _sweep(tmp_path, store)
    outcome, reason = records["run-dev"]
    assert outcome is SweepOutcome.SKIPPED
    assert reason is not None and reason.startswith("inventory_incomplete")
    assert "run-legacy" in reason
    assert store.get_dek(SUBJECT) is not None


def _closed(capsule: Path) -> None:
    capsule.chmod(0)


def _manifest_is_a_dangling_link(capsule: Path) -> None:
    (capsule / "capsule.yaml").unlink()
    (capsule / "capsule.yaml").symlink_to("gone.yaml")


def _folder_is_a_dangling_link(capsule: Path) -> None:
    """As when the capsule was moved to other storage, which is not mounted now."""
    away = capsule.parent.parent / "away"
    capsule.rename(away)
    capsule.symlink_to(capsule.parent.parent / "not-mounted")


@pytest.mark.parametrize(
    "hide",
    [
        pytest.param(_closed, marks=pytest.mark.skipif(
            os.name == "nt" or os.geteuid() == 0, reason="needs file permissions")),
        _manifest_is_a_dangling_link,
        _folder_is_a_dangling_link,
    ],
)
def test_a_sibling_the_sweep_cannot_look_into_blocks_the_shred(
    tmp_path: Path, hide: Callable[[Path], None]
) -> None:
    """It was not listed at all, so the key it shares was destroyed."""
    store = _store(tmp_path)
    ref = subject_ref(PEPPER, SUBJECT)
    capture_shaped(tmp_path / "capsules", "run-dev", [ref])
    prod = capture_shaped(tmp_path / "capsules", "run-prod", [ref], env="production")
    (tmp_path / "capsules" / "no-capsule").mkdir()
    (tmp_path / "capsules" / "a-file").write_text("x")
    hide(prod)
    try:
        inventory = scan_capsules(tmp_path / "capsules")
        records = _sweep(tmp_path, store)
    finally:
        if not prod.is_symlink():
            prod.chmod(0o700)

    assert store.get_dek(SUBJECT) is not None, "a key shared with a hidden capsule died"
    assert [u.name for u in inventory.unreadable] == ["run-prod"]
    assert records == {"run-dev": (SweepOutcome.SKIPPED, "inventory_incomplete: run-prod")}


@pytest.mark.skipif(os.name == "nt" or os.geteuid() == 0, reason="needs file permissions")
def test_the_file_systems_own_closed_directory_blocks_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A store at the root of an ext4 volume always holds one; it is no capsule."""
    store = _store(tmp_path)
    capture_shaped(tmp_path / "capsules", "run-dev", [subject_ref(PEPPER, SUBJECT)])
    (tmp_path / "capsules" / "lost+found").mkdir(mode=0)
    monkeypatch.setattr(sweep_mod, "_ROOT_UID", os.getuid())  # as mkfs makes it
    monkeypatch.setattr(os.path, "ismount", lambda _: True)

    assert _sweep(tmp_path, store)["run-dev"][0] is SweepOutcome.APPLIED
    assert store.get_dek(SUBJECT) is None


@pytest.mark.skipif(os.name == "nt" or os.geteuid() == 0, reason="needs file permissions")
def test_a_store_that_cannot_be_listed_is_reported(tmp_path: Path) -> None:
    capsules = tmp_path / "capsules"
    capture_shaped(capsules, "run-dev", [subject_ref(PEPPER, SUBJECT)])
    capsules.chmod(0o300)
    try:
        inventory = scan_capsules(capsules)
    finally:
        capsules.chmod(0o700)

    assert inventory.items == []
    assert [u.path for u in inventory.unreadable] == [capsules]


@pytest.mark.skipif(os.name == "nt" or os.geteuid() == 0, reason="needs file permissions")
@pytest.mark.parametrize("is_dir", [Path.is_dir, os.path.isdir], ids=["pathlib", "3.14"])
def test_a_store_that_cannot_be_looked_at_is_reported(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, is_dir: Callable[[Path], bool]
) -> None:
    """``Path.is_dir`` raises for a denied look, and answers False since Python 3.14."""
    monkeypatch.setattr(Path, "is_dir", lambda self, **_: is_dir(self))
    storage = tmp_path / "storage"
    capture_shaped(storage / "capsules", "run-dev", [subject_ref(PEPPER, SUBJECT)])
    storage.chmod(0)
    try:
        inventory = scan_capsules(storage / "capsules")
    finally:
        storage.chmod(0o700)

    assert inventory.items == []
    assert [u.path for u in inventory.unreadable] == [storage / "capsules"]


def test_a_store_that_is_not_there_holds_nothing(tmp_path: Path) -> None:
    (tmp_path / "a-file").write_text("x")
    for path in (tmp_path / "gone", tmp_path / "a-file", tmp_path / "a-file" / "capsules"):
        assert scan_capsules(path) == CapsuleInventory(items=[])


def test_a_masked_entry_needs_no_subject(tmp_path: Path) -> None:
    """``mask`` says that no key was used."""
    d = capture_shaped(tmp_path / "capsules", "run-dev", [])
    (d / "redaction_manifest.json").write_text('{"entries": [{"protection": "mask"}]}')

    [item] = enumerate_capsules(tmp_path / "capsules")
    assert (item.pii_subject_refs, item.redaction_manifest_error) == ([], None)


@pytest.mark.parametrize("protection", [{}, {"protection": None}, {"protection": "envelope-v2"}])
def test_an_entry_that_does_not_say_masked_may_have_used_the_key_of_its_subject(
    tmp_path: Path, protection: dict[str, str | None]
) -> None:
    ref = subject_ref(PEPPER, SUBJECT)
    d = capture_shaped(tmp_path / "capsules", "run-dev", [])
    (d / "redaction_manifest.json").write_text(
        json.dumps({"entries": [{"subject_id_hmac": ref, **protection}]})
    )

    [item] = enumerate_capsules(tmp_path / "capsules")
    assert (item.pii_subject_refs, item.redaction_manifest_error) == ([ref], None)


def test_the_capture_stage_says_of_every_entry_how_it_is_protected(tmp_path: Path) -> None:
    """Why the rule above costs no capture anything: the one writer never leaves it out."""
    for name, reachable in (("run-envelope", True), ("run-mask", False)):
        capsule = tmp_path / "capsules" / name
        (capsule / "outputs").mkdir(parents=True)
        (capsule / "outputs" / "stdout.txt").write_text(f"mail to {SUBJECT}")

        def keys(reachable: bool = reachable) -> DEKStore:
            if not reachable:
                raise OSError("no key store")
            return DEKStore(tmp_path / "dek.db")

        SubjectEnvelopeStage(SUBJECT, pepper=PEPPER, dek_store_factory=keys).run(capsule, name)

        [entry] = json.loads((capsule / "redaction_manifest.json").read_text())["entries"]
        assert entry["protection"] == name.removeprefix("run-")
        assert entry["subject_id_hmac"] == subject_ref(PEPPER, SUBJECT)


def test_an_unfinished_capture_blocks_the_shred(tmp_path: Path) -> None:
    """A capture writes ``redaction_manifest.json`` before its capsule manifest."""
    store = _store(tmp_path)
    ref = subject_ref(PEPPER, SUBJECT)
    capture_shaped(tmp_path / "capsules", "run-dev", [ref])
    stopped = capture_shaped(tmp_path / "capsules", "run-stopped", [ref])
    (stopped / "capsule.yaml").unlink()

    outcome, reason = _sweep(tmp_path, store)["run-dev"]

    assert (outcome, reason) == (SweepOutcome.SKIPPED, "inventory_incomplete: run-stopped")
    assert store.get_dek(SUBJECT) is not None


def test_a_directory_that_holds_no_capsule_blocks_nothing(tmp_path: Path) -> None:
    store = _store(tmp_path)
    capture_shaped(tmp_path / "capsules", "run-dev", [subject_ref(PEPPER, SUBJECT)])
    (tmp_path / "capsules" / "notes").mkdir()
    (tmp_path / "capsules" / "notes" / "stdout.txt").write_text("started")

    assert scan_capsules(tmp_path / "capsules").unreadable == []
    assert _sweep(tmp_path, store)["run-dev"][0] is SweepOutcome.APPLIED


def test_a_retained_sibling_with_unreadable_bookkeeping_blocks_the_shred(tmp_path: Path) -> None:
    """The sibling is readable but not due; its subjects are unknown, not 'none'."""
    store = _store(tmp_path)
    ref = subject_ref(PEPPER, SUBJECT)
    capture_shaped(tmp_path / "capsules", "run-dev", [ref])
    prod = capture_shaped(tmp_path / "capsules", "run-prod", [ref], env="production")
    (prod / "redaction_manifest.json").write_text("{torn")

    records = _sweep(tmp_path, store, _DEV_ONLY)
    assert "run-prod" not in records  # no binding covers it
    outcome, reason = records["run-dev"]
    assert outcome is SweepOutcome.SKIPPED
    assert reason is not None and reason.startswith("inventory_incomplete")
    assert "run-prod" in reason
    assert store.get_dek(SUBJECT) is not None


def test_a_healthy_inventory_shreds_as_before(tmp_path: Path) -> None:
    store = _store(tmp_path)
    ref = subject_ref(PEPPER, SUBJECT)
    capture_shaped(tmp_path / "capsules", "run-dev", [ref])
    capture_shaped(tmp_path / "capsules", "run-prod", [ref], env="production")

    assert scan_capsules(tmp_path / "capsules").unreadable == []
    records = _sweep(tmp_path, store)
    assert {o for o, _ in records.values()} == {SweepOutcome.APPLIED}
    assert store.get_dek(SUBJECT) is None, "a healthy shred no longer destroys the key"


def test_an_unreadable_capsule_does_not_block_other_actions(tmp_path: Path) -> None:
    """Only crypto-shred destroys a key shared across capsules; expire is unaffected."""
    capture_shaped(tmp_path / "capsules", "run-dev", [])
    broken = capture_shaped(tmp_path / "capsules", "run-prod", [], env="production")
    (broken / "capsule.yaml").write_text("run_id: run-prod\ncreated_at: [unterminated\n")
    expire = RetentionBinding.model_validate(
        {"id": "x", "match": {"age": "P30D"}, "window": "P90D", "action": "expire-metadata"}
    )
    inventory = scan_capsules(tmp_path / "capsules")
    plan = plan_sweep(inventory.items, [expire], HoldContext(), now=NOW)
    [record] = SweepExecutor(
        registry="reg", principal="t", audit_log=None, hold_check=lambda _: None
    ).execute(plan, dry_run=False, inventory=inventory.items,
              unreadable=[u.name for u in inventory.unreadable])
    assert (record.item_id, record.outcome) == ("run-dev", SweepOutcome.APPLIED)


# ---------------------------------------------------------------------------
# The CLI wires the full inventory through
# ---------------------------------------------------------------------------


def test_nova_retention_apply_refuses_a_shred_beside_an_unreadable_capsule(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = tmp_path / "home"
    cwd = tmp_path / "cwd"
    cwd.mkdir()
    monkeypatch.chdir(cwd)
    monkeypatch.setenv("HOME", str(tmp_path / "user-home"))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "xdg-config"))
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "xdg-data"))
    monkeypatch.setenv("NOVAFABRIC_HOME", str(home))
    monkeypatch.setenv("NOVA_PII_PEPPER", PEPPER.decode())
    monkeypatch.setenv("NOVAFABRIC_AUDIT_LOG_PATH", str(tmp_path / "audit.jsonl"))
    monkeypatch.delenv("NOVAFABRIC_CAPSULE_DIR", raising=False)

    home.mkdir()
    store = DEKStore(home / "dek.db")
    store.get_or_create_dek(SUBJECT)
    store.close()
    ref = subject_ref(PEPPER, SUBJECT)
    capture_shaped(home / "capsules", "run-dev", [ref])
    prod = capture_shaped(home / "capsules", "run-prod", [ref], env="production")
    (prod / "capsule.yaml").write_text("run_id: run-prod\ncreated_at: [unterminated\n")
    stopped = capture_shaped(home / "capsules", "run-stopped", [ref])
    (stopped / "capsule.yaml").unlink()

    policy = cwd / ".novafabric" / "registries" / "reg" / "retention-policy.yaml"
    policy.parent.mkdir(parents=True)
    policy.write_text(
        "version: 1\nregistry: reg\nretention_days: 0\ninclude_capture_capsules: true\n"
        "bindings:\n  - id: shred\n    match: {age: PT0S}\n    window: PT0S\n"
        "    action: crypto-shred\n"
    )
    result = runner.invoke(
        app, ["retention", "apply", "-r", "reg", "--yes", "--json", "--retention-months", "0"]
    )
    assert isinstance(result.exception, SystemExit) or result.exception is None, result.exception
    assert result.exit_code == 0, result.output
    payload = json.loads(result.stdout)
    assert payload["due"] == []
    [record] = payload["held"]
    assert (record["item_id"], record["outcome"]) == ("run-dev", "skipped")
    # The directories, not only their names: no command finds a capsule without a manifest.
    assert record["reason"] == f"inventory_incomplete: {prod}, {stopped}"
    assert payload["unknown_subjects"]["unreadable_capsules"] == ["run-prod", "run-stopped"]

    store = DEKStore(home / "dek.db")
    try:
        assert store.get_dek(SUBJECT) is not None, "apply destroyed a key beside an unreadable capsule"
    finally:
        store.close()
