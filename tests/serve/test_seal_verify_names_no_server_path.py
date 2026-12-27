"""Seal verification answers name no path or library text of the server, and quote no
unverified content of a stored envelope. Signed content of the wrong type is refused too,
never a 500.

The approval verifier (``nova serve`` and ``nova server``) and the Sigstore verifier
(``nova serve``) keep the full reason in the result, for the CLI, and in the server log.
"""

from __future__ import annotations

import json
import logging
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID

pytest.importorskip("fastapi")

from fastapi.testclient import TestClient  # noqa: E402

from novafabric import _paths  # noqa: E402
from novafabric.promote.bundle_store import PromoteBundleStore  # noqa: E402
from novafabric.promote.capsule_digest import capsule_content_digest  # noqa: E402
from novafabric.promote.policy_store import PolicyStore  # noqa: E402
from novafabric.promote.predicates import (  # noqa: E402
    APPROVAL_PAYLOAD_TYPE,
    BYPASS_PAYLOAD_TYPE,
    PROPOSAL_PAYLOAD_TYPE,
    build_approval_predicate,
    build_policy_predicate,
    build_proposal_predicate,
    sign_promote_envelope,
)
from novafabric.promote.verifier import VerifyResult, verify_sod  # noqa: E402
from novafabric.serve.app import create_app  # noqa: E402
from novafabric.server import deps  # noqa: E402
from novafabric.server.app import create_app as create_server_app  # noqa: E402
from novafabric.server.config import ServerConfig  # noqa: E402
from novafabric.trust.novaseal.config import resolve_merkle_db_path  # noqa: E402

TOKEN = "seal-verify-path-token"
HEADERS = {"host": "127.0.0.1:4321", "authorization": f"Bearer {TOKEN}"}
RUN = "01EVFL00000000000000000001"
UNKNOWN = "01EVFL00000000000000000009"
PRIVATE = "private-place"
CA_ENV = "NOVAFABRIC_PROMOTE_CA_BUNDLE"
INSECURE_ENV = "NOVAFABRIC_PROMOTE_INSECURE_SELF_SIGNED"

KEYS = Path(__file__).parent.parent / "fixtures" / "promote" / "keys"
STORED = "STORED-CONTENT"
STORED_INT = 12345678901234567890

SURFACES = ["serve", "server"]


@pytest.fixture(autouse=True)
def _home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("NOVAFABRIC_HOME", str(tmp_path / "home"))
    monkeypatch.delenv(CA_ENV, raising=False)
    monkeypatch.delenv(INSECURE_ENV, raising=False)
    capsule = tmp_path / "runs" / RUN
    capsule.mkdir(parents=True)
    (capsule / "capsule.yaml").write_text(f"run_id: {RUN}\n")


def _ask(tmp_path: Path, surface: str, method: str, path: str) -> Any:
    runs = tmp_path / "runs"
    if surface == "serve":
        app = create_app(token=TOKEN, capsule_dir=runs, db_path=tmp_path / "r.db")
    else:
        app = create_server_app(
            ServerConfig(db_path=str(tmp_path / "server.db"), insecure_no_auth=True)
        )
        app.dependency_overrides[deps.get_capsule_dir] = lambda: runs
    url = f"{'/api' if surface == 'serve' else '/v0'}/seal/{path}"
    headers = HEADERS if surface == "serve" else {}
    client = TestClient(app, raise_server_exceptions=False)
    response = client.request(method, url, headers=headers)
    assert response.status_code == 200, response.text
    return response


def _verify(tmp_path: Path, surface: str, run_id: str = RUN) -> tuple[dict[str, Any], str]:
    response = _ask(tmp_path, surface, "POST", f"{run_id}/verify")
    return response.json(), response.text


@pytest.mark.parametrize("surface", SURFACES)
@pytest.mark.parametrize("content", [None, b"", b"-----BEGIN CERTIFICATE-----\nnot base64\n"])
def test_an_unusable_ca_bundle_is_refused_without_its_path(
    surface: str,
    content: bytes | None,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    bundle = tmp_path / PRIVATE / "ca.pem"
    bundle.parent.mkdir()
    if content is not None:
        bundle.write_bytes(content)
    monkeypatch.setenv(CA_ENV, str(bundle))

    with caplog.at_level(logging.WARNING):
        body, text = _verify(tmp_path, surface)

    assert body["passed"] is False and body["exit_code"] == 3
    assert str(tmp_path) not in text and PRIVATE not in text and "Errno" not in text, text
    assert "CA bundle" in body["message"] and "error ref" in body["message"]
    assert [c["message"] for c in body["check_results"]] == [body["message"]]
    ref = body["message"].rsplit("error ref ", 1)[1].rstrip(")")
    logged = [r.getMessage() for r in caplog.records if ref in r.getMessage()]
    assert len(logged) == 1 and str(bundle) in logged[0]


@pytest.mark.parametrize("surface", SURFACES)
def test_a_missing_trust_root_still_says_how_to_set_one(surface: str, tmp_path: Path) -> None:
    body, _ = _verify(tmp_path, surface)
    assert body["exit_code"] == 3
    assert CA_ENV in body["message"] and "error ref" not in body["message"]


@pytest.mark.parametrize("surface", SURFACES)
def test_a_capsule_that_cannot_be_read_is_refused_without_its_path(
    surface: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(INSECURE_ENV, "1")
    manifest = tmp_path / "runs" / RUN / "capsule.yaml"
    manifest.unlink()
    manifest.mkdir()  # there, but not a file

    for run_id in (RUN, UNKNOWN):
        body, text = _verify(tmp_path, surface, run_id)
        assert body["passed"] is False and body["exit_code"] == 10
        assert body["check_results"] == []
        assert str(tmp_path) not in text, text
        assert "capsule.yaml" in body["message"]


def test_the_result_keeps_the_full_reason_for_the_cli(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def _result(capsule: Path) -> VerifyResult:
        policies = PolicyStore(tmp_path / "policy.db")
        try:
            return verify_sod(
                RUN, policies, PromoteBundleStore(tmp_path / "seal"), capsule_dir=capsule
            )
        finally:
            policies.close()

    absent = tmp_path / PRIVATE / "ca.pem"
    monkeypatch.setenv(CA_ENV, str(absent))
    result = _result(tmp_path / "runs" / RUN)
    assert result.exit_code == 3 and str(absent) in result.message
    assert result.public_message and str(tmp_path) not in result.public_message

    monkeypatch.delenv(CA_ENV)
    monkeypatch.setenv(INSECURE_ENV, "1")
    result = _result(tmp_path / PRIVATE)
    assert result.exit_code == 10 and str(tmp_path / PRIVATE) in result.message
    assert result.public_message and str(tmp_path) not in result.public_message

    # A refusal in NovaFabric's own words needs no second text.
    result = _result(tmp_path / "runs" / RUN)
    assert result.exit_code == 9 and result.public_message is None


def test_sigstore_verify_does_not_repeat_library_text(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    models = pytest.importorskip("sigstore.models")
    from novafabric.trust.novaseal import sigstore_signer

    detail = f"cannot parse {tmp_path}/{PRIVATE}/rekor.json"

    def _raise(raw: str) -> None:
        raise ValueError(detail)

    monkeypatch.setattr(models.Bundle, "from_json", _raise)
    monkeypatch.setattr(sigstore_signer, "has_cached_trust_root", lambda: True)
    monkeypatch.setattr(sigstore_signer, "_load_verifier", lambda cached_only: (object(), True))
    monkeypatch.setattr(
        sigstore_signer.SigstoreBundleStore, "load_bundle", lambda run_id, home: {"fake": True}
    )
    app = create_app(token=TOKEN, capsule_dir=tmp_path / "runs", db_path=tmp_path / "r.db")

    with caplog.at_level(logging.WARNING):
        response = TestClient(app, raise_server_exceptions=False).post(
            "/api/seal/sigstore/verify", headers=HEADERS, json={"capsule_id": RUN}
        )

    body = response.json()
    assert response.status_code == 200, response.text
    assert body["valid"] is False and body["signature_valid"] is False
    assert PRIVATE not in response.text and str(tmp_path) not in response.text, response.text
    assert "did not verify" in body["error"] and "error ref" in body["error"]
    assert any(detail in r.getMessage() for r in caplog.records)
    # The CLI prints the library's reason.
    result = sigstore_signer.SigstoreSigner().verify_bundle({"fake": True}, b"x")
    assert result.error == detail


# --- what a stored envelope holds before anything vouches for it ---


def _same(envelope: dict[str, Any]) -> None:
    """Leave *envelope* as it was signed."""


def _retyped(envelope: dict[str, Any]) -> None:
    envelope["payloadType"] = STORED


def _with_a_big_integer(envelope: dict[str, Any]) -> None:
    envelope["extra"] = STORED_INT


def _unparseable_cert(envelope: dict[str, Any]) -> None:
    envelope["signatures"][0]["cert"] = "AAAA"


def _expired_signer(folder: Path) -> tuple[Path, Path]:
    """A self-signed certificate that has expired and names :data:`STORED`."""
    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, STORED)])
    now = datetime.now(UTC)
    cert = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - timedelta(days=2))
        .not_valid_after(now - timedelta(days=1))
        .sign(key, hashes.SHA256())
    )
    key_path, cert_path = folder / "expired.pem", folder / "expired_cert.pem"
    key_path.write_bytes(
        key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )
    )
    cert_path.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    return key_path, cert_path


def _encoded(predicate: dict[str, Any]) -> bytes:
    return json.dumps(predicate).encode()


def _with(**fields: Any) -> Callable[[dict[str, Any]], bytes]:
    return lambda predicate: _encoded({**predicate, **fields})


def _store_chain(
    tmp_path: Path,
    *,
    proposal: Callable[[dict[str, Any]], None] = _same,
    approval: Callable[[dict[str, Any]], None] = _same,
    policy: dict[str, Any] | str | None = None,
    proposer: tuple[Path, Path] = (KEYS / "proposer.pem", KEYS / "proposer_cert.pem"),
    proposes: Callable[[dict[str, Any]], bytes] = _encoded,
    approves: Callable[[dict[str, Any]], bytes] = _encoded,
) -> None:
    """Store a policy, a proposal and an approval of RUN.

    *proposes* and *approves* give the bytes that are signed; *proposal* and *approval*
    change the envelope afterwards.
    """
    db = resolve_merkle_db_path()
    db.parent.mkdir(parents=True, exist_ok=True)
    policies = PolicyStore(db)
    try:
        policy = policy or build_policy_predicate(["proposer"], ["approver"])
        version = policies.put(policy if isinstance(policy, str) else json.dumps(policy))
    finally:
        policies.close()

    def _signed(
        payload: bytes,
        kind: str,
        signer: tuple[Path, Path],
        change: Callable[[dict[str, Any]], None],
    ) -> bytes:
        # An expired signer is stored on purpose: verification has to refuse it.
        envelope = json.loads(
            sign_promote_envelope(payload, kind, *signer, require_usable_pair=False)
        )
        change(envelope)
        return json.dumps(envelope).encode()

    proposed = build_proposal_predicate(
        capsule_id=RUN,
        capsule_digest_hex=capsule_content_digest(tmp_path / "runs" / RUN),
        target_env="staging",
        justification="Ready for production after the full review cycle.",
        proposer_subject="proposer",
        policy_version=str(version),
    )
    signed = _signed(proposes(proposed), PROPOSAL_PAYLOAD_TYPE, proposer, proposal)
    try:
        approved = build_approval_predicate(signed, "approved", "approver")
    except (ValueError, RecursionError):  # a proposal that has no digest at all
        original = _signed(proposes(proposed), PROPOSAL_PAYLOAD_TYPE, proposer, _same)
        approved = build_approval_predicate(original, "approved", "approver")
    bundles = PromoteBundleStore(_paths.seal_data_dir())
    uuid = bundles.put_proposal(RUN, signed)
    approver = (KEYS / "approver.pem", KEYS / "approver_cert.pem")
    bundles.put_approval(
        RUN, _signed(approves(approved), APPROVAL_PAYLOAD_TYPE, approver, approval), uuid
    )


@pytest.mark.parametrize("surface", SURFACES)
@pytest.mark.parametrize(
    ("chain", "exit_code", "says"),
    [
        ({"proposal": _retyped}, 3, "proposal signature invalid: "),
        ({"approval": _retyped}, 4, "approval signature invalid: "),
        (
            {"policy": {"payloadType": STORED, "payload": "", "signatures": [{}]}},
            3,
            "policy signature invalid",
        ),
        ({"proposal": _with_a_big_integer}, 5, "not canonicalizable"),
        ({"proposal": _unparseable_cert}, 3, "proposal signature invalid: "),
    ],
)
def test_an_unverified_envelope_is_refused_without_its_content(
    surface: str,
    chain: dict[str, Any],
    exit_code: int,
    says: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv(INSECURE_ENV, "1")
    _store_chain(tmp_path, **chain)

    body, text = _verify(tmp_path, surface)

    assert body["passed"] is False and body["exit_code"] == exit_code, text
    for hidden in (STORED, str(STORED_INT), "ParseError"):
        assert hidden not in text, text
    assert says in body["message"] and "error ref" in body["message"]
    assert body["check_results"][-1]["message"] == body["message"]


@pytest.mark.parametrize("surface", SURFACES)
def test_an_untrusted_certificate_is_refused_without_its_subject(
    surface: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    _store_chain(tmp_path, proposer=_expired_signer(tmp_path))
    monkeypatch.setenv(CA_ENV, str(KEYS / "admin_cert.pem"))

    with caplog.at_level(logging.WARNING):
        body, text = _verify(tmp_path, surface)

    assert body["exit_code"] == 3 and STORED not in text, text
    assert "does not chain to the promote trust root" in body["message"]
    ref = body["message"].rsplit("error ref ", 1)[1].rstrip(")")
    assert any(ref in m and STORED in m for m in (r.getMessage() for r in caplog.records))


@pytest.mark.parametrize("surface", SURFACES)
def test_a_refusal_in_our_own_words_is_answered_as_it_is(
    surface: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(INSECURE_ENV, "1")
    _store_chain(tmp_path, policy=build_policy_predicate(["someone"], ["approver"]))
    body, _ = _verify(tmp_path, surface)
    assert body["message"] == "proposer key 'proposer' not in policy proposer_key_ids"


# --- signed content of the wrong type or shape ---

_NESTED = b"[" * 100_000 + b"]" * 100_000
_BAD_VERSION = "the proposal's signed policy_version is not a policy version number"


def _nested_extra(envelope: dict[str, Any]) -> None:
    """An unsigned field that is still parsed, but too deep to canonicalize."""
    value: list[Any] = []
    for _ in range(3000):
        value = [value]
    envelope["extra"] = value


@pytest.mark.parametrize("surface", SURFACES)
@pytest.mark.parametrize(
    ("chain", "exit_code", "says"),
    [
        *(
            ({"proposes": _with(policy_version=value)}, 3, _BAD_VERSION)
            for value in (None, [], {}, True, 1.5, float("inf"), "", STORED, "9" * 30)
        ),
        *(
            ({"proposes": lambda _, raw=raw: raw}, 3, "the signed proposal is not a JSON object")
            for raw in (b"[]", b"null", b"not json", b"\xff", _NESTED)
        ),
        *(
            ({"approves": lambda _, raw=raw: raw}, 8, "the signed approval is not a JSON object")
            for raw in (b"[]", b"not json", b"\xff", _NESTED)
        ),
        *(
            ({"approves": _with(proposal_digest=value)}, 5, "proposal_digest mismatch")
            for value in (None, [], STORED, 1, {"sha256": None})
        ),
        ({"policy": _NESTED.decode()}, 3, "policy not found"),
        ({"proposal": _nested_extra}, 5, "not canonicalizable"),
        ({"proposes": _with(timestamp=None)}, 7, "timestamp missing or unparseable"),
        ({"approves": _with(timestamp=[])}, 7, "timestamp missing or unparseable"),
    ],
)
def test_signed_content_of_the_wrong_type_is_refused(
    surface: str,
    chain: dict[str, Any],
    exit_code: int,
    says: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv(INSECURE_ENV, "1")
    _store_chain(tmp_path, **chain)

    body, text = _verify(tmp_path, surface)

    assert body["passed"] is False and body["exit_code"] == exit_code, text
    assert says in body["message"] and STORED not in text, text


@pytest.mark.parametrize("surface", SURFACES)
@pytest.mark.parametrize(
    ("signed", "answered"),
    [("staging", "staging"), (None, None), ([STORED], None), ("a\ud800b", "a?b")],
)
def test_a_pass_answers_the_signed_environment_only_as_text(
    surface: str,
    signed: Any,
    answered: str | None,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv(INSECURE_ENV, "1")
    _store_chain(tmp_path, proposes=_with(target_environment=signed))
    body, text = _verify(tmp_path, surface)
    assert body["passed"] is True, text
    assert body["target_environment"] == answered


@pytest.mark.parametrize("surface", SURFACES)
@pytest.mark.parametrize(
    ("proposes", "listed"),
    [
        (_with(justification="why", timestamp="t", policy_version=7), ("why", "t", "7")),
        (_with(justification=None, timestamp=1, policy_version=None), ("", "", "")),
        (_with(justification=[STORED], timestamp={}, policy_version=[1]), ("", "", "")),
        (_with(justification="a\ud800b", timestamp="t", policy_version="1"), ("a?b", "t", "1")),
        (lambda _: b"[]", ("", "", "")),
        (lambda _: b"\xff", ("", "", "")),
        (lambda _: _NESTED, ("", "", "")),
    ],
)
def test_the_proposal_list_answers_signed_fields_only_as_text(
    surface: str,
    proposes: Callable[[dict[str, Any]], bytes],
    listed: tuple[str, str, str],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv(INSECURE_ENV, "1")
    _store_chain(
        tmp_path, proposes=proposes, approves=_with(timestamp="2026-01-01T00:00:00\ud800")
    )
    (row,) = _ask(tmp_path, surface, "GET", f"{RUN}/proposals").json()
    assert (row["justification"], row["timestamp"], row["policy_version"]) == listed
    assert row["proposer_subject"] == "proposer" and row["decision"] == "approved"
    assert row["approval_timestamp"] == "2026-01-01T00:00:00?"


@pytest.mark.parametrize("surface", SURFACES)
@pytest.mark.parametrize("payload", [b"[]", b"\xff", _NESTED])
def test_a_signed_non_object_next_to_an_approved_proposal(
    surface: str, payload: bytes, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A signed bypass of that kind is ignored; a signed proposal, maybe the newest, blocks."""
    monkeypatch.setenv(INSECURE_ENV, "1")
    monkeypatch.setenv("NOVAFABRIC_AUDIT_LOG_PATH", str(tmp_path / "audit.jsonl"))
    _store_chain(tmp_path)
    bundles = PromoteBundleStore(_paths.seal_data_dir())
    approver = (KEYS / "approver.pem", KEYS / "approver_cert.pem")
    later = (datetime.now(UTC) + timedelta(hours=1)).isoformat()
    bundles.put_bypass(
        RUN, sign_promote_envelope(payload, BYPASS_PAYLOAD_TYPE, *approver), later
    )
    body, text = _verify(tmp_path, surface)
    assert body["passed"] is True, text
    # RUN's capsule.yaml lists no evidence_digests, and the message says what that means.
    assert body["message"] == (
        "SoD verification passed; evidence files not checked: "
        "capsule.yaml lists no evidence_digests"
    ), text

    bundles.put_proposal(RUN, sign_promote_envelope(payload, PROPOSAL_PAYLOAD_TYPE, *approver))
    body, text = _verify(tmp_path, surface)
    assert body["passed"] is False and body["exit_code"] == 3, text
    assert "the signed proposal is not a JSON object" in body["message"]
