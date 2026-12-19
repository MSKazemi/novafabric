"""The proof views answer a malformed ``redaction-proof.json`` with a fixed 422."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
import yaml

pytest.importorskip("fastapi")

from fastapi.testclient import TestClient  # noqa: E402

from novafabric.serve.app import create_app  # noqa: E402

TOKEN = "proof-view-token"
HEADERS = {"host": "127.0.0.1:4321", "authorization": f"Bearer {TOKEN}"}
RUN = "01PROOFVIEW000000000000001"

NOT_A_MAPPING: dict[str, bytes] = {
    "list": b"[]",
    "null": b"null",
    "number": b"3",
    "text": b'"findings"',
    "empty-file": b"",
    "truncated": b'{"findings": ',
    "not-utf8": b"\xff\xfe\x00",
    "too-deep": b"[" * 200_000,
}

BAD_FINDINGS: dict[str, Any] = {
    "empty-object": {},
    "findings-null": {"findings": None},
    "findings-object": {"findings": {}},
    "finding-text": {"findings": ["AKIA"]},
    "finding-null": {"findings": [None]},
    "counts-list": {"findings": [], "findings_count": []},
    "by-severity-list": {"findings": [], "findings_count": {"by_severity": [1]}},
    "by-severity-text": {"findings": [], "findings_count": {"by_severity": {"high": "1"}}},
}


@pytest.fixture()
def stack(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[TestClient, Path]:
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("NOVAFABRIC_HOME", str(home))
    capsule = tmp_path / "runs" / RUN
    capsule.mkdir(parents=True)
    (capsule / "capsule.yaml").write_text(yaml.safe_dump({"run_id": RUN}))
    app = create_app(token=TOKEN, capsule_dir=capsule.parent, db_path=tmp_path / "registry.db")
    return TestClient(app, raise_server_exceptions=False), capsule


def _get(client: TestClient, view: str) -> Any:
    return client.get(f"/api/runs/{RUN}/{view}", headers=HEADERS)


def _assert_refused(resp: Any, capsule: Path) -> None:
    assert resp.status_code == 422, resp.text
    assert resp.json()["detail"] == (
        "redaction-proof.json cannot be used: it is not a well-formed redaction proof"
    )
    assert str(capsule.parent) not in resp.text


@pytest.mark.parametrize("view", ["scan-secrets", "redaction-proof"])
@pytest.mark.parametrize("data", NOT_A_MAPPING.values(), ids=NOT_A_MAPPING.keys())
def test_a_proof_that_is_not_a_json_object_is_refused(
    stack: tuple[TestClient, Path], view: str, data: bytes
) -> None:
    client, capsule = stack
    (capsule / "redaction-proof.json").write_bytes(data)

    _assert_refused(_get(client, view), capsule)


@pytest.mark.parametrize("proof", BAD_FINDINGS.values(), ids=BAD_FINDINGS.keys())
def test_scan_secrets_refuses_a_proof_it_cannot_count(
    stack: tuple[TestClient, Path], proof: Any
) -> None:
    client, capsule = stack
    (capsule / "redaction-proof.json").write_text(json.dumps(proof))

    _assert_refused(_get(client, "scan-secrets?fail_on=critical"), capsule)


UNRANKED: dict[str, Any] = {
    "missing": {"rule_id": "secret-rule"},
    "null": {"rule_id": "secret-rule", "severity": None},
    "unknown": {"rule_id": "secret-rule", "severity": "secret-level"},
    "not-text": {"rule_id": "secret-rule", "severity": ["high"]},
}


@pytest.mark.parametrize("view", ["scan-secrets?fail_on=critical", "redaction-proof"])
@pytest.mark.parametrize("finding", UNRANKED.values(), ids=UNRANKED.keys())
def test_a_finding_with_no_known_severity_is_refused_not_passed(
    stack: tuple[TestClient, Path], view: str, finding: dict[str, Any]
) -> None:
    client, capsule = stack
    proof = {"findings": [{"severity": "low"}, finding]}
    (capsule / "redaction-proof.json").write_text(json.dumps(proof))

    resp = _get(client, view)

    assert resp.status_code == 422, resp.text
    assert resp.json()["detail"] == (
        "redaction-proof.json cannot be used: findings[1].severity is missing or unknown "
        "(expected one of critical, high, medium, low, info)"
    )
    assert "secret-" not in resp.text
