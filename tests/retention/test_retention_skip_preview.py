"""Previews show the crypto-shred refusals ``nova retention apply`` would make.

``apply`` refuses a crypto-shred whose subjects are unknown
(``redaction_manifest_unreadable``, ``inventory_incomplete: <capsules>``). ``plan``,
``apply --dry-run`` and ``status`` must show the same refusals, from the same check,
or an operator approves a plan that apply then declines. Also:

* the ``inventory_incomplete`` reason (written to the audit log per item) names at
  most 20 capsules, then ``… and N more``; the full list is in the JSON output;
* a linked run directory is never followed: it counts as a capsule whose subjects
  are unknown.
"""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
import yaml
from typer.testing import CliRunner

from novafabric.cli.main import app
from novafabric.pii.dek import DEKStore
from novafabric.pii.envelope import subject_ref
from novafabric.retention.actions import (
    INVENTORY_INCOMPLETE_SHOWN,
    SweepExecutor,
    inventory_incomplete_reason,
)
from novafabric.retention.models import RetentionBinding, SweepOutcome
from novafabric.retention.sweep import (
    HoldContext,
    enumerate_capsules,
    plan_sweep,
    scan_capsules,
)

NOW = datetime(2026, 7, 1, tzinfo=timezone.utc)
OLD = NOW - timedelta(days=400)
PEPPER = b"retention-test-pepper"
SUBJECT = "alice"
REF = subject_ref(PEPPER, SUBJECT)

_SHRED = RetentionBinding.model_validate(
    {"id": "all", "match": {"age": "P30D"}, "window": "P90D", "action": "crypto-shred"}
)
_EXPIRE = RetentionBinding.model_validate(
    {"id": "x", "match": {"age": "P30D"}, "window": "P90D", "action": "expire-metadata"}
)
runner = CliRunner()


def capture_shaped(capsules: Path, run_id: str, refs: list[str] | None) -> Path:
    """A capsule as ``nova capture --pii-subject`` leaves it (``refs=None``: no bookkeeping)."""
    d = capsules / run_id
    d.mkdir(parents=True)
    (d / "capsule.yaml").write_text(yaml.dump({
        "run_id": run_id, "created_at": OLD.isoformat(), "deployment_environment": "dev",
    }))
    if refs is not None:
        entries = [{"subject_id_hmac": r, "protection": "envelope"} for r in refs]
        (d / "redaction_manifest.json").write_text(json.dumps({"entries": entries}))
    return d


def break_manifest(d: Path) -> None:
    (d / "capsule.yaml").write_text(f"run_id: {d.name}\ncreated_at: [unterminated\n")


def _store(path: Path) -> DEKStore:
    store = DEKStore(path)
    store.get_or_create_dek(SUBJECT)
    return store


def _run(
    capsules: Path, *, dry_run: bool, store: DEKStore | None = None,
    binding: RetentionBinding = _SHRED,
) -> dict[str, tuple[SweepOutcome, str | None]]:
    """Plan + execute exactly as the CLI wires it (full inventory, unreadable names)."""
    inventory = scan_capsules(capsules)
    plan = plan_sweep(inventory.items, [binding], HoldContext(), now=NOW)
    executor = SweepExecutor(
        registry="reg", principal="t", audit_log=None, dek_store=store,
        retention_months=0, hold_check=lambda _: None, pepper=PEPPER,
    )
    records = executor.execute(
        plan, dry_run=dry_run, inventory=inventory.items,
        unreadable=[u.name for u in inventory.unreadable],
    )
    return {r.item_id: (r.outcome, r.reason) for r in records}


def _skips(records: dict[str, tuple[SweepOutcome, str | None]]) -> dict[str, str | None]:
    return {k: reason for k, (o, reason) in records.items() if o is SweepOutcome.SKIPPED}


# ---------------------------------------------------------------------------
# The reason string is bounded
# ---------------------------------------------------------------------------


def test_the_reason_names_at_most_twenty_capsules() -> None:
    names = [f"cap-{i:02d}" for i in range(INVENTORY_INCOMPLETE_SHOWN + 5)]
    reason = inventory_incomplete_reason(names)
    assert reason.startswith("inventory_incomplete: cap-00, cap-01")
    assert "cap-19" in reason
    assert "cap-20" not in reason and "cap-24" not in reason
    assert reason.endswith(" … and 5 more")


def test_twenty_or_fewer_capsules_are_all_named_without_a_suffix() -> None:
    names = [f"cap-{i:02d}" for i in range(INVENTORY_INCOMPLETE_SHOWN)]
    reason = inventory_incomplete_reason(names)
    assert reason == "inventory_incomplete: " + ", ".join(names)
    assert "more" not in reason


def test_apply_writes_the_bounded_reason(tmp_path: Path) -> None:
    capsules = tmp_path / "capsules"
    capture_shaped(capsules, "run-dev", [REF])
    for i in range(INVENTORY_INCOMPLETE_SHOWN + 3):
        break_manifest(capture_shaped(capsules, f"run-broken-{i:02d}", [REF]))
    store = _store(tmp_path / "dek.db")
    outcome, reason = _run(capsules, dry_run=False, store=store)["run-dev"]
    assert outcome is SweepOutcome.SKIPPED
    assert reason is not None and reason.endswith(" … and 3 more")
    assert reason.count("run-broken-") == INVENTORY_INCOMPLETE_SHOWN
    assert store.get_dek(SUBJECT) is not None


# ---------------------------------------------------------------------------
# The dry-run preview makes apply's refusals, from the same check
# ---------------------------------------------------------------------------


def test_dry_run_previews_an_unreadable_redaction_manifest(tmp_path: Path) -> None:
    d = capture_shaped(tmp_path / "capsules", "run-dev", [REF])
    (d / "redaction_manifest.json").write_text("{torn")
    assert _run(tmp_path / "capsules", dry_run=True) == {
        "run-dev": (SweepOutcome.SKIPPED, "redaction_manifest_unreadable")
    }


def test_dry_run_previews_inventory_incomplete(tmp_path: Path) -> None:
    capsules = tmp_path / "capsules"
    capture_shaped(capsules, "run-dev", [REF])
    break_manifest(capture_shaped(capsules, "run-prod", [REF]))
    outcome, reason = _run(capsules, dry_run=True)["run-dev"]
    assert outcome is SweepOutcome.SKIPPED
    assert reason == "inventory_incomplete: run-prod"


@pytest.mark.parametrize(
    "scenario", ["torn-own-manifest", "unreadable-sibling", "torn-retained-sibling"]
)
def test_the_preview_skips_exactly_what_apply_skips(tmp_path: Path, scenario: str) -> None:
    capsules = tmp_path / "capsules"
    dev = capture_shaped(capsules, "run-dev", [REF])
    prod = capture_shaped(capsules, "run-prod", [REF])
    if scenario == "torn-own-manifest":
        (dev / "redaction_manifest.json").write_text("{torn")
    elif scenario == "unreadable-sibling":
        break_manifest(prod)
    else:  # readable, not due (unbound), bookkeeping torn
        (prod / "capsule.yaml").write_text(yaml.dump({
            "run_id": "run-prod", "created_at": NOW.isoformat(),
            "deployment_environment": "dev",
        }))
        (prod / "redaction_manifest.json").write_text("{torn")
    preview = _skips(_run(capsules, dry_run=True))
    applied = _skips(_run(capsules, dry_run=False, store=_store(tmp_path / "dek.db")))
    assert preview, "the preview showed no refusal"
    assert preview == applied


def test_a_healthy_inventory_still_previews_dry_run(tmp_path: Path) -> None:
    capsules = tmp_path / "capsules"
    capture_shaped(capsules, "run-dev", [REF])
    capture_shaped(capsules, "run-prod", [REF])
    records = _run(capsules, dry_run=True)
    assert {o for o, _ in records.values()} == {SweepOutcome.DRY_RUN}


def test_a_capsule_with_no_subject_still_previews_dry_run(tmp_path: Path) -> None:
    """No subject, no key to destroy: apply records ``no_dek``, so no refusal is shown."""
    capsules = tmp_path / "capsules"
    capture_shaped(capsules, "run-dev", None)
    break_manifest(capture_shaped(capsules, "run-prod", [REF]))
    assert _run(capsules, dry_run=True) == {"run-dev": (SweepOutcome.DRY_RUN, None)}


def test_other_actions_preview_unchanged_beside_an_unreadable_capsule(tmp_path: Path) -> None:
    capsules = tmp_path / "capsules"
    capture_shaped(capsules, "run-dev", [REF])
    break_manifest(capture_shaped(capsules, "run-prod", [REF]))
    assert _run(capsules, dry_run=True, binding=_EXPIRE) == {
        "run-dev": (SweepOutcome.DRY_RUN, None)
    }


# ---------------------------------------------------------------------------
# A linked run directory is unknown, never followed
# ---------------------------------------------------------------------------


def test_a_linked_run_directory_is_unknown_and_blocks_the_shred(tmp_path: Path) -> None:
    capsules = tmp_path / "capsules"
    capture_shaped(capsules, "run-dev", [REF])
    outside = capture_shaped(tmp_path / "elsewhere", "run-linked", [REF])
    (capsules / "run-linked").symlink_to(outside, target_is_directory=True)

    inventory = scan_capsules(capsules)
    assert [i.item_id for i in inventory.items] == ["run-dev"]
    assert [u.name for u in inventory.unreadable] == ["run-linked"]
    assert [i.item_id for i in enumerate_capsules(capsules)] == ["run-dev"]

    store = _store(tmp_path / "dek.db")
    records = _run(capsules, dry_run=False, store=store)
    assert records == {
        "run-dev": (SweepOutcome.SKIPPED, "inventory_incomplete: run-linked")
    }
    assert store.get_dek(SUBJECT) is not None
    assert (outside / "capsule.yaml").is_file(), "the link target was touched"


# ---------------------------------------------------------------------------
# CLI: plan, apply --dry-run and status show the refusal; JSON has the full list
# ---------------------------------------------------------------------------


@pytest.fixture
def cli_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """An isolated NOVAFABRIC_HOME with a crypto-shred policy and a live DEK."""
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
    _store(home / "dek.db").close()
    policy = cwd / ".novafabric" / "registries" / "reg" / "retention-policy.yaml"
    policy.parent.mkdir(parents=True)
    policy.write_text(
        "version: 1\nregistry: reg\nretention_days: 0\ninclude_capture_capsules: true\n"
        "bindings:\n  - id: shred\n    match: {age: PT0S}\n    window: PT0S\n"
        "    action: crypto-shred\n"
    )
    capsules = home / "capsules"
    capture_shaped(capsules, "run-dev", [REF])
    for i in range(INVENTORY_INCOMPLETE_SHOWN + 2):
        break_manifest(capture_shaped(capsules, f"run-broken-{i:02d}", [REF]))
    return home


def _invoke(args: list[str]) -> dict[str, object]:
    result = runner.invoke(app, ["retention", *args, "-r", "reg", "--json"])
    assert isinstance(result.exception, SystemExit) or result.exception is None, result.exception
    assert result.exit_code == 0, result.output
    payload: dict[str, object] = json.loads(result.stdout)
    return payload


_BROKEN = [f"run-broken-{i:02d}" for i in range(INVENTORY_INCOMPLETE_SHOWN + 2)]


@pytest.mark.parametrize("args", [["plan"], ["apply", "--dry-run"]], ids=["plan", "dry-run"])
def test_cli_preview_shows_the_refusal_and_the_full_list(
    cli_home: Path, args: list[str]
) -> None:
    payload = _invoke(args)
    assert payload["mode"] == "dry-run"
    assert payload["due"] == [], "the preview offers a shred apply would refuse"
    [record] = payload["held"]  # type: ignore[misc]
    assert (record["item_id"], record["outcome"]) == ("run-dev", "skipped")
    assert record["reason"].endswith(" … and 2 more")
    assert payload["unknown_subjects"] == {
        "unreadable_capsules": _BROKEN, "redaction_manifest_unreadable": [],
    }
    store = DEKStore(cli_home / "dek.db")
    try:
        assert store.get_dek(SUBJECT) is not None
    finally:
        store.close()


def test_cli_status_counts_the_refusal(cli_home: Path) -> None:
    payload = _invoke(["status"])
    [row] = payload["bindings"]  # type: ignore[misc]
    assert (row["due_now"], row["due_now_refused"]) == (1, 1)
    assert payload["unknown_subjects"]["unreadable_capsules"] == _BROKEN  # type: ignore[index]


def test_cli_text_preview_names_the_unreadable_capsules(cli_home: Path) -> None:
    result = runner.invoke(app, ["retention", "plan", "-r", "reg"])
    assert result.exit_code == 0, result.output
    text = " ".join(result.output.split())  # Rich wraps long lines
    assert "22 capsule(s) could not be read" in text
    assert "and 2 more" in text
