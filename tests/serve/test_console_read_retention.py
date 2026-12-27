"""The retention reads of the console: what they refuse, and what they never say.

A hold, a WORM lock or a policy that could not be read must never read as "no hold" or
"nothing held". What every read operation keeps to is in ``test_console_read.py``.
"""

from __future__ import annotations

import dataclasses
import json
import os
import sqlite3
from collections.abc import Iterator
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import pytest
import yaml

pytest.importorskip("fastapi")
pytest.importorskip("httpx")

from fastapi.testclient import TestClient  # noqa: E402

from novafabric.retention import binding_holds, reads  # noqa: E402
from novafabric.serve import console_read, token_store  # noqa: E402
from novafabric.serve.app import create_app  # noqa: E402

TOKEN = "t" * 32
RUNS = ("01HZZZZZZZZZZZZZZZZZZZZZZA", "01HZZZZZZZZZZZZZZZZZZZZZZB")
PATHS = {name: f"/api/console/read/retention-{name}" for name in ("status", "plan", "explain")}
ALL = sorted(PATHS)


@pytest.fixture
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Path]:
    home, project = tmp_path / "home", tmp_path / "project"
    home.mkdir()
    project.mkdir()
    for name in ("NOVAFABRIC_CAPSULE_DIR", "NOVAFABRIC_SERVE_TENANCY", "NOVA_PII_PEPPER"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(home / "config"))
    monkeypatch.setenv("NOVAFABRIC_HOME", str(home / "nova"))
    monkeypatch.setenv("NOVAFABRIC_DASHBOARD_AUDIT_FILE", str(home / "nova" / "audit.jsonl"))
    monkeypatch.chdir(project)
    yield home


def _capsule(store: Path, run_id: str, **metadata: str) -> Path:
    directory = store / run_id
    directory.mkdir(parents=True)
    (directory / "capsule.yaml").write_text(
        yaml.safe_dump(
            {"run_id": run_id, "created_at": "2026-01-01T00:00:00Z", "metadata": metadata}
        ),
        encoding="utf-8",
    )
    return directory


def _binding(name: str, action: str = "purge", **more: Any) -> dict[str, Any]:
    return {"id": name, "match": {"age": "P1D"}, "window": "P1D", "action": action, **more}


def _registry(name: str = "records") -> Path:
    directory = Path(os.environ["NOVAFABRIC_HOME"]) / "registries" / name
    directory.mkdir(parents=True, exist_ok=True)
    return directory


def _policy(*bindings: dict[str, Any], name: str = "records", **more: Any) -> None:
    document = {"registry": name, "retention_days": 0, "include_capture_capsules": True, **more}
    (_registry(name) / "retention-policy.yaml").write_text(
        yaml.safe_dump({**document, "bindings": list(bindings)}), encoding="utf-8"
    )


@pytest.fixture
def store(home: Path) -> Path:
    """Two old runs and one binding that is due on both."""
    store = home / "capsules"
    for run_id in RUNS:
        _capsule(store, run_id)
    _policy(_binding("purge-old"))
    return store


def _client(store: Path, **options: Any) -> TestClient:
    app = create_app(token=TOKEN, capsule_dir=store, console_read_enabled=True, **options)
    return TestClient(
        app,
        base_url="http://127.0.0.1",
        headers={"Authorization": f"Bearer {TOKEN}"},
        raise_server_exceptions=False,
    )


def _post(client: TestClient, name: str, **params: Any) -> Any:
    body: dict[str, Any] = {"registry": "records"}
    if name == "explain":
        body["capsule_id"] = RUNS[0]
    return client.post(PATHS[name], json={**body, **params})


def _ok(client: TestClient, name: str, **params: Any) -> dict[str, Any]:
    response = _post(client, name, **params)
    assert response.status_code == 200, response.text
    return response.json()


def _refused(client: TestClient, name: str, status: int, tmp_path: Path) -> str:
    response = _post(client, name)
    assert response.status_code == status, response.text
    assert str(tmp_path) not in response.text
    return str(response.json()["detail"])


def _tree(root: Path) -> dict[str, bytes]:
    return {
        p.relative_to(root).as_posix(): p.read_bytes()
        for p in sorted(root.rglob("*"))
        if p.is_file()
    }


# ---------------------------------------------------------------------------
# Legal holds: read completely, or said not to be
# ---------------------------------------------------------------------------


def test_a_hold_is_reported(store: Path) -> None:
    (_registry() / "holds.jsonl").write_text(
        json.dumps({"hold_id": "hold-1", "registry": "records", "released_at": None}) + "\n"
    )
    client = _client(store)

    assert _ok(client, "explain")["result"]["active_legal_holds"] == ["hold-1"]
    assert {r["reason"] for r in _ok(client, "plan")["result"]["held"]} == {"legal_hold_active"}
    assert _ok(client, "status")["result"]["bindings"][0]["held"] == 2


@pytest.mark.parametrize("name", ALL)
def test_a_ledger_that_cannot_be_parsed_is_said_to_be_incomplete(store: Path, name: str) -> None:
    (_registry() / "holds.jsonl").write_text("not a record\n")

    body = _ok(_client(store), name)

    assert any("could not be read completely" in warning for warning in body["warnings"])
    if name == "explain":
        assert body["result"]["active_legal_holds"] == ["__corrupt__:records"]


def test_a_long_list_of_holds_is_never_cut_to_none(
    store: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (_registry() / "holds.jsonl").write_text(
        json.dumps({"hold_id": "hold-1", "registry": "records", "released_at": None}) + "\n"
    )
    client = _client(store)  # first: the router binds the limit when it is first imported
    monkeypatch.setattr(console_read, "_ENVELOPE_BYTES", 0)
    monkeypatch.setattr(console_read, "MAX_RESPONSE_BYTES", 40)

    assert _ok(client, "explain")["result"]["active_legal_holds"] == ["hold-1"]


@pytest.mark.parametrize("name", ALL)
def test_a_ledger_that_is_not_a_file_is_refused(store: Path, tmp_path: Path, name: str) -> None:
    os.mkfifo(_registry() / "holds.jsonl")  # a read of it would never end

    assert "legal-hold" in _refused(_client(store), name, 422, tmp_path)


@pytest.mark.parametrize("name", ALL)
def test_a_ledger_over_the_read_limit_is_refused(
    store: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, name: str
) -> None:
    (_registry("other") / "holds.jsonl").write_text("x" * 100)
    monkeypatch.setattr(reads, "MAX_LEDGER_BYTES", 50)

    assert "legal-hold" in _refused(_client(store), name, 413, tmp_path)


def test_a_hold_beside_the_store_as_the_operator_wrote_it_is_reported(home: Path) -> None:
    _capsule(home / "real" / "capsules", RUNS[0])
    (home / "written").mkdir()
    link = home / "written" / "capsules"
    link.symlink_to(home / "real" / "capsules")
    _policy(_binding("purge-old"))
    beside = home / "written" / "registries" / "records"
    beside.mkdir(parents=True)
    (beside / "holds.jsonl").write_text(
        json.dumps({"hold_id": "hold-beside", "registry": "records", "released_at": None}) + "\n"
    )

    client = _client(link.resolve(), hold_store=link)

    assert _ok(client, "explain")["result"]["active_legal_holds"] == ["hold-beside"]


def test_a_binding_that_holds_is_said_by_explain(store: Path) -> None:
    _policy(_binding("keep", "expire-metadata", legal_hold=True))

    warnings = _ok(_client(store), "explain")["warnings"]

    assert any("retention binding holds this capsule" in warning for warning in warnings)


# ---------------------------------------------------------------------------
# WORM state and policy
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("name", ALL)
def test_a_worm_database_that_cannot_be_read_is_refused(
    store: Path, tmp_path: Path, name: str
) -> None:
    (_registry() / "worm.db").write_text("not a database")

    assert "WORM" in _refused(_client(store), name, 422, tmp_path)


@pytest.mark.parametrize("name", ALL)
def test_a_worm_database_in_wal_mode_gets_no_side_file(
    store: Path, tmp_path: Path, name: str
) -> None:
    database = sqlite3.connect(_registry() / "worm.db")
    database.execute("PRAGMA journal_mode=WAL")
    database.execute(
        "CREATE TABLE worm_capsules (capsule_id TEXT, data BLOB, locked_until TEXT)"
    )
    database.commit()
    database.close()
    client = _client(store)
    before = _tree(tmp_path)

    assert "WORM" in _refused(client, name, 422, tmp_path)

    assert _tree(tmp_path) == before


def test_a_worm_lock_is_reported(store: Path) -> None:
    database = sqlite3.connect(_registry() / "worm.db")
    database.execute(
        "CREATE TABLE worm_capsules (capsule_id TEXT, data BLOB, locked_until TEXT)"
    )
    database.execute(
        "INSERT INTO worm_capsules VALUES (?, ?, ?)", (RUNS[0], b"", "2999-01-01T00:00:00+00:00")
    )
    database.commit()
    database.close()

    client = _client(store)

    assert _ok(client, "explain")["result"]["worm_locked_until"].startswith("2999-01-01")
    held = _ok(client, "plan")["result"]["held"]
    assert [(r["item_id"], r["reason"]) for r in held] == [(RUNS[0], "worm_hold")]


def test_a_worm_lock_that_has_ended_is_not_said_to_keep_the_run(store: Path) -> None:
    database = sqlite3.connect(_registry() / "worm.db")
    database.execute(
        "CREATE TABLE worm_capsules (capsule_id TEXT, data BLOB, locked_until TEXT)"
    )
    database.execute(
        "INSERT INTO worm_capsules VALUES (?, ?, ?)", (RUNS[0], b"", "2000-01-01T00:00:00+00:00")
    )
    database.commit()
    database.close()

    client = _client(store)

    assert _ok(client, "explain")["result"]["worm_locked_until"] is None
    assert _ok(client, "plan")["result"]["held"] == []


@pytest.mark.parametrize("name", ALL)
def test_a_policy_that_cannot_be_used_is_refused_without_its_value(
    store: Path, tmp_path: Path, name: str
) -> None:
    _policy({**_binding("purge-old"), "window": "value-of-the-file"})

    detail = _refused(_client(store), name, 422, tmp_path)

    assert "policy" in detail and "value-of-the-file" not in detail


# ---------------------------------------------------------------------------
# No path and no text of an error
# ---------------------------------------------------------------------------


def test_a_reason_names_capsules_and_no_directory(home: Path, tmp_path: Path) -> None:
    store = home / "capsules"
    _capsule(store, RUNS[0], pii_subject_id="subject-one")
    (store / "broken").mkdir()
    (store / "broken" / "capsule.yaml").write_text(": : :")
    _policy(_binding("shred-old", "crypto-shred"))

    response = _post(_client(store), "plan")

    assert response.status_code == 200, response.text
    assert str(tmp_path) not in response.text
    body = response.json()
    assert [r["reason"] for r in body["result"]["held"]] == ["inventory_incomplete: broken"]
    assert body["result"]["unknown_subjects"]["unreadable_capsules"] == ["broken"]
    assert any("crypto-shred" in warning for warning in body["warnings"])


def test_a_refusal_of_another_registry_is_its_code_alone(store: Path, tmp_path: Path) -> None:
    (_registry("broken") / "retention-policy.yaml").write_text("retention_days: [")

    response = _post(_client(store), "plan")

    assert response.status_code == 200, response.text
    assert str(tmp_path) not in response.text
    assert {r["reason"] for r in response.json()["result"]["held"]} == {
        "retention_policy_unavailable"
    }


def test_the_notice_of_excluded_capsules_has_no_path(store: Path, tmp_path: Path) -> None:
    _policy(_binding("purge-old"), include_capture_capsules=False)

    response = _post(_client(store), "plan")

    assert str(tmp_path) not in response.text
    capture = response.json()["result"]["capture_capsules"]
    assert "retention-policy.yaml" in capture["notice"]
    assert [r["item_id"] for r in capture["excluded"]] == list(RUNS)


# ---------------------------------------------------------------------------
# The capsule store: confined, bounded, not changed
# ---------------------------------------------------------------------------


def test_a_linked_capsule_is_not_followed(store: Path, home: Path) -> None:
    outside = _capsule(home / "elsewhere", "outside")
    (store / "linked").symlink_to(outside)
    client = _client(store)

    status = _ok(client, "status")["result"]

    assert status["unknown_subjects"]["unreadable_capsules"] == ["linked"]
    assert status["capture_capsules_enumerated"] == 2
    response = _post(client, "explain", capsule_id="linked")
    assert response.status_code == 422, response.text
    assert _post(client, "explain", capsule_id="outside").status_code == 404


@pytest.mark.parametrize("name", ALL)
def test_a_capsule_over_the_read_limit_refuses_the_whole_answer(
    store: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, name: str
) -> None:
    monkeypatch.setattr(reads, "MAX_CAPSULE_FILE_BYTES", 10)

    assert "capsule" in _refused(_client(store), name, 413, tmp_path)


@pytest.mark.parametrize("name", ["status", "plan"])
def test_more_capsules_than_are_swept_refuses_the_whole_answer(
    store: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, name: str
) -> None:
    monkeypatch.setattr(reads, "MAX_CAPSULES", 1)

    assert "capsules" in _refused(_client(store), name, 413, tmp_path)


@pytest.mark.parametrize("name", ["status", "plan"])
def test_the_deadline_is_checked_within_the_sweep(
    store: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, name: str
) -> None:
    calls = []

    def check(stores: object) -> None:
        calls.append(None)

    monkeypatch.setattr(console_read, "_check_time", check)
    _ok(_client(store), name)
    whole = len(calls)
    assert whole >= 2 * len(RUNS), "once as each capsule is read and once as it is judged"

    def late(stores: object) -> None:
        calls.append(None)
        if len(calls) == whole:  # the very last check
            raise TimeoutError

    calls.clear()
    monkeypatch.setattr(console_read, "_check_time", late)

    _refused(_client(store), name, 504, tmp_path)


@pytest.mark.parametrize("name", ALL)
def test_a_shred_preview_leaves_the_key_store_as_it_is(
    home: Path, tmp_path: Path, name: str
) -> None:
    from novafabric.pii.dek import open_dek_store

    store = home / "capsules"
    _capsule(store, RUNS[0], pii_subject_id="subject-one")
    _policy(_binding("shred-old", "crypto-shred"))
    keys = open_dek_store()
    keys.get_or_create_dek("subject-one")
    keys.close()
    client = _client(store)
    before = _tree(tmp_path)

    _ok(client, name)

    assert _tree(tmp_path) == before


def test_a_key_store_that_cannot_be_read_is_said(home: Path) -> None:
    store = home / "capsules"
    _capsule(store, RUNS[0], pii_subject_id="subject-one")
    _policy(_binding("shred-old", "crypto-shred"))
    (home / "nova" / "dek.db").write_text("not a database")

    body = _ok(_client(store), "status")

    assert any("key store could not be read" in warning for warning in body["warnings"])


# ---------------------------------------------------------------------------
# What is not judged is said, and another registry's state
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("name", ["status", "plan"])
def test_a_capsule_that_cannot_be_read_is_warned_of_without_a_shred_binding(
    store: Path, name: str
) -> None:
    (store / "broken").mkdir()
    (store / "broken" / "capsule.yaml").write_text(": : :")

    warnings = _ok(_client(store), name)["warnings"]

    assert any("could not be read" in warning for warning in warnings)
    assert not any("crypto-shred" in warning for warning in warnings)


def test_a_bad_worm_database_of_another_registry(store: Path, tmp_path: Path) -> None:
    """Characterisation: what the preview did before, and what the API reference says."""
    (_registry("other") / "worm.db").write_text("not a database")
    client = _client(store)

    held = _ok(client, "plan")["result"]["held"]

    assert {r["reason"] for r in held} == {"worm_state_unavailable"}
    assert _ok(client, "status")["result"]["bindings"][0]["due_now_refused"] == 2
    _refused(client, "explain", 422, tmp_path)  # a purge matches: every registry's locks


def test_a_bad_policy_of_another_registry_is_warned_of_by_explain(store: Path) -> None:
    """Characterisation: the warning was there before the structured fields."""
    (_registry("other") / "retention-policy.yaml").write_text("retention_days: [")

    warnings = _ok(_client(store), "explain")["warnings"]

    assert any("could not be read" in warning for warning in warnings)


@pytest.mark.parametrize("name", ALL)
def test_bindings_that_are_no_list_are_an_unusable_policy(
    store: Path, tmp_path: Path, name: str
) -> None:
    (_registry() / "retention-policy.yaml").write_text(
        "registry: records\nretention_days: 0\nbindings: 5\n"
    )

    assert "policy" in _refused(_client(store), name, 422, tmp_path)


@pytest.mark.parametrize("name", ALL)
def test_a_linked_seal_folder_is_not_measured(
    store: Path, home: Path, monkeypatch: pytest.MonkeyPatch, name: str
) -> None:
    outside = home / "elsewhere"
    outside.mkdir()
    (outside / "manifest.dsse").write_text("x" * 5000)
    (store / RUNS[0] / ".seal").symlink_to(outside)
    monkeypatch.setattr(reads, "MAX_CAPSULE_FILE_BYTES", 1000)

    _ok(_client(store), name)  # a 413 would tell the size of a file outside the capsule


def _linked_manifest(home: Path, run: Path, manifest: str) -> None:
    """Put *manifest* of *run* outside the store, and a link to it in its place."""
    outside = home / "elsewhere"
    outside.mkdir()
    value = "value-outside" + "-" * 200  # over the limit the test sets
    entry = {"subject_id_hmac": "sha256:" + "0" * 64, "note": value}
    text = {
        "capsule.yaml": (run / "capsule.yaml").read_text(encoding="utf-8") + f"note: {value}\n",
        "capsule.json": json.dumps(
            {
                "run_id": run.name,
                "created_at": "2026-01-01T00:00:00Z",
                "metadata": {"pii_subject_id": value},
            }
        ),
        "redaction_manifest.json": json.dumps({"entries": [entry]}),
    }[manifest]
    (outside / manifest).write_text(text, encoding="utf-8")
    (run / manifest).unlink(missing_ok=True)
    (run / manifest).symlink_to(outside / manifest)


@pytest.mark.parametrize("manifest", ["capsule.yaml", "capsule.json", "redaction_manifest.json"])
@pytest.mark.parametrize("name", ALL)
def test_a_linked_manifest_file_is_refused(
    store: Path, home: Path, monkeypatch: pytest.MonkeyPatch, name: str, manifest: str
) -> None:
    _linked_manifest(home, store / RUNS[0], manifest)
    # A 413 would tell the size of the file outside the capsule.
    monkeypatch.setattr(reads, "MAX_CAPSULE_FILE_BYTES", 150)
    client = _client(store)

    response = _post(client, name)

    assert "value-outside" not in response.text
    refused = manifest != "redaction_manifest.json"
    if name == "explain" and refused:
        assert response.status_code == 422, response.text
        assert "retention.explain: this capsule cannot be read;" in response.json()["detail"]
        return
    assert response.status_code == 200, response.text
    if name != "explain":
        unknown = response.json()["result"]["unknown_subjects"]
        key = "unreadable_capsules" if refused else "redaction_manifest_unreadable"
        assert unknown[key] == [RUNS[0]]


# ---------------------------------------------------------------------------
# Who sees which runs share a subject
# ---------------------------------------------------------------------------


def test_the_runs_that_share_a_subject_are_for_admin(home: Path) -> None:
    store = home / "capsules"
    _capsule(store, RUNS[0], pii_subject_id="subject-one")
    recent = _capsule(store, RUNS[1], pii_subject_id="subject-one")
    manifest = yaml.safe_load((recent / "capsule.yaml").read_text())
    manifest["created_at"] = datetime.now(timezone.utc).isoformat()
    (recent / "capsule.yaml").write_text(yaml.safe_dump(manifest))
    _policy(_binding("shred-old", "crypto-shred"))
    client = _client(store)
    secret = "issued-read-" + "k" * 24
    token_store.issue("test-read", secret, "read")

    def held(**headers: str) -> list[str]:
        response = client.post(PATHS["plan"], json={"registry": "records"}, headers=headers)
        assert response.status_code == 200, response.text
        return [r["reason"] for r in response.json()["result"]["held"]]

    assert held() == [f"subject_in_retained_capsule: {RUNS[1]}"]
    assert held(Authorization=f"Bearer {secret}") == ["subject_in_retained_capsule"]


def test_a_run_with_text_under_the_key_is_shown_as_apply_would_keep_it(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """It names the subject by the HMAC of another pepper, so only the key tells."""
    from novafabric.pii.capture_stage import SubjectEnvelopeStage
    from novafabric.pii.dek import open_dek_store

    monkeypatch.setenv("NOVA_PII_PEPPER", "pepper-of-now")
    store = home / "capsules"
    _capsule(store, RUNS[0], pii_subject_id="subject-one")
    recent = _capsule(store, RUNS[1])
    manifest = yaml.safe_load((recent / "capsule.yaml").read_text())
    manifest["created_at"] = datetime.now(timezone.utc).isoformat()
    (recent / "capsule.yaml").write_text(yaml.safe_dump(manifest))
    (recent / "outputs").mkdir()
    (recent / "outputs" / "stdout.txt").write_text("contact someone@example.com\n")
    stage = SubjectEnvelopeStage("subject-one", pepper=b"pepper-of-before")
    stage.run(recent, RUNS[1], targets=[("outputs/stdout.txt", "output-artifact")])
    _policy(_binding("shred-old", "crypto-shred"))
    assert open_dek_store().get_dek("subject-one") is not None
    client = _client(store)
    secret = "issued-read-" + "k" * 24
    token_store.issue("test-read", secret, "read")

    def held(**headers: str) -> list[str]:
        response = client.post(PATHS["plan"], json={"registry": "records"}, headers=headers)
        assert response.status_code == 200, response.text
        return [r["reason"] for r in response.json()["result"]["held"]]

    assert held() == [f"subject_in_retained_capsule: {RUNS[1]}"]
    assert held(Authorization=f"Bearer {secret}") == ["subject_in_retained_capsule"]


def test_the_deadline_stops_the_reading_of_a_capsule(
    home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Also between the values of one capsule: the request's thread must be let go."""
    from novafabric.pii import envelope
    from novafabric.pii.capture_stage import SubjectEnvelopeStage

    monkeypatch.setenv("NOVA_PII_PEPPER", "pepper-of-now")
    store = home / "capsules"
    _capsule(store, RUNS[0], pii_subject_id="subject-one")
    recent = _capsule(store, RUNS[1])
    manifest = yaml.safe_load((recent / "capsule.yaml").read_text())
    manifest["created_at"] = datetime.now(timezone.utc).isoformat()
    (recent / "capsule.yaml").write_text(yaml.safe_dump(manifest))
    output = recent / "outputs" / "stdout.txt"
    output.parent.mkdir()
    output.write_text("contact someone@example.com\n")
    stage = SubjectEnvelopeStage("subject-one", pepper=b"pepper-of-before")
    stage.run(recent, RUNS[1], targets=[("outputs/stdout.txt", "output-artifact")])
    # Off the line it was made for, no value opens, so the reading would try every one.
    output.write_text("\n" + output.read_text() * 200)
    _policy(_binding("shred-old", "crypto-shred"))
    tried: list[None] = []
    real = envelope.open_value

    def counting(*args: Any, **kwargs: Any) -> str:
        tried.append(None)
        return real(*args, **kwargs)

    def late(stores: object) -> None:
        if tried:  # the time is up once a value was tried
            raise TimeoutError

    monkeypatch.setattr(envelope, "open_value", counting)
    monkeypatch.setattr(console_read, "_check_time", late)

    _refused(_client(store), "plan", 504, tmp_path)

    assert len(tried) == 1


def test_a_preview_that_cannot_read_the_keys_says_so_and_shreds_nothing(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from novafabric.pii import dek
    from novafabric.pii.envelope import subject_ref

    monkeypatch.setenv("NOVA_PII_PEPPER", "pepper-of-now")
    store = home / "capsules"
    _capsule(store, RUNS[0], pii_subject_id="subject-one")
    recent = _capsule(store, RUNS[1])
    manifest = yaml.safe_load((recent / "capsule.yaml").read_text())
    manifest["created_at"] = datetime.now(timezone.utc).isoformat()
    (recent / "capsule.yaml").write_text(yaml.safe_dump(manifest))
    ref = subject_ref(b"pepper-of-before", "subject-one")
    entry = {"protection": "envelope", "subject_id_hmac": ref}
    (recent / "redaction_manifest.json").write_text(json.dumps({"entries": [entry]}))
    _policy(_binding("shred-old", "crypto-shred"))
    keys = dek.open_dek_store()
    keys.get_or_create_dek("subject-one")
    keys.close()

    def refused(*_: object, **__: object) -> list[object]:
        raise OSError("only a copy could read it now")

    monkeypatch.setattr(dek.store, "read_keys_without_writing", refused)

    body = _ok(_client(store), "plan", registry="records")

    held = [r["reason"] for r in body["result"]["held"]]
    assert held == [f"inventory_incomplete: {RUNS[1]}"]
    assert any("keys of the key store" in warning for warning in body["warnings"])


# ---------------------------------------------------------------------------
# The holds of retention bindings, in the answer and not only in a warning
# ---------------------------------------------------------------------------


def _binding_holds(store: Path, tmp_path: Path) -> tuple[list[Any], list[Any]]:
    response = _post(_client(store), "explain")
    assert response.status_code == 200, response.text
    assert str(tmp_path) not in response.text
    result = response.json()["result"]
    return result["binding_holds"], result["binding_holds_unknown"]


def _named(registry: str, binding: str) -> dict[str, str]:
    return {
        "hold_id": f"binding:{registry}/{binding}", "registry": registry, "binding_id": binding
    }


def test_explain_names_the_bindings_that_hold_the_run(store: Path, tmp_path: Path) -> None:
    _policy(_binding("keep", "expire-metadata", legal_hold=True))
    _policy(_binding("elsewhere", legal_hold=True), name="other")

    held, unknown = _binding_holds(store, tmp_path)

    assert sorted(held, key=lambda h: h["hold_id"]) == [
        _named("other", "elsewhere"), _named("records", "keep")
    ]
    assert unknown == []


def test_explain_says_that_no_binding_holds_the_run(store: Path, tmp_path: Path) -> None:
    assert _binding_holds(store, tmp_path) == ([], [])


def test_a_policy_that_cannot_be_read_leaves_the_holds_unknown(
    store: Path, tmp_path: Path
) -> None:
    (_registry("broken") / "retention-policy.yaml").write_text("retention_days: [")

    _, unknown = _binding_holds(store, tmp_path)

    assert unknown == [
        {"registry": "broken", "binding_id": None, "reason": "the retention policy cannot be read"}
    ]


def test_a_binding_whose_hold_cannot_be_read_is_named_as_unknown(
    store: Path, tmp_path: Path
) -> None:
    (_registry("broken") / "retention-policy.yaml").write_text(
        "registry: broken\nretention_days: 0\nbindings:\n- id: typo\n  legal_hold: maybe\n"
    )

    _, unknown = _binding_holds(store, tmp_path)

    assert unknown == [
        {
            "registry": "broken",
            "binding_id": "typo",
            "reason": "the retention policy cannot be read",
        }
    ]


# ---------------------------------------------------------------------------
# What keeps a run is read in every registry, whatever binding matches it
# ---------------------------------------------------------------------------


def _worm(name: str, until: str) -> None:
    database = sqlite3.connect(_registry(name) / "worm.db")
    database.execute(
        "CREATE TABLE worm_capsules (capsule_id TEXT, data BLOB, locked_until TEXT)"
    )
    database.execute("INSERT INTO worm_capsules VALUES (?, ?, ?)", (RUNS[0], b"", until))
    database.commit()
    database.close()


@pytest.fixture
def expiring(store: Path) -> Path:
    """The store, with a binding that erases nothing in the registry asked for."""
    _policy(_binding("expire-old", "expire-metadata"))
    return store


def test_explain_reports_a_worm_lock_of_another_registry(expiring: Path) -> None:
    _worm("other", "2999-01-01T00:00:00+00:00")

    result = _ok(_client(expiring), "explain")["result"]

    assert result["worm_locked_until"].startswith("2999-01-01")


def test_explain_refuses_when_a_worm_database_of_another_registry_is_bad(
    expiring: Path, tmp_path: Path
) -> None:
    (_registry("other") / "worm.db").write_text("not a database")

    assert "WORM" in _refused(_client(expiring), "explain", 422, tmp_path)


def test_explain_reports_a_hold_of_another_registry(expiring: Path) -> None:
    (_registry("other") / "holds.jsonl").write_text(
        json.dumps({"hold_id": "hold-other", "registry": "other", "released_at": None}) + "\n"
    )

    assert _ok(_client(expiring), "explain")["result"]["active_legal_holds"] == ["hold-other"]


def test_bad_policies_hide_no_holder_and_are_each_named(store: Path, tmp_path: Path) -> None:
    _policy(_binding("keep", legal_hold=True), name="other")
    for name in ("broken-a", "broken-b"):
        (_registry(name) / "retention-policy.yaml").write_text("retention_days: [")

    held, unknown = _binding_holds(store, tmp_path)

    assert held == [_named("other", "keep")]
    assert [u["registry"] for u in unknown] == ["broken-a", "broken-b"]


@pytest.mark.parametrize("field", ["binding_holds", "binding_holds_unknown"])
def test_the_lists_of_binding_holds_stop_at_the_row_limit(
    store: Path, monkeypatch: pytest.MonkeyPatch, field: str
) -> None:
    for number in range(3):
        _policy(_binding("keep", legal_hold=True), name=f"held-{number}")
        (_registry(f"broken-{number}") / "retention-policy.yaml").write_text("retention_days: [")
    operation = console_read.OPERATIONS["retention.explain"]
    monkeypatch.setitem(
        console_read.OPERATIONS,
        "retention.explain",
        dataclasses.replace(operation, max_rows=1),
    )

    body = _ok(_client(store), "explain")

    assert len(body["result"][field]) == 1 and body["truncated"] is True


def test_more_registries_with_a_policy_than_are_read_refuses(
    store: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _policy(_binding("keep", legal_hold=True), name="other")
    monkeypatch.setattr(console_read, "MAX_POLICY_REGISTRIES", 1)

    assert "retention polic" in _refused(_client(store), "explain", 413, tmp_path)


def test_the_deadline_is_checked_between_the_policies_of_the_registries(
    store: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _policy(_binding("keep", legal_hold=True), name="other")
    read: list[str | None] = []
    real = binding_holds.declared_binding_holds

    def spy(**options: Any) -> Any:
        read.append(options.get("registry"))
        return real(**options)

    def check(stores: object) -> None:
        if read:
            raise TimeoutError

    monkeypatch.setattr(binding_holds, "declared_binding_holds", spy)
    monkeypatch.setattr(console_read, "_check_time", check)

    _refused(_client(store), "explain", 504, tmp_path)

    assert len(read) == 1
