"""4xx answers whose error can carry server internals answer with fixed text.

Paths, OS, library and subprocess text, and a policy's free-form reason go to the server
log. One case or more per route family of ``nova serve`` and ``nova server``.
"""

from __future__ import annotations

import io
import logging
import zipfile
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
import yaml

pytest.importorskip("fastapi")

from fastapi.testclient import TestClient  # noqa: E402

from novafabric.eval import (
    score_store,
    score_submission,  # noqa: E402
)
from novafabric.policy import FailClosedEngine  # noqa: E402
from novafabric.registry import service  # noqa: E402
from novafabric.serve import app as serve_app  # noqa: E402
from novafabric.server import capsule_delete, deps  # noqa: E402
from novafabric.server.app import create_app as create_server_app  # noqa: E402
from novafabric.server.config import ServerConfig  # noqa: E402
from novafabric.spec.models import AssetStatus  # noqa: E402
from novafabric.spec.validator import validate_spec  # noqa: E402

TOKEN = "remaining-refusals-token"
HEADERS = {"host": "127.0.0.1:4321", "authorization": f"Bearer {TOKEN}"}
RUN = "01EVFL00000000000000000001"
OTHER = "01EVFL00000000000000000002"
SENTINEL = "SENTINEL-DETAIL"
_SPAN = "sha256:" + "1" * 64
_SCORE = {
    "name": "answer_correct",
    "value": 0.5,
    "value_type": "numeric",
    "source": "code",
    "evaluator_id": "ci://judge@v1",
    "subject": _SPAN,
    "eval_card_digest": "sha256:" + "2" * 64,
}


def _raiser(error: BaseException) -> Callable[..., Any]:
    def _raise(*args: object, **kwargs: object) -> None:
        raise error

    return _raise


def _capsules(tmp_path: Path) -> Path:
    for run_id in (RUN, OTHER):
        capsule = tmp_path / "runs" / run_id
        capsule.mkdir(parents=True, exist_ok=True)
        (capsule / "capsule.yaml").write_text(yaml.safe_dump({"run_id": run_id}))
    return tmp_path / "runs"


@pytest.fixture(autouse=True)
def _home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("NOVAFABRIC_HOME", str(home))
    monkeypatch.setenv("NOVAFABRIC_EVIDENCE_DIR", str(home / "evidence"))
    monkeypatch.setenv("NOVAFABRIC_AUDIT_LOG_PATH", str(home / "audit.jsonl"))
    monkeypatch.setenv("NOVAFABRIC_DASHBOARD_AUDIT_FILE", str(home / "dashboard.jsonl"))


def _serve(tmp_path: Path) -> TestClient:
    app = serve_app.create_app(
        token=TOKEN, capsule_dir=_capsules(tmp_path), db_path=tmp_path / "registry.db"
    )
    return TestClient(app, raise_server_exceptions=False)


def _server(tmp_path: Path) -> TestClient:
    capsules = _capsules(tmp_path)
    app = create_server_app(
        ServerConfig(db_path=str(tmp_path / "server.db"), insecure_no_auth=True)
    )
    app.dependency_overrides[deps.get_capsule_dir] = lambda: capsules
    return TestClient(app, raise_server_exceptions=False)


def _assert_fixed(response: Any, status: int, tmp_path: Path, *absent: str) -> None:
    assert response.status_code == status, response.text
    for text in (str(tmp_path), SENTINEL, *absent):
        assert text not in response.text, response.text


# --- nova serve: a function a route calls raises with server detail in its message ---


def _injected(tmp_path: Path) -> list[Any]:
    from novafabric.evals._loader import EvalSuiteError
    from novafabric.query.content_index import ContentSearchError
    from novafabric.safetycase.compiler import NotACapsuleError
    from novafabric.safetycase.templates import TemplateError

    detail = f"{tmp_path}/internal {SENTINEL}"
    safety = f"/api/runs/{RUN}/safety-case"
    return [
        ("novafabric.safetycase.compiler.SafetyCaseCompiler.build", TemplateError(detail),
         "GET", safety, None, 400),
        ("novafabric.safetycase.compiler.SafetyCaseCompiler.build", NotACapsuleError(detail),
         "GET", safety, None, 422),
        ("novafabric.evals._loader.load_eval_suite", EvalSuiteError(detail),
         "POST", "/api/eval/run", {"suite": "s", "run_id": RUN}, 400),
        ("novafabric.query.content_index.search_content", ContentSearchError(detail),
         "GET", "/api/runs/search?scope=content&q=x", None, 400),
    ]


@pytest.mark.parametrize("index", range(4))
def test_serve_does_not_repeat_a_raised_message(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    index: int,
) -> None:
    target, error, method, path, body, status = _injected(tmp_path)[index]
    monkeypatch.setattr(target, _raiser(error))

    with caplog.at_level(logging.WARNING):
        r = _serve(tmp_path).request(method, path, headers=HEADERS, json=body)

    _assert_fixed(r, status, tmp_path)
    assert "error ref " in r.json()["detail"]
    assert SENTINEL in caplog.text


# --- nova serve: real triggers -------------------------------------------------


def test_diff_of_an_unreadable_capsule_names_the_file_only(tmp_path: Path) -> None:
    client = _serve(tmp_path)
    (tmp_path / "runs" / OTHER / "capsule.yaml").write_text("- not a mapping\n")

    r = client.get(f"/api/diff?run_a={RUN}&run_b={OTHER}", headers=HEADERS)

    _assert_fixed(r, 422, tmp_path)
    detail = r.json()["detail"]
    assert "cannot compare" in detail
    assert "capsule.yaml: top level is a list, not a mapping" in detail


@pytest.mark.parametrize(
    ("path", "content", "status"),
    [
        ("/api/otlp/v1/traces", "{CANARY", 400),
        ("/api/policy/check", '{"CANARY": 1}', 422),
        ("/api/compliance/export/foia", '{"decision_ref": "d", "redactions": "{CANARY"}', 422),
    ],
)
def test_parser_text_about_the_callers_input_is_not_repeated(
    tmp_path: Path, path: str, content: str, status: int
) -> None:
    r = _serve(tmp_path).post(
        path, headers={**HEADERS, "content-type": "application/json"}, content=content
    )

    _assert_fixed(r, status, tmp_path, "CANARY", "column", "Expecting")


def test_a_missing_signing_key_is_refused_without_its_resolved_path(tmp_path: Path) -> None:
    client = _serve(tmp_path)
    body = {
        "proposer_subjects": ["a"],
        "approver_subjects": ["b"],
        "key_path": str(tmp_path / "runs" / "absent.key"),
        "cert_path": str(tmp_path / "runs" / "absent.crt"),
    }

    r = client.post("/api/policy/sign", headers=HEADERS, json=body)

    _assert_fixed(r, 400, tmp_path)
    assert "key_path" in r.json()["detail"]


def _certificate() -> str:
    from cryptography import x509
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
    from cryptography.x509.oid import NameOID

    key = Ed25519PrivateKey.generate()
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "op")])
    now = datetime.now(UTC)
    cert = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(1)
        .not_valid_before(now - timedelta(days=1))
        .not_valid_after(now + timedelta(days=1))
        .sign(key, None)
    )
    return cert.public_bytes(serialization.Encoding.PEM).decode()


@pytest.mark.parametrize("stage", ["certificate", "digest", "predicate"])
def test_seal_bypass_refusals_repeat_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, stage: str
) -> None:
    from novafabric.promote.capsule_digest import CapsuleDigestError
    from novafabric.promote.exceptions import PredicateValidationError

    detail = f"{tmp_path}/internal {SENTINEL}"
    if stage == "digest":
        monkeypatch.setattr(
            "novafabric.promote.capsule_digest.capsule_content_digest",
            _raiser(CapsuleDigestError(detail)),
        )
    if stage == "predicate":
        monkeypatch.setattr(
            "novafabric.promote.predicates.validate_predicate",
            _raiser(PredicateValidationError(detail)),
        )
    body = {
        "reason": "r" * 60,
        "key_pem": "k",
        "cert_pem": "CANARY" if stage == "certificate" else _certificate(),
    }

    r = _serve(tmp_path).post(f"/api/seal/{RUN}/bypass", headers=HEADERS, json=body)

    _assert_fixed(r, 422, tmp_path, "CANARY")
    assert "error ref " in r.json()["detail"]


def test_an_unusable_seal_log_setting_is_refused_without_its_path(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from novafabric.trust.novaseal import config

    error = config.SealConfigError(f"{tmp_path}/novaseal.yaml {SENTINEL}")
    monkeypatch.setattr(config, "resolve_merkle_db_uri", _raiser(error))
    client = _serve(tmp_path)

    r = client.get("/api/seal/log/verify", headers=HEADERS)

    _assert_fixed(r, 422, tmp_path)
    assert "NovaSeal log location" in r.json()["detail"]


def test_an_unreadable_parent_manifest_is_refused_without_its_path(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from novafabric._capsule_manifest import CapsuleManifestError

    monkeypatch.setattr(
        "novafabric._capsule_manifest.read_capsule_manifest",
        _raiser(CapsuleManifestError(f"{tmp_path}/capsule.yaml {SENTINEL}", rel="capsule.yaml")),
    )

    r = _serve(tmp_path).get(f"/api/runs/{RUN}/children", headers=HEADERS)

    _assert_fixed(r, 422, tmp_path)
    assert "Cannot parse manifest" in r.json()["detail"]


@pytest.mark.parametrize("side", ["serve", "server"])
@pytest.mark.parametrize("code", ["retention_policy_unavailable", "worm_state_unavailable"])
def test_a_blocked_delete_names_no_file_of_the_server(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, side: str, code: str
) -> None:
    path = f"{tmp_path}/registry/{SENTINEL}"
    error = capsule_delete.DeleteBlockedError(
        f"{code}: {path} unreadable",
        code=code,
        details={"policy": path, "worm_db": path, "reason": path},
    )
    monkeypatch.setattr(capsule_delete, "check_deletable", _raiser(error))
    if side == "serve":
        r = _serve(tmp_path).delete(f"/api/runs/{RUN}", headers=HEADERS)
    else:
        r = _server(tmp_path).delete(f"/v0/capsules/{RUN}")

    _assert_fixed(r, 409, tmp_path)
    assert code in r.text


def test_a_promotion_policy_denial_shows_the_rule_not_the_reason(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    client = _serve(tmp_path)
    fixture = Path(__file__).parents[1] / "fixtures" / "valid_model.yaml"
    spec = validate_spec(fixture)
    service.register_asset(spec, fixture, db_path=tmp_path / "registry.db")
    engine = FailClosedEngine(f"{tmp_path}/rules.rego says {SENTINEL}")
    monkeypatch.setattr(service, "get_policy_engine", lambda: engine)

    r = client.post(
        "/api/assets/fraud-model/1.0.0/promote",
        headers=HEADERS,
        json={"to_status": "validated", "confirmed": True},
    )

    _assert_fixed(r, 412, tmp_path)
    detail = r.json()["detail"]
    assert "Policy denied promotion of 'fraud-model@1.0.0' [policy.denied]" in detail


# --- nova server ---------------------------------------------------------------


def _break_scores(
    monkeypatch: pytest.MonkeyPatch, site: str, detail: str
) -> dict[str, Any]:
    """Make the real raise *site* of a score refusal quote *detail*; return the body."""
    from novafabric._capsule_fs import CapsuleEntryError
    from novafabric.capture._line_append import StrictAppendRefusedError

    if site == "supersedes":  # its own message names the scores file in full
        return {**_SCORE, "supersedes": "01ARZ3NDEKTSV4RRFFQ69G5FAV"}
    if site == "store":  # a sealed capsule's own place among the stored scores
        monkeypatch.setattr(score_store, "_score_refusal", lambda capsule_dir: None)
        monkeypatch.setattr(score_store, "is_sealed", lambda capsule_dir: True)
        monkeypatch.setattr(score_store, "_key_for", lambda *args: score_store.ScoreKey(RUN, "a" * 64))
        monkeypatch.setattr(score_store.FileScoreStore, "read", _raiser(ValueError(detail)))
        monkeypatch.setattr(score_submission, "capsule_scores", lambda root: [])
        return _SCORE
    if site == "record":
        monkeypatch.setattr(score_submission, "capsule_scores", _raiser(ValueError(detail)))
        return _SCORE
    if site == "entry":
        monkeypatch.setattr(
            score_submission, "capsule_known_digests", _raiser(CapsuleEntryError(detail))
        )
        return _SCORE
    monkeypatch.setattr(score_submission, "capsule_known_digests", lambda root: {_SPAN})
    monkeypatch.setattr(
        score_store, "append_score", _raiser(StrictAppendRefusedError("scores.jsonl", detail))
    )
    return _SCORE


@pytest.mark.parametrize("side", ["serve", "server"])
@pytest.mark.parametrize("site", ["supersedes", "store", "record", "entry", "append"])
def test_score_refusals_name_no_server_path(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, side: str, site: str
) -> None:
    body = _break_scores(monkeypatch, site, f"{tmp_path}/scores {SENTINEL}")

    if side == "serve":
        r = _serve(tmp_path).post(f"/api/runs/{RUN}/scores", headers=HEADERS, json=body)
    else:
        r = _server(tmp_path).post(f"/v0/capsules/{RUN}/scores", json=body)

    assert r.status_code in (409, 422), r.text
    _assert_fixed(r, r.status_code, tmp_path)
    assert "nothing" in r.text or "not present" in r.text
    assert "error ref " in r.text


def test_a_sealed_capsule_with_an_unreadable_seal_still_says_so(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    client = _serve(tmp_path)
    monkeypatch.setattr(score_store, "_score_refusal", lambda capsule_dir: None)
    monkeypatch.setattr(score_store, "is_sealed", lambda capsule_dir: True)

    r = client.post(f"/api/runs/{RUN}/scores", headers=HEADERS, json=_SCORE)

    _assert_fixed(r, 422, tmp_path)
    assert f"capsule {RUN} is sealed and its seal cannot be read" in r.json()["detail"]


def test_an_audit_report_check_repeats_only_what_is_wrong_in_the_report(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from novafabric.compliance.audit.models import AuditReport

    client = _serve(tmp_path)
    url, body = "/api/compliance/audit/verify", {"report": {"overall_score": "high"}}

    own = client.post(url, headers=HEADERS, json=body)
    assert own.status_code == 200 and own.json()["valid"] is False
    assert "overall_score" in own.json()["errors"][0]

    error = OSError(13, SENTINEL, f"{tmp_path}/internal")
    monkeypatch.setattr(AuditReport, "model_validate", _raiser(error))
    r = client.post(url, headers=HEADERS, json=body)
    _assert_fixed(r, 200, tmp_path)
    assert r.json()["valid"] is False and "error ref " in r.json()["errors"][0]


def test_a_missing_capsule_keeps_its_path_out_of_the_public_message(tmp_path: Path) -> None:
    request = score_submission.ScoreSubmissionRequest.model_validate(_SCORE)

    with pytest.raises(score_submission.CapsuleNotFoundError) as refused:
        score_submission.submit_request(tmp_path / "absent", request)

    assert str(tmp_path) in str(refused.value)  # the CLI still names the directory
    assert refused.value.public_message == "capsule not found"


def test_an_undecodable_protobuf_body_gets_no_decoder_text(tmp_path: Path) -> None:
    pytest.importorskip("opentelemetry.proto")

    r = _serve(tmp_path).post(
        "/api/otlp/v1/traces",
        headers={**HEADERS, "content-type": "application/x-protobuf"},
        content=b"\xff\xff\xff",
    )

    assert r.status_code == 400, r.text
    assert r.json()["detail"] == "not a decodable OTLP/protobuf trace export"


def test_a_run_id_that_leaves_the_store_is_refused_without_the_store(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from novafabric._safe_path import PathEscapeError
    from novafabric.server.routes import replays

    monkeypatch.setattr(
        replays,
        "safe_child",
        _raiser(PathEscapeError(f"run_id does not resolve inside {tmp_path}")),
    )

    r = _server(tmp_path).post("/v0/replays", json={"run_id": RUN, "mode": "forensic"})

    _assert_fixed(r, 400, tmp_path)
    assert "run_id" in r.json()["error"]["message"]


def test_an_uploaded_manifest_is_not_quoted_back(tmp_path: Path) -> None:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr("capsule.yaml", "{CANARY: [")

    r = _server(tmp_path).post(
        "/v0/capsules",
        files={"capsule": ("c.zip", buffer.getvalue(), "application/zip")},
    )

    _assert_fixed(r, 400, tmp_path, "CANARY", "column")
    assert "invalid YAML" in r.json()["error"]["message"]


def test_a_bad_cursor_is_not_explained_with_parser_text(tmp_path: Path) -> None:
    r = _server(tmp_path).get("/v0/capsules?cursor=Q0FOQVJZ")

    _assert_fixed(r, 400, tmp_path, "Expecting", "column")
    assert "cursor" in r.json()["error"]["message"]


def test_scim_malformed_json_is_not_quoted_back(tmp_path: Path) -> None:
    from novafabric.server.config import ScimConfig

    config = ServerConfig(db_path=str(tmp_path / "server.db"), scim=ScimConfig(enabled=True))
    config.scim_token = "provisioning-token"
    client = TestClient(create_server_app(config), raise_server_exceptions=False)

    r = client.post(
        "/scim/v2/Users",
        headers={"Authorization": "Bearer provisioning-token"},
        content="{CANARY",
    )

    _assert_fixed(r, 400, tmp_path, "Expecting", "column")
    assert "Malformed JSON body" in r.text


def test_an_unresolvable_webhook_host_gives_no_resolver_text(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from novafabric.server import webhooks

    monkeypatch.setattr("socket.getaddrinfo", _raiser(OSError(SENTINEL)))

    with pytest.raises(webhooks.InvalidWebhookUrlError) as refused:
        webhooks.resolve_delivery_target("https://hooks.example.org/x")

    assert SENTINEL not in str(refused.value)
    assert "could not be resolved" in str(refused.value)


@pytest.mark.parametrize("side", ["serve", "server"])
def test_a_refused_direct_promotion_does_not_quote_the_policy(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, side: str
) -> None:
    client = _serve(tmp_path) if side == "serve" else _server(tmp_path)
    db = tmp_path / ("registry.db" if side == "serve" else "server.db")
    fixture = Path(__file__).parents[1] / "fixtures" / "valid_model.yaml"
    service.register_asset(validate_spec(fixture), fixture, db_path=db)
    service.promote_asset("fraud-model", "1.0.0", AssetStatus.validated, "seed", db_path=db)
    asset = service.get_asset("fraud-model", "1.0.0", db_path=db)
    engine = FailClosedEngine(f"{tmp_path}/rules.rego says {SENTINEL}")
    monkeypatch.setattr(service, "get_policy_engine", lambda: engine)

    if side == "serve":
        r = client.post(
            "/api/assets/fraud-model/1.0.0/promote",
            headers=HEADERS,
            json={"to_status": "production", "confirmed": True},
        )
    else:
        r = client.put(f"/v0/assets/{asset['id']}/promote", json={"to_status": "production"})

    _assert_fixed(r, 403, tmp_path)
    assert "promote propose" in r.text and "[policy.denied]" in r.text


def _post_score(client: TestClient, side: str, body: dict[str, Any]) -> Any:
    if side == "serve":
        return client.post(f"/api/runs/{RUN}/scores", headers=HEADERS, json=body)
    return client.post(f"/v0/capsules/{RUN}/scores", json=body)


@pytest.mark.parametrize("side", ["serve", "server"])
@pytest.mark.parametrize("field", ["supersedes", "score_id"])
def test_a_refused_score_cuts_a_long_id_it_quotes(
    tmp_path: Path, side: str, field: str
) -> None:
    client = _serve(tmp_path) if side == "serve" else _server(tmp_path)

    r = _post_score(client, side, {**_SCORE, field: "Z" * 5000})

    assert r.status_code == 400, r.text
    assert f"{field} is not a valid ULID" in r.text
    assert "Z" * 64 + "..." in r.text and "Z" * 65 not in r.text


@pytest.mark.parametrize("side", ["serve", "server"])
def test_a_refused_correction_cuts_the_long_name_it_quotes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, side: str
) -> None:
    monkeypatch.setattr(score_submission, "capsule_known_digests", lambda root: {_SPAN})
    client = _serve(tmp_path) if side == "serve" else _server(tmp_path)
    first = _post_score(client, side, _SCORE)
    assert first.status_code == 201, first.text
    correction = {**_SCORE, "name": "N" * 5000, "supersedes": first.json()["score"]["score_id"]}

    r = _post_score(client, side, correction)

    assert r.status_code == 422, r.text
    assert "a correction must keep the name" in r.text
    assert "N" * 64 + "..." in r.text and "N" * 65 not in r.text
