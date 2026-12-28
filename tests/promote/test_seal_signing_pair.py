"""``nova seal`` signs only with a key and certificate that verification can accept.

``propose``, ``approve`` and ``bypass`` reported success for a key that was not the
certificate's and for an expired certificate, leaving an envelope that
``nova seal verify`` refused.
"""
from __future__ import annotations

import json
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from _promote_capsule import make_capsule
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID
from typer.testing import CliRunner

from novafabric.cli.main import app
from novafabric.promote.bundle_store import PromoteBundleStore
from novafabric.promote.policy_store import PolicyStore
from novafabric.promote.predicates import (
    PROPOSAL_PAYLOAD_TYPE,
    UnusableSigningPairError,
    build_policy_predicate,
    sign_promote_envelope,
)

DAY = timedelta(days=1)
MINUTE = timedelta(minutes=1)
RUN = "run-signing-pair"
REASON = "Emergency bypass for incident INC-7070: the checker is unreachable and prod is down."

#: (certificate and key to use, what the refusal says)
UNUSABLE = ["mismatched", "expired", "not_yet_valid"]
SAID = {
    "mismatched": "does not match",
    "expired": "expired",
    "not_yet_valid": "not valid before",
}


def _pair(
    folder: Path,
    name: str,
    *,
    starts: timedelta = -DAY,
    ends: timedelta = DAY,
) -> tuple[Path, Path]:
    key = ec.generate_private_key(ec.SECP256R1())
    subject = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, name)])
    now = datetime.now(UTC)
    cert = (
        x509.CertificateBuilder()
        .subject_name(subject)
        .issuer_name(subject)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now + starts)
        .not_valid_after(now + ends)
        .sign(key, hashes.SHA256())
    )
    folder.mkdir(parents=True, exist_ok=True)
    key_path, cert_path = folder / f"{name}.pem", folder / f"{name}_cert.pem"
    key_path.write_bytes(
        key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )
    )
    cert_path.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    return key_path, cert_path


def _unusable(folder: Path, name: str, case: str) -> tuple[Path, Path]:
    if case == "mismatched":
        key, _ = _pair(folder / "one", name)
        _, cert = _pair(folder / "two", name)
        return key, cert
    if case == "expired":
        return _pair(folder, name, starts=-2 * DAY, ends=-DAY)
    return _pair(folder, name, starts=DAY, ends=2 * DAY)


def _run(*args: str, answer: str | None = None) -> tuple[int, str]:
    result = CliRunner().invoke(app, ["seal", *args], input=answer)
    return result.exit_code, " ".join(result.output.split())


def _policy_db(tmp_path: Path) -> Path:
    db = tmp_path / "merkle.db"
    store = PolicyStore(db)
    store.put(json.dumps(build_policy_predicate(["proposer"], ["approver"])))
    store.close()
    return db


def _propose(tmp_path: Path, key: Path, cert: Path) -> tuple[int, str]:
    return _run(
        "propose", RUN,
        "--justification", "Ready for production after the full review cycle.",
        "--key", str(key), "--cert", str(cert),
        "--db", str(_policy_db(tmp_path)),
        "--data-dir", str(tmp_path / "data"),
    )


@pytest.mark.parametrize("case", UNUSABLE)
def test_propose_refuses_and_stores_nothing(tmp_path: Path, case: str) -> None:
    make_capsule(RUN)
    code, output = _propose(tmp_path, *_unusable(tmp_path / "keys", "proposer", case))
    assert code == 1
    assert SAID[case] in output
    assert PromoteBundleStore(tmp_path / "data").list_proposals(RUN) == []


@pytest.mark.parametrize("case", UNUSABLE)
def test_approve_refuses_and_stores_nothing(tmp_path: Path, case: str) -> None:
    make_capsule(RUN)
    code, output = _propose(tmp_path, *_pair(tmp_path / "keys", "proposer"))
    assert code == 0, output
    store = PromoteBundleStore(tmp_path / "data")
    (proposal,) = store.list_proposals(RUN)
    key, cert = _unusable(tmp_path / "keys", "approver", case)

    code, output = _run(
        "approve", proposal,
        "--capsule-id", RUN,
        "--key", str(key), "--cert", str(cert),
        "--data-dir", str(tmp_path / "data"),
        "--insecure-self-signed",
        answer="y\n",
    )

    assert code == 1
    assert SAID[case] in output
    assert not store.approval_path(RUN, proposal).exists()


@pytest.mark.parametrize("case", UNUSABLE)
def test_bypass_refuses_and_stores_nothing(tmp_path: Path, case: str) -> None:
    make_capsule(RUN)
    key, cert = _unusable(tmp_path / "keys", "operator", case)

    code, output = _run(
        "bypass", RUN,
        "--reason", REASON,
        "--key", str(key), "--cert", str(cert),
        "--db", str(_policy_db(tmp_path)),
        "--data-dir", str(tmp_path / "data"),
    )

    assert code == 1
    assert SAID[case] in output
    assert PromoteBundleStore(tmp_path / "data").list_bypasses(RUN) == []


@pytest.fixture()
def serve_client(tmp_path: Path) -> Iterator[tuple[object, str]]:
    pytest.importorskip("fastapi")
    from fastapi.testclient import TestClient

    from novafabric.serve.app import create_app

    make_capsule(RUN, tmp_path / "runs")
    token = "test-token-signing-pair"
    api = create_app(
        capsule_dir=tmp_path / "runs", token=token, db_path=tmp_path / "r.db", static_dir=None
    )
    with TestClient(api) as client:
        yield client, token


@pytest.mark.parametrize("case", UNUSABLE)
def test_serve_bypass_refuses_and_stores_nothing(
    tmp_path: Path, serve_client: tuple[object, str], case: str
) -> None:
    from novafabric import _paths
    from novafabric.promote.service_data_dir import service_seal_data_dir

    client, token = serve_client
    key, cert = _unusable(tmp_path / "keys", "operator", case)

    res = client.post(  # type: ignore[attr-defined]
        f"/api/seal/{RUN}/bypass",
        json={
            "reason": REASON,
            "duration_hours": 2,
            "key_pem": key.read_text(),
            "cert_pem": cert.read_text(),
        },
        headers={"host": "127.0.0.1:4321", "Authorization": f"Bearer {token}"},
    )

    assert res.status_code == 422, res.text
    assert "does not match the certificate" in res.json()["detail"]
    data_dir = service_seal_data_dir()
    store = PromoteBundleStore(data_dir, fallback_dirs=_paths.seal_fallback_data_dirs(data_dir))
    assert store.list_bypasses(RUN) == []


@pytest.mark.parametrize(
    ("starts", "ends"),
    [(-DAY, DAY), (2 * MINUTE, DAY)],
    ids=["valid", "starts_within_the_clock_skew"],
)
def test_a_usable_pair_signs(tmp_path: Path, starts: timedelta, ends: timedelta) -> None:
    key, cert = _pair(tmp_path, "proposer", starts=starts, ends=ends)
    envelope = sign_promote_envelope(b"{}", PROPOSAL_PAYLOAD_TYPE, key, cert)
    assert json.loads(envelope)["signatures"]


@pytest.mark.parametrize(
    ("starts", "ends", "said"),
    [
        (10 * MINUTE, DAY, "not valid before"),
        # Expiry has no clock-skew allowance.
        (-DAY, -MINUTE, "expired"),
    ],
    ids=["starts_beyond_the_clock_skew", "just_expired"],
)
def test_the_signing_helper_refuses_by_default(
    tmp_path: Path, starts: timedelta, ends: timedelta, said: str
) -> None:
    key, cert = _pair(tmp_path, "proposer", starts=starts, ends=ends)
    with pytest.raises(UnusableSigningPairError, match=said):
        sign_promote_envelope(b"{}", PROPOSAL_PAYLOAD_TYPE, key, cert)
