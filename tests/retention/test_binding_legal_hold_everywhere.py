"""A binding with ``legal_hold: true`` keeps the capsules it matches, on every path.

ADR-0134: a legal hold overrides deletion, always. Only the sweep of the binding's own
registry read the flag, so ``nova capsule delete``, the server delete routes, ``nova pii
erase``, another registry's sweep, the commands that replace a capsule's file, tenant key
deletion and the key replay of a restore destroyed what it matched.
"""

from __future__ import annotations

import json
import shutil
from collections.abc import Iterator
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import pytest
import yaml
from typer.testing import CliRunner

from novafabric.cli.main import app
from novafabric.pii.dek import DEKStore
from novafabric.pii.envelope import subject_ref
from novafabric.retention.binding_holds import holds_on_subject
from novafabric.retention.holds import HoldLocations
from novafabric.server import capsule_delete

runner = CliRunner()
HELD = "01M5JDD2Y0VKD0XK5YZ4CZNND8"
FREE = "01M5JDD2Y0VKD0XK5YZ4CZNND9"
HOLD_ID = "binding:keeper/keep-trade"
SUBJECT = "user-42"
PEPPER = "binding-hold-pepper"
TOKEN = "binding-hold-token-0123456789abcdef"
H = {"host": "127.0.0.1:4321", "authorization": f"Bearer {TOKEN}"}
OLD = datetime.now(tz=timezone.utc) - timedelta(days=400)
EXAMPLE = Path(__file__).resolve().parents[2] / "examples" / "capsules" / "minimal-run"

KEEPER = """version: 1
registry: keeper
retention_days: 0
bindings:
  - id: keep-trade
    match:
      tag: trade
    window: P3650D
    action: purge
    legal_hold: true
"""

SWEEPER = """version: 1
registry: sweeper
retention_days: 0
include_capture_capsules: true
bindings:
  - id: sweep-all
    match:
      age: PT0S
    window: P90D
    action: {action}
"""


def _capsule(store: Path, run_id: str, tag: str, subject: str | None = None) -> Path:
    capsule = store / run_id
    capsule.mkdir(parents=True)
    (capsule / "capsule.yaml").write_text(
        f"run_id: {run_id}\ncreated_at: '{OLD.isoformat()}'\nmetadata:\n  tags: {tag}\n"
    )
    if subject is not None:
        (capsule / "redaction_manifest.json").write_text(
            json.dumps(
                {
                    "capsule_id": run_id,
                    "entries": [
                        {
                            "field_path": "model_calls[0].messages[0].content",
                            "subject_id_hmac": subject_ref(PEPPER.encode(), subject),
                            "protection": "envelope",
                        }
                    ],
                }
            )
        )
    return capsule


def _policy(home: Path, registry: str, text: str) -> Path:
    path = home / "registries" / registry / "retention-policy.yaml"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    return path


@pytest.fixture
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    h = tmp_path / "home"
    cwd = tmp_path / "cwd"
    cwd.mkdir()
    monkeypatch.chdir(cwd)
    monkeypatch.setenv("NOVAFABRIC_HOME", str(h))
    monkeypatch.setenv("NOVAFABRIC_AUDIT_LOG_PATH", str(tmp_path / "audit.jsonl"))
    monkeypatch.setenv("NOVA_PII_PEPPER", PEPPER)
    monkeypatch.setenv("NOVA_AI_ACT_RETENTION_MONTHS", "0")
    for var in ("NOVAFABRIC_CAPSULE_DIR", "NOVAFABRIC_DB_PATH", "NOVAFABRIC_METADATA_DB_PATH"):
        monkeypatch.delenv(var, raising=False)
    _capsule(h / "capsules", HELD, "trade", SUBJECT)
    _capsule(h / "capsules", FREE, "other")
    _policy(h, "keeper", KEEPER)
    return h


def _key(home: Path, subject: str = SUBJECT) -> str | None:
    store = DEKStore(home / "dek.db")
    try:
        record = store.get_dek(subject)
        return None if record is None else record.dek_hex
    finally:
        store.close()


def _make_key(home: Path, subject: str = SUBJECT) -> None:
    store = DEKStore(home / "dek.db")
    try:
        store.get_or_create_dek(subject)
    finally:
        store.close()


def _text(output: str) -> str:
    return "".join(output.split())


def _files(capsule: Path) -> dict[str, bytes]:
    return {str(p.relative_to(capsule)): p.read_bytes() for p in capsule.rglob("*") if p.is_file()}


# ---------------------------------------------------------------------------
# Deleting a capsule
# ---------------------------------------------------------------------------


def test_capsule_delete_refuses_and_names_the_binding(home: Path) -> None:
    res = runner.invoke(
        app,
        ["capsule", "delete", HELD, "--registry", "other", "--force"],
        env={"COLUMNS": "400"},
    )
    assert res.exit_code != 0, res.output
    assert HOLD_ID in _text(res.output)
    assert (home / "capsules" / HELD / "capsule.yaml").is_file()


def test_capsule_delete_removes_what_no_holding_binding_matches(home: Path) -> None:
    res = runner.invoke(app, ["capsule", "delete", FREE, "--registry", "other", "--force"])
    assert res.exit_code == 0, res.output
    assert not (home / "capsules" / FREE).exists()


@pytest.mark.parametrize("off", ["legal_hold: false", "legal_hold: true\n    enabled: false"])
def test_a_binding_that_does_not_hold_keeps_nothing(home: Path, off: str) -> None:
    _policy(home, "keeper", KEEPER.replace("legal_hold: true", off))
    capsule_delete.check_deletable(home / "capsules", HELD, retention_window=False)


@pytest.mark.parametrize("damage", ["binding", "yaml", "manifest"])
def test_what_cannot_be_read_holds(home: Path, damage: str) -> None:
    if damage == "binding":
        _policy(home, "keeper", KEEPER.replace("window: P3650D", "window: nonsense"))
    elif damage == "yaml":
        _policy(home, "keeper", "bindings: [")
    else:
        (home / "capsules" / HELD / "capsule.yaml").write_text("run_id: [")
    with pytest.raises(capsule_delete.DeleteBlockedError):
        capsule_delete.check_deletable(home / "capsules", HELD, retention_window=False)


def test_a_policy_in_a_legacy_location_holds(home: Path, tmp_path: Path) -> None:
    (home / "registries" / "keeper" / "retention-policy.yaml").unlink()
    _policy(tmp_path / "cwd" / ".novafabric", "keeper", KEEPER)
    with pytest.raises(capsule_delete.DeleteBlockedError, match=HOLD_ID):
        capsule_delete.check_deletable(home / "capsules", HELD, retention_window=False)


@pytest.mark.parametrize("route", ["dashboard", "v0", "bulk"])
def test_the_delete_routes_refuse(home: Path, tmp_path: Path, route: str) -> None:
    pytest.importorskip("fastapi")
    from fastapi.testclient import TestClient

    from novafabric.serve.app import create_app as create_dashboard
    from novafabric.server import deps
    from novafabric.server.app import create_app as create_server
    from novafabric.server.config import ServerConfig

    capsules = home / "capsules"
    if route == "dashboard":
        app_: Any = create_dashboard(
            capsule_dir=capsules, token=TOKEN, db_path=tmp_path / "r.db", static_dir=None
        )
    else:
        config = ServerConfig.model_validate({"db_path": str(tmp_path / "r.db")})
        config.local_token = TOKEN
        app_ = create_server(config)
        app_.dependency_overrides[deps.get_capsule_dir] = lambda: capsules
    with TestClient(app_, base_url="http://127.0.0.1:4321") as client:
        if route == "dashboard":
            res = client.delete(f"/api/runs/{HELD}", headers=H)
        elif route == "v0":
            res = client.delete(f"/v0/capsules/{HELD}", headers=H)
        else:
            res = client.post("/v0/capsules/bulk-delete", json={"run_ids": [HELD]}, headers=H)
    assert res.status_code == (200 if route == "bulk" else 409), res.text
    assert "legal_hold_active" in res.text
    assert (capsules / HELD / "capsule.yaml").is_file()


def test_run_index_delete_refuses(home: Path) -> None:
    from uuid import UUID

    from novafabric.metadata_store.run_delete import check_runs_deletable

    run = UUID("6f1c1f1e-7d6e-4a44-9a5b-0c1d2e3f4a5b")
    _capsule(home / "capsules", str(run), "trade")
    [refusal] = check_runs_deletable([run], capsule_dir=home / "capsules")
    assert refusal.code == "legal_hold_active"
    assert HOLD_ID in refusal.details["hold_ids"]


def test_run_index_delete_keeps_the_rows_of_a_capsule_that_is_gone(home: Path) -> None:
    """What the binding matches cannot be told any more, so any binding that holds does."""
    from uuid import uuid4

    from novafabric.metadata_store.run_delete import check_runs_deletable

    run = uuid4()
    [refusal] = check_runs_deletable([run], capsule_dir=home / "capsules")
    assert refusal.code == "legal_hold_active"
    assert refusal.details["hold_ids"] == [HOLD_ID]

    _policy(home, "keeper", KEEPER.replace("legal_hold: true", "legal_hold: false"))
    assert check_runs_deletable([run], capsule_dir=home / "capsules") == []


# ---------------------------------------------------------------------------
# Another registry's retention sweep
# ---------------------------------------------------------------------------


def _sweep(home: Path, action: str, command: str = "apply") -> Any:
    _policy(home, "sweeper", SWEEPER.format(action=action))
    args = ["retention", command, "--registry", "sweeper", "--json"]
    if command == "apply":
        args.append("--yes")
    return runner.invoke(app, args)


def _outcomes(output: str) -> dict[str, tuple[str, str | None]]:
    payload = json.loads(output[output.index("{") :])
    return {
        r["item_id"]: (r["outcome"], r.get("reason"))
        for key in ("due", "held", "errors")
        for r in payload.get(key, [])
    }


@pytest.mark.parametrize("command", ["apply", "plan"])
def test_another_registrys_purge_leaves_a_held_capsule(home: Path, command: str) -> None:
    res = _sweep(home, "purge", command)
    assert res.exit_code == 0, res.output
    assert (home / "capsules" / HELD / "capsule.yaml").is_file()
    outcome, reason = _outcomes(res.stdout)[HELD]
    assert outcome == "skipped"
    assert reason is not None and HOLD_ID in reason
    assert (home / "capsules" / FREE).exists() is (command == "plan")


@pytest.mark.parametrize("command", ["apply", "plan"])
def test_another_registrys_shred_keeps_the_key(home: Path, command: str) -> None:
    _make_key(home)
    key = _key(home)
    res = _sweep(home, "crypto-shred", command)
    assert res.exit_code == 0, res.output
    assert _key(home) == key
    outcome, reason = _outcomes(res.stdout)[HELD]
    assert outcome == "skipped"
    assert reason is not None and HOLD_ID in reason


# ---------------------------------------------------------------------------
# Erasing a subject's key
# ---------------------------------------------------------------------------


def test_pii_erase_keeps_the_key_of_a_held_capsule(home: Path, tmp_path: Path) -> None:
    _make_key(home)
    receipt = tmp_path / "receipt.json"
    res = runner.invoke(app, ["pii", "erase", SUBJECT, "--output", str(receipt)])
    assert res.exit_code == 3, res.output
    assert _key(home) is not None
    [hold] = json.loads(receipt.read_text())["holds"]
    assert hold["hold_id"] == HOLD_ID


def test_pii_erase_erases_a_subject_that_no_held_capsule_carries(home: Path) -> None:
    _make_key(home)  # the held capsule's subject: its key accounts for the reference
    _make_key(home, "somebody-else")
    res = runner.invoke(app, ["pii", "erase", "somebody-else"])
    assert res.exit_code == 0, res.output
    assert _key(home, "somebody-else") is None


@pytest.mark.parametrize("unknown", ["no-pepper", "torn-manifest"])
def test_pii_erase_keeps_a_key_that_a_held_capsule_may_need(
    home: Path, monkeypatch: pytest.MonkeyPatch, unknown: str
) -> None:
    _make_key(home, "somebody-else")
    if unknown == "no-pepper":
        monkeypatch.delenv("NOVA_PII_PEPPER")
    else:
        (home / "capsules" / HELD / "redaction_manifest.json").write_text("{torn")
    res = runner.invoke(app, ["pii", "erase", "somebody-else"])
    assert res.exit_code == 3, res.output
    assert _key(home, "somebody-else") is not None


@pytest.mark.parametrize("route", ["erasure/request", "pii/erase"])
def test_the_erasure_routes_keep_the_key(home: Path, tmp_path: Path, route: str) -> None:
    pytest.importorskip("fastapi")
    from fastapi.testclient import TestClient

    from novafabric.serve.app import create_app

    _make_key(home)
    app_ = create_app(
        token=TOKEN, capsule_dir=home / "capsules", db_path=tmp_path / "r.db", static_dir=None
    )
    body: dict[str, Any] = {"subject_id": SUBJECT, "capsule_ids": [HELD]}
    body |= {"confirmed": True} if route == "erasure/request" else {"retention_months": 0}
    with TestClient(app_) as client:
        res = client.post(f"/api/compliance/{route}", headers=H, json=body)
    assert res.status_code == 409, res.text
    assert HOLD_ID in res.text
    assert _key(home) is not None


def test_an_erase_of_a_custom_store_reads_its_capsules(home: Path, tmp_path: Path) -> None:
    other = tmp_path / "elsewhere"
    _capsule(other, HELD, "trade", "somebody-else")
    _make_key(home, "somebody-else")
    res = runner.invoke(app, ["pii", "erase", "somebody-else", "--capsule-dir", str(other)])
    assert res.exit_code == 3, res.output
    assert _key(home, "somebody-else") is not None


# ---------------------------------------------------------------------------
# Replacing a file of a capsule
# ---------------------------------------------------------------------------


def test_a_held_capsule_is_not_rewritten(home: Path) -> None:
    with pytest.raises(capsule_delete.DeleteBlockedError, match=HOLD_ID):
        capsule_delete.check_rewritable(home / "capsules" / HELD)
    capsule_delete.check_rewritable(home / "capsules" / FREE)


def test_a_recovery_of_an_unfinished_capture_is_held(home: Path) -> None:
    unfinished = home / "capsules" / "01M5JDD2Y0VKD0XK5YZ4CZNNDA"
    unfinished.mkdir()
    (unfinished / "model-calls.jsonl").write_text("{}\n")
    with pytest.raises(capsule_delete.DeleteBlockedError, match=HOLD_ID):
        capsule_delete.check_rewritable(unfinished, unfinished=True)


def _replaceable(capsule: Path) -> None:
    """A file for each command to replace: a secret, an old schema, a missing verdict."""
    (capsule / "trace.jsonl").write_text(json.dumps({"k": "AKIA" + "ABCDEFGHIJKLMNOP"}) + "\n")
    (capsule / "manifest.json").write_text(json.dumps({"run_id": HELD}))
    (capsule / "event_log.jsonl").write_text("{}\n")
    (capsule / "schemas").mkdir(exist_ok=True)
    (capsule / "schemas" / "a.json").write_text(json.dumps({"type": "object"}))
    call = {
        "tool_call_id": "c1", "tool_name": "t", "arguments": {}, "result": {},
        "arguments_schema_ref": "schemas/a.json",
    }  # fmt: skip
    (capsule / "tool-calls.jsonl").write_text(json.dumps(call) + "\n")


def _as_example(capsule: Path) -> None:
    """The example capsule in its place, so that ``nova validate`` accepts it."""
    shutil.copytree(EXAMPLE, capsule, dirs_exist_ok=True)
    manifest = yaml.safe_load((capsule / "capsule.yaml").read_text())
    manifest["run_id"] = HELD
    manifest["metadata"] = {"tags": "trade"}
    (capsule / "capsule.yaml").write_text(yaml.safe_dump(manifest))


@pytest.mark.parametrize("holding", [True, False], ids=["held", "not-held"])
@pytest.mark.parametrize(
    "command",
    [
        ["redact", "{capsule}"],
        ["migrate-schema", "--capsule-dir", "{store}"],
        ["validate", "{capsule}", "--schemas", "--write"],
    ],
    ids=["redact", "migrate-schema", "validate-write"],
)
def test_the_commands_that_replace_files_leave_a_held_capsule(
    home: Path, command: list[str], holding: bool
) -> None:
    if not holding:  # the control: without the hold the command does replace a file
        _policy(home, "keeper", KEEPER.replace("legal_hold: true", "legal_hold: false"))
    store = home / "capsules"
    capsule = store / HELD
    _as_example(capsule)
    _replaceable(capsule)
    before = _files(capsule)
    res = runner.invoke(
        app,
        [part.format(capsule=capsule, store=store) for part in command],
        env={"COLUMNS": "400"},
    )
    after = _files(capsule)
    changed = {name: after.get(name) for name in before} != before
    assert changed is not holding, res.output


# ---------------------------------------------------------------------------
# The key replay of a restore
# ---------------------------------------------------------------------------


def test_a_restore_does_not_destroy_the_key_of_a_held_capsule(
    home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The holding binding is newer than the shred that the restore would repeat."""
    from novafabric.audit import AuditLog
    from novafabric.backup import create_backup, restore_backup
    from novafabric.registry.store import get_connection, init_schema
    from novafabric.retention.actions import SweepExecutor
    from novafabric.retention.models import RetentionBinding, SweepItem
    from novafabric.retention.sweep import HoldContext, plan_sweep

    monkeypatch.setattr("novafabric.backup.create.load_signing_profile", lambda: None)
    conn = get_connection(home / "registry.db")
    init_schema(conn)
    conn.close()
    (home / "registries" / "keeper" / "retention-policy.yaml").unlink()
    _make_key(home)
    archive = create_backup(tmp_path / "set.tar.gz", home=home).archive_path
    shred = RetentionBinding.model_validate(
        {"id": "all", "match": {"age": "PT0S"}, "window": "PT0S", "action": "crypto-shred"}
    )
    item = SweepItem(item_id="run-001", created_at=OLD, pii_subject_id=SUBJECT)
    store = DEKStore(home / "dek.db")
    try:
        SweepExecutor(
            registry="reg", principal="t", audit_log=AuditLog(tmp_path / "audit.jsonl"),
            dek_store=store, receipt_dir=home / "evidence" / "erasure", retention_months=0,
        ).execute(plan_sweep([item], [shred], HoldContext()), dry_run=False)
    finally:
        store.close()
    assert _key(home) is None
    _policy(tmp_path / "cwd" / ".novafabric", "keeper", KEEPER)

    target = tmp_path / "restored"
    result = restore_backup(
        archive, home=target, force=True, decision_log_path=tmp_path / "audit.jsonl"
    )

    step = next(s for s in result.steps if s.name == "crypto-shred-replay")
    assert step.ok is False, step.detail
    assert HOLD_ID in step.detail
    assert _key(target) is not None


# ---------------------------------------------------------------------------
# Tenant keys
# ---------------------------------------------------------------------------


@pytest.fixture
def keks(home: Path, tmp_path: Path) -> Iterator[Path]:
    directory = tmp_path / "keks"
    directory.mkdir()
    (directory / "acme.kek").write_bytes(b"k" * 32)
    yield directory


def test_a_tenant_key_is_kept(keks: Path) -> None:
    from novafabric.trust.tenant_keys import TenantKeyHeldError, revoke_tenant_kek

    with pytest.raises(TenantKeyHeldError, match=HOLD_ID):
        revoke_tenant_kek(keks, "acme")
    assert (keks / "acme.kek").is_file()


def test_a_tenant_key_is_deleted_without_a_holding_binding(home: Path, keks: Path) -> None:
    from novafabric.trust.tenant_keys import revoke_tenant_kek

    _policy(home, "keeper", KEEPER.replace("legal_hold: true", "legal_hold: false"))
    assert revoke_tenant_kek(keks, "acme") is True


# ---------------------------------------------------------------------------
# A capsule with both manifests is held when either one matches
# ---------------------------------------------------------------------------


def _json_manifest(capsule: Path, **metadata: str) -> None:
    (capsule / "capsule.json").write_text(
        json.dumps({"run_id": capsule.name, "created_at": OLD.isoformat(), "metadata": metadata})
    )


def _two_manifests(capsule: Path, which: str) -> None:
    """*capsule* gets a ``capsule.json``; only one of the two manifests says ``trade``."""
    if which == "yaml-holds":
        _json_manifest(capsule)
        return
    _json_manifest(capsule, tags="trade")
    text = (capsule / "capsule.yaml").read_text()
    (capsule / "capsule.yaml").write_text(
        "run_id: [" if which == "yaml-unreadable" else text.replace("tags: trade", "tags: x")
    )


@pytest.mark.parametrize("which", ["yaml-holds", "json-holds", "yaml-unreadable"])
def test_either_manifest_holds(home: Path, which: str) -> None:
    _two_manifests(home / "capsules" / HELD, which)
    for check in (capsule_delete.check_rewritable,):
        with pytest.raises(capsule_delete.DeleteBlockedError, match=HOLD_ID):
            check(home / "capsules" / HELD)
    res = runner.invoke(
        app, ["capsule", "delete", HELD, "-r", "keeper", "--force"], env={"COLUMNS": "400"}
    )
    assert res.exit_code != 0, res.output
    assert (home / "capsules" / HELD / "capsule.yaml").is_file()


def test_a_subject_that_one_manifest_names_keeps_its_key(home: Path) -> None:
    held = home / "capsules" / HELD
    (held / "redaction_manifest.json").unlink()
    text = (held / "capsule.yaml").read_text()
    (held / "capsule.yaml").write_text(text + "  pii_subject_id: somebody-else\n")
    _json_manifest(held)
    _make_key(home, "somebody-else")
    res = runner.invoke(app, ["pii", "erase", "somebody-else"])
    assert res.exit_code == 3, res.output
    assert _key(home, "somebody-else") is not None


@pytest.mark.parametrize("action", ["purge", "expire-metadata", "crypto-shred"])
def test_the_bindings_own_sweep_reads_both_manifests(home: Path, action: str) -> None:
    held = home / "capsules" / HELD
    (held / "redaction_manifest.json").unlink()
    _json_manifest(held, pii_subject_id=SUBJECT)
    _make_key(home)
    drop = f"  - id: drop-all\n    match:\n      age: PT0S\n    window: P90D\n    action: {action}\n"
    _policy(home, "keeper", KEEPER + drop)
    res = runner.invoke(app, ["retention", "apply", "--registry", "keeper", "--yes", "--json"])
    assert res.exit_code == 0, res.output
    outcome, reason = _outcomes(res.stdout)[HELD]
    assert outcome == "skipped", reason
    assert reason is not None and reason.startswith("legal_hold_active")
    assert (held / "capsule.yaml").is_file()
    assert not (held / "retention-expired.json").exists()
    assert _key(home) is not None


# ---------------------------------------------------------------------------
# What cannot be told keeps the key
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("subject", [SUBJECT, "somebody-else"])
def test_a_wrong_pepper_keeps_the_key(
    home: Path, monkeypatch: pytest.MonkeyPatch, subject: str
) -> None:
    _make_key(home)
    _make_key(home, "somebody-else")
    monkeypatch.setenv("NOVA_PII_PEPPER", "not-the-capture-pepper")
    res = runner.invoke(app, ["pii", "erase", subject])
    assert res.exit_code == 3, res.output
    assert _key(home, subject) is not None


def test_an_erased_subject_of_a_held_capsule_does_not_keep_other_keys(home: Path) -> None:
    _make_key(home)
    _make_key(home, "somebody-else")
    _policy(home, "keeper", KEEPER.replace("legal_hold: true", "legal_hold: false"))
    assert runner.invoke(app, ["pii", "erase", SUBJECT]).exit_code == 0
    _policy(home, "keeper", KEEPER)
    res = runner.invoke(app, ["pii", "erase", "somebody-else"])
    assert res.exit_code == 0, res.output
    assert _key(home, "somebody-else") is None


@pytest.mark.parametrize("missing", ["env", "option", "default"])
def test_a_missing_capsule_store_keeps_the_key(
    home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, missing: str
) -> None:
    _make_key(home, "somebody-else")
    args = ["pii", "erase", "somebody-else"]
    gone = str(tmp_path / "not-mounted")
    if missing == "env":
        monkeypatch.setenv("NOVAFABRIC_CAPSULE_DIR", gone)
    elif missing == "option":
        args += ["--capsule-dir", gone]
    else:
        shutil.rmtree(home / "capsules")
    res = runner.invoke(app, args)
    assert res.exit_code == 3, res.output
    assert _key(home, "somebody-else") is not None


# ---------------------------------------------------------------------------
# A mistake in a binding
# ---------------------------------------------------------------------------

_TYPO = KEEPER.replace("window: P3650D", "window: nonsense")


@pytest.mark.parametrize(
    "policy",
    [
        _TYPO.replace("legal_hold: true", "legal_hold: false"),
        _TYPO.replace("    legal_hold: true\n", ""),
        _TYPO.replace("legal_hold: true", "legal_hold: true\n    enabled: false"),
        _TYPO.replace("legal_hold: true", "legal_hold: 'no'"),
    ],
    ids=["not-holding", "no-flag", "disabled", "readably-false"],
)
def test_a_mistake_in_a_binding_that_cannot_hold_blocks_nothing(
    home: Path, keks: Path, policy: str
) -> None:
    from novafabric.trust.tenant_keys import revoke_tenant_kek

    _policy(home, "keeper", policy)
    _make_key(home)
    capsule_delete.check_rewritable(home / "capsules" / HELD)
    capsule_delete.check_deletable(home / "capsules", HELD, retention_window=False)
    assert revoke_tenant_kek(keks, "acme") is True
    assert runner.invoke(app, ["pii", "erase", SUBJECT]).exit_code == 0
    assert _key(home) is None


@pytest.mark.parametrize(
    ("policy", "binding", "problem"),
    [
        (_TYPO, "keep-trade", "window"),
        (KEEPER.replace("legal_hold: true", "legal_hold: maybe"), "keep-trade", "legal_hold"),
        (KEEPER.replace("legal_hold: true", "legal_hod: true"), "keep-trade", "legal_hod"),
        (_TYPO.replace("legal_hold: true", "legal_hold: true\n    enabled: maybe"),
         "keep-trade", "enabled"),
        (
            KEEPER.replace("    legal_hold: true\n", "").replace(
                "      tag: trade\n", "      tag: trade\n      legal_hold: true\n"
            ),
            "keep-trade",
            "match.legal_hold",
        ),
        (KEEPER.split("bindings:")[0] + "bindings:\n  - keep-trade\n", "#1", "mapping"),
        (KEEPER.split("bindings:")[0] + "bindings:\n  keep-trade: {}\n", "*", "list"),
    ],
    ids=[
        "window",
        "flag",
        "misspelt-flag",
        "enabled",
        "indented-flag",
        "not-a-mapping",
        "not-a-list",
    ],
)
def test_a_binding_whose_hold_cannot_be_read_blocks_and_says_why(
    home: Path, keks: Path, tmp_path: Path, policy: str, binding: str, problem: str
) -> None:
    from novafabric.trust.tenant_keys import TenantKeyHeldError, revoke_tenant_kek

    _policy(home, "keeper", policy)
    with pytest.raises(capsule_delete.DeleteBlockedError) as refused:
        capsule_delete.check_rewritable(home / "capsules" / HELD)
    for part in ("keeper", binding, problem):
        assert part in str(refused.value)
    with pytest.raises(TenantKeyHeldError, match="__corrupt__:keeper/"):
        revoke_tenant_kek(keks, "acme")
    _make_key(home)
    receipt = tmp_path / "receipt.json"
    res = runner.invoke(app, ["pii", "erase", SUBJECT, "--output", str(receipt)])
    assert res.exit_code == 3, res.output
    [hold] = json.loads(receipt.read_text())["holds"]
    assert hold["registry"] == "keeper"
    assert binding in hold["reason"] and problem in hold["reason"]
    assert str(home) not in receipt.read_text()


# ---------------------------------------------------------------------------
# No server path in an answer
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("route", ["redact", "aibom"])
def test_a_refused_change_names_no_server_path(home: Path, tmp_path: Path, route: str) -> None:
    pytest.importorskip("fastapi")
    from fastapi.testclient import TestClient

    from novafabric.serve.app import create_app

    held = home / "capsules" / HELD
    _as_example(held)
    (held / "aibom.json").write_text("{}")
    _policy(home, "keeper", _TYPO)
    app_ = create_app(
        token=TOKEN, capsule_dir=home / "capsules", db_path=tmp_path / "r.db", static_dir=None
    )
    with TestClient(app_) as client:
        if route == "redact":
            res = client.post(f"/api/runs/{HELD}/redact", headers=H, json={"confirmed": True})
        else:
            res = client.post(
                "/api/aibom/generate", headers=H, json={"run_id": HELD, "force": True}
            )
    assert res.status_code == 409, res.text
    assert "retention policy" in res.json()["detail"]
    assert str(tmp_path) not in res.text


# ---------------------------------------------------------------------------
# A manifest that is nested too deeply
# ---------------------------------------------------------------------------

_DEEP = "[" * 200_000


@pytest.mark.parametrize("name", ["capsule.json", "redaction_manifest.json"])
def test_a_deeply_nested_file_refuses(home: Path, name: str) -> None:
    (home / "capsules" / HELD / name).write_text(_DEEP)
    if name == "capsule.json":
        with pytest.raises(capsule_delete.DeleteBlockedError, match=HOLD_ID):
            capsule_delete.check_deletable(home / "capsules", HELD, retention_window=False)
    _make_key(home)
    res = runner.invoke(app, ["pii", "erase", SUBJECT])
    assert res.exit_code == 3, res.output
    assert _key(home) is not None


@pytest.mark.parametrize("name", ["lit..run", "-run", "run "])
def test_a_folder_that_is_no_run_id_is_held(home: Path, name: str) -> None:
    capsule = _capsule(home / "capsules", name, "trade")
    with pytest.raises(capsule_delete.DeleteBlockedError, match=HOLD_ID):
        capsule_delete.check_rewritable(capsule)
    assert capsule_delete.binding_holds(capsule.parent, name) == [HOLD_ID]


@pytest.mark.parametrize("spelled", [".", "sub/.."])
def test_a_held_capsule_named_from_inside_is_held(
    home: Path, monkeypatch: pytest.MonkeyPatch, spelled: str
) -> None:
    capsule = home / "capsules" / HELD
    (capsule / "sub").mkdir()
    monkeypatch.chdir(capsule)
    with pytest.raises(capsule_delete.DeleteBlockedError, match=HOLD_ID):
        capsule_delete.check_rewritable(Path(spelled))


def test_a_worm_lock_on_the_run_holds_a_folder_that_is_no_run_id(home: Path) -> None:
    from novafabric.storage._local_worm import LocalWormAdapter

    capsule = _capsule(home / "capsules", "lit..run", "other")
    manifest = capsule / "capsule.yaml"
    manifest.write_text(manifest.read_text().replace("lit..run", "locked-run"))
    worm_db = home / "registries" / "keeper" / "worm.db"
    LocalWormAdapter(worm_db).put("locked-run", b"x", retention_days=30)
    with pytest.raises(capsule_delete.DeleteBlockedError, match="WORM"):
        capsule_delete.check_rewritable(capsule)


def test_a_killed_capture_is_held_and_the_message_says_how_to_recover_it(
    home: Path,
) -> None:
    killed = home / "capsules" / "01KILLEDRUN00000000000000"
    killed.mkdir(mode=0o700)
    (killed / "trace.jsonl").write_text('{"note": "raw"}\n')
    (killed.parent / f".{killed.name}.capture.lock").touch(mode=0o600)

    result = runner.invoke(app, ["doctor", "--recover"])

    assert result.exit_code == 1, result.output
    assert f"held{killed.name}" in _text(result.output)
    assert _text("set `enabled: false` on every such binding") in _text(result.output)
    assert (killed / "trace.jsonl").read_text() == '{"note": "raw"}\n'


def test_a_second_hold_check_does_not_demand_a_default_store_that_is_not_there(
    home: Path, tmp_path: Path
) -> None:
    store = tmp_path / "elsewhere"
    _capsule(store, FREE, "other")
    shutil.rmtree(home / "capsules")
    locations = HoldLocations(store)

    first = holds_on_subject("somebody-else", extra_roots=locations)
    second = holds_on_subject("somebody-else", extra_roots=locations)

    assert first == second == {}
