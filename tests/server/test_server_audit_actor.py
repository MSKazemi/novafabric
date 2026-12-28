"""An audit record of ``nova server`` names the whole authenticated subject.

Two subjects that share their first eight characters drive every ``@audited`` route, and
each record must name the one that made the call. A new audited route fails
:func:`test_every_audited_route_is_driven_or_listed` until it is given a call here.
"""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

pytest.importorskip("fastapi")
pytest.importorskip("httpx")

from fastapi.routing import iter_route_contexts  # noqa: E402

from novafabric._route_params import plain_template  # noqa: E402
from novafabric.audit import AuditEventType, AuditLog  # noqa: E402
from novafabric.server import api_keys, rbac_store, workspace_store  # noqa: E402
from novafabric.server import webhooks as webhook_store  # noqa: E402
from novafabric.server.auth import AuthContext, verify_token  # noqa: E402

from .test_openapi_matches_server import DIGEST, RUN_ID, _archive  # noqa: E402
from .test_server_write_audit import HOOK_URL, Server  # noqa: E402

#: The same first eight characters: ``svc:depl``.
SUBJECTS = ("svc:deploy-prod", "svc:deploy-test")

#: Audited routes whose caller is not an authenticated subject.
NO_SUBJECT = {
    ("POST", "/v0/auth/device/code"): "called without a credential",
    ("POST", "/v0/auth/approve"): "called without a credential (demo device sign-in)",
    **{
        (method, f"/scim/v2/{path}"): "the caller is the provisioning token, not a person"
        for method, path in (
            ("POST", "Users"),
            ("PATCH", "Users/{user_id}"),
            ("PUT", "Users/{user_id}"),
            ("DELETE", "Users/{user_id}"),
            ("POST", "Groups"),
            ("PATCH", "Groups/{group_id}"),
            ("PUT", "Groups/{group_id}"),
            ("DELETE", "Groups/{group_id}"),
        )
    },
}

#: Set-up, done as nobody in particular; returns the one call whose records are read.
Prepare = Callable[[Server], Callable[[], Any]]


class _Dispatcher:
    """The delivery worker's two calls: no thread, no network, the same chain entry."""

    def __init__(self, chain: Path) -> None:
        self.chain = chain

    def _record(self, event: AuditEventType, actor: str) -> None:
        AuditLog(self.chain).append(event_type=event, actor=actor, resource_id="delivery-1")

    def ping(self, hook_id: str, *, requested_by: str) -> str:
        self._record(AuditEventType.WEBHOOK_PING, requested_by)
        return "delivery-1"

    def redeliver(self, hook_id: str, delivery_id: str, *, actor: str) -> None:
        self._record(AuditEventType.WEBHOOK_REDELIVER, actor)


def _workspace(server: Server) -> str:
    workspace_store.ensure_default(db_path=server.db)
    return str(workspace_store.list_workspaces(db_path=server.db)[0]["id"])


def _org(server: Server) -> str:
    return str(workspace_store.create_org("acme", "Acme", "seed", db_path=server.db)["id"])


def _hook(server: Server) -> str:
    _, record = webhook_store.create_webhook(HOOK_URL, actor="seed", db_path=server.db)
    return str(record["hook_id"])


def _key(server: Server) -> str:
    _, record = api_keys.create_key("ci", ["reader"], actor="seed", db_path=server.db)
    return str(record["key_id"])


def _register_asset(server: Server) -> Callable[[], Any]:
    return server.asset


def _promote_asset(server: Server) -> Callable[[], Any]:
    asset_id = server.asset().json()["id"]
    return lambda: server.client.put(
        f"/v0/assets/{asset_id}/promote", json={"to_status": "staging"}
    )


def _export_evidence(server: Server) -> Callable[[], Any]:
    server.capsule()
    return lambda: server.client.post("/v0/evidence", json={"run_id": RUN_ID})


def _schedule_replay(server: Server) -> Callable[[], Any]:
    from novafabric.server.routes import replays

    server.monkeypatch.setattr(replays, "_run_replay_job", lambda *_: None)  # stays running
    server.capsule()
    return lambda: server.client.post("/v0/replays", json={"run_id": RUN_ID, "mode": "forensic"})


def _cancel_replay(server: Server) -> Callable[[], Any]:
    replay_id = _schedule_replay(server)().json()["replay_id"]
    return lambda: server.client.delete(f"/v0/replays/{replay_id}")


def _score(server: Server) -> Callable[[], Any]:
    server.capsule()
    score = {
        "name": "correct",
        "value": True,
        "value_type": "boolean",
        "source": "judge",
        "evaluator_id": "ci://acme/repo#judge@v3",
        "subject": DIGEST,
        "eval_card_digest": DIGEST,
    }
    return lambda: server.client.post(f"/v0/capsules/{RUN_ID}/scores", json=score)


def _assign_role(server: Server) -> Callable[[], Any]:
    body = {"subject": "u@example.test", "role": "writer"}
    return lambda: server.client.post("/v0/admin/roles", json=body)


def _revoke_role(server: Server) -> Callable[[], Any]:
    rbac_store.assign_role("u@example.test", "writer", "seed", db_path=server.db)
    return lambda: server.client.delete("/v0/admin/roles/u@example.test/writer")


def _delete_org(server: Server) -> Callable[[], Any]:
    org_id = _org(server)
    return lambda: server.client.delete(f"/v0/orgs/{org_id}")


def _create_workspace(server: Server) -> Callable[[], Any]:
    body = {"org_id": _org(server), "slug": "ml", "name": "ML"}
    return lambda: server.client.post("/v0/workspaces", json=body)


def _delete_workspace(server: Server) -> Callable[[], Any]:
    made = workspace_store.create_workspace(_org(server), "ml", "ML", "seed", db_path=server.db)
    return lambda: server.client.delete(f"/v0/workspaces/{made['id']}")


def _grant(server: Server) -> Callable[[], Any]:
    url = f"/v0/workspaces/{_workspace(server)}/memberships"
    return lambda: server.client.post(url, json={"principal": "u@example.test", "role": "writer"})


def _revoke(server: Server) -> Callable[[], Any]:
    ws_id = _workspace(server)
    workspace_store.add_membership(
        "u@example.test", "workspace", ws_id, "writer", "seed", db_path=server.db
    )
    return lambda: server.client.delete(
        f"/v0/workspaces/{ws_id}/memberships/u@example.test/writer"
    )


def _create_service_account(server: Server) -> Callable[[], Any]:
    return lambda: server.client.post("/v0/service-accounts", json={"name": "ci"})


def _disable_service_account(server: Server) -> Callable[[], Any]:
    account = workspace_store.create_service_account("ci", "", "seed", db_path=server.db)
    return lambda: server.client.post(f"/v0/service-accounts/{account['id']}/disable")


def _create_key(server: Server) -> Callable[[], Any]:
    return lambda: server.client.post("/v0/api-keys", json={"owner": "ci"})


def _revoke_key(server: Server) -> Callable[[], Any]:
    key_id = _key(server)
    return lambda: server.client.delete(f"/v0/api-keys/{key_id}")


def _rotate_key(server: Server) -> Callable[[], Any]:
    key_id = _key(server)
    return lambda: server.client.post(f"/v0/api-keys/{key_id}/rotate")


def _create_hook(server: Server) -> Callable[[], Any]:
    return lambda: server.client.post("/v0/webhooks", json={"url": HOOK_URL})


def _update_hook(server: Server) -> Callable[[], Any]:
    hook_id = _hook(server)
    return lambda: server.client.patch(f"/v0/webhooks/{hook_id}", json={"disabled": True})


def _delete_hook(server: Server) -> Callable[[], Any]:
    hook_id = _hook(server)
    return lambda: server.client.delete(f"/v0/webhooks/{hook_id}")


def _ping_hook(server: Server) -> Callable[[], Any]:
    hook_id = _hook(server)
    server.app.state.webhook_dispatcher = _Dispatcher(server.chain)
    return lambda: server.client.post(f"/v0/webhooks/{hook_id}/ping")


def _redeliver(server: Server) -> Callable[[], Any]:
    hook_id = _hook(server)
    server.app.state.webhook_dispatcher = _Dispatcher(server.chain)
    return lambda: server.client.post(
        f"/v0/webhooks/{hook_id}/deliveries/delivery-1/redeliver"
    )


CALLS: dict[tuple[str, str], Prepare] = {
    ("POST", "/v0/admin/flush-jwks"): lambda s: lambda: s.client.post("/v0/admin/flush-jwks"),
    ("POST", "/v0/admin/offline-tokens/{token_id}/revoke"): lambda s: lambda: s.client.post(
        "/v0/admin/offline-tokens/tok-1/revoke"
    ),
    ("POST", "/v0/admin/roles"): _assign_role,
    ("DELETE", "/v0/admin/roles/{subject}/{role}"): _revoke_role,
    ("POST", "/v0/assets"): _register_asset,
    ("PUT", "/v0/assets/{asset_id}/promote"): _promote_asset,
    ("POST", "/v0/capsules"): lambda s: lambda: s.client.post(
        "/v0/capsules", files=_archive(RUN_ID)
    ),
    ("POST", "/v0/capsules/{run_id}/scores"): _score,
    ("POST", "/v0/evidence"): _export_evidence,
    ("POST", "/v0/replays"): _schedule_replay,
    ("DELETE", "/v0/replays/{replay_id}"): _cancel_replay,
    ("POST", "/v0/orgs"): lambda s: lambda: s.client.post(
        "/v0/orgs", json={"slug": "acme", "name": "Acme"}
    ),
    ("DELETE", "/v0/orgs/{org_id}"): _delete_org,
    ("POST", "/v0/workspaces"): _create_workspace,
    ("DELETE", "/v0/workspaces/{ws_id}"): _delete_workspace,
    ("POST", "/v0/workspaces/{ws_id}/memberships"): _grant,
    ("DELETE", "/v0/workspaces/{ws_id}/memberships/{principal}/{role}"): _revoke,
    ("POST", "/v0/service-accounts"): _create_service_account,
    ("POST", "/v0/service-accounts/{account_id}/disable"): _disable_service_account,
    ("POST", "/v0/api-keys"): _create_key,
    ("DELETE", "/v0/api-keys/{key_id}"): _revoke_key,
    ("POST", "/v0/api-keys/{key_id}/rotate"): _rotate_key,
    ("POST", "/v0/webhooks"): _create_hook,
    ("PATCH", "/v0/webhooks/{hook_id}"): _update_hook,
    ("DELETE", "/v0/webhooks/{hook_id}"): _delete_hook,
    ("POST", "/v0/webhooks/{hook_id}/ping"): _ping_hook,
    ("POST", "/v0/webhooks/{hook_id}/deliveries/{delivery_id}/redeliver"): _redeliver,
}


def _server(root: Path, monkeypatch: pytest.MonkeyPatch, subject: str) -> Server:
    root.mkdir(exist_ok=True)
    server = Server(root, monkeypatch, offline_key_path=str(root / "offline.key"))
    server.app.dependency_overrides[verify_token] = lambda: AuthContext(
        subject=subject, roles=["admin"]
    )
    return server


def _chained(server: Server) -> list[Any]:
    return AuditLog(server.chain).query()


def _actors(server: Server, call: Callable[[], Any]) -> list[str]:
    """Who the records that *call* adds to either log name."""
    dashboard, chain = len(server.records()), len(_chained(server))
    answer = call()
    assert answer.status_code < 300, answer.text
    return [r["actor_token_fp"] for r in server.records()[dashboard:]] + [
        e.actor for e in _chained(server)[chain:]
    ]


#: The registry's provenance says where its actor came from, ahead of the whole subject.
PREFIXED = {("PUT", "/v0/assets/{asset_id}/promote"): "server:"}


@pytest.mark.parametrize("operation", sorted(CALLS), ids=" ".join)
def test_each_record_names_the_whole_subject(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, operation: tuple[str, str]
) -> None:
    for subject in SUBJECTS:
        server = _server(tmp_path / subject.rsplit("-", 1)[1], monkeypatch, subject)
        named = _actors(server, CALLS[operation](server))
        assert named, "the call left no record"
        assert {n.removeprefix(PREFIXED.get(operation, "")) for n in named} == {subject}


@pytest.mark.parametrize(("status", "role"), [(404, "writer"), (409, "admin")])
def test_a_refused_revoke_names_the_whole_subject(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, status: int, role: str
) -> None:
    server = _server(tmp_path, monkeypatch, SUBJECTS[0])
    rbac_store.assign_role("boss", "admin", "seed", db_path=server.db)
    answer = server.client.delete(f"/v0/admin/roles/boss/{role}")
    assert answer.status_code == status, answer.text
    assert server.one("revoke_role")["actor_token_fp"] == SUBJECTS[0]


def test_every_audited_route_is_driven_or_listed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    server = Server(tmp_path, monkeypatch, demo_device_grant=True)
    audited = {
        (method, plain_template(str(route.path)))
        for route in iter_route_contexts(server.app.routes)
        if hasattr(route.endpoint, "__audit_action__")
        for method in set(route.methods or ()) - {"GET", "HEAD", "OPTIONS"}
    }
    assert audited == set(CALLS) | set(NO_SUBJECT)
