"""4xx answers of the compliance audit, EU AI Act and ``/v0/evidence`` routes.

Each is a fixed sentence and an error reference; what was raised goes to the server log.
"""

from __future__ import annotations

import json
import logging
import re
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
import yaml

pytest.importorskip("fastapi")

from fastapi.testclient import TestClient  # noqa: E402

from novafabric.compliance.audit import loader  # noqa: E402
from novafabric.eval.score_config import ScoreCategory  # noqa: E402
from novafabric.eval.score_config_catalog import register_config  # noqa: E402
from novafabric.eval.scores import ScoreValueType  # noqa: E402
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


# --- The whole answer of each route, from real bad input ------------------------------

_REF = r" \(details in the server log, error ref [0-9a-f]+\)"
_PROFILE = "unknown or unusable control profile; name a packaged one or a valid file"
_SHAPE = "a field does not hold the structure this export needs"
_KIND = "/api/compliance/export/"

#: ``(method, path, body, status, the fixed sentence, what the log has instead)``.
_FIXED: dict[str, tuple[str, str, Any, int, str, str]] = {
    "audit-map": (
        "GET", "/api/compliance/audit/map?profile={bad}", None, 422, _PROFILE, "bad-profile.yaml"),
    "audit-report": (
        "POST", "/api/compliance/audit/report", {"run_id": RUN, "profile": "{bad}"},
        422, _PROFILE, "bad-profile.yaml"),
    "euaiact-from-date": (
        "POST", "/api/compliance/euaiact/export", {"from_date": "CANARY"},
        422, "invalid date format; use ISO 8601 (YYYY-MM-DD)", "isoformat"),
    "euaiact-to-date": (
        "POST", "/api/compliance/euaiact/export", {"to_date": "CANARY"},
        422, "invalid date format; use ISO 8601 (YYYY-MM-DD)", "isoformat"),
    "export-kind-library-error": (
        "POST", _KIND + "foia", {"decision_ref": "d", "redactions": [{"CANARY": 1}]},
        400, _SHAPE, "validation errors for FOIARedaction"),
    "export-kind-type-error": (
        "POST", _KIND + "control-attestation", {"capsule_root": "c", "catalog": ["CANARY"]},
        400, _SHAPE, "string indices must be integers"),
    "export-kind-key-error": (
        "POST", _KIND + "control-attestation", {"capsule_root": "c", "catalog": [{"CANARY": 1}]},
        400, _SHAPE, "KeyError"),
}


@pytest.mark.parametrize("route", list(_FIXED))
def test_a_route_answers_with_its_fixed_text_only(
    client: TestClient, tmp_path: Path, caplog: pytest.LogCaptureFixture, route: str
) -> None:
    method, path, body, status, sentence, logged = _FIXED[route]
    bad = tmp_path / "runs" / "bad-profile.yaml"
    bad.write_text("id: CANARY\ncontrols: 7\n")
    if body and "profile" in body:
        body = {**body, "profile": str(bad)}

    with caplog.at_level(logging.WARNING):
        r = client.request(method, path.format(bad=bad), headers=HEADERS, json=body)

    assert r.status_code == status, r.text
    assert list(r.json()) == ["detail"]
    assert re.fullmatch(re.escape(sentence) + _REF, r.json()["detail"]), r.text
    assert logged in caplog.text


_SPEC = "/api/assets/register-from-yaml"
_REPEATED = '"CANARY": 1\n"CANARY": 2\n'
#: Requests whose refusal quotes the payload: path, body, audit action and logged error.
_QUOTED: dict[str, tuple[str, dict[str, Any], str, str]] = {
    "library": (_FIXED["export-kind-library-error"][1], _FIXED["export-kind-library-error"][2] or {},
                "export_foia", "ValidationError"),
    "builder": (_KIND + "election-disclosure",
                {"content_ref": "c", "provenance_receipt_ref": "p", "disclosure_label": "CANARY"},
                "export_election_disclosure", "ValueError"),
    "score": (f"/api/runs/{RUN}/scores",
              {"name": "m", "value": True, "value_type": "boolean", "source": "code",
               "evaluator_id": "e", "subject": "CANARY", "eval_card_digest": "sha256:" + "a" * 64},
              "score_submit", "SubmissionInvalidError"),
    "spec": ("/api/assets", {"spec_yaml": _REPEATED, "confirmed": True}, "register_asset",
             "spec validation failed: SpecValidationError"),
    "suggested-spec": (_SPEC, {"spec_yaml": _REPEATED}, "register_asset",
                       "spec validation failed: SpecValidationError"),
}


@pytest.mark.parametrize("case", list(_QUOTED))
def test_a_payload_the_refusal_quotes_does_not_reach_the_audit_log(
    client: TestClient, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, case: str
) -> None:
    audit = tmp_path / "dashboard-audit.jsonl"
    monkeypatch.setenv("NOVAFABRIC_DASHBOARD_AUDIT_FILE", str(audit))
    path, body, action, error = _QUOTED[case]

    answer = client.post(path, headers=HEADERS, json=body)

    # The caller sent the value and may read it back; only `library` has a fixed text.
    assert ("CANARY" in answer.text) == (case != "library"), answer.text
    entry = json.loads(audit.read_text().splitlines()[-1])
    assert (entry["action"], entry["result"], entry["error"]) == (action, "error", error)
    assert "CANARY" not in audit.read_text()


def test_a_category_a_score_config_refuses_does_not_reach_the_audit_log(
    client: TestClient, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    audit = tmp_path / "dashboard-audit.jsonl"
    monkeypatch.setenv("NOVAFABRIC_DASHBOARD_AUDIT_FILE", str(audit))
    subject = "sha256:" + "9" * 64
    (tmp_path / "runs" / RUN / "trace.jsonl").write_text(
        json.dumps({"span_id": "root", "span_digest": subject}) + "\n"
    )
    register_config(
        name="tone", value_type=ScoreValueType.CATEGORICAL, description="Tone.",
        categories=[ScoreCategory(value="calm")], db_path=tmp_path / "registry.db",
    )
    body = {**_QUOTED["score"][1], "name": "tone", "value": "CANARY",
            "value_type": "categorical", "subject": subject}

    answer = client.post(f"/api/runs/{RUN}/scores", headers=HEADERS, json=body)

    assert answer.status_code == 422, answer.text
    entry = json.loads(audit.read_text().splitlines()[-1])
    assert (entry["action"], entry["error"]) == ("score_submit", "ScoreConfigViolation")
    assert "CANARY" not in audit.read_text()
