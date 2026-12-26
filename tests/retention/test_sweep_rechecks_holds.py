"""A hold placed between ``plan`` and ``apply`` still wins (ADR-0134 D4).

Suspected by the adversarial review and confirmed by reading: ``nova retention
apply`` read the holds once, while building the plan, then showed a confirmation
prompt (which can wait indefinitely) and executed the plan without looking again.
A legal hold placed while the operator sat at the prompt -- or while a long sweep
was running -- did not stop the purge.

Pinned here: the executor re-reads holds immediately before every destructive
action, a ``crypto-shred`` the DEK store refuses under a hold is recorded
``skipped``, never ``applied`` (a restore would otherwise *replay* it as an
evidenced shred), and a failing re-check fails closed.
"""

from __future__ import annotations

import json
import os
from collections.abc import Callable
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from novafabric.cli.main import app
from novafabric.pii.dek import DEKStore
from novafabric.retention.actions import SweepExecutor
from novafabric.retention.holds import place_hold
from novafabric.retention.models import (
    Decision,
    PlannedDecision,
    RetentionAction,
    SweepItem,
    SweepOutcome,
)
from novafabric.server import capsule_delete

runner = CliRunner()
REGISTRY = "prod"
OLD = datetime.now(tz=timezone.utc) - timedelta(days=400)
_POLICY = """
version: 1
registry: prod
retention_days: 30
deletion_mode: defensible
bindings:
  - id: purge-old
    match:
      tag: trade
    window: P90D
    action: purge
"""


@pytest.fixture
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    h = tmp_path / "home"
    cwd = tmp_path / "cwd"
    cwd.mkdir()
    monkeypatch.chdir(cwd)
    monkeypatch.setenv("NOVAFABRIC_HOME", str(h))
    monkeypatch.setenv("NOVAFABRIC_AUDIT_LOG_PATH", str(tmp_path / "audit.jsonl"))
    return h


def _capsule(home: Path, run_id: str = "cap-old") -> Path:
    d = home / "capsules" / run_id
    d.mkdir(parents=True, exist_ok=True)
    (d / "capsule.json").write_text(
        json.dumps({"run_id": run_id, "created_at": OLD.isoformat(), "metadata": {"tags": "trade"}})
    )
    return d


def _due(item: SweepItem, action: RetentionAction) -> PlannedDecision:
    return PlannedDecision(
        item=item,
        binding_id="b",
        matched_binding_ids=["b"],
        action=action,
        due_at=OLD,
        decision=Decision.DUE,
    )


def test_executor_rechecks_holds_before_a_purge(home: Path) -> None:
    cap = _capsule(home)
    plan = [_due(SweepItem(item_id="cap-old", created_at=OLD, path=cap), RetentionAction.PURGE)]
    place_hold(REGISTRY, "litigation", actor="legal")  # after planning
    records = SweepExecutor(registry=REGISTRY, principal="t", audit_log=None).execute(
        plan, dry_run=False
    )
    assert records[0].outcome is SweepOutcome.SKIPPED
    assert records[0].reason is not None and records[0].reason.startswith("legal_hold_active")
    assert cap.is_dir()


def test_a_failing_recheck_fails_closed(home: Path) -> None:
    cap = _capsule(home)
    plan = [_due(SweepItem(item_id="cap-old", created_at=OLD, path=cap), RetentionAction.PURGE)]

    def broken(_: PlannedDecision) -> str | None:
        raise OSError("hold store unreadable")

    records = SweepExecutor(
        registry=REGISTRY, principal="t", audit_log=None, hold_check=broken
    ).execute(plan, dry_run=False)
    assert records[0].outcome is SweepOutcome.SKIPPED
    assert "hold_check_failed" in str(records[0].reason)
    assert cap.is_dir()


@pytest.mark.skipif(os.name == "nt" or os.geteuid() == 0, reason="needs file permissions")
def test_a_held_folder_that_cannot_be_read_does_not_end_the_sweep(home: Path) -> None:
    closed, other = _capsule(home, "cap-a"), _capsule(home, "cap-b")
    plan = [
        _due(SweepItem(item_id=c.name, created_at=OLD, path=c), RetentionAction.PURGE)
        for c in (closed, other)
    ]

    def holds_the_first(decision: PlannedDecision) -> str | None:
        return "legal_hold_active: litigation" if decision.item.item_id == "cap-a" else None

    closed.chmod(0o111)  # its files open by name, the folder itself cannot be listed
    try:
        records = SweepExecutor(
            registry=REGISTRY, principal="t", audit_log=None, hold_check=holds_the_first
        ).execute(plan, dry_run=False)
    finally:
        closed.chmod(0o700)
    assert [r.outcome for r in records] == [SweepOutcome.ERROR, SweepOutcome.APPLIED]
    assert (records[0].reason or "").startswith("delete_check_failed"), records[0].reason
    assert closed.is_dir() and not other.exists()


def test_a_held_crypto_shred_is_skipped_not_applied(home: Path) -> None:
    store = DEKStore(home / "dek.db")
    store.get_or_create_dek("user-42")
    item = SweepItem(item_id="cap-old", created_at=OLD, pii_subject_id="user-42")
    executor = SweepExecutor(
        registry=REGISTRY,
        principal="t",
        audit_log=None,
        dek_store=store,
        retention_months=0,
        hold_check=lambda _: None,  # isolate the DEK store's own hold check
    )
    place_hold("another-registry", "litigation", actor="legal")
    try:
        records = executor.execute([_due(item, RetentionAction.CRYPTO_SHRED)], dry_run=False)
        assert store.get_dek("user-42") is not None
    finally:
        store.close()
    assert records[0].outcome is SweepOutcome.SKIPPED
    assert records[0].reason == "legal_hold_active"


def test_cli_apply_honours_a_hold_placed_at_the_prompt(
    home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cap = _capsule(home)
    policy = tmp_path / "cwd" / ".novafabric" / "registries" / REGISTRY / "retention-policy.yaml"
    policy.parent.mkdir(parents=True)
    policy.write_text(_POLICY)

    def confirm_while_a_hold_lands(*_: object, **__: object) -> bool:
        place_hold(REGISTRY, "subpoena arrived", actor="legal")
        return True

    monkeypatch.setattr("typer.confirm", confirm_while_a_hold_lands)
    res = runner.invoke(app, ["retention", "apply", "--registry", REGISTRY, "--json"])
    assert isinstance(res.exception, SystemExit) or res.exception is None, res.exception
    assert cap.is_dir(), res.output
    assert '"skipped"' in res.output


# ---------------------------------------------------------------------------
# Bindings and capsules are protections too
# ---------------------------------------------------------------------------
#
# The bug: the re-check read holds, WORM locks, deletion_mode and retention_days,
# but not the bindings. A `legal_hold: true` binding added after the plan was made
# did not stop the purge.

_HOLD_BINDING = """  - id: litigation
    match:
      tag: {tag}
    window: P90D
    action: purge
    legal_hold: true
"""


def _policy(home: Path, text: str = _POLICY) -> Path:
    path = home / "registries" / REGISTRY / "retention-policy.yaml"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    return path


def _add_hold_binding(path: Path, tag: str = "trade") -> None:
    path.write_text(path.read_text() + _HOLD_BINDING.format(tag=tag))


def _apply(
    monkeypatch: pytest.MonkeyPatch, at_prompt: Callable[[], object] = lambda: None
) -> dict[str, tuple[str, str | None]]:
    def confirm(*_: object, **__: object) -> bool:
        at_prompt()
        return True

    monkeypatch.setattr("typer.confirm", confirm)
    res = runner.invoke(app, ["retention", "apply", "--registry", REGISTRY, "--json"])
    assert res.exit_code == 0, res.output
    payload = json.loads(res.stdout[res.stdout.index("{") :])
    return {
        r["item_id"]: (r["outcome"], r.get("reason"))
        for key in ("due", "held", "errors")
        for r in payload.get(key, [])
    }


@pytest.mark.parametrize("action", ["purge", "expire-metadata"])
def test_a_legal_hold_binding_added_at_the_prompt_holds_the_item(
    home: Path, monkeypatch: pytest.MonkeyPatch, action: str
) -> None:
    cap = _capsule(home)
    policy = _policy(home, _POLICY.replace("action: purge", f"action: {action}"))
    outcomes = _apply(monkeypatch, lambda: _add_hold_binding(policy))
    assert cap.is_dir() and not (cap / ".expired").exists()
    outcome, reason = outcomes["cap-old"]
    assert outcome == "skipped"
    assert (reason or "").startswith("retention_policy_changed"), reason


def test_a_legal_hold_binding_added_while_the_sweep_runs_holds_the_rest(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    caps = [_capsule(home, run_id) for run_id in ("cap-a", "cap-b")]
    policy = _policy(home)
    real = capsule_delete.execute_delete

    def delete_then_hold(*args: Any, **kwargs: Any) -> Any:
        outcome = real(*args, **kwargs)
        _add_hold_binding(policy)
        return outcome

    monkeypatch.setattr(capsule_delete, "execute_delete", delete_then_hold)
    outcomes = _apply(monkeypatch)
    assert [c.is_dir() for c in caps].count(True) == 1
    assert sorted(o for o, _ in outcomes.values()) == ["applied", "skipped"]


def test_a_policy_that_is_gone_after_the_prompt_stops_the_purge(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cap = _capsule(home)
    policy = _policy(home)
    outcomes = _apply(monkeypatch, policy.unlink)
    assert cap.is_dir()
    assert outcomes["cap-old"][0] == "skipped"


def test_a_capsule_that_a_hold_binding_covers_after_the_prompt_is_kept(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The policy stays as it was; the capsule changes so that its hold binding matches."""
    cap = _capsule(home)
    _policy(home, _POLICY + _HOLD_BINDING.format(tag="dispute"))
    manifest = cap / "capsule.json"

    def retag() -> None:
        data = json.loads(manifest.read_text())
        data["metadata"]["tags"] = "trade,dispute"
        manifest.write_text(json.dumps(data))

    outcomes = _apply(monkeypatch, retag)
    assert cap.is_dir()
    outcome, reason = outcomes["cap-old"]
    assert outcome == "skipped"
    assert (reason or "").startswith("no_longer_due"), reason


_MATCH_CASES = {
    "tag": ("tag: trade", {"metadata": {"tags": "keep"}}),
    "environment": ("deployment_environment: prod", {"metadata": {"deployment_environment": "dev"}}),
    "asset": ("asset: model-a", {"alias": "model-b"}),
}
_MATCHED = {
    "alias": "model-a",
    "metadata": {"tags": "trade", "deployment_environment": "prod"},
}


@pytest.mark.parametrize("action", ["purge", "expire-metadata"])
@pytest.mark.parametrize("criterion", sorted(_MATCH_CASES))
def test_a_capsule_that_leaves_the_selection_after_the_prompt_is_kept(
    home: Path, monkeypatch: pytest.MonkeyPatch, criterion: str, action: str
) -> None:
    match, change = _MATCH_CASES[criterion]
    cap = _capsule(home)
    manifest = cap / "capsule.json"
    data = {**json.loads(manifest.read_text()), **_MATCHED}
    manifest.write_text(json.dumps(data))
    _policy(home, _POLICY.replace("tag: trade", match).replace("action: purge", f"action: {action}"))
    outcomes = _apply(monkeypatch, lambda: manifest.write_text(json.dumps({**data, **change})))
    assert cap.is_dir() and not (cap / "retention-expired.json").exists()
    outcome, reason = outcomes["cap-old"]
    assert outcome == "skipped"
    assert (reason or "").startswith("no_longer_due"), reason


def test_a_directory_replaced_after_the_prompt_by_an_unselected_capsule_is_kept(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cap = _capsule(home)
    _policy(home)

    def replace_directory() -> None:
        cap.rename(home / "moved-away")
        manifest = _capsule(home) / "capsule.json"
        data = json.loads(manifest.read_text())
        data["metadata"]["tags"] = "keep"
        manifest.write_text(json.dumps(data))

    outcomes = _apply(monkeypatch, replace_directory)
    assert cap.is_dir()
    outcome, reason = outcomes["cap-old"]
    assert outcome == "skipped"
    assert (reason or "").startswith("no_longer_due"), reason


@pytest.mark.parametrize("damage", ["not json", "{}"])
def test_a_capsule_that_cannot_be_read_after_the_prompt_is_kept(
    home: Path, monkeypatch: pytest.MonkeyPatch, damage: str
) -> None:
    cap = _capsule(home)
    _policy(home)
    outcomes = _apply(monkeypatch, lambda: (cap / "capsule.json").write_text(damage))
    assert cap.is_dir()
    assert outcomes["cap-old"][0] == "skipped"
