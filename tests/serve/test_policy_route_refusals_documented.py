"""``api/openapi-dashboard.yaml`` names every 4xx of the policy routes, and no other.

Each refusal is provoked for real. The answer must fit the body its route documents, and a
status that no case here gets must not be documented.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

pytest.importorskip("fastapi")

from _sealed_capsule import seal_home, sealed_capsule  # noqa: E402
from fastapi import FastAPI  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402
from jsonschema import Draft202012Validator  # noqa: E402

from novafabric.serve import token_store  # noqa: E402
from novafabric.serve.app import create_app  # noqa: E402

ADMIN = "test-token-" + "1234567890abcdef"
READER = "issued-read-" + "abcdefghijklmnop"
ROUTES = [
    ("POST", "/api/policy/check"),
    ("GET", "/api/policy/capture-level"),
    ("POST", "/api/policy/capture-level"),
    ("POST", "/api/policy/test"),
    ("GET", "/api/policy/recent-decisions"),
    ("GET", "/api/policy/explain"),
    ("GET", "/api/policy/list"),
    ("POST", "/api/policy/sign"),
    ("GET", "/api/seal/policy"),
]
#: The files need not exist: each case is refused before they are read, or because of that.
SIGN = {
    "proposer_subjects": ["alice"],
    "approver_subjects": ["bob"],
    "key_path": "k.pem",
    "cert_path": "c.pem",
}


@pytest.fixture
def app(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> FastAPI:
    seal_home(tmp_path / "home", monkeypatch)
    token_store.issue("reader", READER, "read")
    runs = tmp_path / "runs"
    runs.mkdir()
    return create_app(token=ADMIN, capsule_dir=runs, db_path=tmp_path / "r.db", static_dir=None)


class _Refusals:
    """Sends requests that are refused, and compares each answer with the contract."""

    def __init__(self, app: FastAPI) -> None:
        self._client = TestClient(app)
        self._document = app.openapi()
        self.seen: dict[tuple[str, str], set[str]] = {route: set() for route in ROUTES}
        self.problems: list[str] = []

    def documented(self, route: tuple[str, str]) -> dict[str, Any]:
        method, path = route
        responses = self._document["paths"][path][method.lower()]["responses"]
        return {status: entry for status, entry in responses.items() if status[0] == "4"}

    def expect(
        self, status: int, route: tuple[str, str], token: str | None = ADMIN, **request: Any
    ) -> None:
        headers = {"host": "127.0.0.1:4321", **request.pop("headers", {})}
        if token is not None:
            headers["Authorization"] = f"Bearer {token}"
        answer = self._client.request(*route, headers=headers, **request)
        case = f"{' '.join(route)} {request} -> {answer.status_code}"
        if answer.status_code != status:
            self.problems.append(f"{case}, expected {status}: {answer.text[:200]}")
            return
        self.seen[route].add(str(status))
        entry = self.documented(route).get(str(status))
        if entry is None:
            self.problems.append(f"{case} is not documented")
            return
        schema = entry["content"]["application/json"]["schema"]
        validator = Draft202012Validator({**schema, "components": self._document["components"]})
        self.problems += [f"{case}: {e.message}" for e in validator.iter_errors(answer.json())]


def test_every_refusal_of_a_policy_route_is_documented(
    app: FastAPI, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    refusals = _Refusals(app)
    expect = refusals.expect
    for route in ROUTES:
        expect(401, route, token=None)
        expect(403, route, headers={"host": "elsewhere.example"})
        if route[0] == "POST":
            expect(400, route, content=b'{"a": "\xff"}', headers={"Content-Type": "application/json"})
            expect(413, route, content=b"{}", headers={"Content-Length": "9" * 12})

    check, sign = ("POST", "/api/policy/check"), ("POST", "/api/policy/sign")
    expect(403, check, token=READER, json={"policy_source": "package x"})
    expect(422, check, json={"explain": "yes"})
    expect(422, check, json={})
    expect(422, ("POST", "/api/policy/capture-level"), json={"level": "nope"})
    expect(422, ("POST", "/api/policy/test"), json=[])
    expect(403, ("POST", "/api/policy/test"), token=READER, json={"bundle_path": "b"})
    expect(403, ("POST", "/api/policy/test"), json={"bundle_path": "/etc"})
    expect(400, ("POST", "/api/policy/test"), json={"bundle_path": "a\0b"})
    for path in ("/api/policy/recent-decisions", "/api/policy/explain"):
        expect(403, ("GET", path), token=READER)
        expect(422, ("GET", path), params={"limit": 0})

    expect(403, sign, token=READER, json=SIGN)
    expect(403, sign, json=SIGN | {"key_path": "/etc/key.pem"})
    expect(400, sign, json=SIGN)
    expect(400, sign, json=SIGN | {"proposer_subjects": []})
    expect(400, sign, json=SIGN | {"bypass_valid_hours": 999})
    expect(422, sign, json=SIGN | {"db_path": 5})
    capsule = sealed_capsule(tmp_path / "home" / "exports" / "cap")
    expect(409, sign, json=SIGN | {"db_path": str(capsule / "capsule.yaml")})
    # No such location is supported, so there is no store to read.
    monkeypatch.setenv("NOVAFABRIC_SEAL_DB_PATH", "host=db dbname=seal")
    for path in ("/api/policy/list", "/api/seal/policy"):
        expect(422, ("GET", path))

    assert not refusals.problems, "\n".join(refusals.problems)
    # FastAPI documents its own 422 on every route that reads the Authorization header.
    never = {
        route: extra
        for route in ROUTES
        if (extra := set(refusals.documented(route)) - refusals.seen[route] - {"422"})
    }
    assert not never, f"documented and never answered: {never}"
