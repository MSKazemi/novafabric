"""A retention sweep keys every check on the capsule directory, and spares sealed capsules.

* The WORM lock lookup used the manifest's ``run_id`` while the purge removed the
  directory: a capsule whose manifest names another run dodged its lock. Such a
  capsule is now refused (``identity_mismatch``) and never acted on; the item id,
  the lock key and the receipt name are the directory name.
* A receipt path is never built from an id that would leave the receipt directory.
* A purge skips a NovaSeal-sealed capsule (``sealed_capsule``), as
  ``nova capsule delete`` refuses one; ``--include-sealed`` opts in, and the record
  then keeps the sealed manifest's digest (``seal_root_digest``).
* A malformed binding's error text is printed literally, never as Rich markup.
"""

from __future__ import annotations

import base64
import hashlib
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from _help_assert import assert_flag_in_help
from typer.testing import CliRunner

from novafabric.cli.main import app
from novafabric.pii.dek import DEKStore
from novafabric.retention.actions import SweepExecutor
from novafabric.retention.models import (
    Decision,
    PlannedDecision,
    RetentionAction,
    RetentionBinding,
    SweepItem,
    SweepOutcome,
)
from novafabric.retention.sweep import (
    IDENTITY_MISMATCH,
    SEALED_SKIPPED,
    HoldContext,
    plan_sweep,
    scan_capsules,
)
from novafabric.storage._local_worm import LocalWormAdapter

runner = CliRunner()

NOW = datetime(2026, 7, 1, tzinfo=timezone.utc)
OLD = NOW - timedelta(days=400)
REGISTRY = "reg"
SUBJECT = "user@example.com"

_PURGE = RetentionBinding.model_validate(
    {"id": "purge", "match": {"age": "P30D"}, "window": "P90D", "action": "purge"}
)
_SHRED = RetentionBinding.model_validate(
    {"id": "shred", "match": {"age": "P30D"}, "window": "P90D", "action": "crypto-shred"}
)
# A signed date: an undated sealed manifest counts as age 0 and is never purged.
_PAYLOAD = json.dumps(
    {"run_id": "cap-sealed", "created_at": "2020-01-01T00:00:00+00:00", "evidence_digests": {}}
).encode()


def _capsule(
    capsules: Path, name: str, *, run_id: str | None = None, created: datetime = OLD,
    subject: str | None = None,
) -> Path:
    d = capsules / name
    d.mkdir(parents=True)
    metadata: dict[str, object] = {"tags": "trade"}
    if subject is not None:
        metadata["pii_subject_id"] = subject
    (d / "capsule.json").write_text(json.dumps({
        "run_id": name if run_id is None else run_id,
        "created_at": created.isoformat(),
        "metadata": metadata,
    }))
    return d


def _seal(d: Path, payload: bytes | None = _PAYLOAD) -> None:
    seal = d / ".seal"
    seal.mkdir()
    if payload is not None:
        envelope = {
            "payloadType": "application/vnd.novafabric.capsule+json",
            "payload": base64.b64encode(payload).decode(),
            "signatures": [],
        }
        (seal / "manifest.dsse").write_text(json.dumps(envelope))


def _executor(**kwargs: object) -> SweepExecutor:
    return SweepExecutor(
        registry=REGISTRY, principal="t", audit_log=None, retention_months=0,
        hold_check=lambda _: None, **kwargs,  # type: ignore[arg-type]
    )


def _sweep(
    capsules: Path, binding: RetentionBinding, *, include_sealed: bool = False,
    holds: HoldContext | None = None, **kwargs: object,
) -> dict[str, tuple[SweepOutcome, str | None]]:
    inventory = scan_capsules(capsules)
    plan = plan_sweep(
        inventory.items, [binding], holds or HoldContext(), now=NOW,
        include_sealed=include_sealed,
    )
    records = _executor(include_sealed=include_sealed, **kwargs).execute(
        plan, dry_run=False, inventory=inventory.items
    )
    return {r.item_id: (r.outcome, r.reason) for r in records}


# ---------------------------------------------------------------------------
# Identity: the directory name is the item id; a mismatch is refused
# ---------------------------------------------------------------------------


def test_the_item_id_is_the_directory_name(tmp_path: Path) -> None:
    _capsule(tmp_path / "capsules", "cap-a", run_id="cap-b")
    [item] = scan_capsules(tmp_path / "capsules").items
    assert item.item_id == "cap-a"
    assert item.identity_error is not None
    assert item.identity_error.startswith(f"{IDENTITY_MISMATCH}: ")
    assert "'cap-b'" in item.identity_error and "'cap-a'" in item.identity_error


def test_a_matching_or_absent_run_id_is_no_mismatch(tmp_path: Path) -> None:
    capsules = tmp_path / "capsules"
    _capsule(capsules, "cap-a")
    bare = capsules / "cap-bare"
    bare.mkdir()
    (bare / "capsule.json").write_text(json.dumps({"created_at": OLD.isoformat()}))
    items = {i.item_id: i for i in scan_capsules(capsules).items}
    assert set(items) == {"cap-a", "cap-bare"}
    assert items["cap-a"].identity_error is None
    assert items["cap-bare"].identity_error is None


def test_a_mismatched_capsule_is_skipped_not_purged(tmp_path: Path) -> None:
    capsules = tmp_path / "capsules"
    d = _capsule(capsules, "cap-a", run_id="cap-b")
    [(outcome, reason)] = _sweep(capsules, _PURGE).values()
    assert outcome is SweepOutcome.SKIPPED
    assert reason is not None and reason.startswith(f"{IDENTITY_MISMATCH}: ")
    assert d.is_dir(), "a capsule whose manifest names another run was purged"


def test_the_mismatch_is_shown_in_the_plan(tmp_path: Path) -> None:
    capsules = tmp_path / "capsules"
    _capsule(capsules, "cap-a", run_id="cap-b")
    [decision] = plan_sweep(scan_capsules(capsules).items, [_PURGE], HoldContext(), now=NOW)
    assert decision.decision is Decision.HELD
    assert decision.reason is not None and decision.reason.startswith(IDENTITY_MISMATCH)


def test_the_lock_on_the_directory_name_still_holds(tmp_path: Path) -> None:
    """Locked under the directory name, manifest names a decoy: nothing is purged."""
    capsules = tmp_path / "capsules"
    locked = _capsule(capsules, "cap-a", run_id="decoy")
    matching = _capsule(capsules, "cap-c")
    holds = HoldContext(worm_locks={
        "cap-a": NOW + timedelta(days=3650), "cap-c": NOW + timedelta(days=3650),
    })
    records = _sweep(capsules, _PURGE, holds=holds)
    assert records["cap-c"] == (SweepOutcome.SKIPPED, "worm_hold")
    assert records["cap-a"][0] is SweepOutcome.SKIPPED
    assert locked.is_dir() and matching.is_dir()


def test_a_decision_marked_due_elsewhere_is_still_refused(tmp_path: Path) -> None:
    """The executor re-checks: a plan built by another caller cannot purge a mismatch."""
    d = _capsule(tmp_path / "capsules", "cap-a", run_id="cap-b")
    item = SweepItem(
        item_id="cap-a", created_at=OLD, path=d, identity_error="identity_mismatch: x"
    )
    decision = PlannedDecision(
        item=item, binding_id="purge", matched_binding_ids=["purge"],
        action=RetentionAction.PURGE, due_at=OLD, decision=Decision.DUE,
    )
    [record] = _executor().execute([decision], dry_run=False)
    assert (record.outcome, record.reason) == (SweepOutcome.SKIPPED, "identity_mismatch: x")
    assert d.is_dir()


@pytest.fixture
def workspace(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Isolated cwd + NOVAFABRIC_HOME with a purge policy; the audit log is private."""
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("HOME", str(tmp_path / "user-home"))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "xdg-config"))
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "xdg-data"))
    monkeypatch.setenv("NOVAFABRIC_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("NOVAFABRIC_AUDIT_LOG_PATH", str(tmp_path / "audit.jsonl"))
    monkeypatch.delenv("NOVAFABRIC_CAPSULE_DIR", raising=False)
    monkeypatch.delenv("NOVAFABRIC_ALLOW_SEALED_DELETE", raising=False)
    reg_dir = tmp_path / ".novafabric" / "registries" / REGISTRY
    reg_dir.mkdir(parents=True)
    (reg_dir / "retention-policy.yaml").write_text(
        "version: 1\nregistry: reg\nretention_days: 30\ndeletion_mode: defensible\n"
        "bindings:\n  - id: purge\n    match: {tag: trade}\n    window: P90D\n"
        "    action: purge\n"
    )
    return tmp_path


def _apply(*extra: str) -> dict[str, object]:
    result = runner.invoke(
        app, ["retention", "apply", "-r", REGISTRY, "--yes", "--json", *extra]
    )
    assert result.exception is None or isinstance(result.exception, SystemExit), result.exception
    assert result.exit_code == 0, result.output
    payload: dict[str, object] = json.loads(result.stdout)
    return payload


def test_cli_a_locked_capsule_with_a_decoy_run_id_survives(workspace: Path) -> None:
    capsules = workspace / "home" / "capsules"
    d = _capsule(capsules, "cap-a", run_id="decoy", created=datetime.now(timezone.utc) - timedelta(days=400))
    worm_db = workspace / ".novafabric" / "registries" / REGISTRY / "worm.db"
    LocalWormAdapter(worm_db).put("cap-a", b"data", retention_days=3650)

    payload = _apply()
    assert payload["due"] == []
    [held] = payload["held"]  # type: ignore[misc]
    assert held["item_id"] == "cap-a"
    assert held["outcome"] == "skipped"
    assert held["reason"].startswith(f"{IDENTITY_MISMATCH}: ")
    assert d.is_dir()


# ---------------------------------------------------------------------------
# Receipts never leave the receipt directory
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("bad", ["../x", "a/b", "..", "/abs"])
def test_a_receipt_path_outside_the_directory_is_refused(tmp_path: Path, bad: str) -> None:
    executor = _executor(receipt_dir=tmp_path / "receipts")
    with pytest.raises(ValueError):
        executor._receipt_path(bad)


def test_a_dotdot_run_id_writes_no_receipt_outside_the_directory(tmp_path: Path) -> None:
    """The manifest's '../x' is a mismatch: skipped, the key kept, no receipt anywhere."""
    capsules = tmp_path / "capsules"
    _capsule(capsules, "cap-a", run_id="../x", subject=SUBJECT)
    store = DEKStore(tmp_path / "dek.db")
    store.get_or_create_dek(SUBJECT)
    receipts = tmp_path / "receipts"
    records = _sweep(capsules, _SHRED, dek_store=store, receipt_dir=receipts)
    outcome, reason = records["cap-a"]
    assert outcome is SweepOutcome.SKIPPED
    assert reason is not None and reason.startswith(IDENTITY_MISMATCH)
    assert store.get_dek(SUBJECT) is not None, "a key was destroyed"
    assert not (tmp_path / "x.receipt.json").exists()
    assert not receipts.exists() or not any(receipts.iterdir())


def test_an_unsafe_item_id_errors_before_the_key_is_destroyed(tmp_path: Path) -> None:
    """A plan built elsewhere with a '../x' id: recorded error, key and tree untouched."""
    store = DEKStore(tmp_path / "dek.db")
    store.get_or_create_dek(SUBJECT)
    receipts = tmp_path / "sub" / "receipts"
    item = SweepItem(item_id="../x", created_at=OLD, pii_subject_id=SUBJECT)
    decision = PlannedDecision(
        item=item, binding_id="shred", matched_binding_ids=["shred"],
        action=RetentionAction.CRYPTO_SHRED, due_at=OLD, decision=Decision.DUE,
    )
    [record] = _executor(dek_store=store, receipt_dir=receipts).execute(
        [decision], dry_run=False
    )
    assert record.outcome is SweepOutcome.ERROR
    assert store.get_dek(SUBJECT) is not None, "the key was destroyed before the refusal"
    assert not (tmp_path / "sub" / "x.receipt.json").exists()


def test_a_receipt_of_another_run_id_is_not_read_as_already_shredded(tmp_path: Path) -> None:
    """The 'already_shredded' lookup keys on the directory, not a manifest's chosen name."""
    capsules = tmp_path / "capsules"
    _capsule(capsules, "cap-a", run_id="cap-victim", subject=SUBJECT)
    receipts = tmp_path / "receipts"
    receipts.mkdir()
    (receipts / "cap-victim.receipt.json").write_text("{}")
    store = DEKStore(tmp_path / "dek.db")
    store.get_or_create_dek(SUBJECT)
    outcome, reason = _sweep(capsules, _SHRED, dek_store=store, receipt_dir=receipts)["cap-a"]
    assert outcome is SweepOutcome.SKIPPED
    assert reason != "already_shredded"
    assert store.get_dek(SUBJECT) is not None


# ---------------------------------------------------------------------------
# A28: purge skips sealed capsules unless --include-sealed
# ---------------------------------------------------------------------------


def test_a_sealed_capsule_is_skipped_by_default(tmp_path: Path) -> None:
    capsules = tmp_path / "capsules"
    d = _capsule(capsules, "cap-sealed")
    _seal(d)
    assert scan_capsules(capsules).items[0].sealed is True
    assert _sweep(capsules, _PURGE) == {"cap-sealed": (SweepOutcome.SKIPPED, SEALED_SKIPPED)}
    assert d.is_dir()


def test_an_unsealed_capsule_is_still_purged(tmp_path: Path) -> None:
    capsules = tmp_path / "capsules"
    d = _capsule(capsules, "cap-plain")
    assert _sweep(capsules, _PURGE) == {"cap-plain": (SweepOutcome.APPLIED, None)}
    assert not d.exists()


def test_include_sealed_purges_and_records_the_seal_root_digest(tmp_path: Path) -> None:
    capsules = tmp_path / "capsules"
    d = _capsule(capsules, "cap-sealed")
    _seal(d)
    inventory = scan_capsules(capsules)
    plan = plan_sweep(inventory.items, [_PURGE], HoldContext(), now=NOW, include_sealed=True)
    [record] = _executor(include_sealed=True).execute(plan, dry_run=False)
    assert record.outcome is SweepOutcome.APPLIED
    assert record.seal_root_digest == "sha256:" + hashlib.sha256(_PAYLOAD).hexdigest()
    assert not d.exists()
    dumped = record.model_dump(mode="json", exclude_none=True)
    assert dumped["seal_root_digest"] == record.seal_root_digest


def test_include_sealed_without_a_readable_seal_manifest_keeps_the_capsule(
    tmp_path: Path,
) -> None:
    """No digest, no deletion: the record must keep the integrity evidence."""
    capsules = tmp_path / "capsules"
    d = _capsule(capsules, "cap-sealed")
    _seal(d, payload=None)
    assert _sweep(capsules, _PURGE, include_sealed=True) == {
        "cap-sealed": (SweepOutcome.SKIPPED, "seal_root_digest_unavailable")
    }
    assert d.is_dir()


def test_a_seal_added_after_planning_still_stops_the_purge(tmp_path: Path) -> None:
    capsules = tmp_path / "capsules"
    d = _capsule(capsules, "cap-late")
    plan = plan_sweep(scan_capsules(capsules).items, [_PURGE], HoldContext(), now=NOW)
    assert plan[0].decision is Decision.DUE
    _seal(d)
    [record] = _executor().execute(plan, dry_run=False)
    assert (record.outcome, record.reason) == (SweepOutcome.SKIPPED, SEALED_SKIPPED)
    assert d.is_dir()


def test_a_sealed_capsule_is_not_skipped_for_other_actions(tmp_path: Path) -> None:
    capsules = tmp_path / "capsules"
    _seal(_capsule(capsules, "cap-sealed"))
    expire = RetentionBinding.model_validate(
        {"id": "x", "match": {"age": "P30D"}, "window": "P90D", "action": "expire-metadata"}
    )
    [decision] = plan_sweep(scan_capsules(capsules).items, [expire], HoldContext(), now=NOW)
    assert decision.decision is Decision.DUE


def test_cli_sealed_is_skipped_then_purged_with_include_sealed(workspace: Path) -> None:
    capsules = workspace / "home" / "capsules"
    d = _capsule(capsules, "cap-sealed", created=datetime.now(timezone.utc) - timedelta(days=400))
    _seal(d)

    payload = _apply()
    [held] = payload["held"]  # type: ignore[misc]
    assert (held["item_id"], held["outcome"], held["reason"]) == (
        "cap-sealed", "skipped", SEALED_SKIPPED,
    )
    assert d.is_dir()

    payload = _apply("--include-sealed")
    [done] = payload["due"]  # type: ignore[misc]
    assert done["outcome"] == "applied"
    assert done["seal_root_digest"] == "sha256:" + hashlib.sha256(_PAYLOAD).hexdigest()
    assert not d.exists()
    entries = [
        json.loads(line) for line in (workspace / "audit.jsonl").read_text().splitlines()
    ]
    applied = [e for e in entries if e["details"].get("outcome") == "applied"]
    assert applied[-1]["details"]["seal_root_digest"] == done["seal_root_digest"]


def test_cli_include_sealed_is_in_apply_help() -> None:
    result = runner.invoke(app, ["retention", "apply", "--help"])
    assert result.exit_code == 0
    assert_flag_in_help(result, "--include-sealed")


# ---------------------------------------------------------------------------
# A malformed binding's error text is printed literally
# ---------------------------------------------------------------------------


def test_a_binding_error_with_markup_is_printed_literally(workspace: Path) -> None:
    policy = workspace / ".novafabric" / "registries" / REGISTRY / "retention-policy.yaml"
    policy.write_text(
        "version: 1\nregistry: reg\nretention_days: 30\nbindings:\n"
        "  - {id: '[bold]dup[/bold]', match: {tag: t}, window: P1D, action: purge}\n"
        "  - {id: '[bold]dup[/bold]', match: {tag: t}, window: P1D, action: purge}\n"
    )
    result = runner.invoke(app, ["retention", "plan", "-r", REGISTRY])
    assert result.exit_code == 1
    assert "[bold]dup[/bold]" in result.output


def test_a_sweep_option_error_with_markup_is_printed_literally(workspace: Path) -> None:
    policy = workspace / ".novafabric" / "registries" / REGISTRY / "retention-policy.yaml"
    policy.write_text(
        "version: 1\nregistry: reg\nretention_days: 30\n"
        "include_capture_capsules: '[red]yes[/red]'\n"
    )
    result = runner.invoke(app, ["retention", "plan", "-r", REGISTRY])
    assert result.exit_code == 1
    assert "[red]yes[/red]" in result.output
