"""Every state-changing ``nova server`` route leaves an audit record.

One record per completed call, naming the actor, the action and the object by identifier,
and never a secret or the request's content. A log that cannot be written is a 503 before
the route acts; a record lost after it acted is ``audit_recorded: false``, not a 500.
"""

from __future__ import annotations

import base64
import json
import sqlite3
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

pytest.importorskip("fastapi")
pytest.importorskip("httpx")

from fastapi.routing import iter_route_contexts  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from novafabric._route_params import plain_template  # noqa: E402
from novafabric.audit import AuditLog  # noqa: E402
from novafabric.serve import audit  # noqa: E402
from novafabric.server import api_keys, rbac_store, scim_store, workspace_store  # noqa: E402
from novafabric.server.app import create_app  # noqa: E402
from novafabric.server.auth import AuthContext, verify_token  # noqa: E402
from novafabric.server.config import ServerConfig  # noqa: E402

from .test_openapi_matches_server import (  # noqa: E402
    MODEL_YAML,
    RUN_ID,
    SAML,
    _archive,
    _store_capsule,
)

ADMIN = "admin@example.test"
SCIM_TOKEN = "scim-" + "token-for-tests-0123456789"
SCIM = {"Authorization": f"Bearer {SCIM_TOKEN}"}
USER_URN = "urn:ietf:params:scim:schemas:core:2.0:User"
GROUP_URN = "urn:ietf:params:scim:schemas:core:2.0:Group"
PATCH_URN = "urn:ietf:params:scim:api:messages:2.0:PatchOp"
HOOK_URL = "https://93.184.216.34/hook"

#: State-changing routes that need no wrapper, each with the reason.
NO_RECORD_NEEDED = {
    ("POST", "/v0/seal/{capsule_id}/verify"): "only verifies; it writes nothing",
    ("DELETE", "/v0/capsules/{run_id}"): "writes its own records and answers for an unwritten one",
    ("POST", "/v0/capsules/bulk-delete"): "writes one record per item and reports a lost one",
    ("POST", "/v0/auth/token"): "records the hand-out itself; a pending poll does nothing",
    ("POST", "/v0/auth/saml/acs"): "records its own accept and reject decisions",
}


def _no_space(*_args: object, **_kwargs: object) -> None:
    raise OSError(28, "No space left on device")


class Server:
    """The real app, with its logs and stores under one temporary directory."""

    def __init__(self, root: Path, monkeypatch: pytest.MonkeyPatch, **config: Any) -> None:
        self.root = root
        self.log = root / "dashboard-audit.jsonl"
        self.chain = root / "audit.jsonl"
        self.db = root / "server.db"
        self.runs = root / "runs"
        self.runs.mkdir()
        for name, value in {
            "NOVAFABRIC_HOME": root / "home",
            "NOVAFABRIC_CAPSULE_DIR": self.runs,
            "NOVAFABRIC_EVIDENCE_DIR": root / "evidence",
            "NOVAFABRIC_DASHBOARD_AUDIT_FILE": self.log,
            "NOVAFABRIC_AUDIT_LOG_PATH": self.chain,
        }.items():
            monkeypatch.setenv(name, str(value))
        monkeypatch.setenv("NOVAFABRIC_SCIM_TOKEN", SCIM_TOKEN)
        self.monkeypatch = monkeypatch
        settings = {"db_path": str(self.db), "scim": {"enabled": True}, **config}
        self.app = create_app(ServerConfig.model_validate(settings))
        self.app.dependency_overrides[verify_token] = lambda: AuthContext(
            subject=ADMIN, roles=["admin"]
        )
        self.client = TestClient(self.app, raise_server_exceptions=False)

    def records(self, action: str | None = None) -> list[dict[str, Any]]:
        if not self.log.is_file():
            return []
        lines = [json.loads(line) for line in self.log.read_text().splitlines()]
        return [r for r in lines if action is None or r["action"] == action]

    def one(self, action: str) -> dict[str, Any]:
        found = self.records(action)
        assert len(found) == 1, (action, self.records())
        return found[0]

    def block_log(self) -> None:
        """The dashboard log cannot be opened: a directory stands in its place."""
        self.log.unlink(missing_ok=True)
        self.log.mkdir()

    def lose_records(self) -> None:
        """The dashboard log opens, and takes no line."""
        self.monkeypatch.setattr(audit, "append_line", _no_space)

    def block_chain(self) -> None:
        self.chain.unlink(missing_ok=True)
        self.chain.mkdir()

    def lose_chain_records(self, only: str | None = None) -> None:
        """The chain opens, and takes no line, or none for the action *only*."""
        append = AuditLog.append

        def full(log: AuditLog, **entry: Any) -> Any:
            if only is None or entry["event_type"].value == only:
                raise OSError(28, "No space left on device")
            return append(log, **entry)

        self.monkeypatch.setattr(AuditLog, "append", full)

    def lose_provisioning_records(self) -> None:
        scim_store.list_audit_events(db_path=self.db)  # makes the table
        with sqlite3.connect(self.db) as conn:
            conn.execute(
                "CREATE TRIGGER no_audit BEFORE INSERT ON scim_audit_events "
                "BEGIN SELECT RAISE(ABORT, 'full'); END"
            )

    def events(self, subject: str) -> list[str]:
        found = scim_store.list_audit_events(subject=subject, db_path=self.db)
        return [e["operation"] for e in found]

    def capsule(self) -> None:
        _store_capsule(self.runs)

    def asset(self, version: str = "1.0.0") -> Any:
        spec = MODEL_YAML.format(version=version)
        return self.client.post("/v0/assets", json={"spec_yaml": spec})

    def user(self, name: str) -> str:
        made = self.client.post(
            "/scim/v2/Users", headers=SCIM, json={"schemas": [USER_URN], "userName": name}
        )
        assert made.status_code == 201, made.text
        return str(made.json()["id"])

    def group(self, *members: str) -> Any:
        body = {
            "schemas": [GROUP_URN],
            "displayName": "engineers",
            "members": [{"value": m} for m in members],
        }
        return self.client.post("/scim/v2/Groups", headers=SCIM, json=body)


@pytest.fixture
def server(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Server:
    return Server(tmp_path, monkeypatch)


def _ok(record: dict[str, Any], **args: Any) -> None:
    assert record["result"] == "ok", record
    assert record["actor_token_fp"] == ADMIN
    assert args.items() <= record["args"].items(), record


# ---------- one record per completed action ---------------------------------


def test_flush_jwks_is_recorded(server: Server) -> None:
    assert server.client.post("/v0/admin/flush-jwks").status_code == 200
    _ok(server.one("flush_jwks"))


def test_asset_registration_and_promotion_are_recorded(server: Server) -> None:
    made = server.asset()
    assert made.status_code == 201, made.text
    asset_id = made.json()["id"]
    _ok(server.one("register_asset"), asset_id=asset_id, name="documented-model", version="1.0.0")
    moved = server.client.put(f"/v0/assets/{asset_id}/promote", json={"to_status": "staging"})
    assert moved.status_code == 200, moved.text
    _ok(server.one("promote_asset"), asset_id=asset_id, to_status="staging")
    assert "artifact_path" not in server.log.read_text(), "the spec is request content"


def test_refused_asset_calls_are_recorded_by_code(server: Server) -> None:
    assert server.client.post("/v0/assets", json={}).status_code == 400
    record = server.one("register_asset")
    assert (record["result"], record["error"]) == ("error", "bad_request")
    bad = server.client.post("/v0/assets", json={"spec_yaml": "asset_type: hunter2"})
    assert bad.status_code == 422
    assert "hunter2" not in server.log.read_text(), "a refusal quotes no request content"


def test_capsule_upload_and_evidence_export_are_recorded(server: Server) -> None:
    sent = server.client.post("/v0/capsules", files=_archive(RUN_ID))
    assert sent.status_code == 201, sent.text
    _ok(server.one("upload_capsule"), run_id=RUN_ID)
    assert server.client.post("/v0/capsules", files=_archive(RUN_ID)).status_code == 409
    assert [r["result"] for r in server.records("upload_capsule")] == ["ok", "error"]


def test_evidence_export_is_recorded(server: Server) -> None:
    server.capsule()
    sent = server.client.post("/v0/evidence", json={"run_id": RUN_ID})
    assert sent.status_code == 202, sent.text
    _ok(server.one("export_evidence"), run_id=RUN_ID, bundle_id=sent.json()["bundle_id"])


def test_replay_scheduling_and_cancelling_are_recorded(server: Server) -> None:
    from novafabric.server.routes import replays

    server.monkeypatch.setattr(replays, "_run_replay_job", lambda *_: None)  # stays running
    server.capsule()
    sent = server.client.post("/v0/replays", json={"run_id": RUN_ID, "mode": "forensic"})
    assert sent.status_code == 202, sent.text
    replay_id = sent.json()["replay_id"]
    _ok(server.one("schedule_replay"), replay_id=replay_id, run_id=RUN_ID, mode="forensic")
    assert server.client.delete(f"/v0/replays/{replay_id}").status_code == 200
    _ok(server.one("cancel_replay"), replay_id=replay_id)



def test_a_value_of_the_request_is_one_quoted_word_of_the_recorded_line(server: Server) -> None:
    value = "%24%28id%29%3B%20x"  # a substitution, an operator and a space
    assert server.client.delete(f"/v0/replays/{value}").status_code == 404
    moved = server.client.put(f"/v0/assets/{value}/promote", json={"to_status": "staging"})
    assert moved.status_code >= 400, moved.text
    cancelled = server.one("cancel_replay")["cli_equivalent"]
    assert cancelled == "DELETE '/v0/replays/$(id); x'"
    promoted = server.one("promote_asset")["cli_equivalent"]
    assert promoted == "PUT '/v0/assets/$(id); x/promote'"


def test_a_secret_in_a_recorded_line_is_masked_before_it_is_quoted(server: Server) -> None:
    head = "sw0rd" + "fish"
    server.client.delete(f"/v0/replays/password%3D{head}%27tail")
    assert server.one("cancel_replay")["result"] == "error"
    assert head not in server.log.read_text()

def test_device_sign_in_is_recorded_without_its_codes_or_token(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    server = Server(tmp_path, monkeypatch, demo_device_grant=True)
    codes = server.client.post("/v0/auth/device/code", json={}).json()
    pending = server.client.post("/v0/auth/token", json={"device_code": codes["device_code"]})
    assert pending.json() == {"error": "authorization_pending"}
    approval = {"user_code": codes["user_code"], "subject": "u@example.test", "roles": ["reader"]}
    assert server.client.post("/v0/auth/approve", json=approval).status_code == 200
    token = server.client.post("/v0/auth/token", json={"device_code": codes["device_code"]}).json()

    started = server.one("start_device_sign_in")
    approved = server.one("approve_sign_in")
    handed_out = server.one("issue_token")
    sign_in = started["args"]["sign_in_id"]
    for record in (approved, handed_out):
        assert record["args"]["sign_in_id"] == sign_in
        assert record["args"]["subject"] == "u@example.test"
        assert record["args"]["roles"] == ["reader"]
    assert {started["actor_token_fp"], approved["actor_token_fp"]} == {"anonymous"}
    assert len(server.records()) == 3, "a pending poll is not a record"
    text = server.log.read_text()
    for secret in (codes["device_code"], codes["user_code"], token["access_token"],
                   token["refresh_token"]):
        assert secret not in text


def test_a_token_that_cannot_be_recorded_is_not_handed_out(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    server = Server(tmp_path, monkeypatch, demo_device_grant=True)
    codes = server.client.post("/v0/auth/device/code", json={}).json()
    approval = {"user_code": codes["user_code"]}
    assert server.client.post("/v0/auth/approve", json=approval).status_code == 200
    server.block_log()
    refused = server.client.post("/v0/auth/token", json={"device_code": codes["device_code"]})
    assert refused.status_code == 503, refused.text
    assert refused.json()["error"]["code"] == "audit_unavailable"
    assert "access_token" not in refused.text
    server.log.rmdir()
    again = server.client.post("/v0/auth/token", json={"device_code": codes["device_code"]})
    assert "access_token" in again.json(), "the approval is still there"


def _saml_server(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *, refused: str | None = None
) -> Server:
    """A server whose verifier and policy are replaced; *refused* fails the policy."""
    from novafabric.server import saml, saml_verify
    from novafabric.server.routes import saml as saml_routes

    certificate = tmp_path / "idp.crt"
    certificate.write_text("not read by the replaced verifier")
    settings = {**SAML, "experimental_acs_enabled": True}
    settings["idp"] = {**SAML["idp"], "x509_cert_path": str(certificate)}
    server = Server(tmp_path, monkeypatch, saml=settings)
    parsed = SimpleNamespace(in_response_to=None, assertion_id="_assert1")

    def policy(*_args: object, **_kwargs: object) -> None:
        if refused is not None:
            raise saml.SamlValidationError(refused, "names alice@example.test")

    monkeypatch.setattr(saml_routes, "require_signature_verifier", lambda _: None)
    monkeypatch.setattr(saml_verify, "parse_and_verify_response", lambda *_a, **_k: parsed)
    monkeypatch.setattr(saml, "validate_assertion_policy", policy)
    monkeypatch.setattr(saml, "resolve_subject", lambda *_: "alice@example.test")
    return server


_SAML_FORM = {"SAMLResponse": base64.b64encode(b"<secret-assertion/>").decode()}


def test_a_verified_saml_sign_in_is_recorded(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from novafabric.server.saml import hash_subject

    server = _saml_server(tmp_path, monkeypatch)
    answer = server.client.post("/v0/auth/saml/acs", data=_SAML_FORM)
    assert answer.status_code == 501, answer.text
    record = server.one("saml_sign_in")
    assert record["actor_token_fp"] == hash_subject("alice@example.test")
    assert record["args"].pop("received_at")
    assert record["args"] == {
        "event": "saml_assertion_accepted",
        "assertion_id": "_assert1",
        "idp_entity_id": SAML["idp"]["entity_id"],
        "sub_hash": hash_subject("alice@example.test"),
        "mapped_roles": [],
        "idp_initiated": True,
    }
    assert (record["result"], record["error"]) == ("error", "saml_session_unavailable")
    written = server.log.read_text()
    assert "alice" not in written
    assert "secret-assertion" not in written
    assert _SAML_FORM["SAMLResponse"] not in written


def test_a_verified_assertion_that_breaks_a_rule_is_recorded_by_hash(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from novafabric.server.saml import hash_subject

    server = _saml_server(tmp_path, monkeypatch, refused="expired")
    answer = server.client.post("/v0/auth/saml/acs", data=_SAML_FORM)
    assert answer.status_code == 401, answer.text
    record = server.one("saml_sign_in")
    assert (record["result"], record["error"]) == ("error", "saml_assertion_rejected")
    assert record["args"]["event"] == "saml_assertion_rejected"
    assert record["args"]["reject_reason"] == "expired"
    assert record["args"]["sub_hash"] == hash_subject("alice@example.test")
    assert record["args"]["mapped_roles"] == []
    assert "alice" not in server.log.read_text()
    assert "alice" not in answer.text


def test_unverified_saml_posts_cannot_grow_the_log_without_bound(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from novafabric.server import saml, saml_verify

    server = _saml_server(tmp_path, monkeypatch)
    now = [0.0]
    server.app.state.saml_rejection_budget = saml.RejectionRecordBudget(
        max_records=2, window_seconds=60, clock=lambda: now[0]
    )

    def unsigned(*_args: object, **_kwargs: object) -> None:
        raise saml.SamlValidationError("signature_invalid", "no signature")

    monkeypatch.setattr(saml_verify, "parse_and_verify_response", unsigned)
    for _ in range(5):
        assert server.client.post("/v0/auth/saml/acs", data=_SAML_FORM).status_code == 401
    records = server.records("saml_sign_in")
    assert len(records) == 2
    assert records[0]["actor_token_fp"] == "anonymous"
    assert records[0]["args"].pop("received_at")
    assert records[0]["args"] == {
        "event": "saml_assertion_rejected",
        "idp_entity_id": SAML["idp"]["entity_id"],
        "reject_reason": "signature_invalid",
    }

    now[0] = 61.0
    assert server.client.post("/v0/auth/saml/acs", data=_SAML_FORM).status_code == 401
    assert server.records("saml_sign_in")[-1]["args"]["rejections_not_recorded"] == 3
    assert _SAML_FORM["SAMLResponse"] not in server.log.read_text()


def test_a_saml_rejection_whose_write_failed_is_counted_on_the_next_record(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    server = _saml_server(tmp_path, monkeypatch, refused="expired")
    with monkeypatch.context() as broken:
        broken.setattr(audit, "append_line", _no_space)
        for _ in range(2):
            answer = server.client.post("/v0/auth/saml/acs", data=_SAML_FORM)
            assert (answer.status_code, answer.json()["audit_recorded"]) == (401, False)

    assert server.client.post("/v0/auth/saml/acs", data=_SAML_FORM).status_code == 401
    assert server.one("saml_sign_in")["args"]["rejections_not_recorded"] == 2


def test_a_signed_saml_rejection_does_not_take_the_unsigned_budget(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from novafabric.server import saml, saml_verify

    server = _saml_server(tmp_path, monkeypatch)
    server.app.state.saml_rejection_budget = saml.RejectionRecordBudget(max_records=1)

    def rejected(reason: str, *, signed: bool) -> None:
        def raise_it(*_args: object, **_kwargs: object) -> None:
            error = saml.SamlValidationError(reason, "refused")
            error.signature_verified = signed
            raise error

        monkeypatch.setattr(saml_verify, "parse_and_verify_response", raise_it)
        assert server.client.post("/v0/auth/saml/acs", data=_SAML_FORM).status_code == 401

    rejected("signature_invalid", signed=False)
    rejected("time_malformed", signed=True)

    records = server.records("saml_sign_in")
    assert [r["args"]["reject_reason"] for r in records] == [
        "signature_invalid",
        "time_malformed",
    ]
    assert "sub_hash" not in records[1]["args"]


def test_scim_group_changes_are_recorded(server: Server) -> None:
    member = server.user("m@example.test")
    made = server.group(member)
    assert made.status_code == 201, made.text
    group_id = made.json()["id"]
    one_group = f"/scim/v2/Groups/{group_id}"
    patch = {
        "schemas": [PATCH_URN],
        "Operations": [{"op": "remove", "path": "members", "value": [{"value": member}]}],
    }
    assert server.client.patch(one_group, headers=SCIM, json=patch).status_code == 200
    put = {"schemas": [GROUP_URN], "displayName": "platform", "members": []}
    assert server.client.put(one_group, headers=SCIM, json=put).status_code == 200
    assert server.client.delete(one_group, headers=SCIM).status_code == 204
    assert server.events(group_id) == [
        "group.create", "group.update", "group.update", "group.delete"
    ]


# ---------- the log cannot be written: 503 before acting ---------------------


def test_nothing_is_done_when_the_log_cannot_be_opened(server: Server) -> None:
    server.capsule()
    server.block_log()
    for answer in (
        server.asset(),
        server.client.post("/v0/orgs", json={"slug": "acme", "name": "Acme"}),
        server.client.post("/v0/evidence", json={"run_id": RUN_ID}),
        server.client.post("/v0/replays", json={"run_id": RUN_ID, "mode": "forensic"}),
        server.client.post("/v0/capsules", files=_archive("01TEST00000000000000000078")),
        server.client.post("/v0/admin/roles", json={"subject": "u", "role": "writer"}),
    ):
        assert answer.status_code == 503, answer.text
        assert answer.json()["error"]["code"] == "audit_unavailable"
    assert server.client.get("/v0/assets").json()["items"] == []
    assert workspace_store.list_orgs(db_path=server.db) == []
    assert rbac_store.get_roles("u", db_path=server.db) == []
    assert not (server.runs / "01TEST00000000000000000078").exists()


def test_access_is_taken_away_although_the_log_cannot_be_opened(server: Server) -> None:
    rbac_store.assign_role("boss", "admin", ADMIN, db_path=server.db)
    rbac_store.assign_role("u", "writer", ADMIN, db_path=server.db)
    server.block_log()
    revoked = server.client.delete("/v0/admin/roles/u/writer")
    assert revoked.status_code == 200, revoked.text
    assert revoked.json()["audit_recorded"] is False
    assert rbac_store.get_roles("u", db_path=server.db) == []
    offline = server.client.post("/v0/admin/offline-tokens/tok-1/revoke")
    assert offline.status_code == 200, offline.text
    assert offline.json()["audit_recorded"] is False


# ---------- the record is lost after the action: say so, not 500 -------------


def test_a_lost_record_is_said_not_answered_with_500(server: Server) -> None:
    org = server.client.post("/v0/orgs", json={"slug": "acme", "name": "Acme"}).json()["org"]
    server.lose_records()
    body = {"org_id": org["id"], "slug": "ml", "name": "ML"}
    made = server.client.post("/v0/workspaces", json=body)
    assert made.status_code == 201, made.text
    assert made.json()["audit_recorded"] is False
    registered = server.asset()
    assert registered.status_code == 201, registered.text
    assert registered.json()["audit_recorded"] is False
    role = server.client.post("/v0/admin/roles", json={"subject": "u", "role": "writer"})
    assert (role.status_code, role.json()["audit_recorded"]) == (201, False), role.text


def test_a_service_account_without_a_record_is_withdrawn(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    server = Server(tmp_path, monkeypatch, offline_key_path=str(tmp_path / "offline.key"))
    server.lose_records()
    refused = server.client.post("/v0/service-accounts", json={"name": "ci"})
    assert refused.status_code == 503, refused.text
    error = refused.json()["error"]
    assert error["code"] == "credential_withdrawn"
    assert error["details"]["account_id"] and error["details"]["token_id"]
    assert "token" not in refused.json()
    assert workspace_store.list_service_accounts(db_path=server.db) == []


def test_a_service_account_that_cannot_be_withdrawn_is_named(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    server = Server(tmp_path, monkeypatch, offline_key_path=str(tmp_path / "offline.key"))
    server.lose_records()

    def locked(*_args: object, **_kwargs: object) -> None:
        raise sqlite3.OperationalError("database is locked")

    monkeypatch.setattr(workspace_store, "delete_service_account", locked)
    refused = server.client.post("/v0/service-accounts", json={"name": "ci"})
    assert refused.status_code == 503, refused.text
    error = refused.json()["error"]
    assert error["code"] == "credential_not_withdrawn"
    (account,) = workspace_store.list_service_accounts(db_path=server.db)
    assert error["details"]["account_id"] == account["id"]
    assert "token" not in refused.json()


# ---------- the hash-chained log: API keys and webhooks ----------------------


def test_no_key_or_webhook_is_made_when_the_chain_cannot_be_opened(server: Server) -> None:
    server.block_chain()
    for answer in (
        server.client.post("/v0/api-keys", json={"owner": "ci"}),
        server.client.post("/v0/webhooks", json={"url": HOOK_URL}),
    ):
        assert answer.status_code == 503, answer.text
        assert answer.json()["error"]["code"] == "audit_unavailable"
    assert api_keys.list_keys(db_path=server.db) == []
    assert server.client.get("/v0/webhooks").json()["total"] == 0


def _key(server: Server) -> tuple[str, str]:
    made = server.client.post("/v0/api-keys", json={"owner": "ci"}).json()
    return made["api_key"]["key_id"], made["key"]


def _stored(server: Server) -> dict[str, dict[str, Any]]:
    return {row["key_id"]: row for row in api_keys.list_keys(db_path=server.db)}


def test_a_new_key_without_a_record_is_withdrawn(server: Server) -> None:
    server.lose_chain_records()
    refused = server.client.post("/v0/api-keys", json={"owner": "ci"})
    assert refused.status_code == 503, refused.text
    error = refused.json()["error"]
    assert error["code"] == "credential_withdrawn"
    assert "key" not in refused.json()
    assert api_keys.key_status(_stored(server)[error["details"]["key_id"]]) == "revoked"


@pytest.mark.parametrize("lost", [None, "api_key.rotate"])
def test_a_rotation_without_a_record_is_undone(server: Server, lost: str | None) -> None:
    key_id, key = _key(server)
    server.lose_chain_records(only=lost)
    refused = server.client.post(f"/v0/api-keys/{key_id}/rotate")
    assert refused.status_code == 503, refused.text
    error = refused.json()["error"]
    assert error["code"] == "credential_withdrawn"
    assert error["details"]["rotated_from"] == key_id
    assert "key" not in refused.json()
    rows = _stored(server)
    assert api_keys.key_status(rows[error["details"]["key_id"]]) == "revoked"
    old = rows[key_id]
    assert (old["rotated_to"], old["rotate_expires_at"], old["revoked_at"]) == (None, None, None)
    assert api_keys.verify_key(key, db_path=server.db), "the old key still works"


@pytest.mark.parametrize("rotating", [False, True])
def test_a_key_that_cannot_be_withdrawn_is_named(server: Server, rotating: bool) -> None:
    key_id, _ = _key(server)
    server.lose_chain_records()

    def locked(*_args: object, **_kwargs: object) -> None:
        raise sqlite3.OperationalError("database is locked")

    server.monkeypatch.setattr(api_keys, "revoke_key", locked)
    server.monkeypatch.setattr(api_keys, "undo_rotation", locked)
    path = f"/v0/api-keys/{key_id}/rotate" if rotating else "/v0/api-keys"
    refused = server.client.post(path, json=None if rotating else {"owner": "ci"})
    assert refused.status_code == 503, refused.text
    error = refused.json()["error"]
    assert error["code"] == "credential_not_withdrawn"
    assert "key" not in refused.json()
    named = _stored(server)[error["details"]["key_id"]]
    assert named["key_id"] != key_id
    assert api_keys.key_status(named) == "active"


def test_lost_chain_records_of_revocations_and_webhooks(server: Server) -> None:
    key_id, _ = _key(server)
    server.lose_chain_records()
    revoked = server.client.delete(f"/v0/api-keys/{key_id}")
    assert (revoked.status_code, revoked.json()["audit_recorded"]) == (200, False), revoked.text
    hook = server.client.post("/v0/webhooks", json={"url": HOOK_URL})
    assert (hook.status_code, hook.json()["audit_recorded"]) == (201, False), hook.text


def _hook(server: Server) -> str:
    made = server.client.post("/v0/webhooks", json={"url": HOOK_URL})
    assert made.status_code == 201, made.text
    return str(made.json()["webhook"]["hook_id"])


@pytest.mark.parametrize("breaks", ["block_chain", "lose_chain_records"])
def test_a_webhook_is_disabled_although_the_log_fails(server: Server, breaks: str) -> None:
    hook_id = _hook(server)
    getattr(server, breaks)()
    answer = server.client.patch(f"/v0/webhooks/{hook_id}", json={"disabled": True})
    assert answer.status_code == 200, answer.text
    assert answer.json()["webhook"]["disabled"] is True
    assert answer.json()["audit_recorded"] is False


@pytest.mark.parametrize(
    "change",
    [
        {"disabled": False},
        {"disabled": True, "url": HOOK_URL + "/other"},
        {"disabled": True, "description": "moved"},
        {"disabled": True, "event_types": None},
        {"disabled": True, "workspace": None},
        {"description": "moved"},
    ],
)
def test_other_webhook_changes_need_the_log(server: Server, change: dict[str, Any]) -> None:
    hook_id = _hook(server)
    server.block_chain()
    answer = server.client.patch(f"/v0/webhooks/{hook_id}", json=change)
    assert answer.status_code == 503, answer.text
    assert answer.json()["error"]["code"] == "audit_unavailable"


# ---------- the actor is text a caller can choose ----------------------------


def test_a_sign_in_actor_is_masked(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    subject = "postgres://u:hunter2@db.internal/x"
    server = Server(tmp_path, monkeypatch, demo_device_grant=True)
    codes = server.client.post("/v0/auth/device/code", json={}).json()
    approval = {"user_code": codes["user_code"], "subject": subject}
    assert server.client.post("/v0/auth/approve", json=approval).status_code == 200
    server.client.post("/v0/auth/token", json={"device_code": codes["device_code"]})
    record = server.one("issue_token")
    assert record["actor_token_fp"] != subject
    assert "u:hunter2@" not in server.log.read_text()
    assert record["args"]["subject_ref"].startswith("hmac-sha256:"), "which subject"


def test_a_sign_in_subject_over_the_limit_issues_no_token(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    server = Server(tmp_path, monkeypatch, demo_device_grant=True)
    codes = server.client.post("/v0/auth/device/code", json={}).json()
    approval = {"user_code": codes["user_code"], "subject": "a" * 2049}
    assert server.client.post("/v0/auth/approve", json=approval).status_code == 400
    answer = server.client.post("/v0/auth/token", json={"device_code": codes["device_code"]})
    assert "access_token" not in answer.json()


# ---------- the provisioning log: SCIM ---------------------------------------


def test_scim_changes_stand_and_say_their_record_is_lost(server: Server) -> None:
    member = server.user("m@example.test")
    server.lose_provisioning_records()
    made = server.group(member)
    assert made.status_code == 201, made.text
    assert made.json()["audit_recorded"] is False
    gone = server.client.delete(f"/scim/v2/Users/{member}", headers=SCIM)
    assert gone.status_code == 204, gone.text
    assert gone.headers["X-NovaFabric-Audit-Recorded"] == "false"
    assert server.client.get(f"/scim/v2/Users/{member}", headers=SCIM).status_code == 404


# ---------- the guard --------------------------------------------------------


def test_every_state_changing_route_is_recorded_or_listed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A new route that changes something needs a record, or a reason listed above."""
    server = Server(tmp_path, monkeypatch, demo_device_grant=True)
    missing, listed = [], set()
    for route in iter_route_contexts(server.app.routes):
        for method in sorted(set(route.methods or ()) - {"GET", "HEAD", "OPTIONS"}):
            operation = (method, plain_template(str(route.path)))
            if operation in NO_RECORD_NEEDED:
                listed.add(operation)
            elif not hasattr(route.endpoint, "__audit_action__"):
                missing.append(operation)
    assert missing == []
    assert listed == set(NO_RECORD_NEEDED), "a listed route is gone"
