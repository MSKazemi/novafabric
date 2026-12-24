"""``nova server`` answers what ``api/openapi.yaml`` says.

Every ``/v0`` and ``/scim/v2`` operation is called for real, in-process, and each answer is compared
with the operation's entry in the generated document: status code, media type, the
top-level fields of a JSON object, and the headers a client acts on. The document's
parameters are compared with the ones the routes read.

``test_openapi_schema_conformance`` validates the values of the ADR-0227 operations
against their models. This module asks the wider question, for every operation: is
there anything in the answer that the document does not mention?
"""

from __future__ import annotations

import importlib.util
import io
import json
import re
import zipfile
from collections.abc import Callable
from copy import deepcopy
from functools import cache
from pathlib import Path
from typing import Any

import pytest
import yaml

pytest.importorskip("fastapi")
pytest.importorskip("httpx")

from fastapi.testclient import TestClient  # noqa: E402
from jsonschema import Draft202012Validator  # noqa: E402

from novafabric.server import api_keys  # noqa: E402
from novafabric.server.app import create_app  # noqa: E402
from novafabric.server.auth import (  # noqa: E402
    AuthContext,
    RegistryUnavailableError,
    verify_token,
)
from novafabric.server.body_budget import BodyBusyError  # noqa: E402
from novafabric.server.capsule_store import (  # noqa: E402
    CapsuleStoreIntegrityError,
    CapsuleStoreUnavailableError,
)
from novafabric.server.config import ServerConfig  # noqa: E402
from novafabric.server.deps import get_capsule_store  # noqa: E402
from novafabric.server.pagination import encode_cursor  # noqa: E402

REPO_ROOT = Path(__file__).resolve().parents[2]
RUN_ID = "01TEST00000000000000000077"
DIGEST = "sha256:" + "ab" * 32
METHODS = ("get", "post", "put", "patch", "delete")
#: Headers a client acts on. The document must name each one next to the status it comes with.
CLIENT_HEADERS = (
    "Retry-After",
    "Deprecation",
    "Content-Disposition",
    "X-Nova-Admission",
    "X-NovaFabric-Quota-Warning",
    "WWW-Authenticate",
)
#: Documented, and never answered; the document says so. Removing them is a contract change.
NEVER_ANSWERED = {
    ("GET", "/v0/auth/saml/login", 200),
    ("POST", "/v0/auth/saml/acs", 200),
    ("POST", "/scim/v2/Users", 200),
    ("POST", "/scim/v2/Groups", 200),
}
SCIM_TOKEN = "scim-" + "token-for-tests-0123456789"
JSON_BODY = {"Content-Type": "application/json"}
#: A lone surrogate, as JSON spells it: valid JSON, but not text that UTF-8 can hold.
SURROGATE = r'"\ud800"'
SAML = {
    "enabled": True,
    "sp_entity_id": "https://nova.example.test",
    "acs_url": "https://nova.example.test/v0/auth/saml/acs",
    "sp_cert_path": "/nonexistent/sp.crt",
    "sp_key_path": "/nonexistent/sp.key",
    "idp": {
        "entity_id": "https://idp.example.test",
        "sso_url": "https://idp.example.test/sso",
        "x509_cert_path": "/nonexistent/idp.crt",
    },
}
MODEL_YAML = """
novafabric_spec_version: "0.1"
asset_type: model
name: documented-model
version: "{version}"
status: development
spec:
  framework: pytorch
  artifact_path: /tmp/model.pt
"""


# --------------------------------------------------------------------------- #
# Comparing one answer with the document
# --------------------------------------------------------------------------- #


def _resolved(document: dict[str, Any], node: dict[str, Any]) -> dict[str, Any]:
    while "$ref" in node:
        target: Any = document
        for part in node["$ref"].removeprefix("#/").split("/"):
            target = target[part]
        node = target
    return node


def _variants(document: dict[str, Any], schema: dict[str, Any]) -> list[dict[str, Any]]:
    """The object schemas *schema* allows, with references followed."""
    schema = _resolved(document, schema)
    found = [
        variant
        for key in ("anyOf", "oneOf")
        for option in schema.get(key, [])
        for variant in _variants(document, option)
    ]
    return found or [schema]


def _body_problem(document: dict[str, Any], schema: dict[str, Any], body: Any) -> str | None:
    root = {**schema, "components": document["components"]}
    for error in Draft202012Validator(root).iter_errors(body):
        return f"{error.json_path}: {error.message[:200]}"
    if not isinstance(body, dict):
        return None
    documented = [set(v.get("properties", {})) for v in _variants(document, schema)]
    if any(set(body) <= names for names in documented):
        return None
    return f"fields {sorted(body)}, documented {[sorted(names) for names in documented]}"


def _problem(document: dict[str, Any], method: str, template: str, response: Any) -> str | None:
    """What the document does not say about *response*, or ``None``."""
    operation = document["paths"][template][method.lower()]
    documented = operation["responses"].get(str(response.status_code))
    if documented is None:
        return f"status not documented: {response.text[:120]}"
    documented = _resolved(document, documented)
    named = {name.lower() for name in documented.get("headers", {})}
    for header in CLIENT_HEADERS:
        if header in response.headers and header.lower() not in named:
            return f"header {header} not documented"
    # Bearer only: a browser opens its own sign-in window for Basic, Digest and the like.
    if response.status_code == 401 and not re.fullmatch(
        r'Bearer( \w+="[^"]*",?)+', response.headers.get("WWW-Authenticate", "")
    ):
        return f"challenge {response.headers.get('WWW-Authenticate')!r}"
    if not response.content:
        return None
    media = response.headers.get("content-type", "").partition(";")[0]
    entry = documented.get("content", {}).get(media)
    if entry is None:
        return f"media type {media!r}, documented {sorted(documented.get('content', {}))}"
    if media not in ("application/json", "application/scim+json"):
        return None
    return _body_problem(document, entry.get("schema", {}), response.json())


@cache
def _document() -> dict[str, Any]:
    """The generated document. No setting used here changes it, and it takes half a second."""
    return create_app(ServerConfig()).openapi()


class Api:
    """The real app, a key for each role, and what its answers did not match."""

    def __init__(self, root: Path, **config: Any) -> None:
        self.runs = root / "runs"
        self.runs.mkdir()
        self.db_path = root / "server.db"
        settings = ServerConfig.model_validate({"db_path": str(self.db_path), **config})
        self.app = create_app(settings)
        self.document = _document()
        self.client = TestClient(self.app, raise_server_exceptions=False)
        self.keys = {
            role: api_keys.create_key(
                f"{role}@example.test",
                [role],
                actor="test",
                db_path=self.db_path,
                audit_log_path=root / "audit.jsonl",
            )[0]
            for role in ("admin", "writer", "reader", "auditor")
        }
        self.keys["scim"] = SCIM_TOKEN
        self.problems: list[str] = []
        self.answered: set[tuple[str, str, int]] = set()

    def call(
        self, method: str, template: str, status: int, *, caller: str | None = "admin", **kwargs: Any
    ) -> Any:
        """Send one request; record a wrong status or anything the document does not say."""
        path = re.sub(r"\{(\w+)\}", lambda m: str(kwargs.pop(m[1], "none-such")), template)
        headers = {"Authorization": f"Bearer {self.keys[caller]}"} if caller else {}
        response = self.client.request(
            method,
            path,
            headers={**headers, **kwargs.pop("headers", {})},
            follow_redirects=False,
            **kwargs,
        )
        problem = _problem(self.document, method, template, response)
        if response.status_code != status:
            problem = f"expected {status}: {response.text[:200]}"
        if problem:
            self.problems.append(f"{method} {path} -> {response.status_code}: {problem}")
        self.answered.add((method, template, status))
        return response

    def operations(self) -> list[tuple[str, str, dict[str, Any]]]:
        return [
            (method.upper(), template, operation)
            for template, item in self.document["paths"].items()
            if template.startswith(("/v0/", "/scim/v2/"))
            for method, operation in item.items()
            if method in METHODS
        ]

    def check(self) -> None:
        assert not self.problems, "\n".join(self.problems)


@pytest.fixture
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Every place the routes write to, under *tmp_path*."""
    monkeypatch.setenv("NOVAFABRIC_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("NOVAFABRIC_CAPSULE_DIR", str(tmp_path / "runs"))
    monkeypatch.setenv("NOVAFABRIC_EVIDENCE_DIR", str(tmp_path / "evidence"))
    return tmp_path


def _manifest(run_id: str) -> dict[str, Any]:
    return {
        "schema_version": "0.1.0",
        "novafabric_version": "0.6.12",
        "run_id": run_id,
        "created_at": "2026-08-06T10:00:00+00:00",
        "finished_at": "2026-08-06T10:00:01+00:00",
        "duration_ms": 1000,
        "command": ["python", "-c", "print('hi')"],
        "exit_code": 0,
        "status": "success",
        "capture_mode": "cli-wrapper",
        "model_call_count": 0,
        "tool_call_count": 0,
        "mutating_tool_count": 0,
    }


def _store_capsule(runs: Path, run_id: str = RUN_ID) -> None:
    from novafabric.capture._ulid import new_ulid
    from novafabric.capture.secrets import recompute_chain_hash

    capsule = runs / run_id
    (capsule / "inputs").mkdir(parents=True)
    (capsule / "outputs").mkdir()
    (capsule / "capsule.yaml").write_text(yaml.safe_dump(_manifest(run_id)))
    (capsule / "trace.jsonl").write_text(json.dumps({"span_id": "r", "span_digest": DIGEST}) + "\n")
    for name in ("model-calls.jsonl", "tool-calls.jsonl", "assets.jsonl"):
        (capsule / name).write_text("")
    (capsule / "env.lock").write_text("{}")
    severities = dict.fromkeys(("critical", "high", "medium", "low", "info"), 0)
    proof = {
        "schema_version": "0.1.0",
        "proof_id": new_ulid(),
        "capsule_run_id": run_id,
        "created_at": "2026-08-06T10:00:00+00:00",
        "scanner": {
            "name": "novafabric.secrets",
            "version": "0.2.0",
            "engine": "regex",
            "engine_version": "0.2.0",
        },
        "packs": [],
        "targets": [],
        "findings_count": {"total": 0, "by_severity": severities},
        "findings": [],
        "bytes_scanned": 0,
        "bytes_redacted": 0,
        "unsafe_skips": [],
    }
    (capsule / "redaction-proof.json").write_text(json.dumps(recompute_chain_hash(proof)))


def _archive(run_id: str) -> dict[str, Any]:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr("capsule.yaml", yaml.safe_dump(_manifest(run_id)))
        archive.writestr("trace.jsonl", "")
    return {"capsule": ("capsule.zip", buffer.getvalue(), "application/zip")}


# --------------------------------------------------------------------------- #
# Each resource: a normal request, a missing resource, a refused input
# --------------------------------------------------------------------------- #


def _walk_assets(api: Api) -> None:
    for version in ("1.0.0", "1.1.0"):
        created = api.call(
            "POST", "/v0/assets", 201, json={"spec_yaml": MODEL_YAML.format(version=version)}
        )
    api.call("POST", "/v0/assets", 409, json={"spec_yaml": MODEL_YAML.format(version="1.0.0")})
    api.call("POST", "/v0/assets", 400, json={})
    api.call("POST", "/v0/assets", 400, json={"spec_yaml": 5})
    unwritable = '{"spec_yaml": %s}' % SURROGATE
    api.call("POST", "/v0/assets", 400, content=unwritable, headers=JSON_BODY)
    api.call("POST", "/v0/assets", 422, json={"spec_yaml": "asset_type: nope"})
    api.call("POST", "/v0/assets", 422, content=b"[]", headers={"Content-Type": "application/json"})
    first = api.call("GET", "/v0/assets", 200, params={"limit": 1}).json()
    api.call("GET", "/v0/assets", 200, params={"cursor": first["next_cursor"]})
    api.call("GET", "/v0/assets", 200, params={"cursor": encode_cursor(1)})
    api.call("GET", "/v0/assets", 400, params={"cursor": "%%"})
    api.call("GET", "/v0/assets", 422, params={"limit": 0})
    asset = {"asset_id": created.json()["id"]}
    api.call("GET", "/v0/assets/{asset_id}", 200, **asset)
    api.call("GET", "/v0/assets/{asset_id}", 404)
    promote = "/v0/assets/{asset_id}/promote"
    api.call("PUT", promote, 200, json={"to_status": "staging"}, **asset)
    api.call("PUT", promote, 409, json={"to_status": "development"}, **asset)
    api.call("PUT", promote, 403, json={"to_status": "production"}, **asset)
    api.call("PUT", promote, 400, json={"to_status": "nope"}, **asset)
    api.call("PUT", promote, 400, json={}, **asset)
    api.call("PUT", promote, 404, json={"to_status": "staging"})


def _walk_capsules(api: Api) -> None:
    _store_capsule(api.runs)
    api.call("POST", "/v0/capsules", 201, files=_archive("01TEST00000000000000000078"))
    api.call("POST", "/v0/capsules", 409, files=_archive("01TEST00000000000000000078"))
    api.call("POST", "/v0/capsules", 400, files={"capsule": ("c.zip", b"no zip")})
    api.call("POST", "/v0/capsules", 422, files={"other": ("c.zip", b"no zip")})
    traversal = io.BytesIO()
    with zipfile.ZipFile(traversal, "w") as archive:
        archive.writestr("../capsule.yaml", "x: 1")
    api.call("POST", "/v0/capsules", 422, files={"capsule": ("c.zip", traversal.getvalue())})
    api.call(
        "POST", "/v0/capsules", 400, content=b"x", headers={"Content-Type": "multipart/form-data"}
    )
    first = api.call("GET", "/v0/capsules", 200, params={"limit": 1}).json()
    api.call("GET", "/v0/capsules", 200, params={"cursor": first["next_cursor"]})
    api.call("GET", "/v0/capsules", 200, params={"cursor": encode_cursor(1)})
    api.call("GET", "/v0/capsules", 400, params={"cursor": "%%"})
    api.call("GET", "/v0/capsules/{run_id}", 200, run_id=RUN_ID)
    api.call("GET", "/v0/capsules/{run_id}", 404)
    api.call("GET", "/v0/capsules/{run_id}", 400, run_id="a%5Cb")
    scores = "/v0/capsules/{run_id}/scores"
    score = {
        "name": "correct",
        "value": True,
        "value_type": "boolean",
        "source": "judge",
        "evaluator_id": "ci://acme/repo#judge@v3",
        "subject": DIGEST,
        "eval_card_digest": DIGEST,
    }
    stored = api.call("POST", scores, 201, run_id=RUN_ID, json=score).json()["score"]["score_id"]
    api.call("POST", scores, 200, run_id=RUN_ID, json={**score, "score_id": stored})
    changed = {**score, "score_id": stored, "value": False}
    api.call("POST", scores, 409, run_id=RUN_ID, json=changed)
    api.call("POST", scores, 400, run_id=RUN_ID, json={})
    unwritable = json.dumps({**score, "created_at": 0}).replace(": 0}", f": {SURROGATE}}}")
    api.call("POST", scores, 400, run_id=RUN_ID, content=unwritable, headers=JSON_BODY)
    api.call("POST", scores, 404, json=score)
    unknown = {**score, "supersedes": "01TEST0000000000000000ZZZZ"}
    api.call("POST", scores, 422, run_id=RUN_ID, json=unknown)
    bulk = "/v0/capsules/bulk-delete"
    api.call("POST", bulk, 200, json={"run_ids": ["none-such"], "dry_run": True})
    api.call("POST", bulk, 400, json={"run_ids": []})
    api.call("POST", bulk, 422, json={"run_ids": [f"r{i}" for i in range(1001)]})
    api.call("POST", bulk, 422, json={"run_ids": 5})
    api.call("DELETE", "/v0/capsules/{run_id}", 400, run_id="a%5Cb")
    api.call("DELETE", "/v0/capsules/{run_id}", 404)
    api.call("DELETE", "/v0/capsules/{run_id}", 200, run_id="01TEST00000000000000000078")


def _walk_evidence(api: Api) -> None:
    _store_capsule(api.runs)
    bundle = api.call("POST", "/v0/evidence", 202, json={"run_id": RUN_ID}).json()
    api.call("POST", "/v0/evidence", 409, json={"run_id": RUN_ID, "require_seal": True})
    api.call("POST", "/v0/evidence", 400, json={})
    api.call("POST", "/v0/evidence", 404, json={"run_id": "none-such"})
    (api.runs / RUN_ID / "env.lock").unlink()
    api.call("POST", "/v0/evidence", 422, json={"run_id": RUN_ID})
    api.call("GET", "/v0/evidence/{bundle_id}", 200, bundle_id=bundle["bundle_id"])
    api.call("GET", "/v0/evidence/{bundle_id}", 404)
    api.call("GET", "/v0/evidence/{bundle_id}/download", 200, bundle_id=bundle["bundle_id"])
    api.call("GET", "/v0/evidence/{bundle_id}/download", 404)


def _walk_replays(api: Api) -> None:
    from novafabric.server.routes.replays import _EVENTS, _jobs

    _store_capsule(api.runs)
    body = {"run_id": RUN_ID, "mode": "forensic"}
    job = {"replay_id": api.call("POST", "/v0/replays", 202, json=body).json()["replay_id"]}
    api.call("POST", "/v0/replays", 400, json={})
    api.call("POST", "/v0/replays", 400, json={"run_id": 5, "mode": "forensic"})
    api.call("POST", "/v0/replays", 403, json={**body, "mode": "mocked"})
    api.call("POST", "/v0/replays", 404, json={**body, "run_id": "none-such"})
    api.call("GET", "/v0/replays/{replay_id}/events", 200, **job)  # ends with the job
    last = {"Last-Event-ID": str(len(_EVENTS[job["replay_id"]]) - 1)}
    api.call("GET", "/v0/replays/{replay_id}/events", 204, params=last, **job)
    api.call("GET", "/v0/replays/{replay_id}/events", 404)
    api.call("GET", "/v0/replays/{replay_id}", 200, **job)
    api.call("GET", "/v0/replays/{replay_id}", 404)
    api.call("DELETE", "/v0/replays/{replay_id}", 409, **job)
    _jobs().enqueue("replay", body, max_attempts=1, job_id="queued")
    api.call("DELETE", "/v0/replays/{replay_id}", 200, replay_id="queued")
    api.call("DELETE", "/v0/replays/{replay_id}", 404)


def _walk_lineage(api: Api) -> None:
    from novafabric.lineage._store import LineageStore
    from novafabric.registry.store import get_connection

    LineageStore(db_path=api.db_path)  # creates the tables
    connection = get_connection(api.db_path)
    for node in ("a", "b", "c"):
        connection.execute(
            "INSERT INTO lineage_nodes (node_id, kind, ref, payload) VALUES (?, 'run', ?, '{}')",
            (node, node),
        )
    connection.commit()
    connection.close()
    first = api.call("GET", "/v0/lineage/nodes", 200, params={"limit": 1}).json()
    api.call("GET", "/v0/lineage/nodes", 200, params={"cursor": first["next_cursor"]})
    api.call("GET", "/v0/lineage/nodes", 200, params={"cursor": encode_cursor(1)})
    api.call("GET", "/v0/lineage/nodes", 400, params={"cursor": "%%"})
    for name, required in (("blast-radius", "ref"), ("provenance", "ref"), ("replay-chain", "run_id")):
        api.call("GET", f"/v0/lineage/{name}", 200, params={required: "a"})
        api.call("GET", f"/v0/lineage/{name}", 400, params={required: ""})
        api.call("GET", f"/v0/lineage/{name}", 422)


def _walk_people(api: Api) -> None:
    keys = "/v0/api-keys"
    key = api.call("POST", keys, 201, json={"owner": "a", "roles": ["reader"]}).json()["api_key"]
    api.call("POST", keys, 400, json={"owner": "a", "roles": ["nope"]})
    api.call("POST", keys, 422, json={})
    api.call("GET", keys, 200)
    api.call("POST", keys + "/{key_id}/rotate", 201, key_id=key["key_id"])
    api.call("POST", keys + "/{key_id}/rotate", 400, key_id=key["key_id"])
    api.call("POST", keys + "/{key_id}/rotate", 404)
    api.call("DELETE", keys + "/{key_id}", 200, key_id=key["key_id"])
    api.call("DELETE", keys + "/{key_id}", 404)

    roles = "/v0/admin/roles"
    api.call("POST", roles, 201, json={"subject": "a", "role": "reader"})
    api.call("POST", roles, 422, json={"subject": "a", "role": "nope"})
    api.call("GET", roles, 200)
    api.call("DELETE", roles + "/{subject}/{role}", 200, subject="a", role="reader")
    api.call("DELETE", roles + "/{subject}/{role}", 404, subject="a", role="reader")
    api.call("POST", roles, 201, json={"subject": "a", "role": "admin"})
    api.call("DELETE", roles + "/{subject}/{role}", 409, subject="a", role="admin")
    api.call("POST", "/v0/admin/flush-jwks", 200)
    revoke = "/v0/admin/offline-tokens/{token_id}/revoke"
    api.call("POST", revoke, 200, token_id="t1", json={"reason": "lost"})
    api.call("POST", revoke, 200, token_id="t1")
    api.call("POST", revoke, 422, token_id="a b")

    accounts = "/v0/service-accounts"
    api.call("POST", accounts, 400, json={"name": "bot"})  # no signing key configured
    api.app.state.config.offline_key_path = str(api.db_path.parent / "offline.pem")
    account = api.call("POST", accounts, 201, json={"name": "bot"}).json()["service_account"]
    api.call("POST", accounts, 409, json={"name": "bot"})
    api.call("POST", accounts, 422, json={"name": "No Good"})
    api.call("GET", accounts, 200)
    api.call("POST", accounts + "/{account_id}/disable", 200, account_id=account["id"])
    api.call("POST", accounts + "/{account_id}/disable", 404)


def _walk_organizations(api: Api) -> None:
    orgs, spaces = "/v0/orgs", "/v0/workspaces"
    org = api.call("POST", orgs, 201, json={"slug": "acme", "name": "Acme"}).json()["org"]
    api.call("POST", orgs, 409, json={"slug": "other", "name": "Other"})
    api.call("POST", orgs, 422, json={})
    api.call("GET", orgs, 200)
    api.call("GET", orgs + "/{org_id}", 200, org_id=org["id"])
    api.call("GET", orgs + "/{org_id}", 404)

    body = {"org_id": org["id"], "slug": "ml", "name": "ML"}
    space = {"ws_id": api.call("POST", spaces, 201, json=body).json()["workspace"]["id"]}
    api.call("POST", spaces, 409, json=body)
    api.call("POST", spaces, 404, json={**body, "org_id": "none-such"})
    api.call("GET", spaces, 200, params={"org_id": org["id"]})
    api.call("GET", spaces + "/{ws_id}", 200, **space)
    api.call("GET", spaces + "/{ws_id}", 404)
    members = spaces + "/{ws_id}/memberships"
    member = {"principal": "a", "role": "reader"}
    api.call("POST", members, 201, json=member, **space)
    api.call("POST", members, 404, json=member)
    api.call("POST", members, 422, json={"principal": "a", "role": "nope"}, **space)
    api.call("DELETE", spaces + "/{ws_id}", 409, **space)
    api.call("DELETE", orgs + "/{org_id}", 409, org_id=org["id"])
    api.call("DELETE", members + "/{principal}/{role}", 200, **member, **space)
    api.call("DELETE", members + "/{principal}/{role}", 404, **member, **space)
    api.call("DELETE", spaces + "/{ws_id}", 200, **space)
    api.call("DELETE", spaces + "/{ws_id}", 404)
    api.call("DELETE", orgs + "/{org_id}", 200, org_id=org["id"])
    api.call("DELETE", orgs + "/{org_id}", 404)


class _Dispatcher:
    """The delivery worker's two calls, without its thread or any network."""

    def ping(self, hook_id: str, *, requested_by: str) -> str:
        return "delivery-1"

    def redeliver(self, hook_id: str, delivery_id: str, *, actor: str) -> None:
        from novafabric.server.webhooks import UnknownDeliveryError

        if delivery_id != "delivery-1":
            raise UnknownDeliveryError(delivery_id)


def _walk_webhooks(api: Api) -> None:
    hooks = "/v0/webhooks"
    body = {"url": "https://93.184.216.34/hook"}
    hook = {"hook_id": api.call("POST", hooks, 201, json=body).json()["webhook"]["hook_id"]}
    api.call("POST", hooks, 400, json={"url": "ftp://example.test"})
    api.call("POST", hooks, 422, json={})
    api.call("GET", hooks, 200)
    one, ping, log = hooks + "/{hook_id}", hooks + "/{hook_id}/ping", hooks + "/{hook_id}/deliveries"
    again = log + "/{delivery_id}/redeliver"
    api.call("GET", one, 200, **hook)
    api.call("GET", one, 404)
    api.call("PATCH", one, 200, json={"description": "new"}, **hook)
    api.call("PATCH", one, 400, json={"secret": "x"}, **hook)
    api.call("PATCH", one, 404, json={"description": "new"})
    api.call("POST", ping, 409, **hook)  # dispatch is off
    api.call("POST", again, 409, **hook)
    api.app.state.webhook_dispatcher = _Dispatcher()
    api.call("POST", ping, 202, **hook)
    api.call("POST", again, 202, delivery_id="delivery-1", **hook)
    api.call("POST", again, 404, **hook)
    api.call("GET", log, 200, params={"limit": 0}, **hook)
    api.call("GET", log, 400, params={"cursor": "%%"}, **hook)
    api.call("GET", log, 404)
    api.call("DELETE", one, 200, **hook)
    api.call("DELETE", one, 404)


def _walk_reports(api: Api) -> None:
    _store_capsule(api.runs)
    api.call("GET", "/v0/usage", 200)
    api.call("GET", "/v0/usage", 200, caller="reader")
    api.call("GET", "/v0/usage", 400, params={"period": "2026"})
    export = "/v0/usage/export"
    api.call("GET", export, 200)
    api.call("GET", export, 200, params={"format": "ndjson"})
    api.call("GET", export, 400, params={"format": "xml"})
    api.call("GET", "/v0/version", 200)
    suggest = "/v0/runs/suggest-register"
    api.call("GET", suggest, 200)
    api.call("GET", suggest, 422, params={"capsule_limit": 0})


def _walk_seal(api: Api) -> None:
    from novafabric.promote.policy_store import PolicyStore
    from novafabric.server.routes.seal import _merkle_db_path

    api.call("GET", "/v0/seal/policy", 404)
    policies = PolicyStore(_merkle_db_path())
    policies.put(json.dumps({"rules": []}))
    policies.close()
    api.call("GET", "/v0/seal/policy", 200)
    api.call("GET", "/v0/seal/{capsule_id}/proposals", 200, capsule_id=RUN_ID)
    api.call("GET", "/v0/seal/{capsule_id}/proposals", 400, capsule_id="a%5Cb")
    api.call("POST", "/v0/seal/{capsule_id}/verify", 200, capsule_id=RUN_ID)
    api.call("POST", "/v0/seal/{capsule_id}/verify", 400, capsule_id="a%5Cb")


def _walk_saml(api: Api) -> None:
    from novafabric.server.saml import SamlConfig

    metadata, login, acs = (f"/v0/auth/saml/{name}" for name in ("metadata", "login", "acs"))
    for method, path in (("GET", metadata), ("GET", login), ("POST", acs)):
        api.call(method, path, 404, caller=None)  # not configured
    api.app.state.config.saml = SamlConfig.model_validate(SAML)
    api.call("GET", metadata, 200, caller=None)
    api.call("GET", login, 501, caller=None)
    api.call("POST", acs, 501, caller=None)
    api.app.state.config.saml = SamlConfig.model_validate({**SAML, "experimental_acs_enabled": True})
    api.call("GET", login, 302, caller=None)
    api.call("POST", acs, 400, caller=None)
    api.call("POST", acs, 500, caller=None, data={"SAMLResponse": "eA=="})  # no IdP certificate


def _enable_scim(api: Api) -> None:
    api.app.state.config.scim.enabled = True
    api.app.state.config.scim_token = SCIM_TOKEN


def _walk_scim(api: Api) -> None:
    urn = "urn:ietf:params:scim:"
    users, user = "/scim/v2/Users", "/scim/v2/Users/{user_id}"
    groups, group = "/scim/v2/Groups", "/scim/v2/Groups/{group_id}"
    for method, template, _ in api.operations():
        if template.startswith("/scim/"):
            api.call(method, template, 404, caller="scim")  # not enabled
    _enable_scim(api)
    for name in ("ServiceProviderConfig", "ResourceTypes", "Schemas"):
        api.call("GET", f"/scim/v2/{name}", 200, caller="scim")

    ann = {
        "schemas": [f"{urn}schemas:core:2.0:User"],
        "userName": "ann",
        "externalId": "x-1",
        "displayName": "Ann",
        "emails": [{"value": "ann@example.test", "primary": True}],
    }
    ann_id = api.call("POST", users, 201, caller="scim", json=ann).json()["id"]
    api.call("POST", users, 409, caller="scim", json=ann)
    api.call("POST", users, 400, caller="scim", json={})
    api.call("GET", users, 200, caller="scim", params={"filter": 'userName eq "ann"'})
    api.call("GET", users, 200, caller="scim", params={"startIndex": 1, "count": 0})
    api.call("GET", users, 400, caller="scim", params={"filter": "userName sw a"})
    api.call("GET", users, 400, caller="scim", params={"count": "many"})
    api.call("GET", user, 200, caller="scim", user_id=ann_id)

    staff = {
        "schemas": [f"{urn}schemas:core:2.0:Group"],
        "displayName": "staff",
        "externalId": "g-1",
        "members": [{"value": ann_id}],
    }
    staff_id = api.call("POST", groups, 201, caller="scim", json=staff).json()["id"]
    api.call("POST", groups, 400, caller="scim", json={})
    api.call("GET", groups, 200, caller="scim")
    api.call("GET", groups, 400, caller="scim", params={"filter": "x"})
    api.call("GET", group, 200, caller="scim", group_id=staff_id)
    api.call("PUT", group, 200, caller="scim", group_id=staff_id, json=staff)
    api.call("PUT", group, 400, caller="scim", group_id=staff_id, json={})

    def patch(op: str, path: str, value: Any = None) -> dict[str, Any]:
        operation = {"op": op, "path": path, "value": value}
        return {"schemas": [f"{urn}api:messages:2.0:PatchOp"], "Operations": [operation]}

    join = patch("add", "members", [{"value": ann_id}])
    api.call("PATCH", group, 200, caller="scim", group_id=staff_id, json=join)
    api.call("PATCH", group, 400, caller="scim", group_id=staff_id, json={})
    rename = patch("replace", "displayName", "Ann B.")
    api.call("PATCH", user, 200, caller="scim", user_id=ann_id, json=rename)
    api.call("PATCH", user, 400, caller="scim", user_id=ann_id, json={})
    api.call("PUT", user, 200, caller="scim", user_id=ann_id, json=ann)
    api.call("PUT", user, 400, caller="scim", user_id=ann_id, json={})
    for template in (user, group):
        for method in ("GET", "PATCH", "DELETE"):
            api.call(method, template, 404, caller="scim", json=None if method != "PATCH" else {})
    api.call("PUT", group, 404, caller="scim", json={})
    api.call("PUT", user, 404, caller="scim", json={})

    from novafabric.server import rbac_store

    rbac_store.assign_role("ann", "admin", assigned_by="test", db_path=api.db_path)
    api.call("DELETE", user, 409, caller="scim", user_id=ann_id)  # the last admin
    inactive = {**ann, "active": False}
    api.call("PUT", user, 409, caller="scim", user_id=ann_id, json=inactive)
    leave = patch("replace", "active", False)
    api.call("PATCH", user, 409, caller="scim", user_id=ann_id, json=leave)
    rbac_store.assign_role("bob", "admin", assigned_by="test", db_path=api.db_path)
    api.call("DELETE", user, 204, caller="scim", user_id=ann_id)
    api.call("DELETE", group, 204, caller="scim", group_id=staff_id)


#: Each walk, and the paths whose every documented success it must have seen.
WALKS: list[tuple[Callable[[Api], None], str]] = [
    (_walk_assets, r"/v0/assets"),
    (_walk_capsules, r"/v0/capsules"),
    (_walk_evidence, r"/v0/evidence"),
    (_walk_replays, r"/v0/replays"),
    (_walk_lineage, r"/v0/lineage"),
    (_walk_people, r"/v0/(api-keys|admin|service-accounts)"),
    (_walk_organizations, r"/v0/(orgs|workspaces)"),
    (_walk_webhooks, r"/v0/webhooks"),
    (_walk_reports, r"/v0/(usage|version|runs)"),
    (_walk_seal, r"/v0/seal"),
    (_walk_saml, r"/v0/auth/saml"),
    (_walk_scim, r"/scim/v2"),
]


@pytest.mark.parametrize(("walk", "paths"), WALKS, ids=[walk.__name__[6:] for walk, _ in WALKS])
def test_answers_are_documented(home: Path, walk: Callable[[Api], None], paths: str) -> None:
    api = Api(home)
    walk(api)
    api.check()
    unseen = [
        f"{method} {template} {status}"
        for method, template, operation in api.operations()
        if re.match(paths, template)
        for status in operation["responses"]
        if status[0] in "23"
        and (method, template, int(status)) not in api.answered | NEVER_ANSWERED
    ]
    assert not unseen, f"documented successes this walk never got: {unseen}"


def test_every_operation_belongs_to_a_walk(home: Path) -> None:
    walked = "|".join(paths for _, paths in WALKS)
    left = [f"{m} {path}" for m, path, _ in Api(home).operations() if not re.match(walked, path)]
    assert not left, f"add these to a walk above: {left}"


# --------------------------------------------------------------------------- #
# What every operation answers whatever it does
# --------------------------------------------------------------------------- #


def _answer_everywhere(
    api: Api, status: int, *, among: Callable[[dict[str, Any]], bool], **kwargs: Any
) -> None:
    """Expect *status* from each operation *among* picks."""
    picked = [(m, path) for m, path, operation in api.operations() if among(operation)]
    assert picked
    for method, template in picked:
        api.call(method, template, status, **kwargs)
    api.check()


def _takes_credential(operation: dict[str, Any]) -> bool:
    return operation.get("security") == [{"bearer": []}]


def _takes_scim_token(operation: dict[str, Any]) -> bool:
    return operation.get("security") == [{"scim": []}]


def _takes_json(operation: dict[str, Any]) -> bool:
    return "application/json" in operation.get("requestBody", {}).get("content", {})


def _enable_and_answer_scim(api: Api, status: int, *, bodies_only: bool, **kwargs: Any) -> None:
    _enable_scim(api)
    _answer_everywhere(
        api,
        status,
        among=lambda operation: _takes_scim_token(operation)
        and (_takes_json(operation) or not bodies_only),
        **kwargs,
    )


def test_a_request_without_a_credential(home: Path) -> None:
    api = Api(home)
    _answer_everywhere(api, 401, among=_takes_credential, caller=None)
    _enable_and_answer_scim(api, 401, bodies_only=False, caller=None)
    _enable_and_answer_scim(api, 401, bodies_only=False, caller="admin")
    public = {path for _, path, operation in api.operations() if "security" not in operation}
    assert public == {f"/v0/auth/saml/{name}" for name in ("metadata", "login", "acs")}


def test_a_caller_without_a_role(home: Path) -> None:
    api = Api(home)
    api.app.dependency_overrides[verify_token] = lambda: AuthContext(subject="a", roles=[])
    _answer_everywhere(api, 403, among=_takes_credential)


def test_a_sign_in_that_is_too_old(home: Path) -> None:
    api = Api(home, step_up={"enabled": True})
    api.app.dependency_overrides[verify_token] = lambda: AuthContext(
        subject="a", roles=["admin"], auth_time=1.0
    )
    destructive = [
        ("POST", "/v0/admin/roles", {"subject": "a", "role": "reader"}),
        ("DELETE", "/v0/admin/roles/{subject}/{role}", None),
        ("POST", "/v0/api-keys", {"owner": "a"}),
        ("POST", "/v0/api-keys/{key_id}/rotate", None),
        ("POST", "/v0/service-accounts", {"name": "bot"}),
        ("POST", "/v0/workspaces/{ws_id}/memberships", {"principal": "a", "role": "reader"}),
        ("DELETE", "/v0/workspaces/{ws_id}/memberships/{principal}/{role}", None),
        ("DELETE", "/v0/capsules/{run_id}", None),
        ("POST", "/v0/capsules/bulk-delete", {"run_ids": ["a"]}),
    ]
    for method, template, body in destructive:
        answer = api.call(method, template, 401, json=body)
        assert answer.json()["detail"]["code"] == "step_up_required"
    api.check()


def test_a_body_that_cannot_be_decoded(home: Path) -> None:
    api = Api(home)
    _answer_everywhere(
        api,
        400,
        among=lambda operation: _takes_credential(operation) and _takes_json(operation),
        content=b"\xff",
        headers=JSON_BODY,
    )
    _enable_scim(api)
    for path in ("/scim/v2/Users", "/scim/v2/Groups"):
        api.call("POST", path, 400, caller="scim", content=b"\xff")
    api.check()


def test_a_body_over_the_limit(home: Path) -> None:
    api = Api(home, max_body_bytes=1, ingest={"max_upload_bytes": 1})
    _answer_everywhere(
        api,
        413,
        among=lambda operation: _takes_credential(operation) and _takes_json(operation),
        content=b"{ }",
        headers=JSON_BODY,
    )
    _enable_and_answer_scim(api, 413, bodies_only=True, caller="scim", content=b"{ }")
    api.call("POST", "/v0/auth/saml/acs", 413, caller=None, data={"SAMLResponse": "eA=="})
    upload = {"capsule": ("c.zip", b"0" * (2 * 1024 * 1024))}
    api.call("POST", "/v0/capsules", 413, files=upload)
    api.check()


def test_a_caller_over_the_rate_limit(home: Path) -> None:
    once = {"rate": 0.001, "burst": 1}
    limits = {"enabled": True, "ingest": once, "read": once, "admin": once}
    api = Api(home, rate_limits=limits)
    for path in ("/v0/version", "/v0/admin/roles"):
        api.client.get(path)  # takes the one token of its class
    api.client.post("/v0/orgs")
    _answer_everywhere(api, 429, among=lambda _: True, caller=None)


def test_storage_over_quota(home: Path) -> None:
    quota = {"max_capsules_soft": 1, "max_capsules_hard": 2}
    api = Api(home, rate_limits={"enabled": True, "quota": quota})
    for name, status in (("81", 201), ("82", 201), ("83", 429)):
        api.app.state.quota_checker.invalidate()
        api.call("POST", "/v0/capsules", status, files=_archive(f"01TEST000000000000000000{name}"))
    api.check()


@pytest.mark.parametrize(
    "refusal",
    [
        RegistryUnavailableError("a lookup"),
        BodyBusyError(1, "server.max_inflight_body_bytes", before_handler=True),
    ],
    ids=["registry", "busy"],
)
def test_a_server_that_cannot_answer_now(home: Path, refusal: Exception) -> None:
    api = Api(home)

    def refuse() -> None:
        raise refusal

    api.app.dependency_overrides[verify_token] = refuse
    _answer_everywhere(api, 503, among=_takes_credential)


@pytest.mark.parametrize(
    ("refusal", "status"),
    [(CapsuleStoreIntegrityError("x"), 500), (CapsuleStoreUnavailableError("x"), 503)],
    ids=["damaged", "unavailable"],
)
def test_a_capsule_store_that_fails(home: Path, refusal: Exception, status: int) -> None:
    api = Api(home)

    def refuse() -> None:
        raise refusal

    api.app.dependency_overrides[get_capsule_store] = refuse
    for method, template in (
        ("GET", "/v0/capsules"),
        ("POST", "/v0/capsules"),
        ("GET", "/v0/capsules/{run_id}"),
        ("POST", "/v0/evidence"),
        ("POST", "/v0/seal/{capsule_id}/verify"),
    ):
        api.call(method, template, status)
    api.check()


def test_a_promotion_policy_that_cannot_be_read(
    home: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    from novafabric.promote.policy_store import PolicyStore
    from novafabric.server.routes.seal import _merkle_db_path

    api = Api(home)
    policies = PolicyStore(_merkle_db_path())
    policies.put("[]")
    policies.close()
    api.call("GET", "/v0/seal/policy", 422)
    # Neither is a store of policies: an unsupported location, and a log kept in Postgres.
    for location in ("host=db dbname=seal", "postgresql://u:" + "hunter2@db.invalid/seal"):
        monkeypatch.setenv("NOVAFABRIC_SEAL_DB_PATH", location)
        for answer in (
            api.call("GET", "/v0/seal/policy", 422),
            api.call("POST", "/v0/seal/{capsule_id}/verify", 422, capsule_id=RUN_ID),
        ):
            assert answer.json()["error"]["message"] == (
                "The server's NovaSeal configuration cannot be used, so no policy was read."
            )
    api.check()
    assert "hunter2" not in "".join(str(vars(record)) for record in caplog.records)
    assert any("Postgres" in str(vars(record)) for record in caplog.records)


def test_capsules_in_an_object_store(home: Path) -> None:
    api = Api(home)
    api.app.state.config.capsule_store.backend = "s3"
    for method, template, operation in api.operations():
        if "501" in operation["responses"] and not template.startswith("/v0/auth/"):
            if template == "/v0/orgs":  # only from the second organization on
                api.call(method, template, 201, json={"slug": "a", "name": "a"})
            body = {"slug": "b", "name": "b"} if template == "/v0/orgs" else {}
            api.call(method, template, 501, json=body if "requestBody" in operation else None)
    api.check()


# --------------------------------------------------------------------------- #
# The document itself
# --------------------------------------------------------------------------- #


def test_the_committed_document_is_the_generated_one() -> None:
    script = REPO_ROOT / "scripts" / "gen_openapi.py"
    spec = importlib.util.spec_from_file_location("gen_openapi_for_test", script)
    assert spec is not None and spec.loader is not None
    generator = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(generator)
    committed = yaml.load(
        (REPO_ROOT / "api" / "openapi.yaml").read_text(encoding="utf-8"),
        Loader=getattr(yaml, "CSafeLoader", yaml.SafeLoader),
    )
    assert generator.build_spec() == committed, "run: uv run python scripts/gen_openapi.py"


def test_an_undocumented_answer_is_noticed(home: Path) -> None:
    """The comparison itself: each kind of difference is reported."""
    api = Api(home)
    api.document = deepcopy(api.document)
    unchallenged = api.client.get("/v0/orgs")
    del unchallenged.headers["WWW-Authenticate"]
    assert "challenge" in str(_problem(api.document, "GET", "/v0/orgs", unchallenged))
    operation = api.document["paths"]["/v0/orgs"]["get"]
    schema = api.document["components"]["schemas"]["OrgListResponse"]
    del schema["properties"]["truncated"]
    schema["required"].remove("truncated")
    api.call("GET", "/v0/orgs", 200)
    operation["responses"]["200"]["content"] = {"text/plain": {}}
    api.call("GET", "/v0/orgs", 200)
    del operation["responses"]["401"]
    api.call("GET", "/v0/orgs", 401, caller=None)
    fields, media, status = api.problems
    assert "truncated" in fields and "media type" in media and "status not documented" in status
