"""What the sibling check of a crypto-shred covers, and what the command says it does not.

A subject's key is shared by all of its capsules. ``nova retention apply`` destroys it only
when it sees no capsule that still needs it, so what it does not look at must be small and
named: a directory is not skipped for its name, the plan is made again after the
confirmation prompt, and the capsules it never reads are announced before the question.
"""

from __future__ import annotations

import json
import os
import shutil
import sqlite3
from collections.abc import Callable
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import pytest
import yaml
from click.testing import Result
from typer.testing import CliRunner

from novafabric.cli import retention as cli_retention
from novafabric.cli.main import app
from novafabric.pii.capture_stage import SubjectEnvelopeStage
from novafabric.pii.dek import DEKStore
from novafabric.pii.envelope import subject_ref, subjects_opened
from novafabric.retention import sweep as sweep_mod
from novafabric.retention.actions import SweepExecutor
from novafabric.retention.holds import active_hold_ids, place_hold, release_hold
from novafabric.retention.models import PlannedDecision, SweepOutcome
from novafabric.retention.sweep import HoldContext, load_bindings, plan_sweep, scan_capsules
from novafabric.storage._local_worm import LocalWormAdapter

SUBJECT = "alice"
PEPPER = "retention-test-pepper"
runner = CliRunner()


def _capsule(capsules: Path, run_id: str, env: str = "dev", days: int = 400) -> Path:
    d = capsules / run_id
    d.mkdir(parents=True)
    created = datetime.now(timezone.utc) - timedelta(days=days)
    (d / "capsule.yaml").write_text(yaml.dump({
        "run_id": run_id, "created_at": created.isoformat(), "deployment_environment": env,
    }))
    entry = {"protection": "envelope", "subject_id_hmac": subject_ref(PEPPER.encode(), SUBJECT)}
    (d / "redaction_manifest.json").write_text(json.dumps({"entries": [entry]}))
    return d


@pytest.fixture
def capsules(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """The store of a home with a live key and one capsule, ``run-dev``, due for a shred."""
    home = tmp_path / "home"
    policy = home / "registries" / "reg" / "retention-policy.yaml"
    policy.parent.mkdir(parents=True)
    policy.write_text(
        "version: 1\nregistry: reg\nretention_days: 0\ninclude_capture_capsules: true\n"
        "bindings:\n  - id: shred\n    match: {deployment_environment: dev}\n"
        "    window: P90D\n    action: crypto-shred\n"
    )
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("HOME", str(tmp_path / "user-home"))
    monkeypatch.setenv("NOVAFABRIC_HOME", str(home))
    monkeypatch.setenv("NOVA_PII_PEPPER", PEPPER)
    monkeypatch.setenv("NOVAFABRIC_AUDIT_LOG_PATH", str(tmp_path / "audit.jsonl"))
    monkeypatch.delenv("NOVAFABRIC_CAPSULE_DIR", raising=False)
    # These tests are about which capsules keep a key, not about the Art.17(3)(b) window,
    # which a preview judges too and which the key made here is inside.
    monkeypatch.setenv("NOVA_AI_ACT_RETENTION_MONTHS", "0")
    store = DEKStore(home / "dek.db")
    store.get_or_create_dek(SUBJECT)
    store.close()
    _capsule(home / "capsules", "run-dev")
    return home / "capsules"


def _key_is_live(capsules: Path) -> bool:
    store = DEKStore(capsules.parent / "dek.db")
    try:
        return store.get_dek(SUBJECT) is not None
    finally:
        store.close()


def _retention(*args: str) -> Result:
    result = runner.invoke(app, ["retention", *args, "-r", "reg"])
    assert result.exit_code == 0, result.output
    return result


def _apply(*args: str) -> Result:
    return _retention("apply", "--retention-months", "0", *args)


def _reason() -> str:
    """The reason in the last audit entry."""
    lines = Path(os.environ["NOVAFABRIC_AUDIT_LOG_PATH"]).read_text().splitlines()
    return str(json.loads(lines[-1])["details"].get("reason"))


# ---------------------------------------------------------------------------
# lost+found is the file system's own only at a mount point, owned by root
# ---------------------------------------------------------------------------

_no_permissions = pytest.mark.skipif(
    os.name == "nt" or os.geteuid() == 0, reason="needs file permissions"
)


@_no_permissions
@pytest.mark.parametrize("mounted", [True, False])
@pytest.mark.parametrize("by_root", [True, False])
def test_lost_and_found_is_not_exempt_by_its_name(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, mounted: bool, by_root: bool
) -> None:
    capsules = tmp_path / "capsules"
    closed = _capsule(capsules, "lost+found")
    closed.chmod(0)
    monkeypatch.setattr(sweep_mod, "_ROOT_UID", os.getuid() if by_root else os.getuid() + 1)
    monkeypatch.setattr(os.path, "ismount", lambda p: mounted and Path(p) == capsules.resolve())
    try:
        unreadable = [u.path for u in scan_capsules(capsules).unreadable]
    finally:
        closed.chmod(0o700)

    assert unreadable == ([] if mounted and by_root else [closed])


@_no_permissions
def test_a_closed_capsule_named_lost_and_found_keeps_the_key(capsules: Path) -> None:
    closed = _capsule(capsules, "lost+found", env="prod")
    closed.chmod(0)
    try:
        _apply("--yes")
    finally:
        closed.chmod(0o700)

    assert _reason() == f"inventory_incomplete: {closed}"
    assert _key_is_live(capsules)


def test_a_link_named_lost_and_found_is_not_exempt(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    capsules = tmp_path / "capsules"
    capsules.mkdir()
    (capsules / "lost+found").symlink_to(tmp_path / "not-mounted")
    monkeypatch.setattr(sweep_mod, "_ROOT_UID", os.getuid())
    monkeypatch.setattr(os.path, "ismount", lambda _: True)

    assert [u.name for u in scan_capsules(capsules).unreadable] == ["lost+found"]


# ---------------------------------------------------------------------------
# The capsules are read again after the confirmation prompt
# ---------------------------------------------------------------------------


def _at_the_prompt(monkeypatch: pytest.MonkeyPatch, happens: Callable[[], object]) -> None:
    def confirm(*_: object, **__: object) -> bool:
        happens()
        return True

    monkeypatch.setattr("typer.confirm", confirm)


def test_nothing_new_at_the_prompt_shreds_as_before(
    capsules: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _at_the_prompt(monkeypatch, lambda: None)
    _apply()
    assert not _key_is_live(capsules)


@pytest.mark.parametrize("env", ["prod", "dev"])
def test_a_capsule_that_arrives_at_the_prompt_keeps_the_key(
    capsules: Path, monkeypatch: pytest.MonkeyPatch, env: str
) -> None:
    """Also one that a binding covers: the question did not name it."""
    _at_the_prompt(monkeypatch, lambda: _capsule(capsules, "run-new", env=env))
    _apply()
    assert _reason() == "subject_in_retained_capsule: run-new"
    assert _key_is_live(capsules)


def test_a_capture_that_starts_at_the_prompt_keeps_the_key(
    capsules: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _at_the_prompt(
        monkeypatch, lambda: (_capsule(capsules, "run-new") / "capsule.yaml").unlink()
    )
    out = _apply("--json").stdout
    payload = json.loads(out[out.index("{"):])  # after the question
    assert payload["held"][0]["reason"] == f"inventory_incomplete: {capsules / 'run-new'}"
    assert payload["unknown_subjects"]["unreadable_capsules"] == ["run-new"]
    assert _key_is_live(capsules)


def test_a_store_that_goes_away_at_the_prompt_keeps_the_key(
    capsules: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _at_the_prompt(monkeypatch, lambda: shutil.move(capsules, capsules.parent / "elsewhere"))
    result = runner.invoke(app, ["retention", "apply", "-r", "reg", "--retention-months", "0"])
    assert result.exit_code == 1
    assert "Nothing was planned or applied" in " ".join(result.output.split())
    assert _key_is_live(capsules)


def test_a_due_capsule_replaced_at_the_prompt_keeps_the_key(
    capsules: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A second due capsule becomes one that is not due, under the same name."""
    _capsule(capsules, "run-two")

    def replace() -> None:
        shutil.rmtree(capsules / "run-two")
        _capsule(capsules, "run-two", days=1)

    _at_the_prompt(monkeypatch, replace)
    _apply()
    assert _key_is_live(capsules)


# ---------------------------------------------------------------------------
# The whole plan is made again after the prompt: only what is due in both is shredded
# ---------------------------------------------------------------------------


def _policy_file(capsules: Path) -> Path:
    return capsules.parent / "registries" / "reg" / "retention-policy.yaml"


def _reasons() -> dict[str, tuple[str, str | None]]:
    """``{capsule: (outcome, reason)}`` from the audit log."""
    lines = Path(os.environ["NOVAFABRIC_AUDIT_LOG_PATH"]).read_text().splitlines()
    details = [json.loads(line)["details"] for line in lines]
    return {d["item_id"]: (d["outcome"], d.get("reason")) for d in details if "item_id" in d}


def _lock(capsules: Path, run_id: str, registry: str = "reg") -> None:
    db = capsules.parent / "registries" / registry / "worm.db"
    db.parent.mkdir(parents=True, exist_ok=True)
    LocalWormAdapter(db).put(run_id, b"x", retention_days=3650)


def _edit(path: Path, old: str, new: str) -> None:
    text = path.read_text()
    assert old in text
    path.write_text(text.replace(old, new))


_SIBLING_CHANGES: dict[str, tuple[Callable[[Path], object], str]] = {
    "locked": (lambda c: _lock(c, "run-two"), "worm_hold"),
    "sealed": (lambda c: (c / "run-two" / ".seal").mkdir(), "window_not_due_by_signed_date"),
    "names_another_run": (
        lambda c: _edit(c / "run-two" / "capsule.yaml", "run_id: run-two", "run_id: run-six"),
        "identity_mismatch",
    ),
}


@pytest.mark.parametrize("change", sorted(_SIBLING_CHANGES))
def test_a_due_sibling_held_at_the_prompt_keeps_the_key(
    capsules: Path, monkeypatch: pytest.MonkeyPatch, change: str
) -> None:
    _capsule(capsules, "run-two")
    happens, why = _SIBLING_CHANGES[change]
    _at_the_prompt(monkeypatch, lambda: happens(capsules))
    _apply()

    assert _key_is_live(capsules)
    reasons = _reasons()
    assert reasons["run-dev"] == ("skipped", "subject_in_retained_capsule: run-two")
    outcome, reason = reasons["run-two"]
    assert outcome == "skipped" and (reason or "").startswith(why), reason


#: Changes of the policy that reach ``run-two`` and not ``run-dev``, with the reason each
#: of the two capsules is then kept for. A hold on a sibling refuses the shred by name.
_SIBLING_ONLY_POLICY_CHANGES: dict[str, tuple[str, str, str, str]] = {
    "a legal hold": (
        "bindings:\n",
        "bindings:\n  - id: keep\n    match: {deployment_environment: prod}\n"
        "    window: P1D\n    action: crypto-shred\n    legal_hold: true\n",
        "legal_hold_active: binding:reg/keep",
        "legal_hold_active",
    ),
    "a longer window": (
        "P91D", "P10Y", "subject_in_retained_capsule: run-two", "no_longer_due"
    ),
}


@pytest.mark.parametrize("change", sorted(_SIBLING_ONLY_POLICY_CHANGES))
def test_a_policy_change_at_the_prompt_that_reaches_only_a_sibling_keeps_the_key(
    capsules: Path, monkeypatch: pytest.MonkeyPatch, change: str
) -> None:
    """``run-dev`` stays due by the policy; the key is kept for ``run-two`` alone."""
    _capsule(capsules, "run-two", env="prod")
    with _policy_file(capsules).open("a") as policy:  # due when the question is asked
        policy.write(
            "  - id: shred-prod\n    match: {deployment_environment: prod}\n"
            "    window: P91D\n    action: crypto-shred\n"
        )
    old, new, of_dev, of_two = _SIBLING_ONLY_POLICY_CHANGES[change]
    _at_the_prompt(monkeypatch, lambda: _edit(_policy_file(capsules), old, new))
    _apply()

    assert _key_is_live(capsules)
    reasons = _reasons()
    assert reasons["run-dev"] == ("skipped", of_dev)
    outcome, reason = reasons["run-two"]
    assert outcome == "skipped" and (reason or "").startswith(of_two), reason


_POLICY_CHANGES = {
    "a legal hold": (
        "bindings:\n",
        "bindings:\n  - id: keep\n    match: {deployment_environment: dev}\n"
        "    window: P1D\n    action: crypto-shred\n    legal_hold: true\n",
        "legal_hold_active",
    ),
    "a longer window": ("P90D", "P10Y", "no_longer_due"),
    "a disabled binding": (
        "action: crypto-shred\n", "action: crypto-shred\n    enabled: false\n",
        "no_longer_due",
    ),
    "another action": ("action: crypto-shred", "action: purge", "no_longer_due"),
    "no opt-in": (
        "include_capture_capsules: true", "include_capture_capsules: false",
        "no_longer_due",
    ),
}


@pytest.mark.parametrize("change", sorted(_POLICY_CHANGES))
def test_a_policy_that_changes_at_the_prompt_keeps_the_key(
    capsules: Path, monkeypatch: pytest.MonkeyPatch, change: str
) -> None:
    old, new, why = _POLICY_CHANGES[change]
    _at_the_prompt(monkeypatch, lambda: _edit(_policy_file(capsules), old, new))
    _apply()

    assert _key_is_live(capsules)
    assert (capsules / "run-dev").is_dir()  # nor is it purged: the question said shred
    outcome, reason = _reasons()["run-dev"]
    assert outcome == "skipped" and (reason or "").startswith(why), reason


def test_a_policy_that_covers_more_at_the_prompt_does_not_free_the_key(
    capsules: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Due in the second plan only: the question did not name it."""
    _capsule(capsules, "run-prod", env="prod")
    _at_the_prompt(monkeypatch, lambda: _edit(_policy_file(capsules), "dev}", "[dev, prod]}"))
    _apply()
    assert _key_is_live(capsules)
    assert _reasons() == {"run-dev": ("skipped", "subject_in_retained_capsule: run-prod")}


def test_a_policy_that_cannot_be_read_after_the_prompt_stops_the_command(
    capsules: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _at_the_prompt(monkeypatch, lambda: _policy_file(capsules).write_text("bindings: [\n"))
    result = runner.invoke(app, ["retention", "apply", "-r", "reg", "--retention-months", "0"])
    assert result.exit_code == 1
    assert _key_is_live(capsules)


def test_an_unreadable_capsule_that_is_gone_after_the_prompt_still_blocks(
    capsules: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Nobody could read whose data it holds, and it may only have been moved."""
    broken = _capsule(capsules, "run-broken")
    (broken / "capsule.yaml").write_text("run_id: [\n")
    _at_the_prompt(monkeypatch, lambda: shutil.move(broken, capsules.parent / "run-broken"))
    _apply()
    assert _reason() == f"inventory_incomplete: {broken}"
    assert _key_is_live(capsules)


def test_an_unreadable_capsule_repaired_at_the_prompt_is_judged_as_it_is(
    capsules: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    manifest = _capsule(capsules, "run-broken", env="prod") / "capsule.yaml"
    good = manifest.read_text()
    manifest.write_text("run_id: [\n")
    _at_the_prompt(monkeypatch, lambda: manifest.write_text(good))
    _apply()
    assert _reason() == "subject_in_retained_capsule: run-broken"
    assert _key_is_live(capsules)


def _execute(
    capsules: Path, hold_check: Callable[[PlannedDecision], str | None]
) -> dict[str, tuple[SweepOutcome, str | None]]:
    inventory = scan_capsules(capsules)
    plan = plan_sweep(
        inventory.items, load_bindings(_policy_file(capsules)), HoldContext()
    )
    store = DEKStore(capsules.parent / "dek.db")
    try:
        records = SweepExecutor(
            registry="reg", principal="t", audit_log=None, dek_store=store,
            retention_months=0, hold_check=hold_check, pepper=PEPPER.encode(),
        ).execute(plan, dry_run=False, inventory=inventory.items)
    finally:
        store.close()
    return {r.item_id: (r.outcome, r.reason) for r in records}


@pytest.mark.parametrize("fails", [False, True])
def test_the_locks_of_the_siblings_are_checked_right_before_the_key(
    capsules: Path, fails: bool
) -> None:
    """A lock that lands while the sweep runs is in neither plan."""
    _capsule(capsules, "run-two")

    def check(decision: PlannedDecision) -> str | None:
        if decision.item.item_id != "run-two":
            return None
        if fails:
            raise OSError("worm.db is gone")
        return "worm_hold"

    got = _execute(capsules, check)
    assert got["run-dev"] == (SweepOutcome.SKIPPED, "subject_in_retained_capsule: run-two")
    assert got["run-two"][0] is SweepOutcome.SKIPPED
    assert _key_is_live(capsules)


def test_a_hold_that_lands_while_the_siblings_are_checked_keeps_the_key(
    capsules: Path,
) -> None:
    """On another registry: only the check of the key itself reads those."""
    _capsule(capsules, "run-two")

    def check(decision: PlannedDecision) -> str | None:
        if decision.item.item_id == "run-two" and not active_hold_ids():
            place_hold("another-registry", "litigation", actor="legal")
        return None

    got = _execute(capsules, check)
    assert got["run-dev"] == (SweepOutcome.SKIPPED, "legal_hold_active")
    assert _key_is_live(capsules)


@pytest.mark.parametrize("locked", ["run-dev", "run-six", "run-two"])
@pytest.mark.parametrize("after", [1, 2, 3, 4])
def test_a_lock_that_lands_during_the_checks_keeps_the_key(
    capsules: Path, monkeypatch: pytest.MonkeyPatch, locked: str, after: int
) -> None:
    """Whichever capsule it names, and however many of the capsules were judged by then.

    The first is ``run-dev`` when its turn starts; the others are the look at all three
    right before the key is destroyed.
    """
    _capsule(capsules, "run-six")
    _capsule(capsules, "run-two")
    judged = 0
    real = cli_retention.worm_hold

    def judge_then_lock(*args: Any, **kwargs: Any) -> Any:
        nonlocal judged
        held = real(*args, **kwargs)
        judged += 1
        if judged == after:
            _lock(capsules, locked)
        return held

    monkeypatch.setattr(cli_retention, "worm_hold", judge_then_lock)
    _apply("--yes")

    assert judged >= after
    assert _key_is_live(capsules)
    reasons = _reasons()
    assert {outcome for outcome, _ in reasons.values()} == {"skipped"}
    own = locked == "run-dev"
    assert reasons["run-dev"][1] == (
        "worm_hold" if own else f"subject_in_retained_capsule: {locked}"
    )


def _while_it_runs(monkeypatch: pytest.MonkeyPatch, happens: Callable[[], object]) -> None:
    """*happens* once, after the second plan is made and before a key is destroyed."""
    real = cli_retention.worm_hold
    waiting = [happens]

    def judge(*args: Any, **kwargs: Any) -> Any:
        if waiting:
            waiting.pop()()
        return real(*args, **kwargs)

    monkeypatch.setattr(cli_retention, "worm_hold", judge)


_POLICY_FILE_CHANGES: dict[str, Callable[[Path], object]] = {
    **{
        name: lambda c, old=old, new=new: _edit(_policy_file(c), old, new)
        for name, (old, new, _) in _POLICY_CHANGES.items()
    },
    "unreadable": lambda c: _policy_file(c).write_text("bindings: [\n"),
    "gone": lambda c: _policy_file(c).unlink(),
    "a second copy": lambda c: _second_policy(c),
}


def _second_policy(capsules: Path) -> None:
    """A copy in the working directory, which the delete gates read too."""
    copy = Path.cwd() / ".novafabric" / "registries" / "reg" / "retention-policy.yaml"
    copy.parent.mkdir(parents=True)
    copy.write_text(_policy_file(capsules).read_text())


@pytest.mark.parametrize("change", sorted(_POLICY_FILE_CHANGES))
def test_a_policy_that_changes_while_the_sweep_runs_keeps_the_key(
    capsules: Path, monkeypatch: pytest.MonkeyPatch, change: str
) -> None:
    """A binding may now hold a sibling, or cover it for longer: the plan no longer says."""
    _capsule(capsules, "run-two")
    _while_it_runs(monkeypatch, lambda: _POLICY_FILE_CHANGES[change](capsules))
    _apply("--yes")

    assert _key_is_live(capsules)
    reasons = _reasons()
    assert {outcome for outcome, _ in reasons.values()} == {"skipped"}
    why = reasons["run-dev"][1] or ""
    # A binding that now holds is a hold on the capsule itself, and is named as one.
    assert why.startswith(
        ("retention_policy_changed", "retention_policy_unavailable")
        + (("legal_hold_active: binding:reg/",) if change == "a legal hold" else ())
    ), why


@pytest.mark.parametrize("env", ["prod", "dev"])
def test_a_capsule_that_arrives_while_the_sweep_runs_keeps_the_key(
    capsules: Path, monkeypatch: pytest.MonkeyPatch, env: str
) -> None:
    """Also one that a binding covers, and for all of the subject's capsules in that run."""
    _capsule(capsules, "run-two")
    _while_it_runs(monkeypatch, lambda: _capsule(capsules, "run-new", env=env))
    _apply("--yes")

    assert _key_is_live(capsules)
    assert _reasons()["run-dev"] == ("skipped", "subject_in_retained_capsule: run-new")
    assert _reasons()["run-two"][0] == "skipped"
    assert "run-new" not in _reasons()


def test_a_folder_that_becomes_a_capsule_while_the_sweep_runs_keeps_the_key(
    capsules: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A capture that had only made its folder when the plans were made."""
    (capsules / "run-new").mkdir()

    def finish() -> None:
        (capsules / "run-new").rmdir()
        _capsule(capsules, "run-new")

    _while_it_runs(monkeypatch, finish)
    _apply("--yes")
    assert _reason() == "subject_in_retained_capsule: run-new"
    assert _key_is_live(capsules)


def _of_bob(capsule: Path) -> Path:
    entry = {"protection": "envelope", "subject_id_hmac": subject_ref(PEPPER.encode(), "bob")}
    (capsule / "redaction_manifest.json").write_text(json.dumps({"entries": [entry]}))
    return capsule


@pytest.mark.parametrize("env", ["prod", "dev"])
def test_a_capsule_that_takes_a_known_name_while_the_sweep_runs_keeps_the_key(
    capsules: Path, monkeypatch: pytest.MonkeyPatch, env: str
) -> None:
    _of_bob(_capsule(capsules, "run-two", env="prod"))

    def swap() -> None:
        shutil.rmtree(capsules / "run-two")
        _capsule(capsules, "run-two", env=env)

    _while_it_runs(monkeypatch, swap)
    _apply("--yes")
    assert _reasons()["run-dev"] == ("skipped", "subject_in_retained_capsule: run-two")
    assert _key_is_live(capsules)


def test_a_capture_that_names_its_subject_while_the_sweep_runs_keeps_the_key(
    capsules: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Its manifest was there when the plans were made, and who it is about was not."""
    listed = _capsule(capsules, "run-two", env="prod") / "redaction_manifest.json"
    text = listed.read_text()
    listed.unlink()
    _while_it_runs(monkeypatch, lambda: listed.write_text(text))
    _apply("--yes")
    assert _reasons()["run-dev"] == ("skipped", "subject_in_retained_capsule: run-two")
    assert _key_is_live(capsules)


def test_a_capsule_that_takes_the_name_of_the_due_one_keeps_the_key(
    capsules: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def swap() -> None:
        shutil.rmtree(capsules / "run-dev")
        _capsule(capsules, "run-dev", days=1)

    _while_it_runs(monkeypatch, swap)
    _apply("--yes")
    assert _reason() == f"inventory_incomplete: {capsules / 'run-dev'}"
    assert _key_is_live(capsules)


def test_a_known_folder_that_changes_and_reads_the_same_does_not_keep_the_key(
    capsules: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A note beside the manifests, in the due capsule and in another one of the subject."""
    _capsule(capsules, "run-two")
    _of_bob(_capsule(capsules, "run-bob", env="prod"))

    def touch() -> None:
        for name in ("run-dev", "run-two", "run-bob"):
            (capsules / name / "note.txt").write_text("x")

    _while_it_runs(monkeypatch, touch)
    _apply("--yes")
    assert _reasons()["run-dev"] == ("applied", None)
    assert not _key_is_live(capsules)


def _unfinished(capsule: Path) -> None:
    (capsule / "capsule.yaml").unlink()


def _torn(capsule: Path) -> None:
    (capsule / "redaction_manifest.json").write_text("{")


def _unreadable(capsule: Path) -> None:
    (capsule / "capsule.yaml").write_text("[")


@pytest.mark.parametrize("spoil", [_unfinished, _torn, _unreadable])
def test_an_unknown_capsule_that_arrives_while_the_sweep_runs_keeps_the_key(
    capsules: Path, monkeypatch: pytest.MonkeyPatch, spoil: Callable[[Path], None]
) -> None:
    _while_it_runs(monkeypatch, lambda: spoil(_capsule(capsules, "run-new")))
    _apply("--yes")
    assert _reason() == f"inventory_incomplete: {capsules / 'run-new'}"
    assert _key_is_live(capsules)


def test_a_store_that_goes_away_while_the_sweep_runs_keeps_the_key(
    capsules: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Moved at the last look at the folder: earlier, the hold check notices it.
    def move_then_look(folder: Path, *known: Any) -> Any:
        shutil.move(folder, folder.parent / "elsewhere")
        return sweep_mod.arrived_since(folder, *known)

    monkeypatch.setattr(cli_retention, "arrived_since", move_then_look)
    _apply("--yes")
    assert _reason() == f"inventory_incomplete: {capsules}"
    assert _key_is_live(capsules)


def test_a_late_capsule_that_cannot_be_compared_keeps_the_key(
    capsules: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``run-dev`` names its subject by id, the other one by HMAC, and there is no pepper."""
    manifest = capsules / "run-dev" / "capsule.yaml"
    named = {**yaml.safe_load(manifest.read_text()), "metadata": {"pii_subject_id": SUBJECT}}
    manifest.write_text(yaml.dump(named))
    (capsules / "run-dev" / "redaction_manifest.json").unlink()
    monkeypatch.delenv("NOVA_PII_PEPPER")
    _while_it_runs(monkeypatch, lambda: _capsule(capsules, "run-new", env="prod"))
    _apply("--yes")
    assert _reason() == f"inventory_incomplete: {capsules / 'run-new'}"
    assert _key_is_live(capsules)


def test_what_arrives_for_someone_else_does_not_keep_the_key(
    capsules: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def arrive() -> None:
        entry = {"protection": "envelope", "subject_id_hmac": subject_ref(PEPPER.encode(), "bob")}
        (_capsule(capsules, "run-bob", env="prod") / "redaction_manifest.json").write_text(
            json.dumps({"entries": [entry]})
        )
        (_capsule(capsules, "run-plain", env="prod") / "redaction_manifest.json").unlink()
        (capsules / "an-empty-folder").mkdir()
        (capsules / "a-file").write_text("x")

    _while_it_runs(monkeypatch, arrive)
    _apply("--yes")
    assert _reasons()["run-dev"] == ("applied", None)
    assert not _key_is_live(capsules)


def test_locks_that_never_stop_changing_keep_the_key(
    capsules: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Locks of capsules that have nothing to do with it; still nobody saw a settled state."""
    real = cli_retention.read_worm_locks
    reads = 0

    def one_more_each_time(*args: Any, **kwargs: Any) -> Any:
        nonlocal reads
        reads += 1
        _lock(capsules, f"elsewhere-{reads}")
        return real(*args, **kwargs)

    monkeypatch.setattr(cli_retention, "read_worm_locks", one_more_each_time)
    _apply("--yes")
    assert _reason().startswith("hold_check_failed: ")
    assert _key_is_live(capsules)
    assert reads < 20


def test_a_lock_file_that_breaks_before_the_last_look_keeps_the_key(
    capsules: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _lock(capsules, "elsewhere")
    real = cli_retention.worm_hold

    def judge_then_break(*args: Any, **kwargs: Any) -> Any:
        held = real(*args, **kwargs)
        (_policy_file(capsules).parent / "worm.db").write_bytes(b"")
        return held

    monkeypatch.setattr(cli_retention, "worm_hold", judge_then_break)
    _apply("--yes")
    assert _reason().startswith("worm_state_unavailable: ")
    assert _key_is_live(capsules)


def _held_once(run_id: str, *, turn: int, fails: bool = False) -> Callable[..., str | None]:
    """A check that holds *run_id* only the *turn*-th time it is asked about it."""
    asked = 0

    def check(decision: PlannedDecision) -> str | None:
        nonlocal asked
        if decision.item.item_id != run_id:
            return None
        asked += 1
        if asked != turn:
            return None
        if fails:
            raise OSError("cannot be read just now")
        return "worm_hold"

    return check


@pytest.mark.parametrize("fails", [False, True])
@pytest.mark.parametrize("turn", [1, 2])
def test_a_key_that_was_refused_once_is_kept_for_the_whole_pass(
    capsules: Path, turn: int, fails: bool
) -> None:
    """The lock ends while the sweep runs: the first record must stay true."""
    _capsule(capsules, "run-two")

    got = _execute(capsules, _held_once("run-dev", turn=turn, fails=fails))
    assert got["run-dev"][0] is SweepOutcome.SKIPPED
    assert (got["run-dev"][1] or "").startswith("hold_check_failed" if fails else "worm_hold")
    assert got["run-two"] == (SweepOutcome.SKIPPED, "subject_in_retained_capsule: run-dev")
    assert _key_is_live(capsules)

    # The next pass starts anew.
    assert _execute(capsules, lambda _: None)["run-dev"][0] is SweepOutcome.APPLIED
    assert not _key_is_live(capsules)


def test_a_hold_released_during_the_pass_does_not_free_the_key(
    capsules: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A hold of another registry, seen by the key store only."""
    _capsule(capsules, "run-two")
    hold = place_hold("another-registry", "litigation", actor="legal")

    def check(decision: PlannedDecision) -> str | None:
        if decision.item.item_id == "run-two":
            release_hold(hold.hold_id, actor="legal")
        return None

    got = _execute(capsules, check)
    assert got["run-dev"] == (SweepOutcome.SKIPPED, "legal_hold_active")
    assert got["run-two"] == (SweepOutcome.SKIPPED, "subject_in_retained_capsule: run-dev")
    assert _key_is_live(capsules)


def _names(capsule: Path, *subjects: str) -> None:
    entries = [
        {"protection": "envelope", "subject_id_hmac": subject_ref(PEPPER.encode(), who)}
        for who in subjects
    ]
    (capsule / "redaction_manifest.json").write_text(json.dumps({"entries": entries}))


@pytest.mark.parametrize("several", ["run-a", "run-z"])  # its turn is before, or after
def test_a_capsule_of_several_subjects_keeps_their_keys(capsules: Path, several: str) -> None:
    """One item has one receipt, and a restore repeats the shred of the subject in it only."""
    store = DEKStore(capsules.parent / "dek.db")
    store.get_or_create_dek("bob")
    _names(_capsule(capsules, several), SUBJECT, "bob")
    expected = {
        several: "several_pii_subjects",
        "run-dev": f"subject_in_retained_capsule: {several}",
    }
    held = json.loads(_retention("plan", "--json").stdout)["held"]
    assert {r["item_id"]: r["reason"] for r in held} == expected

    _apply("--yes")
    try:
        assert _reasons() == {item: ("skipped", why) for item, why in expected.items()}
        assert store.get_dek("bob") is not None and _key_is_live(capsules)
    finally:
        store.close()


@pytest.mark.parametrize("item", ["run-a", "run-z"])  # its turn is before, or after
@pytest.mark.parametrize(
    ("who", "pepper", "why"),
    [
        ("bob", True, "several_pii_subjects"),
        ("bob", False, "pii_pepper_unavailable"),  # it may be anyone's HMAC
        (SUBJECT, True, None),
        (SUBJECT, False, "pii_pepper_unavailable"),
    ],
)
def test_an_id_and_an_hmac_of_one_capsule_must_be_of_one_subject(
    capsules: Path, monkeypatch: pytest.MonkeyPatch,
    item: str, who: str, pepper: bool, why: str | None,
) -> None:
    both, by_id = _capsule(capsules, item), capsules / "run-dev"
    for capsule in (both, by_id):
        manifest = yaml.safe_load((capsule / "capsule.yaml").read_text())
        manifest["metadata"] = {"pii_subject_id": SUBJECT}
        (capsule / "capsule.yaml").write_text(yaml.dump(manifest))
    _names(both, who)
    (by_id / "redaction_manifest.json").unlink()
    if not pepper:
        monkeypatch.delenv("NOVA_PII_PEPPER")
    other = f"subject_in_retained_capsule: {item}" if pepper else why
    expected = {item: why, "run-dev": other} if why else {}

    held = json.loads(_retention("plan", "--json").stdout)["held"]
    assert {r["item_id"]: r["reason"] for r in held} == expected
    _apply("--yes")
    if why:
        assert _reasons() == {name: ("skipped", said) for name, said in expected.items()}
    assert _key_is_live(capsules) is bool(why)


def _name_by_id(capsule: Path, subject: str) -> None:
    manifest = yaml.safe_load((capsule / "capsule.yaml").read_text())
    manifest["metadata"] = {"pii_subject_id": subject}
    (capsule / "capsule.yaml").write_text(yaml.dump(manifest))


@pytest.mark.parametrize("ids", [True, False], ids=["id and hmac", "hmac only"])
@pytest.mark.parametrize("pepper", [True, False])
@pytest.mark.parametrize("kept_by", ["lock", "hold", "not due"])
def test_a_kept_capsule_keeps_the_key_whatever_else_it_names(
    capsules: Path, monkeypatch: pytest.MonkeyPatch, kept_by: str, pepper: bool, ids: bool
) -> None:
    """``run-x`` needs the key of ``alice``, whom ``run-dev`` names by id only."""
    kept = _capsule(capsules, "run-x", env="prod" if kept_by == "not due" else "dev")
    if ids:
        _name_by_id(kept, "bob")
    _name_by_id(capsules / "run-dev", SUBJECT)
    (capsules / "run-dev" / "redaction_manifest.json").unlink()
    if kept_by == "lock":
        _lock(capsules, "run-x")
    if kept_by == "hold":
        place_hold("reg", "litigation", actor="legal")
    if not pepper:
        monkeypatch.delenv("NOVA_PII_PEPPER")
    held = json.loads(_retention("plan", "--json").stdout)["held"]
    plan = {r["item_id"]: r["reason"] for r in held}
    _apply("--yes")

    assert _key_is_live(capsules)
    said = _reasons()["run-dev"]
    assert said[0] == "skipped" and plan["run-dev"] == said[1]
    if kept_by != "hold":  # which holds every item
        assert said[1] == (
            "subject_in_retained_capsule: run-x" if pepper else "pii_pepper_unavailable"
        )


@pytest.mark.parametrize("pepper", [True, False])
def test_an_id_and_an_hmac_are_not_compared_without_the_pepper(
    capsules: Path, monkeypatch: pytest.MonkeyPatch, pepper: bool
) -> None:
    """``run-prod`` stays, and may be of the subject that ``run-dev`` names by its id."""
    _capsule(capsules, "run-prod", env="prod")
    manifest = yaml.safe_load((capsules / "run-dev" / "capsule.yaml").read_text())
    manifest["metadata"] = {"pii_subject_id": SUBJECT}
    (capsules / "run-dev" / "capsule.yaml").write_text(yaml.dump(manifest))
    (capsules / "run-dev" / "redaction_manifest.json").unlink()
    if not pepper:
        monkeypatch.delenv("NOVA_PII_PEPPER")
    why = "subject_in_retained_capsule: run-prod" if pepper else "pii_pepper_unavailable"
    assert json.loads(_retention("plan", "--json").stdout)["held"][0]["reason"] == why
    _apply("--yes")
    assert _reason() == why
    assert _key_is_live(capsules)


# ---------------------------------------------------------------------------
# A destroyed key goes on record, by the run that destroyed it or by the next one
# ---------------------------------------------------------------------------


def _run_that_cannot_write(monkeypatch: pytest.MonkeyPatch, method: str) -> Result:
    def broken(*_: object, **__: object) -> None:
        raise OSError(5, "Input/output error")

    with pytest.MonkeyPatch.context() as patch:
        if method == "receipt":
            patch.setattr("novafabric.retention.actions.atomic_write_bytes", broken)
        else:
            patch.setattr("novafabric.audit.AuditLog.append", broken)
        return runner.invoke(
            app, ["retention", "apply", "-r", "reg", "--retention-months", "0", "--yes"]
        )


@pytest.mark.parametrize("gone", [True, False], ids=["capsule gone", "not due any more"])
def test_a_run_with_no_key_to_destroy_records_the_shred_of_an_earlier_one(
    capsules: Path, monkeypatch: pytest.MonkeyPatch, gone: bool
) -> None:
    result = _run_that_cannot_write(monkeypatch, "audit")
    assert result.exit_code == 1 and not _key_is_live(capsules)
    shutil.rmtree(capsules / "run-dev")
    if not gone:
        _capsule(capsules, "run-dev", env="prod")

    preview = _retention("apply", "--dry-run")
    assert "on record now" not in preview.output  # a preview writes nothing
    out = " ".join(_retention("apply").output.split())  # nothing is due: it does not ask
    assert "destroyed the key of run-dev" in out and "on record now" in out
    assert _reasons()["run-dev"][0] == "applied"
    [receipt] = (capsules.parent / "evidence" / "erasure").glob("shred.*.receipt.json")
    assert json.loads(receipt.read_text())["capsule_ids_affected"] == ["run-dev"]
    assert "on record now" not in _retention("apply").output


def test_a_receipt_that_cannot_be_written_fails_the_command(
    capsules: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    for again in (False, True):  # by the next run too, for as long as it is missing
        result = _run_that_cannot_write(monkeypatch, "receipt")
        assert result.exit_code == 1
        assert "the receipt of run-dev could not be written" in " ".join(result.output.split())
        status, reason = _reasons()["run-dev"]
        assert status == "applied"
        expected = "already_shredded" if again else "receipt_not_written: "
        assert (reason or "").startswith(expected)
    _retention("apply", "--yes")
    [receipt] = (capsules.parent / "evidence" / "erasure").glob("*.receipt.json")
    assert json.loads(receipt.read_text())["subject_id"] == SUBJECT


@pytest.mark.parametrize(
    ("column", "value"),
    [("receipt_json", "'x'"), ("record_json", "'x'"), ("record_id", "'x'"), ("record_id", "NULL")],
)
def test_a_note_that_cannot_be_used_fails_every_run(
    capsules: Path, monkeypatch: pytest.MonkeyPatch, column: str, value: str
) -> None:
    """A key is gone, and nothing says whose: an older backup would bring it back unseen."""
    _run_that_cannot_write(monkeypatch, "audit")
    shutil.rmtree(capsules / "run-dev")
    db = capsules.parent / "dek.db"
    conn = sqlite3.connect(db)
    conn.execute(f"UPDATE unrecorded_erasures SET {column} = {value}")
    conn.commit()

    for _ in range(2):
        result = runner.invoke(app, ["retention", "apply", "-r", "reg"])
        said = " ".join(result.output.split())
        assert result.exit_code == 1, result.output
        assert "Error: a key was destroyed" in said and "unrecorded_erasures" in said
        assert SUBJECT not in said
    log = Path(os.environ["NOVAFABRIC_AUDIT_LOG_PATH"])
    assert not log.exists() or not log.read_text()
    conn.execute("DELETE FROM unrecorded_erasures")  # what the documentation says
    conn.commit()
    conn.close()
    _retention("apply")


@pytest.mark.parametrize("column", ["receipt_json", "record_json", "record_id"])
def test_a_note_that_is_not_text_stops_only_itself(
    capsules: Path, monkeypatch: pytest.MonkeyPatch, column: str
) -> None:
    _run_that_cannot_write(monkeypatch, "audit")
    store = DEKStore(capsules.parent / "dek.db")
    store.get_or_create_dek(SUBJECT)
    store.close()
    conn = sqlite3.connect(capsules.parent / "dek.db")
    conn.execute(  # a damaged copy, ahead of the good note
        "INSERT INTO unrecorded_erasures (rowid, record_id, receipt_json, record_json) "
        "SELECT rowid - 1, 'x' || record_id, receipt_json, record_json FROM unrecorded_erasures"
    )
    conn.execute(
        f"UPDATE unrecorded_erasures SET {column} = CAST({column} || x'ff' AS TEXT) "
        "WHERE record_id LIKE 'x%'"
    )
    conn.commit()
    conn.close()

    for _ in range(2):
        result = runner.invoke(
            app, ["retention", "apply", "-r", "reg", "--retention-months", "0", "--yes"]
        )
        assert result.exit_code == 1
        assert "Error: a key was destroyed" in " ".join(result.output.split())
        assert SUBJECT not in result.output
    assert not _key_is_live(capsules)  # the capsule was acted on
    lines = Path(os.environ["NOVAFABRIC_AUDIT_LOG_PATH"]).read_text().splitlines()
    applied = [json.loads(line)["details"] for line in lines]
    assert [d.get("reason") for d in applied] == [None, None, "already_shredded"]


@pytest.mark.parametrize("trouble", ["closed", "corrupt", "locked", "older", "none"])
def test_a_key_store_that_cannot_be_asked_for_notes_gives_a_warning(
    capsules: Path, trouble: str
) -> None:
    """Only a purge is due: it is done, and the exit code stays 0."""
    policy = capsules.parent / "registries" / "reg" / "retention-policy.yaml"
    policy.write_text(policy.read_text().replace("crypto-shred", "purge"))
    db = capsules.parent / "dek.db"
    if trouble == "closed" and os.geteuid() == 0:
        pytest.skip("needs file permissions")
    for side in [*db.parent.glob("dek.db-*"), *([db] if trouble == "none" else [])]:
        side.unlink()
    if trouble == "corrupt":
        db.write_bytes(b"not a database, and long enough to be read" * 9)
    if trouble == "closed":
        db.chmod(0)
    conn = sqlite3.connect(db if trouble in ("older", "locked") else ":memory:")
    try:
        if trouble == "older":
            conn.execute("DROP TABLE unrecorded_erasures")
            conn.commit()
        if trouble == "locked":
            conn.execute("PRAGMA journal_mode=DELETE")
            conn.execute("BEGIN EXCLUSIVE")
        result = _retention("apply", "--yes")
    finally:
        conn.close()
        if trouble == "closed":
            db.chmod(0o600)
    assert not (capsules / "run-dev").exists()
    warned = [line for line in result.stderr.splitlines() if "dek.db" in line]
    assert len(warned) == (0 if trouble in ("older", "none") else 1), result.stderr
    assert all(line.startswith("Warning: ") for line in warned)
    assert trouble != "none" or not db.exists()


def test_a_link_at_the_receipt_path_does_not_keep_a_shred_off_the_record(
    capsules: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _run_that_cannot_write(monkeypatch, "audit")
    shutil.rmtree(capsules / "run-dev")
    receipt = capsules.parent / "evidence" / "erasure" / "run-dev.receipt.json"
    receipt.unlink(missing_ok=True)
    receipt.parent.mkdir(parents=True, exist_ok=True)
    receipt.symlink_to(tmp_path / "elsewhere")

    _retention("apply")
    assert _reasons()["run-dev"] == ("applied", None)
    assert receipt.is_symlink() and not (tmp_path / "elsewhere").exists()
    [written] = receipt.parent.glob("shred.*.receipt.json")
    assert json.loads(written.read_text())["subject_id"] == SUBJECT


@pytest.mark.parametrize("command", [("plan",), ("apply", "--yes"), ("apply", "--dry-run")])
def test_a_shred_that_needs_the_pepper_says_how_to_give_it(
    capsules: Path, monkeypatch: pytest.MonkeyPatch, command: tuple[str, ...]
) -> None:
    """The table cuts the reason. The capsule that is kept is of someone else."""
    _names(_capsule(capsules, "run-prod", env="prod"), "bob")
    _name_by_id(capsules / "run-dev", SUBJECT)
    (capsules / "run-dev" / "redaction_manifest.json").unlink()
    assert "NOVA_PII_PEPPER" not in _retention(*command, "--json").stderr
    if command == ("apply", "--yes"):
        DEKStore(capsules.parent / "dek.db").get_or_create_dek(SUBJECT)
    monkeypatch.delenv("NOVA_PII_PEPPER")
    said = _retention(*command)
    assert len([x for x in said.stderr.splitlines() if "NOVA_PII_PEPPER" in x]) == 1
    assert _key_is_live(capsules)


def test_a_key_store_that_cannot_take_the_record_fails_the_command(
    capsules: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _run_that_cannot_write(monkeypatch, "audit")
    shutil.rmtree(capsules / "run-dev")

    def closed(*_: object) -> None:
        raise PermissionError(13, "Permission denied")

    monkeypatch.setattr(cli_retention, "open_dek_store", closed)
    result = runner.invoke(app, ["retention", "apply", "-r", "reg"])
    assert result.exit_code == 1
    assert "did not record it, and this run cannot either" in " ".join(result.output.split())


def test_a_damaged_key_store_does_not_stop_a_run_that_needs_no_key(capsules: Path) -> None:
    shutil.rmtree(capsules / "run-dev")
    for path in capsules.parent.glob("dek.db*"):
        path.unlink()
    (capsules.parent / "dek.db").write_bytes(b"not a database, and long enough to be read" * 9)
    _retention("apply")


@pytest.mark.parametrize("why", ["not due", "never settles"])
def test_a_reason_names_a_bounded_number_of_capsules(
    capsules: Path, monkeypatch: pytest.MonkeyPatch, why: str
) -> None:
    """It is written once per record: naming all of them grows with the square."""
    for n in range(25):
        _capsule(capsules, f"run-e{n:02}", env="prod" if why == "not due" else "dev")
    if why == "never settles":
        monkeypatch.setattr(cli_retention, "_LOCK_READS", 0)
    _apply("--yes")

    others = [reason or "" for _, reason in _reasons().values()]
    named = [r for r in others if r.startswith("subject_in_retained_capsule: ")]
    assert named and all(r.endswith(" … and 5 more") for r in named), named
    assert all(r.count("run-") == 20 for r in named)
    assert _key_is_live(capsules)


@pytest.mark.parametrize("torn", ["run-a", "run-z"])  # its turn is before, or after
def test_a_due_capsule_with_a_torn_redaction_manifest_keeps_the_key(
    capsules: Path, torn: str
) -> None:
    """Its manifest names the subject, and its own shred is refused in any case."""
    d = _capsule(capsules, torn)
    manifest = yaml.safe_load((d / "capsule.yaml").read_text())
    manifest["metadata"] = {"pii_subject_id": SUBJECT}
    (d / "capsule.yaml").write_text(yaml.dump(manifest))
    (d / "redaction_manifest.json").write_text("{")
    _apply("--yes")

    assert _reasons() == {
        torn: ("skipped", "redaction_manifest_unreadable"),
        "run-dev": ("skipped", f"subject_in_retained_capsule: {torn}"),
    }
    assert _key_is_live(capsules)


def test_a_lock_on_a_capsule_of_someone_else_does_not_keep_the_key(capsules: Path) -> None:
    other = _capsule(capsules, "run-other") / "redaction_manifest.json"
    entry = {"protection": "envelope", "subject_id_hmac": subject_ref(PEPPER.encode(), "bob")}
    other.write_text(json.dumps({"entries": [entry]}))

    got = _execute(
        capsules, lambda d: "worm_hold" if d.item.item_id == "run-other" else None
    )
    assert got["run-dev"][0] is SweepOutcome.APPLIED
    assert not _key_is_live(capsules)


# ---------------------------------------------------------------------------
# A capsule belongs to no registry: a lock or hold of any registry keeps the key
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("own_db", [False, True], ids=["default", "--worm-db"])
@pytest.mark.parametrize("when", ["before", "at the prompt", "during the checks"])
@pytest.mark.parametrize("locked", ["run-dev", "run-two"])
def test_a_lock_in_another_registry_keeps_the_key(
    capsules: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    locked: str, when: str, own_db: bool,
) -> None:
    _capsule(capsules, "run-two")
    args = []
    if own_db:  # it adds a database; it does not hide the others
        LocalWormAdapter(tmp_path / "mine.db").put("elsewhere", b"x", retention_days=1)
        args = ["--worm-db", str(tmp_path / "mine.db")]
    if when == "before":
        _lock(capsules, locked, "other")
    elif when == "at the prompt":
        _at_the_prompt(monkeypatch, lambda: _lock(capsules, locked, "other"))
    else:
        real = cli_retention.worm_hold

        def judge_then_lock(*args: Any, **kwargs: Any) -> Any:
            held = real(*args, **kwargs)
            _lock(capsules, locked, "other")
            return held

        monkeypatch.setattr(cli_retention, "worm_hold", judge_then_lock)
    _apply(*args, *([] if when == "at the prompt" else ["--yes"]))

    assert _key_is_live(capsules)
    reasons = _reasons()
    assert reasons[locked][0] == "skipped" and reasons["run-dev"][0] == "skipped"
    assert reasons["run-dev"][1] == (
        "worm_hold" if locked == "run-dev" else "subject_in_retained_capsule: run-two"
    )


def test_the_plan_shows_a_lock_or_hold_of_another_registry(capsules: Path) -> None:
    _capsule(capsules, "run-two")
    _lock(capsules, "run-dev", "other")
    held = json.loads(_retention("plan", "--json").stdout)["held"]
    assert {r["item_id"]: r["reason"] for r in held} == {
        "run-dev": "worm_hold", "run-two": "subject_in_retained_capsule: run-dev",
    }
    [row] = json.loads(_retention("status", "--json").stdout)["bindings"]
    assert (row["held"], row["due_now"], row["due_now_refused"]) == (1, 1, 1)
    place_hold("another-registry", "litigation", actor="legal")
    held = json.loads(_retention("plan", "--json").stdout)["held"]
    assert {r["reason"] for r in held} == {"legal_hold_active"}
    explained = json.loads(_retention("explain", "run-dev", "--json").stdout)
    assert explained["worm_locked_until"] is not None and explained["active_legal_holds"]


@pytest.mark.parametrize("at_prompt", [False, True])
def test_a_lock_file_of_another_registry_that_cannot_be_read_keeps_the_key(
    capsules: Path, monkeypatch: pytest.MonkeyPatch, at_prompt: bool
) -> None:
    db = capsules.parent / "registries" / "other" / "worm.db"
    db.parent.mkdir()
    if at_prompt:
        _at_the_prompt(monkeypatch, lambda: db.write_bytes(b""))
    else:
        db.write_bytes(b"")
    _apply(*([] if at_prompt else ["--yes"]))
    assert _reason().startswith(f"worm_state_unavailable: {db}")
    assert _key_is_live(capsules)


def test_a_lock_of_another_registry_does_not_stop_expire_metadata(capsules: Path) -> None:
    _edit(_policy_file(capsules), "action: crypto-shred", "action: expire-metadata")
    _lock(capsules, "run-dev", "other")
    _apply("--yes")
    assert _reasons()["run-dev"][0] == "applied"


# ---------------------------------------------------------------------------
# A due capsule whose subjects cannot be read is looked at as well
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("torn", ["run-a", "run-z"])  # its turn is before, or after
def test_a_lock_on_a_due_capsule_of_unknown_subjects_keeps_the_key(
    capsules: Path, monkeypatch: pytest.MonkeyPatch, torn: str
) -> None:
    (_capsule(capsules, torn) / "redaction_manifest.json").write_text("{")
    monkeypatch.setattr(
        cli_retention, "open_dek_store",  # after the second plan
        lambda home, real=cli_retention.open_dek_store: (_lock(capsules, torn), real(home))[1],
    )
    _apply("--yes")
    assert _reasons()["run-dev"] == ("skipped", f"inventory_incomplete: {torn}")
    assert _key_is_live(capsules)


def test_a_due_capsule_of_unknown_subjects_held_once_keeps_the_key(capsules: Path) -> None:
    (_capsule(capsules, "run-a") / "redaction_manifest.json").write_text("{")
    got = _execute(capsules, _held_once("run-a", turn=1))
    assert got["run-a"] == (SweepOutcome.SKIPPED, "worm_hold")
    assert got["run-dev"] == (SweepOutcome.SKIPPED, "inventory_incomplete: run-a")
    assert _key_is_live(capsules)


# ---------------------------------------------------------------------------
# An error keeps the key for the rest of the pass, too
# ---------------------------------------------------------------------------


def test_a_key_whose_shred_failed_once_is_kept_for_the_whole_pass(
    capsules: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _capsule(capsules, "run-two")
    real = DEKStore.erase_subject
    calls = 0

    def fails_once(self: DEKStore, *args: Any, **kwargs: Any) -> Any:
        nonlocal calls
        calls += 1
        if calls == 1:
            raise sqlite3.OperationalError("database is locked")
        return real(self, *args, **kwargs)

    monkeypatch.setattr(DEKStore, "erase_subject", fails_once)
    got = _execute(capsules, lambda _: None)
    assert got["run-dev"] == (SweepOutcome.ERROR, "backend_error: database is locked")
    assert got["run-two"] == (SweepOutcome.SKIPPED, "subject_in_retained_capsule: run-dev")
    assert _key_is_live(capsules)


# ---------------------------------------------------------------------------
# The preview shows the refusals of apply
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("args", [["plan"], ["apply", "--dry-run"]])
@pytest.mark.parametrize("named", [False, True], ids=["by-hmac", "by-id"])
def test_the_preview_shows_a_shred_that_a_retained_capsule_stops(
    capsules: Path, args: list[str], named: bool
) -> None:
    _capsule(capsules, "run-prod", env="prod")
    if named:
        for run_id in ("run-dev", "run-prod"):
            manifest = capsules / run_id / "capsule.yaml"
            manifest.write_text(
                manifest.read_text() + f"metadata: {{pii_subject_id: {SUBJECT}}}\n"
            )
            (capsules / run_id / "redaction_manifest.json").unlink()
    payload = json.loads(_retention(*args, "--json").stdout)
    assert payload["due"] == []
    [row] = payload["held"]
    assert (row["item_id"], row["reason"]) == (
        "run-dev", "subject_in_retained_capsule: run-prod"
    )


# ---------------------------------------------------------------------------
# What is not checked is said, before the question
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("args", [["plan"], ["apply", "--dry-run"], ["apply", "--yes"]])
def test_the_command_says_what_it_does_not_check(capsules: Path, args: list[str]) -> None:
    said = " ".join(_retention(*args, "--json").stderr.split())
    assert f"only capsules directly in {capsules} are checked" in said
    assert "another store" in said and "deeper" in said


def test_it_is_said_before_the_question(capsules: Path) -> None:
    result = runner.invoke(app, ["retention", "apply", "-r", "reg"], input="n\n")
    assert result.exit_code == 1
    assert result.output.index("another store") < result.output.index("retention action(s)?")


def test_nothing_is_said_when_no_key_may_be_destroyed(capsules: Path) -> None:
    shutil.rmtree(capsules / "run-dev")
    _capsule(capsules, "run-new", days=1)
    assert "another store" not in _retention("plan").output


# ---------------------------------------------------------------------------
# The key stays while a capsule that stays holds text that it opens. The capsule may name
# the subject by the HMAC of another NOVA_PII_PEPPER: the pepper is no part of the
# encryption, so the key itself says whose text it is.
# ---------------------------------------------------------------------------

OLD_PEPPER = "retention-test-pepper-of-before"
_PII = "contact someone@example.com"
_PLACES = ["outputs/stdout.txt", "model-calls.jsonl", "capsule.yaml"]


def _captured(
    capsule: Path, *, subject: str = SUBJECT, pepper: str = OLD_PEPPER,
    where: str = "outputs/stdout.txt", keys: Path | None = None,
) -> Path:
    """*capsule* as ``nova capture --pii-subject`` leaves it, written by its own stage."""
    db = keys or capsule.parents[1] / "dek.db"
    stage = SubjectEnvelopeStage(
        subject, pepper=pepper.encode(), dek_store_factory=lambda: DEKStore(db)
    )
    (capsule / "redaction_manifest.json").unlink()
    manifest = yaml.safe_load((capsule / "capsule.yaml").read_text())
    run_id, target = manifest["run_id"], capsule / where
    if where == "capsule.yaml":
        manifest.update(stage.mask_mapping({"command": _PII}, where, "capsule-yaml", run_id)[0])
        target.write_text(yaml.dump(manifest))
        stage.run(capsule, run_id, targets=[])
    else:
        target.parent.mkdir(exist_ok=True)
        line = json.dumps({"text": _PII}) if where.endswith(".jsonl") else _PII
        target.write_text(line + "\n")
        stage.run(capsule, run_id, targets=[(where, "trace")])
    assert "[NFPII:" in target.read_text()
    return capsule


def _new_key(capsules: Path, subject: str) -> None:
    store = DEKStore(capsules.parent / "dek.db")
    store.get_or_create_dek(subject)
    store.close()


def _erase(subject: str) -> None:
    result = runner.invoke(app, ["pii", "erase", subject, "--retention-months", "0"])
    assert result.exit_code == 0, result.output


_STAYS: dict[str, Callable[[Path, str], object]] = {
    "not due by a binding": lambda c, w: _captured(_capsule(c, "run-old", env="prod"), where=w),
    "not yet due": lambda c, w: _captured(_capsule(c, "run-old", days=10), where=w),
    "locked": lambda c, w: (
        _captured(_capsule(c, "run-old"), where=w), _lock(c, "run-old")
    ),
}


@pytest.mark.parametrize("where", _PLACES)
@pytest.mark.parametrize("stays", sorted(_STAYS))
def test_a_capsule_of_another_pepper_that_stays_keeps_the_key(
    capsules: Path, stays: str, where: str
) -> None:
    _STAYS[stays](capsules, where)
    held = json.loads(_retention("plan", "--json").stdout)["held"]
    previewed = {r["item_id"]: r["reason"] for r in held}

    _apply("--yes")

    assert _key_is_live(capsules)
    said = ("skipped", "subject_in_retained_capsule: run-old")
    assert _reasons()["run-dev"] == said
    assert previewed["run-dev"] == said[1]


def test_the_text_is_opened_with_the_run_id_of_the_manifest(capsules: Path) -> None:
    """A copy under another name stays (``identity_mismatch``), and its text still opens."""
    _captured(_capsule(capsules, "run-old"))
    (capsules / "run-old").rename(capsules / "run-copy")
    _apply("--yes")
    assert _key_is_live(capsules)
    assert _reasons()["run-dev"] == ("skipped", "subject_in_retained_capsule: run-copy")


def test_a_due_capsule_of_another_pepper_does_not_keep_the_key(capsules: Path) -> None:
    """It is to be shredded too, so nothing that must stay can lose its text."""
    _captured(_capsule(capsules, "run-old"))
    _apply("--yes")
    assert _reasons()["run-dev"] == ("applied", None)
    assert not _key_is_live(capsules)


@pytest.mark.parametrize("when", [_at_the_prompt, _while_it_runs], ids=["prompt", "during"])
def test_a_due_capsule_of_another_pepper_locked_meanwhile_keeps_the_key(
    capsules: Path, monkeypatch: pytest.MonkeyPatch, when: Callable[..., None]
) -> None:
    _captured(_capsule(capsules, "run-old"))
    when(monkeypatch, lambda: _lock(capsules, "run-old"))
    _apply(*([] if when is _at_the_prompt else ["--yes"]))
    assert _key_is_live(capsules)
    assert _reasons()["run-dev"] == ("skipped", "subject_in_retained_capsule: run-old")


def test_a_capsule_of_another_pepper_that_arrives_while_the_sweep_runs_keeps_the_key(
    capsules: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _while_it_runs(monkeypatch, lambda: _captured(_capsule(capsules, "run-old", env="prod")))
    _apply("--yes")
    assert _key_is_live(capsules)
    assert _reasons()["run-dev"] == ("skipped", "subject_in_retained_capsule: run-old")


def test_a_kept_capsule_whose_text_cannot_be_read_keeps_the_key(
    capsules: Path, tmp_path: Path
) -> None:
    old = _captured(_capsule(capsules, "run-old", env="prod"), where="model-calls.jsonl")
    elsewhere = tmp_path / "moved.jsonl"
    (old / "model-calls.jsonl").rename(elsewhere)
    (old / "model-calls.jsonl").symlink_to(elsewhere)

    _apply("--yes")

    assert _key_is_live(capsules)
    assert _reasons()["run-dev"] == ("skipped", "inventory_incomplete: run-old")


@pytest.mark.parametrize("break_it", ["link", "over the limit"])
def test_one_unexaminable_capsule_stops_the_shred_of_an_unrelated_subject(
    capsules: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, break_it: str
) -> None:
    monkeypatch.setattr("novafabric.pii.envelope.PROBE_MAX_BYTES", 1024, raising=False)
    _new_key(capsules, "bob")
    old = _captured(
        _capsule(capsules, "run-old", env="prod"), subject="bob", where="model-calls.jsonl"
    )
    if break_it == "link":
        (old / "model-calls.jsonl").rename(tmp_path / "moved.jsonl")
        (old / "model-calls.jsonl").symlink_to(tmp_path / "moved.jsonl")
    else:
        (old / "model-calls.jsonl").write_text("x" * 4096 + "\n")

    result = _apply("--yes")

    assert _key_is_live(capsules)
    outcome, reason = _reasons()["run-dev"]
    assert outcome == "skipped"
    assert reason is not None and reason.startswith("inventory_incomplete: run-old")
    assert "stop the crypto-shred of any subject" in result.stderr


def _bob_stays(capsules: Path) -> Path:
    _new_key(capsules, "bob")
    return _captured(_capsule(capsules, "run-kept", env="prod"), subject="bob", pepper=PEPPER)


def _erased_and_unlogged(capsules: Path) -> None:
    _bob_stays(capsules)
    _erase("bob")
    Path(os.environ["NOVAFABRIC_AUDIT_LOG_PATH"]).unlink()


def _fake_ref(capsules: Path) -> None:
    entry = {"protection": "envelope", "subject_id_hmac": "sha256:" + "0" * 64}
    kept = _capsule(capsules, "run-kept", env="prod")
    (kept / "redaction_manifest.json").write_text(json.dumps({"entries": [entry]}))


def _key_replaced(capsules: Path) -> None:
    """Text under a key of this subject that is gone already: nothing is left to keep."""
    _captured(_capsule(capsules, "run-kept", env="prod"))
    _erase(SUBJECT)
    _new_key(capsules, SUBJECT)


def _binary_output(capsules: Path) -> None:
    outputs = _bob_stays(capsules) / "outputs"
    (outputs / "image.bin").write_bytes(b"\x00\x01[NFPII:\xff\xfe")


_DOES_NOT_STAY_IN_THE_WAY: dict[str, Callable[[Path], object]] = {
    "another key store": lambda c: _captured(
        _capsule(c, "run-kept", env="prod"), keys=c.parents[1] / "other-dek.db"
    ),
    "another subject": _bob_stays,
    "an erased subject, audit log lost": _erased_and_unlogged,
    "an HMAC of nobody": _fake_ref,
    "text of a key that is gone": _key_replaced,
    "a binary output": _binary_output,
}


@pytest.mark.parametrize("kept", sorted(_DOES_NOT_STAY_IN_THE_WAY))
def test_a_kept_capsule_without_text_under_the_key_does_not_keep_it(
    capsules: Path, kept: str
) -> None:
    _DOES_NOT_STAY_IN_THE_WAY[kept](capsules)
    _apply("--yes")
    assert _reasons()["run-dev"] == ("applied", None)
    assert not _key_is_live(capsules)


# ---------------------------------------------------------------------------
# Reading a kept capsule: bounded, named in the log, and said when it cannot be done.
# ---------------------------------------------------------------------------


def _held(*command: str) -> dict[str, str]:
    result = _retention(*command, "--json")
    return {r["item_id"]: r["reason"] for r in json.loads(result.stdout)["held"]}


@pytest.mark.parametrize("rel", ["model-calls.jsonl", "outputs/stdout.txt"])
def test_a_line_over_the_read_limit_keeps_the_key_and_says_so(
    capsules: Path, monkeypatch: pytest.MonkeyPatch, rel: str
) -> None:
    monkeypatch.setattr("novafabric.pii.envelope.PROBE_MAX_BYTES", 1024, raising=False)
    old = _captured(_capsule(capsules, "run-old", env="prod"))
    (old / rel).write_text("x" * 4096 + "\n")

    _apply("--yes")

    assert _key_is_live(capsules)
    said = "inventory_incomplete: run-old (a file is over the read limit)"
    assert _reasons()["run-dev"] == ("skipped", said)


def test_a_sparse_file_is_not_read_whole(capsules: Path) -> None:
    old = _captured(_capsule(capsules, "run-old", env="prod"))
    (old / "model-calls.jsonl").write_bytes(b"")
    os.truncate(old / "model-calls.jsonl", 1 << 28)

    _apply("--yes")

    said = "inventory_incomplete: run-old (a file is over the read limit)"
    assert _reasons()["run-dev"] == ("skipped", said)


_TEXTS: dict[str, bytes] = {
    "longer than the limit, line by line": b"x\n" * 4000 + f"{_PII}\n".encode(),
    "lone carriage returns": f"first\rsecond\r{_PII}\r\nlast\n".encode(),
    "utf-16": f"first\n{_PII}\n".encode("utf-16"),
    "not utf-8": b"caf\xe9\n" + f"{_PII}\n".encode(),
}


@pytest.mark.parametrize("text", sorted(_TEXTS))
def test_the_token_is_found_however_the_text_is_laid_out(
    capsules: Path, monkeypatch: pytest.MonkeyPatch, text: str
) -> None:
    monkeypatch.setattr("novafabric.pii.envelope.PROBE_MAX_BYTES", 1024, raising=False)
    old = _capsule(capsules, "run-old", env="prod")
    (old / "redaction_manifest.json").unlink()
    (old / "outputs").mkdir()
    (old / "outputs" / "stdout.txt").write_bytes(_TEXTS[text])
    db = capsules.parent / "dek.db"
    stage = SubjectEnvelopeStage(
        SUBJECT, pepper=OLD_PEPPER.encode(), dek_store_factory=lambda: DEKStore(db)
    )
    stage.run(old, "run-old", targets=[("outputs/stdout.txt", "output-artifact")])

    _apply("--yes")

    assert _reasons()["run-dev"] == ("skipped", "subject_in_retained_capsule: run-old")


def _linked_outputs(capsule: Path) -> None:
    outside = capsule.parents[1] / "outputs-elsewhere"
    (capsule / "outputs").rename(outside)
    (capsule / "outputs").symlink_to(outside)


def test_a_linked_outputs_folder_keeps_the_key(capsules: Path) -> None:
    _linked_outputs(_captured(_capsule(capsules, "run-old", env="prod")))
    _apply("--yes")
    assert _key_is_live(capsules)
    assert _reasons()["run-dev"] == ("skipped", "inventory_incomplete: run-old")


def test_an_unreadable_capsule_that_arrives_while_the_sweep_runs_keeps_the_key(
    capsules: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _while_it_runs(
        monkeypatch,
        lambda: _linked_outputs(_captured(_capsule(capsules, "run-old", env="prod"))),
    )
    _apply("--yes")
    assert _key_is_live(capsules)
    outcome, reason = _reasons()["run-dev"]
    assert outcome == "skipped"
    assert str(reason).startswith("inventory_incomplete: ")
    assert str(reason).endswith("run-old")


def test_the_log_names_the_capsule_and_the_file_that_cannot_be_read(
    capsules: Path, caplog: pytest.LogCaptureFixture
) -> None:
    old = _captured(_capsule(capsules, "run-old", env="prod"), where="model-calls.jsonl")
    (old / "model-calls.jsonl").write_bytes(b"\xff\n")

    _apply("--yes")

    said = [r.getMessage() for r in caplog.records if "cannot read" in r.getMessage()]
    assert any("model-calls.jsonl" in m and "run-old" in m for m in said), said


def _many_tokens(capsule: Path, where: str) -> Path:
    """*capsule* with 17 tokens in *where*; the last one is its own, the others are of
    another run."""
    home = capsule.parents[1]
    earlier = _captured(_capsule(home / "earlier", "run-before"))
    copied = (earlier / "outputs" / "stdout.txt").read_text().strip()
    (capsule / "redaction_manifest.json").unlink()
    target = capsule / where
    target.parent.mkdir(exist_ok=True)
    texts = [copied] * 16 + [_PII]
    if where.endswith(".jsonl"):
        texts = [json.dumps({"text": text}) for text in texts]
    target.write_text("".join(f"{text}\n" for text in texts))
    stage = SubjectEnvelopeStage(
        SUBJECT, pepper=OLD_PEPPER.encode(),
        dek_store_factory=lambda: DEKStore(home / "dek.db"),
    )
    stage.run(capsule, capsule.name, targets=[(where, "trace")])
    assert target.read_text().count("[NFPII:") == 17
    return capsule


@pytest.mark.parametrize("where", ["outputs/stdout.txt", "model-calls.jsonl"])
@pytest.mark.parametrize("stays", ["locked", "not due by a binding"])
def test_a_due_key_is_tried_on_every_token_of_a_kept_capsule(
    capsules: Path, stays: str, where: str
) -> None:
    env = "dev" if stays == "locked" else "prod"
    kept = _many_tokens(_capsule(capsules, "run-old", env=env), where)
    if stays == "locked":
        _lock(capsules, "run-old")
    store = DEKStore(capsules.parent / "dek.db")
    keys = store.read_keys()
    store.close()
    # Only the key of a due subject is tried on every token.
    assert subjects_opened(kept, keys, due=set()) == set()
    assert subjects_opened(kept, keys, due={SUBJECT}) == {SUBJECT}

    held = _held("plan")
    _apply("--yes")

    assert _key_is_live(capsules)
    said = "subject_in_retained_capsule: run-old"
    assert _reasons()["run-dev"] == ("skipped", said)
    assert held["run-dev"] == said


def test_a_capsule_of_many_tokens_that_arrives_while_the_sweep_runs_keeps_the_key(
    capsules: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _while_it_runs(
        monkeypatch,
        lambda: _many_tokens(_capsule(capsules, "run-old", env="prod"), "model-calls.jsonl"),
    )
    _apply("--yes")
    assert _key_is_live(capsules)
    assert _reasons()["run-dev"] == ("skipped", "subject_in_retained_capsule: run-old")


def test_an_erased_subject_costs_a_bounded_number_of_tries(
    capsules: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from novafabric.pii import envelope

    kept = _capsule(capsules, "run-kept", env="prod")
    _new_key(capsules, "bob")
    _captured(kept, subject="bob", where="outputs/stdout.txt")
    line = (kept / "outputs" / "stdout.txt").read_text()
    (kept / "outputs" / "stdout.txt").write_text(line * 200)
    _erase("bob")
    _new_key(capsules, "carol")
    tried: list[str] = []
    real = envelope.open_value

    def counting(env: Any, **kwargs: Any) -> str:
        tried.append(kwargs["dek"].subject_id)
        return real(env, **kwargs)

    monkeypatch.setattr(envelope, "open_value", counting)

    _apply("--yes")

    assert _reasons()["run-dev"] == ("applied", None)
    # One file, one reference, 200 tokens: each reading gives up on a key after 16 of them,
    # except on the key of the due subject, which is tried on every one.
    # The run reads it twice (the sweep, then the preview of what it did not act on).
    assert 0 < tried.count("carol") <= 2 * 16
    assert 200 <= tried.count(SUBJECT) <= 2 * 200


def test_a_preview_judges_which_capsules_stay_once(
    capsules: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Not once for every capsule it previews."""
    for number in range(11):
        _capsule(capsules, f"run-{number}")
    judged: list[str] = []
    real = SweepExecutor._stays

    def counting(self: SweepExecutor, other: Any) -> bool:
        judged.append(other.item_id)
        return real(self, other)

    monkeypatch.setattr(SweepExecutor, "_stays", counting)

    assert _held("plan") == {}
    assert 0 < len(judged) <= 2 * 12


@pytest.mark.parametrize("command", [("plan",), ("apply", "--dry-run")], ids=["plan", "dry-run"])
def test_every_preview_tries_the_key(capsules: Path, command: tuple[str, ...]) -> None:
    _captured(_capsule(capsules, "run-old", env="prod"))
    assert _held(*command)["run-dev"] == "subject_in_retained_capsule: run-old"


def _keys_cannot_be_read(monkeypatch: pytest.MonkeyPatch) -> None:
    def refused(*_: object, **__: object) -> list[object]:
        raise OSError("only a copy could read it now")

    monkeypatch.setattr(cli_retention, "read_keys_without_writing", refused)


@pytest.mark.parametrize("command", [("plan",), ("apply", "--dry-run")], ids=["plan", "dry-run"])
def test_a_preview_without_the_keys_does_not_say_that_the_key_goes(
    capsules: Path, monkeypatch: pytest.MonkeyPatch, command: tuple[str, ...]
) -> None:
    _captured(_capsule(capsules, "run-old", env="prod"))
    _keys_cannot_be_read(monkeypatch)

    result = _retention(*command, "--json")

    held = {r["item_id"]: r["reason"] for r in json.loads(result.stdout)["held"]}
    assert held["run-dev"] == "inventory_incomplete: run-old"
    assert result.stderr.count("cannot read the keys of") == 1


def test_a_preview_without_the_keys_is_silent_when_nothing_depends_on_them(
    capsules: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _keys_cannot_be_read(monkeypatch)
    result = _retention("plan", "--json")
    assert json.loads(result.stdout)["held"] == []
    assert "cannot read the keys of" not in result.stderr
