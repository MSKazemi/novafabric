"""4xx answers of the compliance audit, EU AI Act and ``/v0/evidence`` routes.

Each is a fixed sentence and an error reference; what was raised goes to the server log.
"""

from __future__ import annotations

import json
import logging
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
import yaml

pytest.importorskip("fastapi")

from fastapi.testclient import TestClient  # noqa: E402

from novafabric.compliance.audit import loader  # noqa: E402
from novafabric.evidence import bundle  # noqa: E402
from novafabric.serve import app as serve_app  # noqa: E402
from novafabric.server import deps  # noqa: E402
from novafabric.server.app import create_app as create_server_app  # noqa: E402
from novafabric.server.config import ServerConfig  # noqa: E402

TOKEN = "compliance-refusal-token"
HEADERS = {"host": "127.0.0.1:4321", "authorization": f"Bearer {TOKEN}"}
RUN = "01EVFL00000000000000000001"


def _raiser(error: Exception) -> Callable[..., Any]:
    def _raise(*args: object, **kwargs: object) -> None:
        raise error

    return _raise


@pytest.fixture()
def client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> TestClient:
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("NOVAFABRIC_HOME", str(home))
    capsule = tmp_path / "runs" / RUN
    capsule.mkdir(parents=True)
    (capsule / "capsule.yaml").write_text(yaml.safe_dump({"run_id": RUN}))
    app = serve_app.create_app(
        token=TOKEN, capsule_dir=capsule.parent, db_path=tmp_path / "registry.db"
    )
    return TestClient(app)


@pytest.mark.parametrize(
    ("method", "path", "body"),
    [
        ("GET", "/api/compliance/audit/map?run_id=" + RUN, None),
        ("POST", "/api/compliance/audit/report", {"run_id": RUN}),
        ("GET", "/api/compliance/audit/coverage", None),
        ("POST", "/api/compliance/audit/bundle", {"run_id": RUN}),
    ],
)
def test_an_unusable_profile_is_refused_without_its_path(
    client: TestClient,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    method: str,
    path: str,
    body: dict[str, str] | None,
) -> None:
    detail = f"profile {tmp_path}/catalog.yaml is not valid"
    monkeypatch.setattr(loader, "load_profile", _raiser(ValueError(detail)))

    with caplog.at_level(logging.WARNING):
        r = client.request(method, path, headers=HEADERS, json=body)

    assert r.status_code == 422, r.text
    assert "control profile" in r.json()["detail"]
    assert str(tmp_path) not in r.text
    assert detail in caplog.text


@pytest.mark.parametrize(
    ("path", "body", "sentence"),
    [
        ("/api/compliance/audit/verify", {"report": "{CANARY"}, "report is not valid JSON"),
        ("/api/compliance/euaiact/export", {"from_date": "CANARY"}, "invalid date format"),
    ],
)
def test_the_callers_own_bad_input_is_not_echoed(
    client: TestClient, path: str, body: dict[str, str], sentence: str
) -> None:
    r = client.post(path, headers=HEADERS, json=body)

    assert r.status_code == 422, r.text
    detail = r.json()["detail"]
    assert detail.startswith(sentence) and "error ref " in detail
    assert "CANARY" not in detail and "column" not in detail


@pytest.mark.parametrize(
    ("error", "status"),
    [(bundle.UnsafeSkipsError, 409), (bundle.CapsuleValidationError, 422)],
)
def test_the_server_evidence_route_does_not_repeat_the_error(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    error: type[Exception],
    status: int,
) -> None:
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("NOVAFABRIC_HOME", str(home))
    capsule = tmp_path / "runs" / RUN
    capsule.mkdir(parents=True)
    (capsule / "capsule.yaml").write_text(yaml.safe_dump({"run_id": RUN}))
    detail = f"capsule at {tmp_path}/runs holds SENTINEL-DETAIL"
    monkeypatch.setattr(bundle.EvidenceBundleBuilder, "build", _raiser(error(detail)))
    monkeypatch.setenv("NOVAFABRIC_EVIDENCE_DIR", str(tmp_path / "evidence"))
    app = create_server_app(
        ServerConfig(db_path=str(tmp_path / "server.db"), insecure_no_auth=True)
    )
    app.dependency_overrides[deps.get_capsule_dir] = lambda: capsule.parent

    with caplog.at_level(logging.WARNING):
        r = TestClient(app).post("/v0/evidence", json={"run_id": RUN})

    assert r.status_code == status, r.text
    assert str(tmp_path) not in r.text and "SENTINEL-DETAIL" not in r.text
    assert RUN in r.text and "error ref " in r.text
    assert "SENTINEL-DETAIL" in caplog.text


def _export_kind(client: TestClient, kind: str, content: str) -> str:
    r = client.post(
        f"/api/compliance/export/{kind}",
        headers={**HEADERS, "content-type": "application/json"},
        content=content,
    )
    assert r.status_code == 400, r.text
    detail: str = r.json()["detail"]
    return detail


def test_an_export_kind_refusal_cuts_the_submitted_value_and_keeps_the_allowed_ones(
    client: TestClient,
) -> None:
    body = {"content_ref": "c", "provenance_receipt_ref": "p", "disclosure_label": "x" * 5000}

    detail = _export_kind(client, "election-disclosure", json.dumps(body))

    assert "disclosure_label" in detail and "synthetic_media" in detail
    assert "x" * 65 not in detail and len(detail) < 400


def test_an_export_kind_refusal_cuts_and_counts_unknown_keys(client: TestClient) -> None:
    body = {f"{i:02d}" + "k" * 500: 1 for i in range(50)}

    detail = _export_kind(client, "foia", json.dumps(body))

    assert "(and 40 more)" in detail and "decision_ref" in detail
    assert "k" * 65 not in detail and len(detail) < 1000


def test_an_export_kind_refusal_is_one_printable_line(client: TestClient) -> None:
    # Keys reach this builder's message unquoted: a newline, and a lone surrogate
    # that no response could encode.
    content = (
        '{"content_digest": "d", "authenticity_attestation": "a",'
        ' "submitter_email\\n\\ud800": "x"}'
    )

    detail = _export_kind(client, "whistleblower", content)

    assert "source-identifying" in detail and "submitter_email" in detail
    assert detail.isprintable()


def test_an_export_kind_refusal_has_a_total_cap(client: TestClient) -> None:
    body = {"decision_ref": "d", "human_involvement": "solely_automated"}
    body["factors"] = [f"ssn of person {i}" for i in range(500)]  # type: ignore[assignment]

    detail = _export_kind(client, "citizen-explanation", json.dumps(body))

    assert "raw identifiers" in detail and len(detail) <= 1000
